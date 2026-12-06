# 스레드 관리실 · Threads Studio

업리카(Uplika)로 연결한 스레드 계정에 **원문 + 사진 + 이어지는 댓글 체인**을 미리 묶어 두고,
버튼 한 번으로 실제 발행하는 작은 웹 앱입니다.

- 서버: Flask + SQLite (`app.py` 하나)
- 화면: `index.html` 하나 (PC·모바일 모두 대응, 라이트/다크 자동)
- 외부 의존: 없음 (업리카 API만 호출)

```
studio/
├─ app.py            서버 (인증·저장·발행)
├─ index.html        화면
├─ requirements.txt
├─ Procfile          다른 호스팅(Railway·Fly 등)용
├─ vercel.json       Vercel 배포용(실험적 — 아래 주의 참고)
└─ README.md
```

---

## 1. 로컬에서 바로 켜기

```bash
cd studio
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

STUDIO_PASSCODE=1234 UPLIKA_API_KEY=sk_여기에_붙여넣기 python app.py
# -> http://localhost:8000
```

`UPLIKA_API_KEY`는 넣지 않고 켠 뒤 화면 **계정 탭**에서 붙여넣어도 됩니다.
(키를 넣지 않으면 화면 위에 안내가 뜹니다.)

---

## 2. Render에 배포하기 (3단계)

### 1단계 · 저장소 연결

아래 링크를 열면 이 저장소의 `render.yaml`을 읽어 서비스를 만들어 줍니다.

> **https://render.com/deploy?repo=https://github.com/parkcd94-source/threads-auto-post**

Render에 로그인돼 있지 않으면 GitHub로 로그인한 뒤 다시 누르면 됩니다.
블루프린트가 아니어도 됩니다 — **New → Web Service**에서 이 저장소를 고르고
**Root Directory**를 `studio`로 바꾸면 같은 결과가 됩니다.

### 2단계 · 환경 변수 두 개 입력

배포 화면(또는 서비스 → **Environment**)에서:

| 이름 | 값 | 설명 |
|---|---|---|
| `STUDIO_PASSCODE` | 내가 정한 비밀번호 | 이게 없으면 주소를 아는 사람이 누구나 들어옵니다 |
| `UPLIKA_API_KEY` | `sk_...` | 업리카 대시보드에서 복사 |

`render.yaml`이 이 두 값을 `sync: false`로 두기 때문에 **저장소에는 절대 기록되지 않고**,
Render 화면에서만 입력하게 됩니다.

### 3단계 · 열어서 비밀번호 입력

배포가 끝나면 `https://threads-studio-xxxx.onrender.com` 주소가 나옵니다.
주소를 열고 비밀번호를 넣으면 끝입니다. (휴대폰 브라우저에서도 같은 주소)

> 무료 플랜은 15분쯤 접속이 없으면 잠들고, 다음 접속에 30초 안팎 걸립니다. 정상입니다.

### 무료 플랜의 주의 한 가지

무료 인스턴스는 **디스크가 임시**라서 재배포·재시작 때 `studio.db`(저장한 플로우, 계정 설정,
업로드한 사진)가 초기화됩니다. 업리카 키를 환경 변수로 넣었다면 다시 연결만 하면 되고,
플로우는 사라집니다. 오래 보관하려면 Render에서 **Disk**(유료)를 붙이고
`DATA_DIR=/var/data` 환경 변수를 추가하세요. (마운트 경로는 서비스에서 정한 값)

---

## 3. 쓰는 법

| 탭 | 하는 일 |
|---|---|
| **작성** | 계정 고르기 → 발행 방식(원문 그대로 / AI 변형 레퍼런스) → 본문(500자) + 사진(여러 장) → `+ 댓글 추가`로 이어지는 댓글 체인(댓글마다 사진 여러 장 + 인용 메모) → **플로우 저장** 또는 **저장 후 발행** |
| **보관함** | 저장한 플로우 목록. 카드마다 **발행 계정** 드롭다운으로 그 초안의 계정을 1클릭 변경(`PATCH /api/flows/{id}/account`). **지금 발행** → 한 번 더 확인하면 실제로 스레드에 올라갑니다. 발행이 끝나면 **글 보기 ↗** 링크가 붙습니다 |
| **계정** | **업리카 계정 불러오기**로 연결된 스레드 계정 가져오기, 계정별 컨셉·희망 시간·자동 발행 ON/OFF. 업리카에 아직 연결하지 않은 계정도 아이디만 적어 **초안용 수동 계정**으로 추가할 수 있어요 |

### 1.2.0에서 달라진 점

- **보관함 카드의 발행 계정 변경** — 카드의 `발행 계정` 드롭다운에서 바로 바꿉니다. 작성/수정 화면의 계정 선택도 그대로 있어요.
- **화면을 열면 업리카 계정을 한 번 자동으로 확인**합니다(실제 연결 계정이 하나도 없을 때 조용히). 계정 탭에는 큰 **업리카 계정 불러오기** 버튼과 마지막 확인 시각이 남습니다.
- **업리카 API 키를 화면에서 교체 가능** — 이제 환경 변수 `UPLIKA_API_KEY`가 있어도 계정 탭의 `키 변경`으로 다른 업리카 계정의 키를 넣을 수 있고, **화면에서 저장한 키가 환경 변수 키보다 우선**합니다. `환경 변수 키로 되돌리기`로 원래 키로 돌아갑니다.
- **한 업리카 계정에 속한 모든 워크스페이스 지원** — `/v1/accounts`가 `400 workspace_required`로 워크스페이스 목록을 주면, 관리실이 워크스페이스마다 `x-uplika-workspace` 헤더로 한 번씩 불러 **모든 연결 계정을 가져 옵니다**(예: `@sheep._baby_`, `@helthy105`). 계정마다 `workspace_id`를 저장하고, 사진 업로드(presign/complete)·발행(`POST /v1/posts`)·상태 확인(`GET /v1/posts/{id}`) 모두 그 계정의 워크스페이스 헤더를 붙입니니다.
- **왜 계정이 안 보이는지 화면에 그대로 표시** — 업리카가 "연결된 채널 없음"을 돌려주면 그 안내 문구와 함께 **업리카에서 스레드 연결하기 ↗** (`https://uplika.com/dashboard/connections`) 링크를 보여 줍니다. 계정 연결은 사람이 업리카 화면에서 Threads OAuth를 통과해야 하며 API로 대신할 수 없습니다.

