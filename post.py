"""여러 Threads 계정에 매일 오전 7시(KST) 카테고리별 글을 게시한다.

흐름
  1. accounts.json의 계정 중 enabled이고 토큰 Secret이 있는 계정만 고른다.
  2. 계정마다 categories/<카테고리>/topics.json에서 오늘의 주제를 고른다.
     - special(MM-DD)에 오늘이 있으면 그 주제(기념일은 같은 카테고리 전체가 같은 주제)
     - 아니면 pool을 계정 slot만큼 어긋나게 돌려 써서, 같은 날 같은 주제가 겹치지 않게 한다.
  3. categories/<카테고리>/rules.md 전체를 지시문으로 Claude가 150자 이내 글을 쓴다.
  4. 예약 실행이면 07:00 KST까지 기다렸다가 계정마다 20~40초 간격으로 게시한다.

환경 변수
  ALL_SECRETS       GitHub Secrets 전체(JSON). 없으면 일반 환경 변수에서 찾는다.
    ANTHROPIC_API_KEY
    THREADS_TOKEN_<KEY>   계정별 Threads 장기 액세스 토큰 (예: THREADS_TOKEN_HOME01)
  DRY_RUN=1         글만 생성하고 게시하지 않음
  POST_DATE=YYYY-MM-DD  기준 날짜 (테스트용)
  ONLY_ACCOUNT=home01   이 계정만 실행 (쉼표로 여러 개)
"""

import json
import os
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import anthropic
import requests

MAX_CHARS = 150
MODEL = "claude-opus-5-5"
KST = timezone(timedelta(hours=9))
PUBLISH_HOUR, PUBLISH_MINUTE = 7, 0  # 오전 7시 KST
GAP_SECONDS = (20, 40)  # 계정 사이 게시 간격(초)
THREADS_API = "https://graph.threads.net/v1.0"
HERE = Path(__file__).parent
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]


# ---------- 설정 읽기 ----------

def load_secrets() -> dict:
    raw = os.environ.get("ALL_SECRETS", "").strip()
    secrets = json.loads(raw) if raw else {}
    # 로컬 실행 대비: 일반 환경 변수도 함께 본다
    for k, v in os.environ.items():
        if k == "ANTHROPIC_API_KEY" or k.startswith("THREADS_TOKEN_"):
            secrets.setdefault(k, v)
    return secrets


def token_name(key: str) -> str:
    return f"THREADS_TOKEN_{key.upper()}"


def today_kst() -> date:
    override = os.environ.get("POST_DATE", "").strip()
    return date.fromisoformat(override) if override else datetime.now(KST).date()


def load_category(cat: str) -> tuple[dict, str]:
    folder = HERE / "categories" / cat
    topics = json.loads((folder / "topics.json").read_text(encoding="utf-8"))
    rules = (folder / "rules.md").read_text(encoding="utf-8").strip()
    return topics, rules


def pick_topic(topics: dict, slot: int, d: date) -> dict:
    special = topics.get("special", {}).get(d.strftime("%m-%d"))
    if special:
        return special
    pool = topics["pool"]
    step = max(1, len(pool) // 10)  # 60개면 6칸씩 어긋남 → 10개 계정이 같은 날 겹치지 않음
    return pool[(d.toordinal() + slot * step) % len(pool)]


# ---------- 글 생성 ----------

def generate_post(client: anthropic.Anthropic, rules: str, category_name: str,
                  audience: str, topic: dict, d: date) -> str:
    system = (
        f"당신은 Threads에 '{category_name}' 카테고리의 짧은 글을 매일 올리는 한국어 작가입니다. "
        "아래 글쓰기 규칙을 반드시 지키고, 게시할 본문만 출력하세요.\n\n" + rules
    )
    prompt = (
        f"오늘은 {d.isoformat()} ({WEEKDAYS[d.weekday()]}요일)입니다.\n"
        f"이 계정의 독자: {audience}\n"
        f"주제: {topic['topic']}\n"
        f"관점: {topic.get('angle', '')}\n"
        "독자의 상황에 맞는 장면과 팁으로 써 주세요."
    )
    feedback, text = "", ""
    for attempt in range(3):
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=system,
            messages=[{"role": "user", "content": prompt + feedback}],
        )
        if response.stop_reason == "refusal":
            raise RuntimeError(f"Claude가 요청을 거절했습니다: {response.stop_details}")
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        text = text.strip('"“”')
        if 0 < len(text) <= MAX_CHARS:
            return text
        print(f"    [재시도 {attempt + 1}] {len(text)}자 — 길이 초과", file=sys.stderr)
        feedback = f"\n\n(직전 결과가 {len(text)}자였습니다. 반드시 {MAX_CHARS}자 이내로 더 짧게 써 주세요.)"

    cut = text[:MAX_CHARS]
    for sep in (". ", "다.", "요.", "!", "?", "\n"):
        idx = cut.rfind(sep)
        if idx > MAX_CHARS // 2:
            return cut[: idx + len(sep)].strip()
    return cut.strip()


