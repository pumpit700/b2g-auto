# 무료 Google 관리자 로그인 · 실제 운영 전환 체크리스트

**목표:** 기존 브라우저 등록 기능을 완전히 제거하고 Google 계정 1개(추가 승인 가능)로 별표·진행상태·숨기기·KOICA PMC·키워드·수동 갱신·견적관리 접근을 관리한다.

**상태:** 코드·오프라인 테스트는 완료 단계. Google Cloud와 Cloudflare 계정에 실제 접근할 권한이 없으므로, OAuth 클라이언트 발급·무료 Worker 배포·실제 Apps Script 변경은 아직 하지 않았다. 운영 `main`은 기존 코드로 유지한다.

## 비용: 0원만 허용
- Google Identity Services의 기본 로그인 사용 (OAuth 웹 클라이언트 ID). 유료 Google API 사용하지 않음.
- Cloudflare **Workers Free**만 허용. 2026-12-30 기준 일 100,000요청, 요청당 CPU 10ms. 제한 초과 시 차단되며, 유료 플랜 변경 금지.
- 기존 Google Sheets/Apps Script, GitHub Pages, 기존 Cloudflare Pages만 사용. 새로운 유료 호스팅, 도메인, DB, 스토리지, API 도입 금지.
- 워커 사용 한도·CPU가 무료 범위를 넘으면 수정 요청이 실패하도록 하고, 결제 업그레이드는 하지 않는다.