- 사진은 브라우저에서 **1080px · JPEG로 자동 축소**한 뒤 올라가서 전송이 가볍습니다. 한 토막(원문/댓글)에 **20장까지** 붙일 수 있어요(스레드 캐러셀 한도).
- **인용 메모**는 발행 글자로 나가지 않는 보관용 메모입니다. 업리카/스레드 API는 인용 글(quote post)을 만들 수 없어서, 어느 글을 인용할지만 적어둡니다.
- 수동 계정으로 저장한 초안은 발행이 막히고, 나중에 업리카에 **같은 아이디**가 연결되면 `업리카 새로고침` 때 초안이 실제 계정으로 자동으로 옮겨집니다.
- 발행은 `POST https://api.uplika.com/v1/posts`에 `threadItems`(첫 항목이 원문, 나머지가 답글)로
  한 번에 나갑니다. 사진은 `presign → PUT → complete` 세 단계를 거칩니다.
- 업리카가 202로 먼저 답하기 때문에, 서버가 `GET /v1/posts/{id}`를 다시 읽어
  **발행 완료/실패**를 확인한 뒤 보관함 상태를 바꿉니다. 오래 걸리면 `발행 상태 확인` 버튼으로 이어서 확인합니다.

---

## 환경 변수

| 이름 | 필수 | 설명 |
|---|---|---|
| `STUDIO_PASSCODE` | 권장 | 화면 잠금 비밀번호. 비우면 누구나 접속(화면에 경고 표시) |
| `UPLIKA_API_KEY` | 권장 | 업리카 API 키 기본값. 화면에서 저장한 키가 있으면 그 키가 우선 |
| `DATA_DIR` | 선택 | DB·사진 폴더 (기본: 실행 폴더) |
| `STUDIO_SECRET` | 선택 | 세션 쿠키 서명 키. 기본값은 비밀번호에서 유도 |
| `STUDIO_SESSION_DAYS` | 선택 | 로그인 유지 일수 (기본 30) |
| `PORT` | 선택 | 로컬 포트 (기본 8000) |

---

## API (직접 부를 때)

모든 `/api/*`는 세션 쿠키 또는 `X-Studio-Passcode: <비밀번호>` 헤더가 필요합니다.

```bash
BASE=https://내주소
H="X-Studio-Passcode: $STUDIO_PASSCODE"

curl -H "$H" $BASE/api/load                       # 계정·플로우·키 상태
curl -X POST -H "$H" $BASE/api/accounts/sync      # 업리카 계정 새로고침 (= 계정 탭 '업리카 계정 불러오기')
curl -X POST -H "$H" -H "Content-Type: application/json" \
     -d '{"apiKey":"sk_..."}' $BASE/api/settings      # 화면 키 저장(환경 변수 키보다 우선)
curl -X DELETE -H "$H" $BASE/api/settings         # 화면 키 지우고 환경 변수 키로 되돌리기
curl -X POST -H "$H" -H "Content-Type: application/json" \
     -d '{"handle":"@sub_account"}' $BASE/api/accounts/manual   # 초안용 수동 계정
curl -X POST -H "$H" $BASE/api/flows              # 플로우 저장 (JSON)
curl -X PATCH -H "$H" -H "Content-Type: application/json" \
     -d '{"account_id":"acc_..."}' $BASE/api/flows/1/account   # 초안 발행 계정만 변경
curl -X POST -H "$H" $BASE/api/flows/1/publish    # 지금 발행
curl -X POST -H "$H" $BASE/api/flows/1/check      # 발행 상태 다시 확인
curl -X DELETE -H "$H" $BASE/api/flows/1          # 삭제
```

---

## 보안

- 비밀번호는 서버 환경 변수와 `hmac.compare_digest`로만 비교하고, 브라우저에는
  `HttpOnly` 세션 쿠키만 남깁니다. 같은 IP에서 8번 틀리면 10분간 잠깁니다.
- 업리카 키는 **서버에서만** 쓰이고 응답·화면·로그로 나가지 않습니다.
- 이 저장소는 공개입니다. `.env`, `studio.db`, `uploads/`는 `.gitignore`로 제외돼 있습니다.
- 비밀번호를 바꾸면 기존 로그인 세션은 자동으로 풀립니다.

## Vercel에 올린다면 (실험적)

`vercel.json`을 넣어 두었지만 **권장하지 않습니다**. 서버리스는 파일 시스템이 매번 초기화돼서
SQLite에 저장한 플로우가 남지 않고, 동시 요청이 서로 다른 인스턴스로 가면 내용도 갈립니다.
발행 기능만 잠깐 써 보는 용도로만 쓰고, 실제 보관은 Render나 로컬(DATA_DIR)을 쓰세요.
