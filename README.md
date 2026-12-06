# Threads 멀티 계정 자동 게시

매일 **오전 7시(KST)**에 GitHub Actions가 실행되어, 계정마다 카테고리 주제로 Claude가 150자 이내의 글을 쓰고 Threads에 게시합니다.

- 카테고리: **집냄새**(home01~home10), **이사 꿀팁**(move01~move10)
- 같은 카테고리 계정끼리는 같은 날 서로 다른 주제를 씁니다.
- 계정마다 독자(자취생, 신혼부부 등)가 달라 글의 결도 다릅니다.

## 구성

| 파일 | 역할 |
|---|---|
| `prd.md` | 전체 기획 |
| `accounts.json` | 계정 20개 목록(카테고리, 독자, slot) |
| `categories/home-scent/` | 집냄새 글쓰기 규칙(`rules.md`) + 주제 60개(`topics.json`) |
| `categories/moving-tips/` | 이사 꿀팁 글쓰기 규칙 + 주제 60개 |
| `post.py` | 글 생성과 게시 |
| `.github/workflows/threads-post.yml` | 06:30 시작 → 07:00 게시 |
| `studio/` | **스레드 관리실** — 업리카로 원문·사진·댓글 체인을 묶어 두고 버튼으로 직접 발행하는 웹 앱 ([안내](studio/README.md)) |

## 필요한 Secrets

**Settings → Secrets and variables → Actions**에 등록합니다.

| Secret | 값 |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API 키 |
| `THREADS_TOKEN_HOME01` … `THREADS_TOKEN_HOME10` | 집냄새 계정별 Threads 토큰 |
| `THREADS_TOKEN_MOVE01` … `THREADS_TOKEN_MOVE10` | 이사 꿀팁 계정별 Threads 토큰 |

- 토큰이 없는 계정은 자동으로 건너뜁니다. 계정을 하나씩 늘려 가도 됩니다.
- 사용자 ID는 토큰으로 자동 조회하므로 따로 넣지 않습니다.

## 미리보기

**Actions → Daily Threads Post → Run workflow**에서 실행하면 기본값(`dry_run=true`)으로 글만 만들어 로그에 보여 줍니다.

- `only_account`에 `home01`처럼 적으면 그 계정만 실행합니다.

## 프롬프트·주제 바꾸기

- 글쓰기 규칙(프롬프트): `categories/<카테고리>/rules.md`를 고치면 다음 게시부터 반영됩니다.
- 주제: `categories/<카테고리>/topics.json`의 `pool`(돌려 쓰는 주제), `special`(기념일 `MM-DD`)을 고칩니다.
- 계정별 독자: `accounts.json`의 `audience`를 고칩니다.

## 토큰 갱신

Threads 장기 토큰은 60일 후 만료됩니다. 아래 주소로 새 토큰을 받아 같은 이름의 Secret에 다시 넣으세요.

```
https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=<현재 토큰>
```
