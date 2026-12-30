"""Offline smoke build for Google-only read-only and authenticated dashboard modes.
Does not connect to a spreadsheet, deploy or use any credentials.
"""
import os
import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ["UI_ONLY"] = "1"
os.environ["SKIP_API"] = "1"
os.environ["G2B_SKIP_API"] = "1"

import scan_g2b_sheet as app

source_headers = {
    "1. 발주계획": ["발주계획번호", "사업명", "진행일자", "발주기관", "발주시기"],
    "2. 사전규격": ["사전규격등록번호", "사업명", "규격공개일시", "발주기관", "의견등록마감일"],
    "3. 본규격": ["공고번호", "공고명", "공고일시", "발주기관", "마감일시"],
    "4. 키워드 매칭 공고": ["공고/등록번호", "사업명", "등록일시"],
    "5. 발굴대상 사업": app.FAV_COLS,
    "6. 낙찰결과": ["공고번호", "공고명", "개찰일시", "발주기관"],
}
tabs = {name: pd.DataFrame(columns=columns) for name, columns in source_headers.items()}
out = Path("index.html")

def build():
    app.generate_html_dashboard(tabs, "2026-12-30 15:00",
        watch_keywords=[], exclude_keywords=[], df_koica=pd.DataFrame(),
        df_ext=pd.DataFrame(), dashboard_state={}, koica_state={})
    page = out.read_text(encoding="utf-8")
    assert '<html' in page and '</html>' in page
    assert "const dashboardApi" in page
    assert "starRole" in page
    return page

os.environ.pop("GOOGLE_ADMIN_CLIENT_ID", None)
os.environ.pop("GOOGLE_ADMIN_WORKER_URL", None)
readonly = build()
assert "window.__g2bGoogleAdminConfig =" not in readonly
assert "function createAdminAuthClient" not in readonly
assert "g2b-star-device-v1" not in readonly
assert "starSetup" not in readonly and "starCode" not in readonly
print("Google-only read-only dashboard generates without browser registration.")

# Production rebuild must stop rather than silently dropping Google authentication.
os.environ["GOOGLE_ADMIN_REQUIRED"] = "1"
try:
    build()
except ValueError as exc:
    assert "Google 관리자 인증 설정 누락" in str(exc)
else:
    raise AssertionError("Missing required Google administrator configuration was silently accepted")
finally:
    os.environ.pop("GOOGLE_ADMIN_REQUIRED", None)
print("Missing administrator sign-in configuration correctly blocks production rebuild.")

os.environ["GOOGLE_ADMIN_CLIENT_ID"] = "12345-review.apps.googleusercontent.com"
os.environ["GOOGLE_ADMIN_WORKER_URL"] = "https://auth-review.workers.dev"
new = build()
assert "window.__g2bGoogleAdminConfig =" in new
assert "function createAdminAuthClient" in new
assert "g2b-google-admin-updated" in new
assert "g2bGoogleAdminBox" in new
assert "googleAuth.postRaw('stars'" in new
assert "googleAuth.postRaw('webNotes'" in new
assert "googleAuth.postRaw('quoteLink'" in new
assert "googleAuth.postRaw('g2bRefresh'" in new
assert "googleAuth.postRaw('keywords'" in new
assert "g2b-star-device-v1" not in new, "Old browser device registration must not exist"
assert "starSetup" not in new and "starCode" not in new
assert "signed(change)" not in new
assert "crypto.subtle.sign(\'HMAC\'" not in new
assert "Google 계정" in new
assert "admin-auth-poc" not in new or "admin-client.mjs" not in new, "Single HTML should inline authentication"
print("Review-mode dashboard generates all Google admin routes with safe public placeholders.")
