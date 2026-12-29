# PC 전용 웹 관리 기능 연결

기존 운영 Apps Script를 통째로 덮어쓰지 마세요. GitHub의 Stars.gs와 실제 배포 코드가 다를 수 있습니다.

1. 관리자용 구글 시트 → 확장 프로그램 → Apps Script. 기존 스크립트 백업.
2. 파일 추가(스크립트) → WebNotes 이름으로 새 파일을 만들고 저장소 WebNotes.gs의 내용을 붙여넣기.
3. 기존 doGet(e) 함수의 첫 줄에 다음 한 줄 추가:
   if (e.parameter && e.parameter.action === 'webNotes') return webNotesRoute_(e, false);
4. 기존 doPost(e) 함수의 첫 줄에 다음 한 줄 추가:
   if (e.parameter && e.parameter.action === 'webNotes') return webNotesRoute_(e, true);
   기존 나머지 라우팅과 코드, 키워드 관리/갱신/별표 기능은 변경하지 않음.
5. 저장 → 배포 관리 → 현재 웹 앱 수정 → 새 버전 배포. 기존 URL과 관리자 등록 코드는 그대로 유지.
6. GitHub UI 전용 갱신 후 PC에서 확인. 서버 연결 전에는 숨기기 버튼이 나타나지 않고 PMC는 편집할 수 없음.

웹 관리 기록 탭은 첫 저장 시 자동 생성. 기존 공고 시트/관심사업 시트는 쓰지 않음. 숨김은 발주계획/사전규격/본규격/변경알림/KOICA의 공고·사업ID 단위. 다른 단계로 새 공고번호가 생기면 별도 사업으로 표시. 공개 홈페이지에서 읽는 값이며 숨기기는 UI 필터이지 데이터 접근 제한이나 원본 삭제가 아님. 관리자만 변경 가능. 모바일·태블릿은 기존 UI 유지.

KOICA 단계 연결은 정기 나라장터 원본 수집과 시트 데이터를 재사용. 확인된 상세 URL이 있는 본규격은 직접 연결하며, 발주계획/사전규격 등 URL이 없는 경우 등록번호와 규격서가 있는 자체 상세창으로 연결. 모호한 제목은 연결하지 않음. 이후 수집부터 기록 유지; 과거 전체 이력 소급 조회는 별도 작업.

검증: python -m unittest discover -s tests -p 'test_koica_stage.py' 및 node test_web_notes_server.cjs (모의 Apps Script). 운영 Apps Script 재배포 후 실제 읽기/쓰기와 기존 별표 동작 확인 필요.
