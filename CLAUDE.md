# CLAUDE.md — Threads 멀티 계정 자동 게시

매일 오전 7시(KST) GitHub Actions가 `post.py`를 실행해, `accounts.json`의 계정마다 카테고리 주제로 Claude가 150자 이내 글을 쓰고 Threads에 게시한다. 기획은 `prd.md`, 운영 절차는 `threads-post` 스킬(스레드 글 발행, `.claude/skills/threads-post/SKILL.md`)을 따른다.

## 파일과 역할

| 파일 | 역할 |
|---|---|
| `prd.md` | 전체 기획: 계정·카테고리 구성, 발행 시간, 운영 원칙 |
| `accounts.json` | 계정 목록: key, category, slot(0~9), audience, enabled |
| `categories/<id>/rules.md` | 카테고리 글쓰기 규칙. **파일 전체가 Claude 지시문** |
| `categories/<id>/topics.json` | `pool`(돌려 쓰는 주제), `special`(MM-DD 기념일 주제) |
| `post.py` | 계정 선택 → 주제 선택 → 글 생성·검증 → 07:00 대기 → 게시 |
| `.github/workflows/threads-post.yml` | cron `30 21 * * *`(06:30 KST 시작) + 수동 실행 |

현재 카테고리: `home-scent`(집냄새, home01~10), `moving-tips`(이사 꿀팁, move01~10).

## 글쓰기 규칙 (공통 요약 — 원본은 각 `rules.md`, 다르면 `rules.md`가 우선)

- 공백·해시태그 포함 150자 이내, 본문만, 2~4문장.
- 첫 문장은 구체적인 장면, 가운데는 공감이나 팁 하나, 끝은 여운이나 질문.
- 친근한 해요체. 해시태그 0~2개, 이모지 0~1개.
- 금지: 브랜드·광고, 효능 과장, 가격·법률 단정, 출처 없는 통계, 꾸며 낸 경험, 위험한 방법.
- 같은 카테고리 계정끼리 같은 글을 올리지 않는다.

## 작업 규칙

- **규칙 변경은 `rules.md`에서만.** `post.py`에 규칙 문장을 복사하지 않는다. 글자 수 한도만 `MAX_CHARS`와 함께 바꾼다.
- **계정 추가:** `accounts.json`에 key(영문·숫자), category, 겹치지 않는 slot(0~9), audience를 넣는다. 토큰은 Secret `THREADS_TOKEN_<KEY 대문자>`이며, **워크플로 `env`에도 같은 이름으로 한 줄 추가**한다. `toJSON(secrets)`로 한꺼번에 넘기면 GitHub가 악성 워크플로로 의심해 실행을 막으니 쓰지 않는다.
- **카테고리 추가:** `categories/` 아래 폴더를 복사해 `rules.md`와 `topics.json`을 바꾼다. pool은 60개 정도가 좋다(계정 10개가 겹치지 않게 6칸씩 어긋나게 돌림).
- **시간대:** 날짜·게시 시각은 KST, cron은 UTC(KST − 9시간). 발행 시간을 바꾸면 cron, `PUBLISH_HOUR`/`PUBLISH_MINUTE`, `prd.md`를 함께 고친다.
- **JSON 수정 후 검증:** 파싱 오류, slot 중복, pool 개수를 확인한다.
- **비밀값:** API 키와 토큰은 GitHub Secrets에만 둔다. 코드·커밋·로그·채팅에 값을 쓰지 않으며, Secrets 입력은 사용자가 직접 한다. 오류 메시지에 토큰이 든 URL이 찍히지 않게 `_check()`를 쓴다.
- **바깥에 나가는 작업은 사용자 확인 후에만:** 실제 게시(`dry_run=false`), push, 계정 삭제. 확인은 먼저 `dry_run=true`로 한다. 저장소는 **공개** 저장소다.
- **모델:** `claude-opus-5-5`, 거절 대비 서버측 fallback(`fallbacks="default"`) 유지.
- **로컬 환경:** 이 PC에는 Python이 없다. git은 GitHub Desktop에 들어 있는 것(`%LOCALAPPDATA%\GitHubDesktop\app-*\resources\app\git\cmd`)을, gh는 `C:\Program Files\GitHub CLI\gh.exe`를 쓴다. 동작 확인은 Actions의 `dry_run` 실행으로 한다.
- **사용자는 초보자다.** 설명은 쉬운 말로, 할 일은 단계별로 짧게.
