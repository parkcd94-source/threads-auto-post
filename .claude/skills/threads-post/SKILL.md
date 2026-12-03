---
name: threads-post
description: 스레드 글 발행 — [집냄새] Threads 자동 게시 프로젝트를 운영한다. 글 미리보기(dry run), 수동 발행, 주제 캘린더 연장·수정, 글쓰기 규칙(prd.md) 수정, 발행 시간 변경, Actions 실행 확인, Threads 토큰 갱신을 할 때 사용한다. "스레드 글 발행", "오늘 글 미리 보여줘", "캘린더 60일 더 짜줘", "발행 시간 바꿔줘" 같은 요청에 쓴다.
---

# 스레드 글 발행

매일 저녁 6~7시(KST) GitHub Actions가 `post.py`를 실행해 그날의 [집냄새] 주제로 Claude가 150자 이내 글을 쓰고 Threads에 게시한다. 이 스킬은 그 파이프라인을 운영하고 고치는 절차다. 프로젝트 규칙은 `CLAUDE.md`, 글쓰기 규칙은 `prd.md`가 기준이다.

## 파이프라인 한눈에

1. `topics.json` → 오늘 날짜(KST)의 `calendar` 항목(`topic`, `angle`). 없으면 `weekdays` 요일 주제.
2. `prd.md`의 `## 글쓰기 규칙` 섹션 → Claude 시스템 지시문으로 그대로 전달.
3. Claude(`claude-opus-5-5`)가 본문 생성 → 150자 초과 시 최대 3회 재생성 → 그래도 넘으면 문장 경계에서 자름.
4. Threads API: 컨테이너 생성 → 상태 확인 → `threads_publish`.
5. `.github/workflows/threads-post.yml`: cron `10 9 * * *`(18:10 KST) + 수동 실행(`dry_run`, `post_date` 입력).

## 작업별 절차

### 글 미리보기 (게시 안 함)
- 로컬에 Python과 키가 있으면: `DRY_RUN=1`(필요하면 `POST_DATE=YYYY-MM-DD`)으로 `python post.py`.
- 없으면 Actions에서 실행: `gh workflow run threads-post.yml -f dry_run=true -f post_date=YYYY-MM-DD` → `gh run watch` → `gh run view --log`에서 「생성된 글」 부분을 보여 준다.
- 결과를 prd.md 규칙(길이, 톤, 금지 표현)에 비추어 점검하고 문제를 짚어 준다.

### 수동 발행 (실제 게시)
- 실제 게시는 되돌리기 어렵다. **반드시 사용자에게 먼저 확인**받고 `dry_run=false`로 실행한다.
- 같은 날 예약 실행이 이미 게시했는지 `gh run list --workflow threads-post.yml`로 확인해 중복 게시를 막는다.

### 캘린더 연장·수정
- 형식: `"YYYY-MM-DD": {"topic": "...", "angle": "..."}`. topic은 무엇에 관한 글인지, angle은 어떤 관점·팁으로 풀지.
- 연장할 때: 마지막 날짜 다음 날부터 빈틈없이 이어서 만든다. 1주 단위로 공간·주제 묶음(현관, 부엌, 욕실, 침실, 세탁, 반려동물, 향과 기억 등)을 돌리고, 계절·절기·공휴일을 반영하고, 기존 topic과 겹치지 않게 한다.
- 건강·의학 효능이나 브랜드가 필요한 주제는 넣지 않는다(prd.md 금지 항목).
- 저장 후 검증: JSON 파싱, 날짜 개수, 누락 날짜가 없는지 확인한다(PowerShell이면 `ConvertFrom-Json`으로 연속 날짜 비교).

### 글쓰기 규칙 변경
- `prd.md`의 `## 글쓰기 규칙` 섹션만 고친다. 섹션 제목은 바꾸지 않는다(`post.py`가 이 제목으로 찾는다).
- 규칙을 코드(`post.py`)에 중복해서 적지 않는다. 150자 한도만 코드 상수 `MAX_CHARS`로도 관리되므로 길이를 바꾸면 두 곳을 같이 바꾼다.
- 바꾼 뒤 dry run으로 한 편 생성해 확인한다.

### 발행 시간 변경
- cron은 UTC = KST − 9시간. 예: 20:00 KST → `0 11 * * *`.
- GitHub 예약 실행은 수 분~수십 분 늦을 수 있으니 슬롯 시작보다 5~10분 뒤로 잡는다.
- `post.py`의 `SLOT_START_HOUR`, `SLOT_END_HOUR`, `prd.md`의 「운영」 섹션도 함께 고친다.

### Actions 상태 확인
- `gh run list --workflow threads-post.yml --limit 7`로 최근 실행을 보고, 실패한 실행은 `gh run view <id> --log-failed`로 원인을 찾는다.
- 흔한 원인: Threads 토큰 만료(401/190 오류), Secrets 누락, 슬롯 밖 실행 경고(오류 아님).

### Threads 토큰 갱신 (60일마다)
- 토큰 값은 Claude가 다루지 않는다. 사용자가 직접 갱신 URL을 열어 새 토큰을 받고 `gh secret set THREADS_ACCESS_TOKEN`으로 입력하도록 안내한다.
  `https://graph.threads.net/refresh_access_token?grant_type=th_refresh_token&access_token=<현재 토큰>`

## 변경 후 마무리
- 바꾼 파일을 커밋하고 push한다(push 전 사용자 확인).
- 영향을 받는 경우 dry run 한 번으로 확인한다.
