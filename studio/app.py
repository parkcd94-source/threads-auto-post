"""스레드 관리실(Threads Studio) — 독립 실행형 웹 앱.

Flask + SQLite 하나로 도는 작은 서버입니다. 업리카(Uplika) API로 연결된
스레드 계정을 읽고, 원문 + 사진 + 이어지는 댓글 체인을 저장한 뒤
버튼 한 번으로 실제 발행까지 합니다.

실행
  로컬       : pip install -r requirements.txt
               STUDIO_PASSCODE=1234 UPLIKA_API_KEY=sk_... python app.py
               -> http://localhost:8000
  Render     : gunicorn app:app  (render.yaml 참고)

환경 변수
  STUDIO_PASSCODE  화면 잠금 비밀번호. 비워 두면 누구나 들어올 수 있어요.
  UPLIKA_API_KEY   업리카 API 키(기본값). 화면에서 저장한 키가 있으면 그 키가 우선합니다.
  DATA_DIR         SQLite/업로드 사진을 둘 폴더 (기본: 현재 폴더)
  STUDIO_SECRET    세션 쿠키 서명 키 (기본: 비밀번호에서 유도)
  PORT             로컬 실행 포트 (기본 8000)

이 파일에는 어떤 비밀 값도 들어 있지 않습니다. 키는 환경 변수나
SQLite settings 테이블에만 저장되고, 화면/응답으로 다시 나가지 않습니다.
"""

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import quote

import requests
from flask import Flask, jsonify, make_response, redirect, request, send_file, session

APP_VERSION = "1.2.0"

# ------------------------------------------------------------------ paths

def _default_data_dir():
    if os.environ.get("VERCEL"):
        # 서버리스에서는 현재 폴더가 읽기 전용입니다 (/tmp 는 임시).
        return "/tmp/studio-data"
    return os.getcwd()


BASE_DIR = os.environ.get("DATA_DIR") or _default_data_dir()
DB_PATH = os.path.join(BASE_DIR, "studio.db")
UPLOAD_DIR = os.path.join(BASE_DIR, "uploads")
INDEX_HTML = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")

UPLIKA_BASE = "https://api.uplika.com/v1"
UPLIKA_CONNECT_URL = "https://uplika.com/dashboard/connections"
UPLIKA_TIMEOUT = 20
UPLIKA_UPLOAD_TIMEOUT = 60

MAX_MEDIA_BYTES = 4 * 1024 * 1024
MAX_ROOT_CHARS = 500          # 스레드 본문 한 토막
MAX_REPLY_CHARS = 500
MAX_REPLIES = 20
MAX_MEDIA_PER_ITEM = 20       # 스레드 한 토막에 붙는 사진 수(업리카 Threads 한도)
MAX_QUOTE_CHARS = 300         # 인용 메모(발행 텍스트가 아니라 보관용 메모)
MODES = ("exact", "reference")
STATUSES = ("ready", "scheduled", "posted", "failed")
PUBLISH_POLL_SECONDS = 45
PUBLISH_CHECK_SECONDS = 20

# ------------------------------------------------------------------ gate

PASSCODE = (os.environ.get("STUDIO_PASSCODE") or "").strip()
PASSCODE_SET = bool(PASSCODE)
SESSION_FLAG = "studio_ok"
SESSION_DAYS = int(os.environ.get("STUDIO_SESSION_DAYS") or 30)
MAX_FAILS = 8
FAIL_WINDOW = 600  # 초
_fails = {}
_fails_lock = threading.Lock()


def _secret_key():
    explicit = (os.environ.get("STUDIO_SECRET") or "").strip()
    if explicit:
        return explicit
    if PASSCODE:
        # 비밀번호에서 유도 → 재시작/재배포에도 로그인이 유지되고,
        # 저장소에는 아무것도 남지 않습니다. 비밀번호를 바꾸면 세션이 풀립니다.
        return hashlib.sha256(("threads-studio:" + PASSCODE).encode("utf-8")).hexdigest()
    return hashlib.sha256(("threads-studio-open:" + str(os.getpid())).encode()).hexdigest()


app = Flask(__name__, static_folder=None)
app.secret_key = _secret_key()
app.config.update(
    MAX_CONTENT_LENGTH=6 * 1024 * 1024,
    SESSION_COOKIE_NAME="studio_session",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.environ.get("RENDER") or os.environ.get("STUDIO_COOKIE_SECURE")),
    PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
    JSON_SORT_KEYS=False,
)

