# 관리자 Google 로그인 — 무료 전용 격리 테스트

**운영 반영 금지:** 이 코드는 승인 전 별도 브랜치에서만 시험한다. 운영 main, Google Sheets, 기존 Apps Script, 견적관리 웹앱은 변경하지 않는다.

## 1. 무료 및 보안 제약
- Google Identity Services로 본인 Google 계정 로그인. Cloudflare Workers **Free** 플랜에서 인증 서명 검증.
- 2026-12-30 기준 무료 Workers 한도: 하루 100,000요청, 요청당 CPU 10ms. 무료 한도를 초과하면 요청 차단. **유료 전환과 결제 등록은 진행하지 않음.**
- 유료 API, 신규 도메인, 유료 DB, 유료 스토리지 사용하지 않음. 기존 GitHub Pages / Google Apps Script / Sheets는 유지.
- 검증된 Google ID 토큰의 sub(고유 계정 ID)로 관리자 승인. 화면의 이메일 텍스트만으로 인증 금지.
- 서명키와 Google 토큰은 공개 저장소·로그·브라우저 저장소에 넣지 않음. 권한 확인이 실패하면 읽기 전용.

## 2. 구현한 시험 파일
- worker.mjs : Google RS256/JWKS 검증, 클라이언트ID/발급자/만료 확인, 승인 sub 검사, 고정 출처 CORS.
- login-preview.html : PC·태블릿·모바일 공통 Google 로그인 화면. OAuth 클라이언트 ID 및 Worker가 미설정이면 **로그인 동작을 하지 않고 미설정 표시**.
- worker.test.mjs : 위조 토큰, 타인 계정, 잘못된 대상, 만료, 서명 서버 프록시 및 접근 차단 테스트.
- wrangler.toml : Workers Free 테스트용 템플릿. 쓰기 프록시는 기본 false.
- package.json : 외부 패키지 설치 없이 Node 20+로 테스트.

## 3. 기존 서버를 당장 바꿀 수 없는 이유
현재 stars.js는 브라우저에 등록된 HMAC 키로 쓰기 요청에 서명하고, Google Apps Script는 그 서명을 검증한다. 로그인 버튼만 Google로 바꾸면 기존 서버의 관리자 인증과 호환되지 않는다.

제안 경로: 브라우저 Google 로그인 → Worker가 ID 토큰 서명과 승인된 sub 확인 → Worker가 서버 전용 HMAC 키로 기존 Apps Script에 서명된 명령 전달 → Google Sheets 갱신. 클라이언트에 관리자 HMAC 비밀 키를 제공하지 않는다.

**현재 Worker는 쓰기 프록시가 기본 비활성화되어 실제 Sheets 데이터를 수정하지 못한다.**

## 4. 실제 로그인 테스트에 필요한 사전 설정
1. Google Cloud에서 웹용 OAuth Client ID 발급. 승인 JavaScript 출처에 실제 도메인 및 테스트용 출처만 입력.
2. Cloudflare 계정이 Workers Free인지 확인. 결제 화면이나 요금제 상향을 요구하면 즉시 중단.
3. Cloudflare Worker에 공개 설정(GOOGLE_CLIENT_ID, ALLOWED_ORIGINS)과 별도 비밀 설정(ADMIN_GOOGLE_SUBS)을 입력. Google sub는 최초 계정 로그인 결과에서 확인 가능.
4. login-preview.html에 공개 정보인 OAuth Client ID 및 Worker URL을 연결하여 정상 로그인/타인 차단/로그아웃/새 기기 확인.
5. 그다음 운영 코드를 실제 Apps Script와 비교한 뒤 기존 별표·숨기기·PMC·키워드·수동갱신·견적관리의 권한 검사를 모두 시험.
6. 사용자 최종 승인 전에 기존 브라우저 등록 코드를 폐기하지 않는다.

**비밀값은 GitHub에 올리거나 채팅으로 공유하지 않는다.** 추후 인증 프록시 활성화를 승인받을 때만 Worker 비밀 HMAC_KEY, GAS_API_URL을 서버 환경에 배치하고 기존 Apps Script 측 키를 안전하게 교체해야 한다.

## 5. 시험 및 제한
터미널에서 프로젝트 루트 기준: node --test admin-auth-poc/worker.test.mjs

시험은 모의 Google RSA 공개키와 모의 Apps Script 응답을 사용한다. **실제 Google/Cloudflare/Apps Script 연동의 완료를 보증하지 않는다.** 운영 연결이나 기존 로그인 제거는 별도 검증과 승인 후에만 수행한다.

현재 범위는 기본 로그인 식별 및 계정 승인, 차단된 서버 프록시 골격뿐이다. 키워드 변경 서버 계약은 미확인이라 프록시에서 명시적으로 막아두었으며, 견적관리 웹앱의 기존 소유자 인증은 유지한다.
