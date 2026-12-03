# Threads 자동 게시

매일 저녁 6~7시(KST)에 GitHub Actions가 실행되어, [집냄새] 캘린더 주제로 Claude(`claude-opus-5-5`)가 150자 이내의 글을 쓰고 Threads에 게시합니다.

## 구성

| 파일 | 역할 |
|---|---|
| `prd.md` | 기획 문서. 「글쓰기 규칙」 섹션이 그대로 Claude 지시문으로 쓰임 |
| `topics.json` | `calendar`: 2026-12-05 ~ 2027-02-02 60일 주제와 관점. 캘린더가 끝나면 `weekdays` 주제 사용 |
| `post.py` | 주제 선택 → Claude로 글 생성(150자 초과 시 최대 3회 재요청) → Threads 게시 |
| `.github/workflows/threads-post.yml` | 매일 18:10 KST 실행, 수동 실행도 가능 |

## 설정 방법

1. 이 폴더를 GitHub 저장소로 올립니다(`.github` 폴더가 저장소 루트에 있어야 함).
2. **Settings → Secrets and variables → Actions → New repository secret**에서 아래 3개를 등록합니다.

| Secret | 값 |
|---|---|
| `ANTHROPIC_API_KEY` | Claude Console에서 발급한 API 키 |
| `THREADS_ACCESS_TOKEN` | Threads **장기** 액세스 토큰 (`threads_basic`, `threads_content_publish` 권한) |
| `THREADS_USER_ID` | Threads 사용자 ID (`GET https://graph.threads.net/v1.0/me?access_token=...`의 `id`) |

3. **Actions → Daily Threads Post → Run workflow**에서 `dry_run`을 `true`로 실행해 생성된 글을 로그로 먼저 확인합니다.
4. 문제가 없으면 그대로 두세요. 다음 날부터 매일 자동으로 게시됩니다.

## Threads 토큰 주의사항

- 장기 토큰은 **60일** 후 만료됩니다. 만료 전에 아래 주소로 갱신한 뒤 `THREADS_ACCESS_TOKEN` Secret을 새 값으로 바꿔 주세요.
  ```
  GET https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=<현재 토큰>
  ```
- Threads API는 24시간 동안 게시 250건으로 제한되며, 하루 1건이면 충분히 여유가 있습니다.

## 주제·규칙 바꾸기

- 주제: `topics.json`의 `calendar`에서 날짜별 `topic`과 `angle`을 고치거나, 61일째부터 쓸 날짜를 추가하세요.
- 글쓰기 규칙: `prd.md`의 `## 글쓰기 규칙` 섹션을 고치면 다음 게시부터 반영됩니다. 섹션 제목은 바꾸지 마세요.

## 로컬 테스트

```bash
pip install -r requirements.txt
```

```powershell
$env:ANTHROPIC_API_KEY="..."; $env:DRY_RUN="1"; python post.py
```

`POST_DATE=2026-12-25`를 설정하면 특정 날짜 기준으로 테스트할 수 있습니다.

## 실행 시각 바꾸기

워크플로의 `cron`은 UTC 기준입니다(KST − 9시간). 지금은 `"10 9 * * *"` = 18:10 KST입니다. GitHub 스케줄은 혼잡하면 수 분에서 수십 분까지 늦어질 수 있으며, 19시 이후에 실행되면 게시는 하되 Actions 로그에 경고를 남깁니다. 슬롯을 바꾸면 `post.py`의 `SLOT_START_HOUR`, `SLOT_END_HOUR`도 함께 바꿔 주세요.