## 1. Google Cloud OAuth 클라이언트 (계정 소유자 1회)
1. [Google Cloud 콘솔 OAuth 클라이언트](https://console.cloud.google.com/auth/clients)에 로그인.
2. 무료 Google 프로젝트 선택 또는 생성. OAuth 동의/브랜딩 최소 설정.
3. 유형을 **웹 애플리케이션**으로 선택, JavaScript 승인된 출처에 다음 주소 중 실제 사용하는 사이트를 추가:
   - `https://pumpit700.github.io`
   - `https://bidradar.pages.dev`
   - Cloudflare Worker가 제공하는 전체 `https://<worker-name>.<account>.workers.dev` 출처(2단계 배포 후).
4. 발급된 **클라이언트 ID**(`...apps.googleusercontent.com`)만 기록. `client secret`은 이 방식에 필요하지 않으며 공유하면 안 됨.
5. Google 로그인에 사용할 실제 관리자 계정으로 테스트. 테스트 모드라면 허용된 테스트 사용자에 본인 계정을 등록.

## 2. Cloudflare Workers Free (계정 소유자 1회)
1. [Cloudflare Workers & Pages](https://dash.cloudflare.com/) 접속, **Workers Free** 요금제인지 확인. 카드 등록이나 Paid 전환을 요구하면 중단.
2. **Create application → GitHub 연결 → `pumpit700/b2g-auto`** 저장소 선택.
3. Git 브랜치 `feature/free-google-admin-auth-poc`, 루트 디렉터리 `admin-auth-poc`, Worker 이름 `g2b-admin-auth-poc`을 선택(저장소의 `wrangler.toml` 이름과 동일하게).
4. 빌드 명령은 별도로 필요 없고, 배포 명령은 `npx wrangler deploy`. 무료 Worker URL이 생성되는지 확인.
5. Worker에 `GOOGLE_CLIENT_ID` (공개 OAuth ID), `ALLOWED_ORIGINS` (`https://pumpit700.github.io,https://bidradar.pages.dev`), `GAS_EXPECTED_ORIGIN` (`google-admin-worker-v1`), `ENABLE_WRITE_PROXY=false`, `ENABLE_KEYWORDS_PROXY=true`를 설정.
6. `https://<worker-name>.<account>.workers.dev/health` 응답의 `writes:false` 확인. 초기 단계에서는 **실제 시트 수정이 차단**되어야 함.
7. `/setup` 화면에서 Google 계정 로그인 → 계정 식별 ID 복사. Cloudflare 환경 비밀 `ADMIN_GOOGLE_SUBS`에 해당 ID 등록. 이 ID는 Google 토큰 검증 후 반환되는 `sub` 값임.
8. 다시 `/setup`에 로그인해 **관리자 승인됨**이 표시되는지 확인. 다른 Google 계정은 조회 전용이어야 함.

## 3. 실제 Apps Script 연결·서버 비밀키 교체 (서버 변경 승인 이후)
1. 현재 운영 Apps Script의 실제 `Code.gs`와 배포 버전을 먼저 백업하고 GitHub의 코드와 다른 부분을 대조한다. 특히 `doGet`/`doPost` 충돌 여부 확인.
2. 이 브랜치의 `Stars.gs`, `WebNotes.gs`, `QuoteLink.gs`, **`KeywordAuth.gs`**를 테스트 Apps Script에 넣는다. 기존 기능과 임의의 시트는 삭제하지 않는다.
3. Script Properties의 기존 `book`, `revision`, `QUOTE_WEBAPP_URL`, GitHub 토큰 설정은 유지. **`key`만 48자 이상 난수 서버 전용 HMAC 키로 교체**하고, 동일한 값을 Cloudflare Worker의 **비밀 `HMAC_KEY`**에 입력한다. 키를 GitHub, 메일, 채팅에 보내지 말 것.
4. Worker 비밀 `GAS_API_URL`에 Apps Script 테스트 웹앱의 전체 `/exec` URL 등록.
5. Worker `ENABLE_WRITE_PROXY=true` 활성화 전, 구 브라우저 코드·이전 HMAC 키로 서버 수정이 거부되는지, Google Worker의 신규 서명만 허용되는지 확인한다.
6. 실제 **테스트 시트**에서 별표·진행상태·KOICA·PMC·숨기기·키워드·수동 갱신·견적관리 링크 연동, 타인 계정 차단, 만료·로그아웃·네트워크 오류를 확인한 뒤에만 Worker 쓰기 활성화.

## 4. 모든 자동 갱신에서 Google 로그인이 유지되도록 GitHub 환경변수 설정
- GitHub 저장소 Settings → Secrets and variables → Actions → Variables에 공개 값:
  - `GOOGLE_ADMIN_CLIENT_ID`: 위 Google OAuth Web Client ID
  - `GOOGLE_ADMIN_WORKER_URL`: 배포된 `https://<worker-name>.<account>.workers.dev`
- 이미 개발 브랜치의 `run_scan.yml`, `run_koica.yml`, `ui-only.yml`에 두 변수를 전달하도록 변경했으며 `GOOGLE_ADMIN_REQUIRED=1`로 누락 시 게시가 중단되도록 했다.
- **계정·변수·실서버 검증 완료 전에는 PR을 main에 병합하지 않는다.** 미리 병합하면 관리자 기능이 잠길 수 있다.

## 5. 최종 운영 전환 후 확인
- 구 브라우저 등록 버튼/코드/IndexedDB 키/HMAC 서명 코드가 홈페이지와 새로운 Apps Script에 없는지 확인.
- 승인된 Google 계정만 수정 가능, 다른 계정/로그아웃/만료 시 읽기 전용.
- PC/태블릿/모바일에서 로그인 및 재접속 검증.
- 기본 5일 공고 표출, KOICA, 별표/숨기기/PMC/키워드, 자동 갱신, 견적관리 접근 정상 작동.
- 무료 Workers 사용량 및 CPU 확인. 초과 시 자동 과금이 아닌 실패.
- 장애 시 Worker 쓰기를 비활성화하고 기존 데이터 조회는 유지. **옛 브라우저 코드 인증을 복구 수단으로 재활성화하지 않는다.**

## 내부 검증
- GitHub Actions `Google Admin Auth POC Security Tests (No Deploy)`: Google JWT 검증, 관리자 권한, 구 기기 서명 차단, Apps Script 실제 함수 계약, 키워드 쓰기, 대시보드 HTML JS 구문 검사, 3개 자동 갱신 경로 검사.
- 자동 테스트는 모의 계정·모의 서버 기반. 실제 Cloudflare 무료 CPU와 Google 계정의 운영 로그인 성공을 의미하지 않는다.
- PR: https://github.com/pumpit700/b2g-auto/pull/16
