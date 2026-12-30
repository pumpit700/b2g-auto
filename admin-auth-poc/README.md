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

**현재 Worker는 쓰기 프록시가 기본 비활성화되어 실제 Sheets 데이터를 수정하지 못한다. 개발 브랜치에 브라우저 코드 방식의 우회 경로는 존재하지 않는다.**

## 4. 실제 로그인 테스트에 필요한 사전 설정
1. Google Cloud에서 웹용 OAuth Client ID 발급. 승인 JavaScript 출처에 실제 도메인 및 테스트용 출처만 입력.
2. Cloudflare 계정이 Workers Free인지 확인. 결제 화면이나 요금제 상향을 요구하면 즉시 중단.
3. Cloudflare Worker에 공개 설정(GOOGLE_CLIENT_ID, ALLOWED_ORIGINS)과 별도 비밀 설정(ADMIN_GOOGLE_SUBS)을 입력. Google sub는 최초 계정 로그인 결과에서 확인 가능.
4. login-preview.html에 공개 정보인 OAuth Client ID 및 Worker URL을 연결하여 정상 로그인/타인 차단/로그아웃/새 기기 확인.
5. 그다음 운영 코드를 실제 Apps Script와 비교한 뒤 기존 별표·숨기기·PMC·키워드·수동갱신·견적관리의 권한 검사를 모두 시험.
6. **이 개발 브랜치의 Google-only 구현에서는 브라우저 등록 코드·기기 저장·비밀키 서명을 이미 제거했다.** 운영 main에서는 실제 Google 로그인/서버 쓰기 검증이 끝날 때까지 변경하지 않는다. 운영 전환 시 이전 키를 교체하고 재등록 경로를 배포하지 않는다.

**비밀값은 GitHub에 올리거나 채팅으로 공유하지 않는다.** 추후 인증 프록시 활성화를 승인받을 때만 Worker 비밀 HMAC_KEY, GAS_API_URL을 서버 환경에 배치하고 기존 Apps Script 측 키를 안전하게 교체해야 한다.

## 5. 시험 및 제한
터미널에서 프로젝트 루트 기준: node --test admin-auth-poc/worker.test.mjs

시험은 모의 Google RSA 공개키와 모의 Apps Script 응답을 사용한다. **실제 Google/Cloudflare/Apps Script 연동의 완료를 보증하지 않는다.** 운영 연결이나 기존 로그인 제거는 별도 검증과 승인 후에만 수행한다.

현재 범위는 기본 로그인 식별 및 계정 승인, 차단된 서버 프록시 골격뿐이다. 키워드 변경 서버 계약은 미확인이라 프록시에서 명시적으로 막아두었으며, 견적관리 웹앱의 기존 소유자 인증은 유지한다.

## 6. 브라우저 연동 2차 개발 (2026-12-30)

- `admin-client.mjs`: Google ID 토큰을 브라우저 메모리에만 두고 Worker에서 확인한다. 승인되지 않은 계정·만료·로그아웃·서버 연결 실패 시 **관리자 쓰기 요청을 허용하지 않는다**.
- `admin-client.test.mjs`: 토큰 만료·다른 계정·로그아웃·지연된 로그인 결과·HTTP 200의 Apps Script 오류 응답까지 회귀 테스트한다.
- `login-preview.html`: 중복 인증 로직을 제거하고 공통 인증 모듈에 연결했다. **Google 공개 OAuth 클라이언트 ID와 실제 Worker 주소가 없으면 로그인 버튼을 활성화하지 않는다.**
- `worker.mjs`: 기존 Apps Script 서버가 허용하는 origin을 별도 고정 설정 `GAS_EXPECTED_ORIGIN`으로 전달한다. 허용되지 않은 브라우저 출처를 서버 서명에 사용하지 않는다. 개인정보 토큰은 영구 저장하지 않는다.

### 무료 조건에 대한 한계

Cloudflare 공식 문서의 Free Workers는 하루 10만 요청·요청당 CPU 10ms이며, 인증처럼 무거운 작업은 10ms를 초과할 수도 있다. 그래서 **실제 Cloudflare Free에서 로그인·별표 변경·PMC 저장 성능을 측정하기 전에는 완전 무료로 안정 작동한다고 보장하지 않는다.** 목표는 무료만 유지하고 제한 초과 시 **인증 거부(fail closed)**다. 유료 요금제 변경이나 결제 승인은 수행하지 않는다.

### 전환 전 필수

1. 실제 운영 Apps Script에 설치된 코드/배포 버전과 GitHub의 `Stars.gs`, `WebNotes.gs`, `QuoteLink.gs`를 비교한다. 이전 코드로 덮어쓰지 않는다.
2. Google Cloud의 웹 OAuth Client ID 및 Cloudflare **Workers Free** 계정의 Worker URL이 필요한 실제 로그인 테스트를 한다. 해당 외부 계정의 설정 변경은 현재 연결된 도구로는 수행하지 못했으며 비밀정보를 채팅에 제출할 필요는 없다.
3. 실제 전환 시 과거 기기 등록키가 계속 통하지 않도록 Google Apps Script와 Worker 간 HMAC 키를 **서버 전용 신규 키로 회전**한다. 원본 기기 등록·발급 기능은 새 코드에 포함하지 않는다.
4. 모든 읽기·쓰기 기능의 동일 결과 확인, 다른 계정 거부, 새 브라우저/시크릿 모드, 모바일/태블릿 로그인 검증, 유료 업그레이드 없이 동작하는지 확인한 후에만 운영 반영한다.
5. 사용자가 Google 계정에서 '로그아웃'을 눌러도 이미 발급된 ID 토큰은 만료 시각 전에는 제3자가 갖고 있다면 유효할 수 있다. 본 구현은 토큰을 브라우저 저장소에 보관하지 않고 UI 권한을 즉시 내리며, 로그인된 다른 브라우저를 일괄 폐기하는 기능은 아직 없다.

**상태 요약:** 분리 브랜치에서는 기존 브라우저 등록 기능을 완전히 삭제하고 Google 계정 로그인만 인정한다. 기존 운영 main 및 Apps Script 배포는 실제 Google 연결 검증 완료 전까지 변경하지 않았다.

## 7. Google 전용 전환 명세 (중요)

- 개발 브랜치의 stars.js에서 기기 키 저장소 IndexedDB, starCode/starSetup, keyStore/readDevice, 로컬 HMAC 서명, 브라우저 인증 fallback은 제거됨.
- 서버 Stars.gs에서 onOpen 메뉴 및 issueCode 브라우저 코드 발급 함수 제거됨.
- 화면 생성기와 견적관리/PMC·숨기기/키워드/수동갱신 연결도 Google 인증 Worker가 없는 경우 **관리 작업은 거부**, 공고 열람만 허용.
- **운영 main은 아직 그대로**. Worker와 OAuth 실제 연결이 검증되지 않은 채 기존 인증만 먼저 제거하면 서비스가 잠길 수 있기 때문. 목표는 최종 운영 전환 때 기존 코드 발급 없이 Google 로그인으로 완전히 대체.