# ------------------------------------------------------------------ db

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id               TEXT PRIMARY KEY,
    handle           TEXT,
    display_name     TEXT,
    status           TEXT,
    expires_in_days  INTEGER,
    concept          TEXT DEFAULT '',
    schedule_time    TEXT DEFAULT '',
    enabled          INTEGER DEFAULT 1,
    avatar_url       TEXT,
    platform         TEXT,
    workspace_id     TEXT DEFAULT '',
    token_expires_at TEXT,
    health           TEXT,
    missing_json     TEXT,
    updated_at       TEXT
);
CREATE TABLE IF NOT EXISTS flows (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id    TEXT,
    title         TEXT,
    mode          TEXT,
    root_content  TEXT,
    root_media_id TEXT,
    root_media_ids TEXT DEFAULT '',
    replies_json  TEXT,
    schedule_note TEXT,
    status        TEXT DEFAULT 'ready',
    post_id       TEXT DEFAULT '',
    published_url TEXT DEFAULT '',
    published_at  TEXT DEFAULT '',
    publish_error TEXT DEFAULT '',
    created_at    TEXT,
    updated_at    TEXT
);
CREATE TABLE IF NOT EXISTS media (
    id         TEXT PRIMARY KEY,
    filename   TEXT,
    mime       TEXT,
    bytes      INTEGER,
    created_at TEXT
);
"""

_db_ready = set()
_db_lock = threading.Lock()

# 같은 플로우를 두 번 눌러도 한 번만 나가도록 (워커 1개 기준).
_publish_locks = set()
_publish_guard = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    if DB_PATH in _db_ready and os.path.isfile(DB_PATH):
        return
    with _db_lock:
        if DB_PATH in _db_ready and os.path.isfile(DB_PATH):
            return
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        conn = connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            cols = {row[1] for row in conn.execute("PRAGMA table_info(flows)")}
            for name, ddl in (
                ("post_id", "TEXT DEFAULT ''"),
                ("published_url", "TEXT DEFAULT ''"),
                ("published_at", "TEXT DEFAULT ''"),
                ("publish_error", "TEXT DEFAULT ''"),
                ("root_media_ids", "TEXT DEFAULT ''"),
            ):
                if name not in cols:
                    conn.execute("ALTER TABLE flows ADD COLUMN %s %s" % (name, ddl))
            acols = {row[1] for row in conn.execute("PRAGMA table_info(accounts)")}
            for name, ddl in (
                ("workspace_id", "TEXT DEFAULT ''"),
            ):
                if name not in acols:
                    conn.execute("ALTER TABLE accounts ADD COLUMN %s %s" % (name, ddl))
            conn.commit()
        finally:
            conn.close()
        _db_ready.add(DB_PATH)


def query(sql, args=()):
    conn = connect()
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def execute(sql, args=()):
    conn = connect()
    try:
        cur = conn.execute(sql, args)
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_setting(key):
    rows = query("SELECT value FROM settings WHERE key = ?", (key,))
    return rows[0]["value"] if rows else None


def set_setting(key, value):
    execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def delete_setting(key):
    execute("DELETE FROM settings WHERE key = ?", (key,))


def err(code, message, status=200):
    return jsonify(ok=False, error=code, message=message), status


def text(value, limit):
    if value is None:
        return ""
    return str(value)[:limit]


MEDIA_ID_RE = re.compile(r"[a-f0-9]{16}")


def clean_media_ids(value, legacy=None):
    """사진 id 목록 정리. 리스트·단일 문자열·예전 필드 모두 받는다."""
    if isinstance(value, list):
        raw = value
    elif isinstance(value, str) and value:
        raw = [value]
    else:
        raw = []
    if not raw and isinstance(legacy, str) and legacy:
        raw = [legacy]
    out = []
    for item in raw:
        if isinstance(item, str) and MEDIA_ID_RE.fullmatch(item) and item not in out:
            out.append(item)
    return out[:MAX_MEDIA_PER_ITEM]


def row_media_ids(row, list_key, single_key):
    """DB 행에서 사진 id 목록을 읽는다(새 목록 칼럼 우선, 없으면 예전 단일 칼럼)."""
    keys = row.keys()
    ids = []
    if list_key in keys and row[list_key]:
        try:
            parsed = json.loads(row[list_key])
        except (TypeError, ValueError):
            parsed = []
        ids = clean_media_ids(parsed)
    if not ids and single_key in keys and row[single_key]:
        ids = clean_media_ids(row[single_key])
    return ids


# ------------------------------------------------------------------ auth


def _client_ip():
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or request.remote_addr or "?"


def _blocked(ip):
    with _fails_lock:
        entry = _fails.get(ip)
        if not entry:
            return False
        count, started = entry
        if time.time() - started > FAIL_WINDOW:
            _fails.pop(ip, None)
            return False
        return count >= MAX_FAILS


def _note_fail(ip):
    with _fails_lock:
        count, started = _fails.get(ip, (0, time.time()))
        if time.time() - started > FAIL_WINDOW:
            count, started = 0, time.time()
        _fails[ip] = (count + 1, started)


def _clear_fail(ip):
    with _fails_lock:
        _fails.pop(ip, None)


def check_passcode(value):
    value = (value or "").strip()
    if not value or not PASSCODE:
        return False
    return hmac.compare_digest(value.encode("utf-8"), PASSCODE.encode("utf-8"))


def authorized():
    if not PASSCODE_SET:
        return True
    header = request.headers.get("X-Studio-Passcode")
    if header and check_passcode(header):
        return True
    return session.get(SESSION_FLAG) is True


def mark_session():
    session.permanent = True
    session[SESSION_FLAG] = True
    session["iat"] = now_iso()


OPEN_PATHS = ("/login", "/api/login", "/logout", "/healthz", "/robots.txt", "/favicon.ico")


@app.before_request
def _gate():
    init_db()
    path = request.path
    if path in OPEN_PATHS or path.startswith("/login"):
        return None
    if authorized():
        return None
    if path.startswith("/api/"):
        return err("locked", "비밀번호를 먼저 입력해 주세요.", 401)
    return redirect("/login?next=" + quote(path))


@app.after_request
def _headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


LOGIN_CSS = """
*{box-sizing:border-box}
body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;
  padding:24px;background:#0A0C0B;color:#B3BBAE;
  font-family:'Pretendard',-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo',system-ui,sans-serif;
  background-image:radial-gradient(circle at 1px 1px,rgba(224,240,205,.055) 1px,transparent 0);
  background-size:22px 22px;-webkit-font-smoothing:antialiased}
.card{width:100%;max-width:360px;background:#111413;border:1px solid #242A24;border-radius:18px;
  padding:26px 22px 22px;box-shadow:0 18px 40px rgba(0,0,0,.45)}
