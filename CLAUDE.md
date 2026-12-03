# CLAUDE.md — Threads [집냄새] 자동 게시

매일 저녁 6~7시(KST) GitHub Actions가 `post.py`를 실행해, `topics.json`의 날짜별 주제로 Claude가 150자 이내 글을 쓰고 Threads에 게시한다. 운영 절차는 `threads-post` 스킬(스레드 글 발행, `.claude/skills/threads-post/SKILL.md`)을 따른다.

## 파일과 역할

| 파일 | 역할 |
|---|---|
| `prd.md` | 기획과 **글쓰기 규칙의 원본**. `## 글쓰기 규칙` 섹션이 그대로 Claude 지시문이 된다 |
| `topics.json` | `calendar`(YYYY-MM-DD → topic, angle), 캘린더가 끝난 뒤 쓰는 `weekdays` |
| `post.py` | 주제 선택 → 글 생성 → 150자 검증 → Threads 게시 |
| `.github/workflows/threads-post.yml` | cron `10 9 * * *`(18:10 KST) + 수동 실행 |

## 글쓰기 규칙 (요약 — 원본은 prd.md, 다르면 prd.md가 우선)

- 공백·해시태그 포함 150자 이내, 본문만, 2~4문장.
- 첫 문장은 냄새가 떠오르는 장면, 가운데는 공감이나 팁 하나, 끝은 여운이나 질문.
- 친근한 해요체, 훈계하지 않기. 해시태그 0~2개(`#집냄새` 우선), 이모지 0~1개.
- 금지: 브랜드·광고, 효능 과장과 건강 주장, 출처 없는 통계, 체취 비하, 위험한 청소법(세제 섞기 등).

## 작업 규칙

- **글쓰기 규칙은 prd.md에서만 고친다.** `post.py`에 규칙 문장을 복사하지 않는다. `## 글쓰기 규칙` 제목은 바꾸지 않는다.
- **글자 수 한도**는 prd.md와 `post.py`의 `MAX_CHARS` 두 곳에 있으니 함께 바꾼다.
- **시간대:** 날짜·슬롯 판단은 KST. cron은 UTC(KST − 9시간). 발행 시간을 바꾸면 cron, `SLOT_START_HOUR`/`SLOT_END_HOUR`, prd.md 「운영」을 함께 고친다.
- **캘린더:** 날짜는 빈틈없이 연속, 형식은 `{"topic", "angle"}`. 수정 후 JSON 파싱과 누락 날짜를 검증한다.
- **비밀값:** `ANTHROPIC_API_KEY`, `THREADS_ACCESS_TOKEN`, `THREADS_USER_ID`는 GitHub Secrets에만 둔다. 코드·커밋·로그·채팅에 값을 쓰지 않으며, Secrets 입력은 사용자가 직접 한다.
- **실제 게시는 되돌리기 어렵다.** 수동 발행(`dry_run=false`)이나 push처럼 바깥에 나가는 작업은 사용자 확인 후에만 한다. 확인은 먼저 `dry_run=true`로.
- **모델:** `claude-opus-5-5`, 거절 대비 서버측 fallback(`fallbacks="default"`) 유지.
- **로컬 환경:** 이 PC에는 Python이 없다. 동작 확인은 Actions의 `dry_run` 실행으로 한다.
