"""매일 저녁 6~7시 슬롯에 [집냄새] 캘린더 주제로 Claude가 150자 이내 글을 쓰고
Threads에 게시한다. 글쓰기 규칙은 prd.md의 '## 글쓰기 규칙' 섹션에서 읽는다.

필요한 환경 변수 (GitHub Actions에서는 Secrets로 주입):
  ANTHROPIC_API_KEY     Claude API 키
  THREADS_ACCESS_TOKEN  Threads 장기 액세스 토큰
  THREADS_USER_ID       Threads 사용자 ID
선택:
  DRY_RUN=1             글만 생성하고 게시하지 않음
  POST_DATE=YYYY-MM-DD  특정 날짜 기준으로 실행 (테스트용)
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import anthropic
import requests

MAX_CHARS = 150
MODEL = "claude-opus-5-5"
KST = timezone(timedelta(hours=9))
THREADS_API = "https://graph.threads.net/v1.0"
HERE = Path(__file__).parent
TOPICS_FILE = HERE / "topics.json"
PRD_FILE = HERE / "prd.md"
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]
SLOT_START_HOUR, SLOT_END_HOUR = 18, 19  # 저녁 6~7시 KST 슬롯


def today_kst() -> date:
    override = os.environ.get("POST_DATE", "").strip()
    if override:
        return date.fromisoformat(override)
    return datetime.now(KST).date()


def pick_topic(d: date) -> dict:
    """캘린더(YYYY-MM-DD)에 있으면 그 주제, 없으면 요일 주제."""
    topics = json.loads(TOPICS_FILE.read_text(encoding="utf-8"))
    entry = topics.get("calendar", {}).get(d.isoformat())
    if entry:
        return entry
    return topics["weekdays"][WEEKDAYS[d.weekday()]]


def load_writing_rules() -> str:
    """prd.md의 '## 글쓰기 규칙' 섹션(다음 '## ' 제목 전까지)을 읽는다."""
    lines = PRD_FILE.read_text(encoding="utf-8").splitlines()
    out, inside = [], False
    for line in lines:
        if line.startswith("## "):
            if inside:
                break
            inside = line.strip() == "## 글쓰기 규칙"
            continue
        if inside:
            out.append(line)
    rules = "\n".join(out).strip()
    if not rules:
        raise RuntimeError("prd.md에서 '## 글쓰기 규칙' 섹션을 찾지 못했습니다.")
    return rules


def check_slot() -> None:
    """예약 실행이 저녁 6~7시 슬롯을 벗어나면 경고만 남긴다(게시는 진행)."""
    now = datetime.now(KST)
    if not (SLOT_START_HOUR <= now.hour < SLOT_END_HOUR):
        print(f"::warning::발행 슬롯(18~19시 KST) 밖에서 실행됨: {now:%H:%M} KST")


def generate_post(topic: dict, d: date) -> str:
    client = anthropic.Anthropic()  # ANTHROPIC_API_KEY 환경 변수 사용
    system = (
        "당신은 '집냄새'를 소재로 Threads에 매일 짧은 글을 올리는 한국어 작가입니다. "
        "아래 글쓰기 규칙을 반드시 지키고, 게시할 본문만 출력하세요.\n\n"
        + load_writing_rules()
    )
    prompt = (
        f"오늘은 {d.isoformat()} ({WEEKDAYS[d.weekday()]}요일)입니다.\n"
        f"주제: {topic['topic']}\n"
        f"관점: {topic.get('angle', '')}"
    )
    feedback = ""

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
        print(f"[재시도 {attempt + 1}] {len(text)}자 — 길이 초과", file=sys.stderr)
        feedback = f"\n\n(직전 결과가 {len(text)}자였습니다. 반드시 {MAX_CHARS}자 이내로 더 짧게 써 주세요.)"

    # 세 번 모두 길면 문장 경계 기준으로 자른다
    cut = text[:MAX_CHARS]
    for sep in (". ", "다.", "요.", "!", "?", "\n"):
        idx = cut.rfind(sep)
        if idx > MAX_CHARS // 2:
            return cut[: idx + len(sep)].strip()
    return cut.strip()


def publish_to_threads(text: str) -> str:
    token = os.environ["THREADS_ACCESS_TOKEN"]
    user_id = os.environ["THREADS_USER_ID"]

    # 1) 미디어 컨테이너 생성
    r = requests.post(
        f"{THREADS_API}/{user_id}/threads",
        data={"media_type": "TEXT", "text": text, "access_token": token},
        timeout=30,
    )
    r.raise_for_status()
    creation_id = r.json()["id"]

    # 2) 컨테이너 준비 대기 (텍스트는 보통 바로 끝남)
    for _ in range(10):
        s = requests.get(
            f"{THREADS_API}/{creation_id}",
            params={"fields": "status,error_message", "access_token": token},
            timeout=30,
        )
        s.raise_for_status()
        status = s.json().get("status")
        if status == "FINISHED":
            break
        if status in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"컨테이너 실패: {s.json()}")
        time.sleep(3)

    # 3) 게시
    p = requests.post(
        f"{THREADS_API}/{user_id}/threads_publish",
        data={"creation_id": creation_id, "access_token": token},
        timeout=30,
    )
    p.raise_for_status()
    return p.json()["id"]


def main() -> None:
    d = today_kst()
    topic = pick_topic(d)
    print(f"날짜: {d} / 주제: {topic['topic']} / 관점: {topic.get('angle', '')}")
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        check_slot()

    text = generate_post(topic, d)
    print(f"--- 생성된 글 ({len(text)}자) ---\n{text}\n---")

    if os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes"):
        print("DRY_RUN: 게시하지 않습니다.")
        return

    post_id = publish_to_threads(text)
    print(f"게시 완료: {post_id}")


if __name__ == "__main__":
    main()