.brand{display:flex;align-items:center;gap:8px;margin-bottom:20px}
.led{width:7px;height:7px;border-radius:50%;background:#C8F25A;box-shadow:0 0 0 3px rgba(200,242,90,.18)}
.k{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:10px;letter-spacing:.22em;
  text-transform:uppercase;color:#78816E}
h1{margin:0 0 6px;font-size:26px;font-weight:800;letter-spacing:-.05em;color:#EEF1E6}
p.sub{margin:0 0 20px;font-size:12.5px;color:#78816E;line-height:1.55}
label{display:block;font-family:ui-monospace,Menlo,monospace;font-size:10px;letter-spacing:.14em;
  text-transform:uppercase;color:#78816E;margin-bottom:7px}
input{width:100%;background:#171B19;border:1px solid #323A30;border-radius:11px;padding:13px 14px;
  font:inherit;font-size:16px;letter-spacing:.12em;color:#EEF1E6;outline:none}
input:focus{border-color:#C8F25A}
button{width:100%;margin-top:12px;background:#C8F25A;color:#0B0E06;border:0;border-radius:11px;
  padding:13px;font:inherit;font-size:14.5px;font-weight:700;letter-spacing:-.02em;cursor:pointer}
button:active{transform:translateY(1px)}
.msg{margin:0 0 14px;border-radius:9px;padding:9px 11px;font-size:12px;line-height:1.5}
.msg.bad{background:rgba(240,117,95,.1);border:1px solid rgba(240,117,95,.32);color:#F0755F}
.msg.warn{background:rgba(240,180,98,.1);border:1px solid rgba(240,180,98,.32);color:#F0B462}
.foot{margin:18px 0 0;font-size:11px;color:#5C6455;line-height:1.6;text-align:center}
"""

LOGIN_HTML = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>스레드 관리실 · 잠금</title>
<style>%(css)s</style></head>
<body>
<form class="card" method="post" action="/login">
  <div class="brand"><span class="led"></span><span class="k">Threads Control Room</span></div>
  <h1>스레드 관리실</h1>
  <p class="sub">내 작업실이에요. 비밀번호를 넣으면 열려요.</p>
  %(message)s
  <label for="pw">비밀번호</label>
  <input id="pw" name="passcode" type="password" autocomplete="current-password"
         inputmode="text" autofocus required placeholder="••••">
  <button type="submit">열기</button>
  <p class="foot">이 화면의 비밀번호는 서버의 <b>STUDIO_PASSCODE</b> 값이에요.</p>
</form>
</body></html>
"""


def login_page(message="", status=200):
    body = LOGIN_HTML % {"css": LOGIN_CSS, "message": message}
    resp = make_response(body, status)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _next_target():
    nxt = request.values.get("next") or "/"
    if not nxt.startswith("/") or nxt.startswith("//") or nxt.startswith("/login"):
        return "/"
    return nxt


@app.get("/login")
def login_form():
    if authorized():
        return redirect(_next_target())
    return login_page()


@app.post("/login")
def login_submit():
    ip = _client_ip()
    if _blocked(ip):
        return login_page('<p class="msg bad">시도가 너무 많아요. 10분 뒤에 다시 해 주세요.</p>', 429)
    value = request.form.get("passcode") or (request.get_json(silent=True) or {}).get("passcode")
    if not check_passcode(value):
        _note_fail(ip)
        return login_page('<p class="msg bad">비밀번호가 맞지 않아요.</p>', 401)
    _clear_fail(ip)
    mark_session()
    if request.is_json:
        return jsonify(ok=True)
    return redirect(_next_target())


@app.post("/api/login")
def api_login():
    return login_submit()


@app.route("/logout", methods=["GET", "POST"])
@app.route("/api/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    if request.path.startswith("/api/") or request.is_json:
        return jsonify(ok=True)
    return redirect("/login")


@app.get("/healthz")
def healthz():
    return {"ok": True, "app": "threads-studio", "version": APP_VERSION}


@app.get("/robots.txt")
def robots():
    resp = make_response("User-agent: *\nDisallow: /\n", 200)
    resp.headers["Content-Type"] = "text/plain; charset=utf-8"
    return resp


@app.errorhandler(413)
def _too_large(_e):
    return err("too_large", "사진이 너무 커요. 조금 더 작은 사진으로 다시 골라 주세요.", 413)


@app.errorhandler(500)
def _server_error(_e):
    return err("server", "잠시 문제가 생겼어요. 다시 시도해 주세요.", 500)


# ------------------------------------------------------------------ views


def account_dict(row, ws_names=None):
    try:
        missing = json.loads(row["missing_json"] or "{}")
    except (TypeError, ValueError):
        missing = {}
    if not isinstance(missing, dict):
        missing = {}
    ws_id = (row["workspace_id"] if "workspace_id" in row.keys() else "") or ""
    ws_names = ws_names or {}
    return {
        "id": row["id"],
        "handle": row["handle"] or "",
        "display_name": row["display_name"] or "",
        "status": row["status"] or "unknown",
        "expires_in_days": row["expires_in_days"],
        "token_expires_at": row["token_expires_at"] or "",
        "platform": row["platform"] or "threads",
        "workspace_id": ws_id,
        "workspace_name": ws_names.get(ws_id, "") if ws_id else "",
        "health": row["health"] or "",
        "missing": {k: v for k, v in missing.items() if v},
        "concept": row["concept"] or "",
        "schedule_time": row["schedule_time"] or "",
        "enabled": int(row["enabled"] or 0),
    }


def workspace_names():
    """업리카 워크스페이스 id → 이름 (동기화할 때 저장해 둔다)."""
    try:
        raw = json.loads(get_setting("uplika_workspaces") or "{}")
    except (TypeError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def accounts_list():
    rows = query("SELECT * FROM accounts")
    rows = sorted(rows, key=lambda r: ((r["handle"] or "").lower(), r["id"]))
    names = workspace_names()
    return [account_dict(r, names) for r in rows]


def flow_dict(row, by_id):
    try:
        raw = json.loads(row["replies_json"] or "[]")
    except (TypeError, ValueError):
        raw = []
    replies = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            ids = clean_media_ids(item.get("media_ids"), item.get("media_id"))
            mid = ids[0] if ids else None
            replies.append(
                {
                    "content": item.get("content") or "",
                    "quote": item.get("quote") or "",
                    "media_id": mid,
                    "media_url": ("api/media/" + mid) if mid else None,
                    "media_ids": ids,
                    "media_urls": ["api/media/" + m for m in ids],
                }
            )
    acct = by_id.get(row["account_id"])
    root_ids = row_media_ids(row, "root_media_ids", "root_media_id")
    root_media = root_ids[0] if root_ids else None
    keys = row.keys()
    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "account_handle": (acct["handle"] if acct else "") or "",
        "account_display_name": (acct["display_name"] if acct else "") or "",
        "title": row["title"] or "",
        "mode": row["mode"] or "exact",
        "root_content": row["root_content"] or "",
        "root_media_id": root_media,
        "root_media_url": ("api/media/" + root_media) if root_media else None,
        "root_media_ids": root_ids,
        "root_media_urls": ["api/media/" + m for m in root_ids],
        "replies": replies,
        "reply_count": len(replies),
        "schedule_note": row["schedule_note"] or "",
        "status": row["status"] or "ready",
        "post_id": (row["post_id"] if "post_id" in keys else "") or "",
        "published_url": (row["published_url"] if "published_url" in keys else "") or "",
        "published_at": (row["published_at"] if "published_at" in keys else "") or "",
        "publish_error": (row["publish_error"] if "publish_error" in keys else "") or "",
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
    }


def flow_row(fid):
    rows = query("SELECT * FROM flows WHERE id = ?", (fid,))
    return rows[0] if rows else None


def flow_payload(fid):
    row = flow_row(fid)
    if not row:
        return None
    accts = {r["id"]: r for r in query("SELECT * FROM accounts")}
    return flow_dict(row, accts)


def flows_list():
    rows = query("SELECT * FROM flows ORDER BY id DESC")
    accts = {r["id"]: r for r in query("SELECT * FROM accounts")}
    return [flow_dict(r, accts) for r in rows]


# ------------------------------------------------------------------ uplika


class UplikaError(Exception):
    def __init__(self, code, message, status=200):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def env_uplika_key():
    return (os.environ.get("UPLIKA_API_KEY") or "").strip()


def uplika_key():
    """화면에서 저장한 키 우선, 없으면 환경 변수 키.

    1.2.0: 업리카 계정을 바꿔 쓸 때 화면에서 새 키를 넣어 환경 변수 키를
    덮어쓸 수 있다. 저장한 키를 지우면 환경 변수 키로 돌아간다.
    """
    db_key = (get_setting("uplika_api_key") or "").strip()
    if db_key:
        return db_key, "saved"
    env_key = env_uplika_key()
    if env_key:
        return env_key, "env"
    return "", None


def _auth_headers(key, workspace_id=""):
    headers = {"Authorization": "Bearer " + key, "Accept": "application/json"}
    if workspace_id:
        # 업리카 계정에 워크스페이스가 여러 개면 어느 것인지 꼭 알려야 한다.
        headers["x-uplika-workspace"] = workspace_id
    return headers


def _json_or_none(res):
    try:
        return res.json()
    except ValueError:
        return None


def _error_text(res):
    payload = _json_or_none(res)
    if isinstance(payload, dict):
        for path in (("message",), ("error", "message"), ("error",), ("detail",)):
            node = payload
            for key in path:
                node = node.get(key) if isinstance(node, dict) else None
            if isinstance(node, str) and node.strip():
                return node.strip()[:220]
        code = payload.get("code")
        if isinstance(code, str) and code:
            return code
    body = (res.text or "").strip().replace("\n", " ")
    return body[:220] if body else "HTTP %s" % res.status_code


def _raise_for(res, what):
    if res.status_code >= 400:
        detail = _error_text(res)
        if res.status_code in (401, 403):
            raise UplikaError(
                "auth",
                "업리카가 API 키를 거절했어요. 계정 탭에서 키를 확인해 주세요. (%s)" % detail,
            )
        if res.status_code == 402:
            raise UplikaError("billing", "업리카 쪽 결제/크레딧이 부족해요. (%s)" % detail)
        if res.status_code == 429:
            raise UplikaError("rate", "업리카 요청이 잠시 제한됐어요. 조금 뒤 다시 시도해 주세요. (%s)" % detail)
        if res.status_code == 400:
            payload = _json_or_none(res)
            node = payload.get("error") if isinstance(payload, dict) else None
            if isinstance(node, dict) and node.get("code") == "workspace_required":
                raise UplikaError(
                    "workspace_required",
                    "업리카 계정에 워크스페이스가 여러 개예요. 계정 탭에서 '업리카 계정 불러오기'를 눌러 "
                    "워크스페이스를 먼저 맞춘 뒤 다시 시도해 주세요. (%s)" % detail,
                )
        raise UplikaError("http_%s" % res.status_code, "%s 실패: %s" % (what, detail))


def media_row(media_id):
    rows = query("SELECT * FROM media WHERE id = ?", (media_id,))
    return rows[0] if rows else None


def _fetch_accounts(key, workspace_id=""):
    return requests.get(
        UPLIKA_BASE + "/accounts",
        headers=_auth_headers(key, workspace_id),
        timeout=UPLIKA_TIMEOUT,
    )


def _workspace_required(res):
    """400 workspace_required → {workspaces, message}. 그 외에는 None."""
    if res.status_code != 400:
        return None
    payload = _json_or_none(res)
    node = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(node, dict) or node.get("code") != "workspace_required":
        return None
    raw = node.get("workspaces")
    if not isinstance(raw, list):
        raw = []
    clean = []
    for ws in raw:
        if isinstance(ws, dict) and ws.get("id"):
            clean.append(
                {
                    "id": str(ws["id"]),
                    "name": str(ws.get("name") or ""),
                    "slug": str(ws.get("slug") or ""),
                    "channels": ws.get("channels"),
                }
            )
    return {"workspaces": clean, "message": str(node.get("message") or "")[:300]}


def account_workspace(account_id):
    """계정 행의 workspace_id (없으면 빈 문자열)."""
    rows = query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not rows:
        return ""
    row = rows[0]
    return (row["workspace_id"] if "workspace_id" in row.keys() else "") or ""


def upload_media(media_id, key, workspace_id=""):
    """사진 한 장: presign -> PUT -> complete. 돌려주는 값은 업리카 media id."""
    row = media_row(media_id)
    if not row:
        raise UplikaError("media_missing", "저장된 사진을 찾지 못했어요. 사진을 다시 올려 주세요.")
    path = os.path.join(UPLOAD_DIR, row["filename"])
    if not os.path.isfile(path):
        raise UplikaError("media_missing", "사진 파일이 남아 있지 않아요. 사진을 다시 올려 주세요.")
    with open(path, "rb") as fh:
        raw = fh.read()
    mime = row["mime"] or "image/jpeg"

    try:
        res = requests.post(
            UPLIKA_BASE + "/media/presign",
            json={
                "fileName": row["filename"],
                "contentType": mime,
                "bytes": len(raw),
            },
            headers=_auth_headers(key, workspace_id),
            timeout=UPLIKA_TIMEOUT,
        )
    except requests.RequestException:
        raise UplikaError("network", "업리카에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
    _raise_for(res, "사진 업로드 준비")

    payload = _json_or_none(res) or {}
    uplika_id = payload.get("id")
    upload_url = payload.get("uploadUrl")
    if not uplika_id or not upload_url:
        raise UplikaError("bad_presign", "업리카가 업로드 주소를 주지 않았어요. 다시 시도해 주세요.")

    try:
        put = requests.put(
            upload_url,
            data=raw,
            headers={"Content-Type": payload.get("contentType") or mime},
            timeout=UPLIKA_UPLOAD_TIMEOUT,
        )
    except requests.RequestException:
        raise UplikaError("network", "사진을 저장소로 보내지 못했어요. 잠시 뒤 다시 시도해 주세요.")
    if put.status_code >= 400:
        raise UplikaError("upload_failed", "사진 업로드가 거절됐어요 (HTTP %s)." % put.status_code)

    try:
        done = requests.post(
            UPLIKA_BASE + "/media/%s/complete" % quote(str(uplika_id)),
            headers=_auth_headers(key, workspace_id),
            timeout=UPLIKA_TIMEOUT,
        )
    except requests.RequestException:
        raise UplikaError("network", "사진 업로드 확인에 실패했어요. 잠시 뒤 다시 시도해 주세요.")
    _raise_for(done, "사진 업로드 확인")
    return str(uplika_id)


def build_thread_items(flow):
    """플로우 → [{content, mediaIds}] 체인. 발행 전에 길이를 검사한다."""
    items = []
    root = (flow["root_content"] or "").strip()
    root_ids = row_media_ids(flow, "root_media_ids", "root_media_id")
    if not root and not root_ids:
        raise UplikaError("empty", "본문이나 사진이 있어야 발행할 수 있어요.")
    if len(root) > MAX_ROOT_CHARS:
        raise UplikaError(
            "too_long",
            "본문이 %d자예요. 스레드는 한 토막 %d자까지예요." % (len(root), MAX_ROOT_CHARS),
        )
    items.append({"content": root, "mediaIds": root_ids})

    try:
        raw = json.loads(flow["replies_json"] or "[]")
    except (TypeError, ValueError):
        raw = []
    if not isinstance(raw, list):
        raw = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        content = (item.get("content") or "").strip()
        ids = clean_media_ids(item.get("media_ids"), item.get("media_id"))
        if not content and not ids:
            continue
        if len(content) > MAX_REPLY_CHARS:
            raise UplikaError(
                "too_long",
                "%d번째 댓글이 %d자예요. 한 토막 %d자까지예요."
                % (idx + 1, len(content), MAX_REPLY_CHARS),
            )
        items.append({"content": content, "mediaIds": ids})
    return items


def _target_status(post):
    targets = post.get("targets")
    if not isinstance(targets, list) or not targets:
        return post.get("status") or "publishing"
    states = [str(t.get("status") or "") for t in targets if isinstance(t, dict)]
    if not states:
        return post.get("status") or "publishing"
    if any(s == "failed" for s in states):
        return "failed"
    if any(s == "cancelled" for s in states):
        return "cancelled"
    if all(s == "published" for s in states):
        return "published"
    if any(s == "partial" for s in states):
        return "partial"
    if all(s in ("scheduled", "draft") for s in states):
        return states[0]
    return "publishing"


def _first_url(post):
    for t in post.get("targets") or []:
        if isinstance(t, dict) and t.get("url"):
            return str(t["url"])
    return ""


def _first_error(post):
    for t in post.get("targets") or []:
        if not isinstance(t, dict):
            continue
        node = t.get("error")
        if isinstance(node, dict) and node.get("message"):
            return str(node["message"])[:300]
        if isinstance(node, str) and node.strip():
            return node.strip()[:300]
    return ""


def poll_post(post_id, key, budget=None, workspace_id=""):
    """발행 상태를 마지막까지 따라간다. 202는 완료가 아니라서 꼭 다시 읽어야 한다."""
    if budget is None:
        budget = PUBLISH_POLL_SECONDS
    deadline = time.monotonic() + budget
    last = {}
    while True:
        try:
            res = requests.get(
                UPLIKA_BASE + "/posts/" + quote(str(post_id)),
                headers=_auth_headers(key, workspace_id),
                timeout=UPLIKA_TIMEOUT,
            )
        except requests.RequestException:
            if time.monotonic() >= deadline:
                return last
            time.sleep(2.5)
            continue
        if res.status_code < 400:
            payload = _json_or_none(res)
            if isinstance(payload, dict):
                last = payload
                if _target_status(payload) in ("published", "partial", "failed", "cancelled",
                                              "scheduled", "draft"):
                    return payload
        elif res.status_code != 429:
            _raise_for(res, "발행 상태 확인")
        if time.monotonic() >= deadline:
            return last
        time.sleep(2.5)


def finalize_flow(fid, post):
    """발행 결과를 플로우에 기록하고, 화면에 보낼 결과를 만든다."""
    state = _target_status(post)
    url = _first_url(post)
    error = _first_error(post)
    post_id = str(post.get("id") or "")

    message = ""
    if state == "published":
        execute(
            "UPDATE flows SET status = 'posted', post_id = ?, published_url = ?, "
            "published_at = ?, publish_error = '', updated_at = ? WHERE id = ?",
            (post_id, url, now_iso(), now_iso(), fid),
        )
    elif state in ("failed", "cancelled", "partial"):
        if state == "partial":
            message = "일부 채널만 발행됐어요. " + (error or "업리카 발행 기록을 확인해 주세요.")
        elif state == "cancelled":
            message = "발행이 취소됐어요. " + (error or "")
        else:
            message = error or "업리카가 발행을 실패로 돌려줬어요."
        execute(
            "UPDATE flows SET status = 'failed', post_id = ?, published_url = ?, "
            "publish_error = ?, updated_at = ? WHERE id = ?",
            (post_id, url, message.strip()[:400], now_iso(), fid),
        )
    else:
        execute(
            "UPDATE flows SET status = 'publishing', post_id = ?, published_url = ?, "
            "publish_error = '', updated_at = ? WHERE id = ?",
            (post_id, url, now_iso(), fid),
        )
        message = "업리카가 아직 발행 중이에요. 잠시 뒤 '발행 상태 확인'을 눌러 주세요."
    if state in ("scheduled", "draft"):
        execute(
            "UPDATE flows SET status = 'scheduled', post_id = ?, publish_error = '', updated_at = ? "
            "WHERE id = ?",
            (post_id, now_iso(), fid),
        )
        message = "업리카에 예약으로 잡혔어요. 예약 시각에 나갑니다."
    return state, url, error, message


# ------------------------------------------------------------------ load


@app.get("/")
def index():
    try:
        with open(INDEX_HTML, "rb") as fh:
            body = fh.read()
    except OSError:
        return "index.html을 찾지 못했어요.", 500
    resp = make_response(body)
    resp.headers["Content-Type"] = "text/html; charset=utf-8"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/load")
def load():
    key, source = uplika_key()
    return jsonify(
        ok=True,
        accounts=accounts_list(),
        flows=flows_list(),
        hasApiKey=bool(key),
        keySource=source,
        envKeySet=bool(env_uplika_key()),
        uplikaConnectUrl=UPLIKA_CONNECT_URL,
        passcodeSet=PASSCODE_SET,
        version=APP_VERSION,
    )


# -------------------------------------------------------------- settings


@app.post("/api/settings")
def settings_save():
    """화면에서 업리카 API 키를 저장·교체한다.

    환경 변수 키가 있어도 화면에서 저장한 키가 우선한다(업리카 계정을 바꿔
    쓸 때 환경 변수를 고치지 않고 바로 키를 바꾸기 위해서).
    """
    body = request.get_json(silent=True) or {}
    key = (body.get("apiKey") or "").strip()
    if len(key) < 20 or not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", key):
        return err("bad_key", "키 형식이 올바르지 않아요. 업리카 대시보드에서 다시 복사해 주세요.")
    set_setting("uplika_api_key", key)
    return jsonify(
        ok=True,
        hasApiKey=True,
        keySource="saved",
        envKeySet=bool(env_uplika_key()),
        overridesEnv=bool(env_uplika_key()),
    )


@app.delete("/api/settings")
def settings_clear():
    """화면에서 저장한 키를 지워 환경 변수 키로 돌아간다."""
    delete_setting("uplika_api_key")
    key, source = uplika_key()
    return jsonify(ok=True, hasApiKey=bool(key), keySource=source, envKeySet=bool(env_uplika_key()))


# -------------------------------------------------------------- accounts


@app.post("/api/accounts/sync")
def accounts_sync():
    """업리카에 연결된 스레드 계정을 가져온다.

    업리카 계정 하나에 워크스페이스가 여러 개면 /accounts가 400
    workspace_required와 함께 워크스페이스 목록을 준다. 그때는 워크스페이스마다
    x-uplika-workspace 헤더로 한 번씩 불러 모두 가져오고, 계정마다 어느
    워크스페이스의 계정인지(workspace_id)를 저장한다. 발행·사진·상태 확인도
    그 계정의 workspace_id를 함께 보낸다.
    """
    key, source = uplika_key()
    if not key:
        return err("no_key", "업리카 API 키가 아직 없어요. 계정 탭에서 키를 넣어 주세요.")

    try:
        res = _fetch_accounts(key)
    except requests.RequestException:
        return err("network", "업리카에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.")

    workspaces = []
    items = []          # [(workspace_id, item)]
    next_hint = None

    need_ws = _workspace_required(res)
    if need_ws is not None:
        workspaces = need_ws["workspaces"]
        if not workspaces:
            return err(
                "workspace_required",
                "업리카 계정에 워크스페이스가 여러 개인데 목록을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.",
            )
        for ws in workspaces:
            try:
                sub = _fetch_accounts(key, ws["id"])
            except requests.RequestException:
                return err("network", "업리카에 연결하지 못했어요. 잠시 뒤 다시 시도해 주세요.")
            if sub.status_code in (401, 403):
                return err("auth", "업리카가 이 API 키를 거절했어요. 키를 다시 확인해 주세요.")
            if sub.status_code >= 400:
                continue
            body = _json_or_none(sub)
            got = body.get("data") if isinstance(body, dict) else None
            if not isinstance(got, list):
                continue
            for item in got:
                if isinstance(item, dict) and item.get("id"):
                    items.append((ws["id"], item))
    else:
        if res.status_code in (401, 403):
            return err("auth", "업리카가 이 API 키를 거절했어요. 키를 다시 확인해 주세요.")
        if res.status_code >= 400:
            return err("http_%s" % res.status_code, "업리카가 오류를 돌려줬어요 (%s)." % res.status_code)
        body = _json_or_none(res)
        if body is None:
            return err("bad_json", "업리카 응답을 읽지 못했어요. 잠시 뒤 다시 시도해 주세요.")
        got = body.get("data") if isinstance(body, dict) else None
        if not isinstance(got, list):
            got = []
        items = [("", item) for item in got if isinstance(item, dict) and item.get("id")]
        next_hint = body.get("next") if isinstance(body, dict) else None
        if not isinstance(next_hint, dict):
            next_hint = None

    if not items:
        # 업리카가 "연결된 채널 없음"을 알려주면 그대로 화면에 보여 준다.
        next_hint = next_hint or {
            "action": "connect_channel",
            "url": UPLIKA_CONNECT_URL,
            "message": "No channel is connected yet. Open that link, connect one, then try again.",
        }
        next_hint.setdefault("url", UPLIKA_CONNECT_URL)

    stamp = now_iso()
    if workspaces:
        names = workspace_names()
        for ws in workspaces:
            if ws.get("name"):
                names[ws["id"]] = ws["name"]
        set_setting("uplika_workspaces", json.dumps(names, ensure_ascii=False))
    conn = connect()
    try:
        for workspace_id, item in items:
            missing = {
                "needsReconsent": item.get("needsReconsent") or [],
                "publishMissing": item.get("publishMissing") or [],
                "replyMissing": item.get("replyMissing") or [],
                "locked": item.get("locked") or [],
            }
            conn.execute(
                """
                INSERT INTO accounts (id, handle, display_name, status, expires_in_days,
                                      token_expires_at, avatar_url, platform, workspace_id,
                                      health, missing_json, concept, schedule_time, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '', 1, ?)
                ON CONFLICT(id) DO UPDATE SET
                    handle = excluded.handle,
                    display_name = excluded.display_name,
                    status = excluded.status,
                    expires_in_days = excluded.expires_in_days,
                    token_expires_at = excluded.token_expires_at,
                    avatar_url = excluded.avatar_url,
                    platform = excluded.platform,
                    workspace_id = excluded.workspace_id,
                    health = excluded.health,
                    missing_json = excluded.missing_json,
                    updated_at = excluded.updated_at
                """,
                (
                    item["id"],
                    item.get("handle") or "",
                    item.get("displayName") or "",
                    item.get("status") or "unknown",
                    item.get("expiresInDays"),
                    item.get("tokenExpiresAt") or "",
                    item.get("avatarUrl") or "",
                    item.get("platform") or "threads",
                    workspace_id,
                    item.get("health") or "",
                    json.dumps(missing, ensure_ascii=False),
                    stamp,
                ),
            )
        # 업리카에 같은 아이디가 연결되면 수동으로 적어둔 계정을 실제 계정으로 바꿔 준다.
        synced_handles = {}
        for workspace_id, item in items:
            handle_key = (item.get("handle") or "").strip().lstrip("@").lower()
            if handle_key:
                synced_handles[handle_key] = item["id"]
        for manual in conn.execute(
            "SELECT id, handle FROM accounts WHERE status = 'manual'"
        ).fetchall():
            handle_key = (manual["handle"] or "").strip().lstrip("@").lower()
            target = synced_handles.get(handle_key)
            if target:
                conn.execute(
                    "UPDATE flows SET account_id = ? WHERE account_id = ?", (target, manual["id"])
                )
                conn.execute("DELETE FROM accounts WHERE id = ?", (manual["id"],))
        # 지금 키(워크스페이스)에 없는 예전 계정 정리 — 초안이 있으면 표시만 남긴다.
        seen = {item["id"] for _ws, item in items}
        if items:
            for old in conn.execute(
                "SELECT id FROM accounts WHERE status != 'manual'"
            ).fetchall():
                if old["id"] in seen:
                    continue
                in_use = conn.execute(
                    "SELECT id FROM flows WHERE account_id = ? LIMIT 1", (old["id"],)
                ).fetchone()
                if in_use:
                    conn.execute(
                        "UPDATE accounts SET health = 'missing_in_key', updated_at = ? WHERE id = ?",
                        (stamp, old["id"]),
                    )
                else:
                    conn.execute("DELETE FROM accounts WHERE id = ?", (old["id"],))
        conn.commit()
    finally:
        conn.close()

    return jsonify(
        ok=True,
        synced=len(items),
        accounts=accounts_list(),
        workspaces=workspaces,
        next=next_hint,
        keySource=source,
        uplikaConnectUrl=UPLIKA_CONNECT_URL,
    )


@app.post("/api/accounts/<account_id>")
def account_update(account_id):
    body = request.get_json(silent=True) or {}
    row = query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not row:
        return err("not_found", "그 계정을 찾지 못했어요.", 404)

    fields = {}
    if "concept" in body:
        fields["concept"] = text(body.get("concept"), 400)
    if "schedule_time" in body:
        value = (body.get("schedule_time") or "").strip()
        if value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
            return err("bad_time", "시간은 HH:MM 형식으로 넣어 주세요.")
        fields["schedule_time"] = value
    if "enabled" in body:
        fields["enabled"] = 1 if body.get("enabled") in (True, 1, "1", "true") else 0
    if not fields:
        return err("nothing", "바꿀 값이 없어요.")

    fields["updated_at"] = now_iso()
    sets = ", ".join("%s = ?" % k for k in fields)
    execute("UPDATE accounts SET %s WHERE id = ?" % sets, tuple(fields.values()) + (account_id,))

    row = query("SELECT * FROM accounts WHERE id = ?", (account_id,))[0]
    return jsonify(ok=True, account=account_dict(row, workspace_names()))


@app.post("/api/accounts/manual")
def account_create_manual():
    """업리카에 아직 연결되지 않은 계정도 아이디만 적어 초안을 묶어둘 수 있게."""
    body = request.get_json(silent=True) or {}
    handle = text(body.get("handle"), 60).strip().lstrip("@").strip()
    if not re.fullmatch(r"[A-Za-z0-9._]{2,40}", handle):
        return err("bad_handle", "스레드 아이디는 영문·숫자·._ 2~40자로 넣어 주세요.")
    if query("SELECT id FROM accounts WHERE lower(handle) = lower(?)", (handle,)):
        return err("dup_handle", "이미 같은 아이디의 계정이 있어요.")
    display = text(body.get("display_name"), 80).strip() or handle
    aid = "manual_" + uuid.uuid4().hex[:8]
    execute(
        "INSERT INTO accounts (id, handle, display_name, status, enabled, missing_json, "
        "concept, schedule_time, updated_at) VALUES (?, ?, ?, 'manual', 1, '{}', '', '', ?)",
        (aid, handle, display, now_iso()),
    )
    row = query("SELECT * FROM accounts WHERE id = ?", (aid,))[0]
    return jsonify(ok=True, account=account_dict(row, workspace_names()))


@app.delete("/api/accounts/<account_id>")
def account_delete(account_id):
    rows = query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not rows:
        return err("not_found", "그 계정을 찾지 못했어요.", 404)
    if (rows[0]["status"] or "") != "manual":
        return err(
            "not_manual",
            "업리카에서 가져온 계정은 여기서 지울 수 없어요. 업리카 대시보드에서 연결을 끊어 주세요.",
        )
    if query("SELECT id FROM flows WHERE account_id = ? LIMIT 1", (account_id,)):
        return err("in_use", "이 계정으로 저장한 플로우가 있어서 지울 수 없어요.")
    execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    return jsonify(ok=True, deleted=account_id)


# ----------------------------------------------------------------- media


@app.post("/api/media")
def media_upload():
    body = request.get_json(silent=True) or {}
    data_url = body.get("dataUrl") or ""
    if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
        return err("bad_image", "사진 데이터가 올바르지 않아요.")

    head, _, payload = data_url.partition(",")
    if "base64" not in head:
        return err("bad_image", "사진 데이터가 올바르지 않아요.")
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return err("bad_image", "사진을 읽지 못했어요.")

    if len(raw) > MAX_MEDIA_BYTES:
        return err(
            "too_large",
            "사진이 아직 커요(%dKB). 조금 작은 사진으로 다시 골라 주세요." % (len(raw) // 1024),
        )

    if raw.startswith(b"\xff\xd8\xff"):
        ext, mime = "jpg", "image/jpeg"
    elif raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext, mime = "png", "image/png"
    else:
        return err("bad_image", "JPEG나 PNG 사진만 올릴 수 있어요.")

    media_id = uuid.uuid4().hex[:16]
    filename = "%s.%s" % (media_id, ext)
    path = os.path.join(UPLOAD_DIR, filename)
    with open(path, "wb") as fh:
        fh.write(raw)

    execute(
        "INSERT INTO media(id, filename, mime, bytes, created_at) VALUES (?, ?, ?, ?, ?)",
        (media_id, filename, mime, len(raw), now_iso()),
    )
    return jsonify(ok=True, id=media_id, url="api/media/" + media_id, bytes=len(raw))


@app.get("/api/media/<media_id>")
def media_get(media_id):
    if not re.fullmatch(r"[a-f0-9]{16}", media_id):
        return err("not_found", "그 사진을 찾지 못했어요.", 404)
    rows = query("SELECT * FROM media WHERE id = ?", (media_id,))
    if not rows:
        return err("not_found", "그 사진을 찾지 못했어요.", 404)
    row = rows[0]
    path = os.path.join(UPLOAD_DIR, row["filename"])
    if not os.path.isfile(path):
        return err("not_found", "사진 파일이 남아 있지 않아요.", 404)
    resp = send_file(path, mimetype=row["mime"], max_age=31536000, conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return resp


# ----------------------------------------------------------------- flows


def clean_replies(value):
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    out = []
    for item in value[:MAX_REPLIES]:
        if not isinstance(item, dict):
            continue
        content = text(item.get("content"), MAX_REPLY_CHARS)
        ids = clean_media_ids(item.get("media_ids"), item.get("media_id"))
        quote = text(item.get("quote"), MAX_QUOTE_CHARS).strip()
        if not content.strip() and not ids:
            continue
        out.append(
            {
                "content": content,
                "media_id": ids[0] if ids else None,
                "media_ids": ids,
                "quote": quote,
            }
        )
    return out


@app.post("/api/flows")
def flow_save():
    body = request.get_json(silent=True) or {}
    fid = body.get("id")

    set_fields = {}

    if "account_id" in body:
        account_id = text(body.get("account_id"), 80)
        if not query("SELECT id FROM accounts WHERE id = ?", (account_id,)):
            return err("no_account", "그 계정을 찾지 못했어요. 계정 탭에서 새로고침해 주세요.")
        set_fields["account_id"] = account_id
    if "title" in body:
        set_fields["title"] = text(body.get("title"), 80).strip()
    if "mode" in body:
        mode = body.get("mode")
        if mode not in MODES:
            return err("bad_mode", "발행 방식이 올바르지 않아요.")
        set_fields["mode"] = mode
    if "root_content" in body:
        set_fields["root_content"] = text(body.get("root_content"), 4000)
    if "root_media_ids" in body or "root_media_id" in body:
        raw_ids = body.get("root_media_ids")
        if raw_ids is None:
            raw_ids = body.get("root_media_id")
        raw_list = raw_ids if isinstance(raw_ids, list) else ([raw_ids] if raw_ids else [])
        for candidate in raw_list:
            if candidate and not re.fullmatch(r"[a-f0-9]{16}", str(candidate)):
                return err("bad_media", "사진을 다시 올려 주세요.")
        ids = clean_media_ids(raw_ids)
        set_fields["root_media_ids"] = json.dumps(ids)
        set_fields["root_media_id"] = ids[0] if ids else None
    if "replies" in body:
        replies = clean_replies(body.get("replies"))
        if replies is None:
            return err("bad_replies", "댓글 형식이 올바르지 않아요.")
        set_fields["replies_json"] = json.dumps(replies, ensure_ascii=False)
    if "schedule_note" in body:
        set_fields["schedule_note"] = text(body.get("schedule_note"), 120).strip()
    if "status" in body:
        status = body.get("status")
        if status not in STATUSES:
            return err("bad_status", "상태 값이 올바르지 않아요.")
        set_fields["status"] = status
        if status != "posted":
            set_fields["published_url"] = ""
            set_fields["publish_error"] = ""

    if not set_fields:
        return err("nothing", "저장할 값이 없어요.")

    set_fields["updated_at"] = now_iso()

    if fid:
        try:
            fid = int(fid)
        except (TypeError, ValueError):
            return err("bad_id", "플로우 번호가 올바르지 않아요.")
        if not flow_row(fid):
            return err("not_found", "그 플로우를 찾지 못했어요.", 404)
        sets = ", ".join("%s = ?" % k for k in set_fields)
        execute("UPDATE flows SET %s WHERE id = ?" % sets, tuple(set_fields.values()) + (fid,))
    else:
        for required in ("account_id", "root_content", "replies_json"):
            if required not in set_fields:
                return err("missing", "계정과 본문을 확인해 주세요.")
        set_fields.setdefault("title", "")
        set_fields.setdefault("mode", "exact")
        set_fields.setdefault("root_media_id", None)
        set_fields.setdefault("root_media_ids", "[]")
        set_fields.setdefault("schedule_note", "")
        set_fields.setdefault("status", "ready")
        set_fields["created_at"] = now_iso()
        cols = ", ".join(set_fields.keys())
        marks = ", ".join("?" for _ in set_fields)
        fid = execute(
            "INSERT INTO flows (%s) VALUES (%s)" % (cols, marks), tuple(set_fields.values())
        )

    return jsonify(ok=True, flow=flow_payload(fid))


@app.delete("/api/flows/<int:fid>")
def flow_delete(fid):
    if not flow_row(fid):
        return err("not_found", "그 플로우를 찾지 못했어요.", 404)
    execute("DELETE FROM flows WHERE id = ?", (fid,))
    return jsonify(ok=True, deleted=fid)


@app.route("/api/flows/<int:fid>/account", methods=["PATCH", "PUT", "POST"])
def flow_switch_account(fid):
    """초안 한 건의 발행 계정만 바꿔요(보관함 카드의 계정 변경)."""
    row = flow_row(fid)
    if not row:
        return err("not_found", "그 플로우를 찾지 못했어요.", 404)
    if (row["status"] or "") == "publishing":
        return err("busy", "지금 발행 중이라 계정을 바꿀 수 없어요. 발행이 끝난 뒤에 바꿔 주세요.")

    body = request.get_json(silent=True) or {}
    account_id = text(body.get("account_id"), 80).strip()
    if not account_id:
        return err("missing_account", "바꿀 계정을 골라 주세요.")
    account = query("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not account:
        return err("no_account", "그 계정을 찾지 못했어요. 계정 탭에서 새로고침해 주세요.")

    was_posted = (row["status"] or "") == "posted"
    if (row["account_id"] or "") == account_id:
        return jsonify(ok=True, changed=False, published=was_posted, flow=flow_payload(fid))

    execute(
        "UPDATE flows SET account_id = ?, updated_at = ? WHERE id = ?",
        (account_id, now_iso(), fid),
    )
    return jsonify(
        ok=True,
        changed=True,
        published=was_posted,
        account=account_dict(account[0], workspace_names()),
        flow=flow_payload(fid),
    )


def _begin_publish(fid):
    with _publish_guard:
        if fid in _publish_locks:
            return False
        _publish_locks.add(fid)
        return True


def _end_publish(fid):
    with _publish_guard:
        _publish_locks.discard(fid)


@app.post("/api/flows/<int:fid>/publish")
def flow_publish(fid):
    """지금 바로 발행: 사진 업로드 → 체인 발행 → 상태 확인까지."""
    row = flow_row(fid)
    if not row:
        return err("not_found", "그 플로우를 찾지 못했어요.", 404)

    key, _source = uplika_key()
    if not key:
        return err(
            "no_key",
            "업리카 API 키가 없어요. 계정 탭에서 키를 넣거나 호스팅의 UPLIKA_API_KEY를 설정해 주세요.",
        )
    if not row["account_id"]:
        return err("no_account", "발행할 계정이 지정되지 않았어요. 플로우를 수정해 계정을 골라 주세요.")
    acct_rows = query("SELECT * FROM accounts WHERE id = ?", (row["account_id"],))
    if acct_rows and (acct_rows[0]["status"] or "") == "manual":
        return err(
            "not_connected",
            "이 계정은 업리카에 아직 연결돼 있지 않아요. 업리카 대시보드에서 연결한 뒤 계정 탭에서 "
            "'업리카 계정 불러오기'를 누르고, 플로우를 수정해 실제 계정을 골라 주세요.",
        )
    if acct_rows and (acct_rows[0]["health"] or "") == "missing_in_key":
        return err(
            "not_connected",
            "이 계정은 지금 업리카 키의 워크스페이스에 없어요. 계정 탭에서 키를 확인하고 "
            "'업리카 계정 불러오기'를 다시 눌러 주세요.",
        )
    workspace_id = account_workspace(row["account_id"])

    try:
        items = build_thread_items(row)
    except UplikaError as exc:
        return err(exc.code, exc.message)

    if not _begin_publish(fid):
        return err("busy", "이 플로우는 지금 발행 중이에요. 잠시 뒤 '발행 상태 확인'을 눌러 주세요.")

    post_id = ""
    try:
        media_ids = {}
        for item in items:
            for mid in item.get("mediaIds") or []:
                if mid not in media_ids:
                    media_ids[mid] = upload_media(mid, key, workspace_id)

        payload = {
            "accountIds": [row["account_id"]],
            "threadItems": [
                {"content": item["content"], "mediaIds": [media_ids[m] for m in item["mediaIds"]]}
                if item["mediaIds"]
                else {"content": item["content"]}
                for item in items
            ],
        }
        if len(items) == 1:
            payload["content"] = items[0]["content"]
            if items[0]["mediaIds"]:
                payload["mediaIds"] = [media_ids[m] for m in items[0]["mediaIds"]]
            payload.pop("threadItems")

        execute(
            "UPDATE flows SET status = 'publishing', publish_error = '', updated_at = ? WHERE id = ?",
            (now_iso(), fid),
        )

        try:
            res = requests.post(
                UPLIKA_BASE + "/posts",
                json=payload,
                headers=_auth_headers(key, workspace_id),
                timeout=UPLIKA_UPLOAD_TIMEOUT,
            )
        except requests.RequestException:
            raise UplikaError("network", "업리카에 발행 요청을 보내지 못했어요. 잠시 뒤 다시 시도해 주세요.")
        _raise_for(res, "발행 요청")

        post = _json_or_none(res) or {}
        post_id = str(post.get("id") or "")
        if not post_id:
            raise UplikaError("bad_response", "업리카가 발행 번호를 주지 않았어요. 보관함에서 상태를 확인해 주세요.")

        final = post if _target_status(post) in ("published", "partial", "failed", "cancelled") else poll_post(post_id, key, workspace_id=workspace_id)
        if not final:
            final = {"id": post_id, "status": "publishing", "targets": post.get("targets") or []}
        final.setdefault("id", post_id)
    except UplikaError as exc:
        if post_id:
            # 발행 요청은 이미 나갔어요. 실패로 단정하지 않고 진행 중으로 둔다.
            execute(
                "UPDATE flows SET status = 'publishing', post_id = ?, publish_error = ?, "
                "updated_at = ? WHERE id = ?",
                (post_id, ("확인 필요: " + exc.message)[:400], now_iso(), fid),
            )
            return jsonify(ok=True, status="publishing", postId=post_id, flow=flow_payload(fid),
                           message="발행은 나갔는데 결과를 확인하지 못했어요. '발행 상태 확인'을 눌러 주세요.")
        execute(
            "UPDATE flows SET status = 'failed', publish_error = ?, updated_at = ? WHERE id = ?",
            (exc.message[:400], now_iso(), fid),
        )
        return err(exc.code, exc.message)
    finally:
        _end_publish(fid)

    state, url, _msg, note = finalize_flow(fid, final)
    flow = flow_payload(fid)
    if state == "published":
        return jsonify(ok=True, status="posted", postId=flow["post_id"], url=url, flow=flow,
                       message="스레드에 발행했어요.")
    if state in ("failed", "cancelled", "partial"):
        return jsonify(ok=False, error="publish_failed", status="failed", postId=flow["post_id"],
                       url=url, flow=flow, message=flow["publish_error"] or note)
    if state in ("scheduled", "draft"):
        return jsonify(ok=True, status="scheduled", postId=flow["post_id"], url=url, flow=flow,
                       message=note)
    return jsonify(ok=True, status="publishing", postId=flow["post_id"], url=url, flow=flow,
                   message=note or "업리카가 아직 발행 중이에요. 잠시 뒤 상태를 확인해 주세요.")


@app.post("/api/flows/<int:fid>/check")
def flow_check(fid):
    row = flow_row(fid)
    if not row:
        return err("not_found", "그 플로우를 찾지 못했어요.", 404)
    post_id = row["post_id"] if "post_id" in row.keys() else ""
    if not post_id:
        return err("no_post", "아직 발행 기록이 없어요. '지금 발행'을 눌러 주세요.")
    key, _source = uplika_key()
    if not key:
        return err("no_key", "업리카 API 키가 없어요.")

    try:
        final = poll_post(post_id, key, budget=PUBLISH_CHECK_SECONDS,
                          workspace_id=account_workspace(row["account_id"]))
    except UplikaError as exc:
        return err(exc.code, exc.message)
    if not final:
        return jsonify(ok=True, status="publishing", flow=flow_payload(fid),
                       message="아직 업리카 쪽 응답이 없어요. 잠시 뒤 다시 확인해 주세요.")

    state, url, _msg, note = finalize_flow(fid, final)
    flow = flow_payload(fid)
    if state == "published":
        return jsonify(ok=True, status="posted", url=url, flow=flow, message="발행이 끝났어요.")
    if state in ("failed", "cancelled", "partial"):
        return jsonify(ok=False, error="publish_failed", status="failed", flow=flow,
                       message=flow["publish_error"] or "발행에 실패했어요.")
    return jsonify(ok=True, status="publishing", flow=flow, message=note)


def _startup_note():
    if not PASSCODE_SET:
        print("[studio] STUDIO_PASSCODE가 없어 누구나 접속할 수 있습니다. 공개 주소라면 꼭 설정하세요.")
    if not uplika_key()[0]:
        print("[studio] UPLIKA_API_KEY가 없습니다. 화면 계정 탭에서 넣거나 환경 변수로 설정하세요.")
    print("[studio] data dir: %s" % BASE_DIR)


if __name__ == "__main__":
    init_db()
    _startup_note()
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT") or 8000),
        debug=False,
        threaded=True,
    )