# ---------- Threads 게시 ----------

def _check(r: requests.Response) -> dict:
    """오류 메시지에 토큰이 든 URL이 찍히지 않도록 직접 검사한다."""
    if not r.ok:
        raise RuntimeError(f"Threads API {r.status_code}: {r.text[:300]}")
    return r.json()


def publish_to_threads(token: str, text: str) -> str:
    user_id = _check(requests.get(
        f"{THREADS_API}/me", params={"fields": "id", "access_token": token}, timeout=30))["id"]

    creation_id = _check(requests.post(
        f"{THREADS_API}/{user_id}/threads",
        data={"media_type": "TEXT", "text": text, "access_token": token},
        timeout=30,
    ))["id"]

    for _ in range(10):
        info = _check(requests.get(
            f"{THREADS_API}/{creation_id}",
            params={"fields": "status,error_message", "access_token": token},
            timeout=30,
        ))
        status = info.get("status")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"컨테이너 실패: {info}")
        time.sleep(3)

    return _check(requests.post(
        f"{THREADS_API}/{user_id}/threads_publish",
        data={"creation_id": creation_id, "access_token": token},
        timeout=30,
    ))["id"]


def wait_until_publish_time() -> None:
    now = datetime.now(KST)
    target = now.replace(hour=PUBLISH_HOUR, minute=PUBLISH_MINUTE, second=0, microsecond=0)
    wait = (target - now).total_seconds()
    if 0 < wait < 2 * 3600:
        print(f"게시 시각 {target:%H:%M} KST까지 {int(wait)}초 대기합니다.")
        time.sleep(wait)
    elif wait <= 0 and now - target > timedelta(minutes=30):
        print(f"::warning::게시 시각보다 늦게 실행됨: {now:%H:%M} KST")


# ---------- 메인 ----------

def main() -> None:
    d = today_kst()
    dry_run = os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
    only = {k.strip().lower() for k in os.environ.get("ONLY_ACCOUNT", "").split(",") if k.strip()}
    secrets = load_secrets()

    accounts = json.loads((HERE / "accounts.json").read_text(encoding="utf-8"))["accounts"]
    targets = []
    for acc in accounts:
        if only and acc["key"].lower() not in only:
            continue
        if not acc.get("enabled", True):
            continue
        if not dry_run and not secrets.get(token_name(acc["key"])):
            print(f"- {acc['key']}: 토큰 Secret({token_name(acc['key'])})이 없어 건너뜀")
            continue
        targets.append(acc)

    if not targets:
        print("게시할 계정이 없습니다. 토큰 Secret을 등록했는지 확인하세요.")
        return

    if not secrets.get("ANTHROPIC_API_KEY"):
        sys.exit("ANTHROPIC_API_KEY가 없습니다.")
    client = anthropic.Anthropic(api_key=secrets["ANTHROPIC_API_KEY"])

    print(f"날짜: {d} ({WEEKDAYS[d.weekday()]}) / 대상 계정 {len(targets)}개\n")
    cache: dict[str, tuple[dict, str]] = {}
    drafts, failed = [], []
    for acc in targets:
        cat = acc["category"]
        if cat not in cache:
            cache[cat] = load_category(cat)
        topics, rules = cache[cat]
        topic = pick_topic(topics, acc["slot"], d)
        try:
            text = generate_post(client, rules, topics.get("name", cat), acc["audience"], topic, d)
        except Exception as e:  # 한 계정이 실패해도 나머지는 계속
            print(f"✗ {acc['key']} 글 생성 실패: {e}")
            failed.append(acc["key"])
            continue
        print(f"■ {acc['key']} [{topics.get('name', cat)}] {topic['topic']} — {len(text)}자\n{text}\n")
        drafts.append((acc, text))

    if dry_run:
        print("DRY_RUN: 게시하지 않습니다.")
    else:
        if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
            wait_until_publish_time()
        random.shuffle(drafts)
        for i, (acc, text) in enumerate(drafts):
            if i:
                time.sleep(random.uniform(*GAP_SECONDS))
            try:
                post_id = publish_to_threads(secrets[token_name(acc["key"])], text)
                print(f"✓ {acc['key']} 게시 완료 ({datetime.now(KST):%H:%M:%S}) id={post_id}")
            except Exception as e:
                print(f"✗ {acc['key']} 게시 실패: {e}")
                failed.append(acc["key"])

    if failed:
        sys.exit(f"실패한 계정: {', '.join(failed)}")


if __name__ == "__main__":
    main()
