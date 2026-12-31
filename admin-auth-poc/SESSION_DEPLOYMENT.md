# 관리자 로그인 유지 운영 적용 (무료 D1)

## 적용 조건
기존 Google 서명/계정 승인과 Apps Script 쓰기 보호를 그대로 유지한다. Google ID 토큰은 메모리에만 보관한다.
서버가 준비되면 선택하지 않은 로그인은 현재 페이지에서만 최대 8시간, 로그인 유지 선택 시 최대 14일 동안 유지한다.
서버에는 무작위 세션 ID의 SHA-256 해시만 저장하고, 브라우저에는 HttpOnly/Secure 쿠키만 발급한다.
공용 PC에서는 로그인 유지 선택을 하지 않고, 사용 종료 시 반드시 로그아웃한다.

## 기존 Cloudflare 운영 Worker에서 1회만 수행
1. Cloudflare 대시보드에서 D1 SQL Database를 열고 무료 데이터베이스 `g2b-admin-sessions`를 생성한다.
2. 테이블은 첫 세션 요청 시 자동 생성된다. 별도 SQL 실행은 필요 없다.
3. Workers & Pages → 기존 `g2b-admin-auth-poc` → Bindings → Add binding → D1 database.
   Variable name: `ADMIN_SESSIONS`, Database: `g2b-admin-sessions`.
4. 같은 Worker의 Edit code에서 기존 Worker 파일을 이 브랜치의 `admin-auth-poc/worker.mjs`로 교체하고 Deploy.
   **기존 GOOGLE_CLIENT_ID, ADMIN_GOOGLE_SUBS, HMAC_KEY, GAS_API_URL, ALLOWED_ORIGINS, GAS_EXPECTED_ORIGIN, ENABLE_WRITE_PROXY 및 ENABLE_KEYWORDS_PROXY를 삭제·재설정하지 않는다.**
   기존 설정을 덮어쓰는 wrangler.toml 배포를 하지 않는다. 무료 요금제 유지.
5. 실제 Pages 주소가 ALLOWED_ORIGINS에 이미 포함되어 있는지 확인한다. 다른 사이트는 추가하지 않는다.
6. 공용 PC에서 Google 계정 선택만으로 재로그인되는 것을 막으려면 단일 관리자용 인증 앱을 설정한다. 신뢰하는 개인 기기에서 무작위 Base32 키 32자(160비트)를 생성하고 인증 앱에 등록한다. 시간 기반 SHA-1, 30초, 6자리 코드를 먼저 확인한다. 같은 키를 Worker의 새 Secret `ADMIN_TOTP_SECRET`에 설정한다. 코드를 커밋하거나 채팅에 공유하지 않는다. 이 설정 전에는 저장된 Google 계정만으로 재로그인할 수 있다. 설정 후에는 기존 Google 토큰만으로 요청할 수 없으며 이전 로그인도 무효화된다.
7. GitHub 홈페이지 배포가 완료되면 본인 계정으로 로그인한다. 개인 기기에서 로그인 유지 체크 후 로그인하고 새로고침, 탭 닫기 후 다시 열기, 브라우저 재실행을 시험한다. 로그아웃 후 다시 열 때 관리자 권한이 없어야 한다.

## 운영 점검
- Worker /health: sessionBinding=true; 실제 DB와 스키마 작동은 POST /v1/session/status로 확인해야 한다.
- Cloudflare Pages는 functions/api/admin/[[path]].js로 동일 출처 세션 쿠키를 전달한다. Pages 프로젝트의 실제 배포에 Functions가 포함되는지 확인한다. GitHub Pages 직접 주소는 분할 쿠키를 지원하는 브라우저가 필요하다.
- 세션 서버가 준비되지 않았으면 로그인 유지 선택은 숨김 처리하며 인증 앱 설정 전에는 기존 Google 인증만 사용한다. 인증 앱 설정 후에는 서버 세션이 필수다.
- 타 계정, 만료 세션, 로그아웃된 세션은 서버가 쓰기를 거부해야 한다.
- 실제 계정과 기기 검증 전 운영 적용 완료라고 판단하지 않는다.
