---
name: threads-post
description: 스레드 글 발행 — Threads 멀티 계정(집냄새·이사 꿀팁 등 카테고리별 20개 계정) 자동 게시 프로젝트를 운영한다. 글 미리보기(dry run), 수동 발행, 계정·카테고리 추가, 주제 목록 수정, 글쓰기 규칙(프롬프트) 수정, 발행 시간 변경, Actions 실행 확인, Threads 토큰 등록·갱신을 할 때 사용한다. "스레드 글 발행", "오늘 글 미리 보여줘", "계정 추가해줘", "프롬프트 바꿔줘", "주제 더 짜줘" 같은 요청에 쓴다.
---

# 스레드 글 발행

매일 06:30 KST에 GitHub Actions가 `post.py`를 실행한다. 계정마다 글을 만든 뒤 07:00 KST에 20~40초 간격으로 Threads에 게시한다. 프로젝트 규칙은 `CLAUDE.md`, 기획은 `prd.md`가 기준이다. 사용자는 초보자이므로 쉬운 말로 단계별로 안내한다.

## 파이프라인

1. `accounts.json`: enabled이고 토큰 Secret `THREADS_TOKEN_<KEY>`가 있는 계정만 대상.
2. 주제: `categories/<cat>/topics.json`에서 오늘(MM-DD)이 `special`이면 그 주제, 아니면 `pool[(날짜 + slot×6) % 60]`.
3. 지시문: `categories/<cat>/rules.md` 전체 + 계정 `audience` + 주제·관점 → Claude(`claude-opus-5-5`)가 150자 이내로 작성(초과 시 3회 재시도 후 자름).
4. 게시: 예약 실행이면 07:00까지 대기 → 순서를 섞어 20~40초 간격으로 게시. `/me`로 사용자 ID를 찾으므로 토큰만 있으면 된다.
5. 한 계정 실패는 다른 계정에 영향 없음. 끝에 실패 계정 목록과 함께 실행을 실패로 표시.

## 작업별 절차

### 글 미리보기 (게시 안 함)
- `gh workflow run threads-post.yml -f dry_run=true [-f post_date=YYYY-MM-DD] [-f only_account=home01]`
- `gh run watch` 후 `gh run view --log`에서 「■ 계정 [카테고리] 주제」 아래 본문을 보여 주고, `rules.md` 기준(길이, 톤, 금지 표현, 계정끼리 겹치는 문장)으로 점검한다.
- 수동 실행은 기본값이 `dry_run=true`라 실수로 게시되지 않는다.

### 수동 발행 (실제 게시)
- 되돌리기 어렵다. **사용자 확인 후** `-f dry_run=false`로 실행한다. 가능하면 `only_account`로 범위를 좁힌다.
- 같은 날 예약 실행이 이미 게시했는지 `gh run list --workflow threads-post.yml`로 확인해 중복을 막는다.

### 자세한 프롬프트(글쓰기 규칙) 반영
- 사용자가 준 프롬프트를 해당 카테고리 `categories/<cat>/rules.md`에 반영한다. 파일 전체가 지시문이므로 섹션 구조(카테고리, 형식, 구성, 톤, 금지, 사실 정보)에 맞춰 넣는다.
- 150자 한도를 바꾸면 `post.py`의 `MAX_CHARS`도 바꾼다.
- 특정 계정에만 적용할 내용은 그 계정의 `audience`를 구체적으로 고치는 것으로 처리한다.
- 반영 후 dry run으로 카테고리별 1~2개 계정을 확인한다.

### 계정 추가·변경
- `accounts.json`에 `{"key", "category", "slot", "handle", "enabled", "audience"}` 추가. key는 영문·숫자, slot은 같은 카테고리 안에서 0~9 중 겹치지 않게.
- 계정이 10개를 넘는 카테고리는 pool을 늘리거나 slot 간격(`post.py`의 step)을 다시 계산해 같은 날 주제가 겹치지 않는지 확인한다.
- `.github/workflows/threads-post.yml`의 `env`에 `THREADS_TOKEN_<KEY>: ${{ secrets.THREADS_TOKEN_<KEY> }}` 한 줄을 추가한다(`toJSON(secrets)`는 GitHub가 악성으로 의심해 막으니 금지).
- 토큰 등록 안내(아래)를 이어서 한다. 초보자에게는 GitHub 웹의 Secret 추가 페이지(`/settings/secrets/actions/new`)에서 Name과 값을 붙여 넣게 하는 방법이 가장 쉽다.

### 카테고리 추가
- `categories/` 아래 기존 폴더를 복사해 새 영문 id로 만들고 `rules.md`, `topics.json`(`name`, `special`, `pool` 60개)을 새로 쓴다.
- pool 작성 기준: 실용 팁과 공감 소재를 섞고, 계절·기념일은 `special`로, 겹치는 주제 없이.

### 발행 시간 변경
- `post.py`의 `PUBLISH_HOUR`, `PUBLISH_MINUTE`와 cron(UTC = KST − 9시간, 게시 30분 전 시작)을 함께 고치고 `prd.md`에도 반영한다.

### Threads 토큰 등록·갱신
- 토큰 값은 Claude가 보거나 입력하지 않는다. 사용자가 직접 입력한다.
- 발급: Meta 개발자 사이트에서 앱 하나(사용 사례 "Threads API 액세스", 권한 `threads_basic`·`threads_content_publish`)에 각 Threads 계정을 테스터로 추가 → 계정에서 초대 수락 → 사용자 토큰 생성기에서 계정별 토큰 생성.
- 등록: 터미널에서 `gh secret set THREADS_TOKEN_HOME01 --repo parkcd94-source/threads-auto-post` 실행 후 붙여 넣기. 터미널 도구로 실행하면 입력 대기 중 Ctrl-C가 들어갈 수 있으니, 사용자가 직접 입력하게 하거나 GitHub 웹(Settings → Secrets and variables → Actions)을 안내한다.
- 갱신(60일마다): `https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=<현재 토큰>`으로 새 토큰을 받아 같은 이름으로 다시 등록.

### Actions 상태 확인
- `gh run list --workflow threads-post.yml --limit 7`, 실패하면 `gh run view <id> --log-failed`.
- 흔한 원인: 토큰 만료(401, 오류 코드 190), Secret 이름 오타, ANTHROPIC_API_KEY 없음.

## 변경 후 마무리
- JSON을 고쳤으면 파싱·slot 중복·pool 개수를 검증한다.
- 커밋하고, 사용자 확인 후 push한다.
