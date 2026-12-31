import os
import hashlib
import re
import json
import time
import html
import datetime
import requests
import pandas as pd
import gspread
from gspread.http_client import HTTPClient
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials
from pathlib import Path
from share_preview import build_share_page
from g2b_api_guard import ApiGuard, collect_pages, collect_award_windows, preserve_partial_rows, recover_primary_tasks
from g2b_refresh_state import run_metadata
from long_watch import watch_key, collect_long_watch, current_stages, recent_events as recent_watch_events
from koica_stage import STAGES as KOICA_STAGES, plan_id as koica_plan_id, merge_matches as merge_koica_matches, raw_candidates as koica_raw_candidates, sheet_candidates as koica_sheet_candidates
from concurrent.futures import ThreadPoolExecutor, as_completed
from dashboard_support import (business_day, new_expiry, read_json, write_json, update_state, market_payload, status_payload, iso_label, STATE, KOICA_STATE, BUCKETS, THEME_CSS, MARKET_JS, parse_kst_datetime, project_identity, stage_successors, date_sort_key)


# ==========================================
# [환경변수] GitHub Secrets에서 자동 로드
# ==========================================
DATA_GO_KR_KEY = os.environ.get("DATA_GO_KR_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GCP_SA_KEY = os.environ.get("GCP_SA_KEY", "")
SPREADSHEET_NAME = "나라장터_공고_모니터링"
KOICA_EXCEL_PATH = "koica_plan.xlsx"
EXT_ORGS_EXCEL_PATH = "ext_orgs.xlsx"
GITHUB_REPO_URL = "https://github.com/pumpit700/b2g-auto"
AWARD_KEEP_DAYS = 365  # 6. 낙찰결과 누적 보관 기간(일) - 1년
# ==========================================

t_start_all = time.time()

KST = datetime.timezone(datetime.timedelta(hours=9))
today = datetime.datetime.now(KST)
today_date = today.date()

# Scheduled runs are gated by the latest due slot; manual and UI runs are unaffected.
is_ui_only = any(os.environ.get(k) == "1" for k in ("UI_ONLY", "SKIP_API", "G2B_SKIP_API"))
if __name__ == "__main__" and os.environ.get("GITHUB_EVENT_NAME") == "schedule" and not is_ui_only and os.environ.get("G2B_GATE_CHECKED") != "1":
    from dashboard_support import scheduled_scan_due
    if not scheduled_scan_due(today, read_json(STATE)):
        print("예약 수집 대상 없음: 운영시간 외 또는 해당 회차 수집 완료.")
        raise SystemExit(0)

if __name__ == "__main__" and not is_ui_only:
    import google.generativeai as genai
    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel("gemini-2.5-flash")

# Public service origin shared by every generator (scheduled, KOICA and UI-only).
STAR_CONFIG = Path(__file__).with_name("stars_url.txt")
STAR_API = os.environ.get("STAR_API", "").strip()
if not STAR_API and STAR_CONFIG.exists():
    STAR_API = STAR_CONFIG.read_text(encoding="utf-8").strip()
STAR_API = STAR_API.rstrip("/")
if STAR_API and not re.fullmatch(r"https://script[.]google[.]com/macros/s/[a-zA-Z0-9_-]+/exec|http://127[.]0[.]0[.]1:[0-9]+", STAR_API):
    raise ValueError("STAR_API 주소를 확인하세요.")
STAR_VERSION = "G2B_STAR_VERSION"

award_cutoff_date = (today - datetime.timedelta(days=AWARD_KEEP_DAYS)).date()
start_dt = (today - datetime.timedelta(days=5)).strftime("%Y%m%d0000")
end_dt = today.strftime("%Y%m%d2359")
start_ym = (today - datetime.timedelta(days=5)).strftime("%Y%m")
end_ym = (today + datetime.timedelta(days=180)).strftime("%Y%m")

HTTP_SESSION = requests.Session()
adapter = requests.adapters.HTTPAdapter(pool_connections=8, pool_maxsize=8)
HTTP_SESSION.mount("https://", adapter)

STATUS_OPTIONS = ["확인중","견적중","영업보호걸림","투찰예정","보류","포기","입찰완료","결과대기중"]
FINAL_SHEET_ORDER = [
    "1. 발주계획",
    "2. 사전규격",
    "3. 본규격",
    "4. 키워드 매칭 공고",
    "5. 발굴대상 사업",
    "6. 낙찰결과",
    "모니터링 키워드",
    "제외키워드",
]


class QuotaRetryHTTPClient(HTTPClient):
    # Retry only explicit quota rejections; do not blindly replay uncertain writes.
    def request(self, *args, **kwargs):
        for attempt in range(4):
            try:
                return super().request(*args, **kwargs)
            except APIError as exc:
                if getattr(exc.response, "status_code", None) != 429 or attempt == 3:
                    raise
                retry_after = exc.response.headers.get("Retry-After", "")
                delay = max(65, int(retry_after) if retry_after.isdigit() else 0)
                print(f"Google Sheets quota: retry in {delay}s ({attempt + 1}/3)")
                time.sleep(delay)


def connect_gsheet():
    creds_dict = json.loads(GCP_SA_KEY)
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive",
    ]
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    gc = gspread.authorize(creds, http_client=QuotaRetryHTTPClient)
    return gc.open(SPREADSHEET_NAME)



LEGACY_SHEETS = {"4. 관심키워드 사업": "4. 키워드 매칭 공고", "5. 찜한공고": "5. 발굴대상 사업", "관심키워드": "모니터링 키워드"}
LEGACY_HEADERS = {"찜": "발굴 등록", "찜한일시": "발굴 등록일", "진행상태": "발굴 진행상태", "추적키워드": "모니터링 키워드"}


def migrate_dashboard_names(sh):
    existing = {ws.title: ws for ws in sh.worksheets()}
    for old, new in LEGACY_SHEETS.items():
        if old in existing and new in existing:
            raise RuntimeError(f"기존/신규 시트가 모두 존재합니다. 데이터 보호를 위해 중단: {old} / {new}")
    # Keep a one-time copy of the legacy favorite sheet before removing old management columns.
    old_fav = existing.get("5. 찜한공고") or existing.get("5. 발굴대상 사업")
    if old_fav is not None:
        hdr = old_fav.row_values(1)
        if any(c in hdr for c in ("소싱처", "내부메모")) and "발굴대상 사업_이전백업" not in existing:
            old_fav.duplicate(new_sheet_name="발굴대상 사업_이전백업")
    changes = []
    for name, ws in existing.items():
        new_name = LEGACY_SHEETS.get(name, name)
        if STAR_API and new_name == FINAL_SHEET_ORDER[4]:
            continue
        if new_name not in FINAL_SHEET_ORDER:
            continue
        if new_name != name:
            changes.append({"updateSheetProperties": {"properties": {"sheetId": ws.id, "title": new_name}, "fields": "title"}})
        hdr = ws.row_values(1)
        # The keyword tab has its own header. Other tabs only rename the known legacy fields.
        new_hdr = [LEGACY_HEADERS.get(c, c) for c in hdr]
        if new_hdr != hdr:
            if len(set(new_hdr)) != len(new_hdr):
                raise RuntimeError(f"중복 항목 이름이 있어 중단: {name}")
            changes.append({"updateCells": {"start": {"sheetId": ws.id, "rowIndex": 0, "columnIndex": 0}, "rows": [{"values": [{"userEnteredValue": {"stringValue": c}} for c in new_hdr]}], "fields": "userEnteredValue"}})
    if changes:
        sh.batch_update({"requests": changes})


def sheet_cell_links(sh, tabs, worksheets=None, source_rows=None):
    if STAR_API:
        return {}
    result = {}
    worksheets = worksheets if worksheets is not None else {ws.title: ws for ws in sh.worksheets()}
    for name, df in tabs.items():
        if "발굴 등록" not in df.columns or name not in worksheets:
            continue
        ws = worksheets[name]
        rows = source_rows[name] if source_rows is not None and name in source_rows else ws.get_all_records()
        if not rows or "발굴 등록" not in rows[0]:
            continue
        col = list(rows[0]).index("발굴 등록") + 1
        for i, row in enumerate(rows, start=2):
            key = extract_key_from_row(row)
            if key:
                result[(name, key)] = sh.url.split("#")[0] + f"#gid={ws.id}&range={gspread.utils.rowcol_to_a1(i, col)}"
    return result


def get_or_create_clean_ws(sh, title, rows=200, cols=20):
    try:
        return sh.worksheet(title)
    except gspread.WorksheetNotFound:
        return sh.add_worksheet(title=title, rows=rows, cols=cols)


def load_existing_sheet_df(sh, sheet_name):
    try:
        ws = sh.worksheet(sheet_name)
        rows = read_favorite_rows(sh, ws)
        return pd.DataFrame(rows) if rows else pd.DataFrame()
    except gspread.WorksheetNotFound:
        return pd.DataFrame()


def cleanup_and_reorder_sheets(sh):
    remove_targets = set()
    existing = {ws.title: ws for ws in sh.worksheets()}
    for t in remove_targets:
        if t in existing and len(existing) > 1:
            try:
                sh.del_worksheet(existing[t])
                del existing[t]
                print(f"   -> 중복/불필요 시트 삭제: {t}")
            except Exception as e:
                print(f"   -> 시트 삭제 안내({t}): {e}")

    ordered_ws = [existing[n] for n in FINAL_SHEET_ORDER if n in existing]
    for name, ws in existing.items():
        if ws not in ordered_ws:
            ordered_ws.append(ws)
    if ordered_ws:
        try:
            sh.reorder_worksheets(ordered_ws)
            print("   -> 시트 번호 순서 정렬 완료")
        except Exception as e:
            print(f"   -> 시트 정렬 안내: {e}")


def parse_date_safe(val):
    digits = re.sub(r"[^0-9]", "", str(val or ""))
    if len(digits) >= 8:
        try:
            return datetime.datetime.strptime(digits[:8], "%Y%m%d").date()
        except ValueError:
            return None
    return None


def parse_datetime_safe(val):
    return parse_kst_datetime(val)


def prespec_open_until(row, now):
    published = parse_datetime_safe(row.get("규격공개일시", ""))
    deadline = parse_datetime_safe(row.get("의견등록마감일", ""))
    return deadline if published is not None and published <= now and deadline is not None and deadline >= now else None


def sorted_notice_frame(df, field):
    if field not in df.columns or df.empty:
        return df
    out = df.copy()
    parsed = out[field].map(parse_datetime_safe)
    out[field] = [stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp is not None and not pd.isna(stamp) else old for stamp, old in zip(parsed, out[field])]
    return out.assign(_notice_sort=pd.to_datetime(parsed, utc=True)).sort_values("_notice_sort", ascending=False, na_position="last", kind="stable").drop(columns="_notice_sort")


NOTICE_DATE_FIELDS = {"1. 발주계획": "진행일자", "2. 사전규격": "규격공개일시", "3. 본규격": "공고일시", "4. 키워드 매칭 공고": "등록일시", "5. 발굴대상 사업": "등록일시", "6. 낙찰결과": "개찰일시"}


def is_in_new_slot(dt_val, now_kst):
    stamp = parse_datetime_safe(dt_val)
    expiry = new_expiry(stamp)
    return bool(stamp and expiry and stamp <= now_kst < expiry)


def parse_num_safe(val):
    s = re.sub(r"[^0-9.]", "", str(val or ""))
    if not s:
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def format_amt_kr(val):
    n = parse_num_safe(val)
    if n <= 0:
        return "알수없음"
    if n >= 100_000_000:
        return f"{n/100_000_000:.2f}억"
    if n >= 10_000:
        return f"{int(round(n/10_000)):,}만"
    return f"{int(n):,}원"


def norm_title_key(text):
    t = re.sub(r"\([^)]*\)", "", str(text or ""))
    t = re.sub(r"\[[^\]]*\]", "", t)
    return re.sub(r"[^\w]", "", t).upper()


def stage_rank(stage_text):
    s = str(stage_text or "")
    if "본규격" in s or "본공고" in s:
        return 3
    if "사전규격" in s:
        return 2
    if "발주계획" in s:
        return 1
    return 0


def extract_key_from_row(row_dict):
    for no_col in ("공고번호", "사전규격등록번호", "발주계획번호", "공고/등록번호"):
        val = str(row_dict.get(no_col, "") or "").strip()
        if val and val.lower() != "nan":
            return f"NO:{val}"
    for t_col in ("공고명", "품명/사업명", "사업명"):
        val = str(row_dict.get(t_col, "") or "").strip()
        if val and val.lower() != "nan":
            return f"TITLE:{norm_title_key(val)}"
    return ""


def is_favorited(row_key, title, fav_keys, fav_title_keys):
    if row_key and row_key in fav_keys:
        return True
    t_key = norm_title_key(title)
    return bool(t_key and t_key in fav_title_keys)


def is_checked_fav(val):
    s = str(val if val is not None else "").strip().upper()
    return s in ("TRUE", "★", "1", "Y", "YES", "ㅇ")


def clean_val(v):
    if pd.isna(v):
        return ""
    if isinstance(v, (bool, int, float)):
        return v
    return str(v)


# ==========================================
# 엑셀 로드 (코이카 / 유관기관)
# ==========================================
def load_excel_with_links(path):
    if not os.path.exists(path):
        return pd.DataFrame(), []
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, data_only=True)
        ws = wb.active
        headers = [str(cell.value or "").strip() for cell in ws[1]]
        rows = []
        links_matrix = []
        for r_idx in range(2, ws.max_row + 1):
            row_dict = {}
            row_links = {}
            has_val = False
            for c_idx, h in enumerate(headers, start=1):
                cell = ws.cell(row=r_idx, column=c_idx)
                val = cell.value
                if val is not None and str(val).strip() != "":
                    has_val = True
                row_dict[h] = val
                if cell.hyperlink and cell.hyperlink.target:
                    row_links[h] = cell.hyperlink.target
            if has_val:
                rows.append(row_dict)
                links_matrix.append(row_links)
        return pd.DataFrame(rows), links_matrix
    except Exception as e:
        print(f"   [{path}] 엑셀 로드 안내: {e}")
        return pd.DataFrame(), []


# ==========================================
# 구글 시트 서식 + 체크박스 + 발굴 진행상태 드롭다운
# ==========================================
CENTER_KEYS = ("사업분야", "세부분류", "구분", "번호", "담당자", "일자", "일시", "마감", "발주시기", "단계", "키워드", "투찰률", "업체수", "매칭출처", "원본시트", "수원국", "입찰구분", "계약방법", "발주예정시기", "나라장터상태", "발굴 진행상태", "전환여부", "예산변화")
MONEY_KEYS = ("예산", "추정가격", "기초/추정금액", "낙찰금액", "입찰한도액")


def hex_to_rgb(hex_str):
    h = hex_str.lstrip("#")
    return {
        "red": int(h[0:2], 16) / 255.0,
        "green": int(h[2:4], 16) / 255.0,
        "blue": int(h[4:6], 16) / 255.0,
    }


RGB_HEADER = hex_to_rgb("1C1C1E")
RGB_WHITE = hex_to_rgb("FFFFFF")
RGB_HIGHLIGHT = hex_to_rgb("FEF3C7")
RGB_FAV = hex_to_rgb("FDE68A")
RGB_FAV_TEXT = hex_to_rgb("B45309")
RGB_LINK = hex_to_rgb("007AFF")
RGB_BORDER = hex_to_rgb("E5E5EA")
RGB_ROW_ALT = hex_to_rgb("F0F5F9")


def get_col_width_px(col_name):
    if col_name == "발굴 등록":
        return 56
    if col_name in ("전환여부", "예산변화"):
        return 115
    if col_name == "발굴 진행상태":
        return 125
    if col_name in ("사업분야", "세부분류", "소싱처"):
        return 145
    if col_name == "내부메모":
        return 240
    if any(k in col_name for k in ("품명", "사업명", "공고명", "발주명")):
        return 380
    if "비고" in col_name or "핵심키워드" in col_name:
        return 240
    if "모니터링 키워드" in col_name or "제외키워드" in col_name:
        return 220
    if any(k in col_name for k in ("기관", "낙찰업체")):
        return 200
    if "번호" in col_name:
        return 160
    if any(k in col_name for k in ("예산", "추정가격", "금액", "입찰한도액")):
        return 140
    if any(k in col_name for k in ("일자", "일시", "마감", "발굴 등록일")):
        return 160
    if "링크" in col_name:
        return 135
    return 125


def write_and_style_sheet(sh, sheet_name, df, min_rows=2, use_checkbox=False, status_dropdown=False):
    ws = get_or_create_clean_ws(sh, sheet_name, rows=max(len(df) + 10, min_rows, 50), cols=max(len(df.columns) + 2, 10))
    ws.clear()

    headers = list(df.columns)
    values = [headers]
    link_cells = []

    for ri, (_, row) in enumerate(df.iterrows(), start=1):
        r_vals = []
        for ci, col in enumerate(headers):
            v = clean_val(row[col])
            if col == "발굴 등록" and use_checkbox:
                r_vals.append(is_checked_fav(v))
            elif "링크" in col and isinstance(v, str) and v.startswith("http"):
                label = "공고 바로가기" if "g2b.go.kr/link" in v else "규격서 다운로드"
                r_vals.append(label)
                link_cells.append((ri, ci, v))
            else:
                r_vals.append(v)
        values.append(r_vals)

    data_rows = len(values)
    num_rows = max(data_rows, min_rows)
    num_cols = len(headers)
    if num_cols == 0:
        return

    ws.resize(rows=num_rows, cols=num_cols)
    ws.update(values=values, range_name="A1", value_input_option="USER_ENTERED")

    sid = ws.id
    requests_body = [
        {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {"frozenRowCount": 1}}, "fields": "gridProperties.frozenRowCount"}},
        {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 0, "endIndex": 1}, "properties": {"pixelSize": 36}, "fields": "pixelSize"}},
    ]

    if num_rows > 1:
        requests_body.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS", "startIndex": 1, "endIndex": num_rows}, "properties": {"pixelSize": 30}, "fields": "pixelSize"}})

    for ci, col_name in enumerate(headers):
        requests_body.append({"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS", "startIndex": ci, "endIndex": ci + 1}, "properties": {"pixelSize": get_col_width_px(col_name)}, "fields": "pixelSize"}})

    requests_body.append({
        "repeatCell": {
            "range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": num_cols},
            "cell": {"userEnteredFormat": {"backgroundColor": RGB_HEADER, "horizontalAlignment": "CENTER", "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP", "textFormat": {"bold": True, "fontSize": 10, "foregroundColor": RGB_WHITE}}},
            "fields": "userEnteredFormat(backgroundColor,horizontalAlignment,verticalAlignment,wrapStrategy,textFormat)",
        }
    })

    if num_rows > 1:
        requests_body.append({
            "repeatCell": {
                "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": num_rows, "startColumnIndex": 0, "endColumnIndex": num_cols},
                "cell": {"userEnteredFormat": {"backgroundColor": RGB_WHITE, "verticalAlignment": "MIDDLE", "wrapStrategy": "WRAP", "textFormat": {"fontSize": 10, "bold": False}}},
                "fields": "userEnteredFormat(backgroundColor,verticalAlignment,wrapStrategy,textFormat)",
            }
        })

        for ci, col_name in enumerate(headers):
            if col_name == "발굴 등록" or "링크" in col_name or any(k in col_name for k in CENTER_KEYS):
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": num_rows, "startColumnIndex": ci, "endColumnIndex": ci + 1}, "cell": {"userEnteredFormat": {"horizontalAlignment": "CENTER"}}, "fields": "userEnteredFormat.horizontalAlignment"}})
            elif any(k in col_name for k in MONEY_KEYS) and "변화" not in col_name:
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": num_rows, "startColumnIndex": ci, "endColumnIndex": ci + 1}, "cell": {"userEnteredFormat": {"horizontalAlignment": "RIGHT", "numberFormat": {"type": "NUMBER", "pattern": "#,##0"}}}, "fields": "userEnteredFormat(horizontalAlignment,numberFormat)"}})
            else:
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": num_rows, "startColumnIndex": ci, "endColumnIndex": ci + 1}, "cell": {"userEnteredFormat": {"horizontalAlignment": "LEFT"}}, "fields": "userEnteredFormat.horizontalAlignment"}})

        fav_idx = headers.index("발굴 등록") if "발굴 등록" in headers else None
        if use_checkbox and fav_idx is not None and data_rows > 1:
            requests_body.append({
                "setDataValidation": {
                    "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": data_rows, "startColumnIndex": fav_idx, "endColumnIndex": fav_idx + 1},
                    "rule": {"condition": {"type": "BOOLEAN"}, "strict": True, "showCustomUi": True},
                }
            })

        if status_dropdown and "발굴 진행상태" in headers:
            st_idx = headers.index("발굴 진행상태")
            requests_body.append({
                "setDataValidation": {
                    "range": {"sheetId": sid, "startRowIndex": 1, "endRowIndex": num_rows, "startColumnIndex": st_idx, "endColumnIndex": st_idx + 1},
                    "rule": {
                        "condition": {
                            "type": "ONE_OF_LIST",
                            "values": [{"userEnteredValue": opt} for opt in STATUS_OPTIONS],
                        },
                        "strict": False,
                        "showCustomUi": True,
                    },
                }
            })

        for ri, ci, url in link_cells:
            requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": ri, "endRowIndex": ri + 1, "startColumnIndex": ci, "endColumnIndex": ci + 1}, "cell": {"userEnteredFormat": {"textFormat": {"fontSize": 10, "foregroundColor": RGB_LINK, "underline": True, "link": {"uri": url}}}}, "fields": "userEnteredFormat.textFormat"}})

        stage_idx = headers.index("현재단계") if "현재단계" in headers else None
        for ri in range(1, data_rows):
            row_vals = values[ri]
            is_fav = bool(fav_idx is not None and is_checked_fav(row_vals[fav_idx]))
            is_main_bid = bool(stage_idx is not None and str(row_vals[stage_idx]).strip() == "본규격")
            if is_fav:
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": ri, "endRowIndex": ri + 1, "startColumnIndex": 0, "endColumnIndex": num_cols}, "cell": {"userEnteredFormat": {"backgroundColor": RGB_FAV}}, "fields": "userEnteredFormat.backgroundColor"}})
                if fav_idx is not None and not use_checkbox:
                    requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": ri, "endRowIndex": ri + 1, "startColumnIndex": fav_idx, "endColumnIndex": fav_idx + 1}, "cell": {"userEnteredFormat": {"textFormat": {"bold": True, "fontSize": 11, "foregroundColor": RGB_FAV_TEXT}}}, "fields": "userEnteredFormat.textFormat"}})
            elif is_main_bid:
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": ri, "endRowIndex": ri + 1, "startColumnIndex": 0, "endColumnIndex": num_cols}, "cell": {"userEnteredFormat": {"backgroundColor": RGB_HIGHLIGHT}}, "fields": "userEnteredFormat.backgroundColor"}})
            elif ri % 2 == 0:
                requests_body.append({"repeatCell": {"range": {"sheetId": sid, "startRowIndex": ri, "endRowIndex": ri + 1, "startColumnIndex": 0, "endColumnIndex": num_cols}, "cell": {"userEnteredFormat": {"backgroundColor": RGB_ROW_ALT}}, "fields": "userEnteredFormat.backgroundColor"}})

    thin_border = {"style": "SOLID", "color": RGB_BORDER}
    requests_body.append({"updateBorders": {"range": {"sheetId": sid, "startRowIndex": 0, "endRowIndex": num_rows, "startColumnIndex": 0, "endColumnIndex": num_cols}, "top": thin_border, "bottom": thin_border, "left": thin_border, "right": thin_border, "innerHorizontal": thin_border, "innerVertical": thin_border}})

    try:
        sh.batch_update({"requests": requests_body})
    except Exception as e:
        print(f"   [{sheet_name}] 서식 적용 안내: {e}")


def load_prev_tracking_stages(sh):
    prev_map = {}
    try:
        ws = sh.worksheet("4. 키워드 매칭 공고")
        for r in ws.get_all_records():
            tk = norm_title_key(r.get("사업명", ""))
            st = str(r.get("현재단계", "")).strip()
            amt = parse_num_safe(r.get("예산/추정가격", 0))
            if tk and st:
                prev_map[tk] = {"stage": st, "amt": amt}
    except Exception:
        pass
    return prev_map


def load_and_style_watch_keywords(sh):
    rows_data = []
    default_rows = [
        {"모니터링 키워드": "한국국제협력단", "비고": "ODA 사업 추적"},
        {"모니터링 키워드": "수출입은행", "비고": "EDCF 사업 추적"},
        {"모니터링 키워드": "전산업무환경", "비고": "관심 사업명 예시"},
    ]
    try:
        ws_w = sh.worksheet("모니터링 키워드")
        all_vals = ws_w.get_all_values()
        if len(all_vals) > 1:
            for r in all_vals[1:]:
                kw = str(r[0]).strip() if len(r) > 0 else ""
                note = str(r[1]).strip() if len(r) > 1 else ""
                if kw:
                    rows_data.append({"모니터링 키워드": kw, "비고": note})
    except gspread.WorksheetNotFound:
        rows_data = default_rows
    except Exception:
        raise
    if rows_data is default_rows:
        write_and_style_sheet(sh, "모니터링 키워드", pd.DataFrame(rows_data, columns=["모니터링 키워드", "비고"]), min_rows=25)
    return [r["모니터링 키워드"] for r in rows_data if r["모니터링 키워드"]]


def load_and_style_exclude_keywords(sh):
    rows_data = []
    default_rows = [
        {"제외키워드": "유지보수", "사유": "기본 제외"},
        {"제외키워드": "감리", "사유": "기본 제외"},
        {"제외키워드": "청소", "사유": "노이즈 제거"},
        {"제외키워드": "방역", "사유": "노이즈 제거"},
        {"제외키워드": "급식", "사유": "노이즈 제거"},
        {"제외키워드": "인쇄", "사유": "노이즈 제거"},
    ]
    try:
        ws_ex = sh.worksheet("제외키워드")
        all_vals = ws_ex.get_all_values()
        if len(all_vals) > 1:
            for r in all_vals[1:]:
                kw = str(r[0]).strip() if len(r) > 0 else ""
                note = str(r[1]).strip() if len(r) > 1 else ""
                if kw:
                    rows_data.append({"제외키워드": kw, "사유": note})
    except gspread.WorksheetNotFound:
        rows_data = default_rows
    except Exception:
        raise
    if rows_data is default_rows:
        write_and_style_sheet(sh, "제외키워드", pd.DataFrame(rows_data, columns=["제외키워드", "사유"]), min_rows=25)
    return [r["제외키워드"] for r in rows_data if r["제외키워드"]]


# 발굴대상 사업에 필요한 원본 정보와 링크를 읽습니다.
def read_favorite_rows(sh, ws):
    rows = ws.get_all_records()
    if not rows:
        return rows
    headers = list(rows[0].keys())
    link_cols = [i for i, h in enumerate(headers, start=1) if "링크" in h]
    if not link_cols:
        return rows
    # 기존 시트는 링크 주소 대신 "규격서 다운로드" 등의 글자를 저장합니다.
    # 실제 링크가 필요한 경우에만 구글 시트의 링크 정보를 읽습니다.
    needs_metadata = any(
        str(row.get(headers[i - 1], "") or "").strip()
        and not str(row.get(headers[i - 1], "") or "").strip().startswith(("https://", "http://"))
        for row in rows for i in link_cols
    )
    if not needs_metadata:
        return rows
    title = ws.title.replace("'", "''")
    ranges = [f"'{title}'!{gspread.utils.rowcol_to_a1(2, i)}:{gspread.utils.rowcol_to_a1(len(rows) + 1, i)}" for i in link_cols]
    metadata = sh.fetch_sheet_metadata(params={
        "ranges": ranges,
        "includeGridData": "true",
        "fields": "sheets(data(startRow,startColumn,rowData(values(hyperlink,userEnteredFormat(textFormat(link)),textFormatRuns(format(link))))))"
    })
    for sheet in metadata.get("sheets", []):
        for grid in sheet.get("data", []):
            for ri, row_data in enumerate(grid.get("rowData", [])):
                idx = grid.get("startRow", 0) + ri - 1
                for ci, cell in enumerate(row_data.get("values", [])):
                    col = grid.get("startColumn", 0) + ci
                    url = cell.get("hyperlink") or cell.get("userEnteredFormat", {}).get("textFormat", {}).get("link", {}).get("uri", "")
                    if not url:
                        url = next((run.get("format", {}).get("link", {}).get("uri", "") for run in cell.get("textFormatRuns", []) if run.get("format", {}).get("link", {}).get("uri")), "")
                    if str(url).startswith(("https://", "http://")) and 0 <= idx < len(rows) and 0 <= col < len(headers):
                        rows[idx][headers[col]] = url
    return rows


def favorite_source_data(rd, sname):
    def pick(*keys):
        for k in keys:
            v = rd.get(k, "")
            if v is not None and not pd.isna(v) and str(v).strip():
                return v
        return ""

    def url(*keys):
        v = str(pick(*keys)).strip()
        return v if v.startswith(("https://", "http://")) else ""

    return {
        "원본시트": sname,
        "사업분야": pick("사업분야"),
        "세부분류": pick("세부분류"),
        "업무구분": pick("업무구분"),
        "공고/등록번호": str(pick("공고번호", "사전규격등록번호", "발주계획번호", "공고/등록번호")).strip(),
        "사업명": str(pick("공고명", "품명/사업명", "사업명")).strip(),
        "핵심키워드": pick("핵심키워드"),
        "발주/수요기관": str(pick("발주/수요기관", "발주기관", "수요기관")).strip(),
        "담당자": pick("담당자") if sname == "1. 발주계획" else "",
        "예산/추정가격": pick("추정가격", "배정예산액", "예산금액", "예산/추정가격"),
        "등록일시": str(pick("공고일시", "규격공개일시", "진행일자", "등록일시")).strip(),
        "마감/발주시기": str(pick("마감일시", "의견등록마감일", "발주시기", "마감/발주시기")).strip(),
        "규격서링크1": url("규격서링크1"),
        "규격서링크2": url("규격서링크2"),
        "규격서링크3": url("규격서링크3"),
        "링크": url("공고링크", "바로가기링크", "링크"),
        "고유키": extract_key_from_row(rd),
    }


def merge_favorite_source(record, source):
    # 원본 데이터가 일시적으로 누락되어도 이전에 확보한 값을 지우지 않습니다.
    for k, v in source.items():
        if k == "담당자":
            record[k] = v
        elif v != "" or k not in record:
            record[k] = v


def live_favorites(records):
    # Only sheet 5 owns membership. Unchecked rows retain the original date and status.
    return [r for r in records if is_checked_fav(r.get("발굴 등록")) and extract_key_from_row(r)]


def star_id(name, row):
    key = extract_key_from_row(row)
    if name in FINAL_SHEET_ORDER[:3] and key.startswith("NO:"):
        return name[0] + ":" + key[3:]
    return ""


def load_and_sync_favorites_gsheet(sh):
    if STAR_API:
        records = live_favorites(read_favorite_rows(sh, sh.worksheet(FINAL_SHEET_ORDER[4])))
        for r in records:
            r["고유키"] = extract_key_from_row(r)
        return pd.DataFrame(records), {r["고유키"] for r in records}, set()
    fav_records = []
    unstarred_in_fav = set()
    try:
        ws_fav = sh.worksheet("5. 발굴대상 사업")
    except gspread.WorksheetNotFound:
        ws_fav = None
    if ws_fav is not None:
        # 기존 찜 시트를 읽지 못하면 중단: 빈 데이터로 덮어쓰지 않습니다.
        existing_rows = read_favorite_rows(sh, ws_fav)
        for r in existing_rows:
            if not (r.get("사업명") or r.get("공고/등록번호")):
                continue
            key = extract_key_from_row(r)
            if not key:
                continue
            if not is_checked_fav(r.get("발굴 등록", "")):
                unstarred_in_fav.add(key)
                continue
            r["고유키"] = key
            r.setdefault("발굴 진행상태", "")
            # 이전 버전의 담당자는 내부 관리용이므로 원본에서 확인된 값만 복원합니다.
            if "소싱처" in r or "내부메모" in r or r.get("원본시트") != "1. 발주계획":
                r["담당자"] = ""
            r.pop("소싱처", None)
            r.pop("내부메모", None)
            fav_records.append(r)

    checked_keys = set()
    unchecked_keys = set()
    newly_added = 0
    existing_by_key = {str(r.get("고유키", "")): r for r in fav_records if r.get("고유키")}

    source_keys = set()
    for sname in ("1. 발주계획", "2. 사전규격", "3. 본규격", "4. 키워드 매칭 공고"):
        try:
            ws = sh.worksheet(sname)
        except gspread.WorksheetNotFound:
            continue
        rows = read_favorite_rows(sh, ws)
        for rd in rows:
            key = extract_key_from_row(rd)
            if not key:
                continue
            if sname == "4. 키워드 매칭 공고":
                # Shared rows are registered in the original 1–3 sheet. The 4th sheet is authoritative only for match-only rows.
                if key in source_keys or "발굴 등록" not in rd:
                    continue
                real_stage = {"발주계획": "1. 발주계획", "사전규격": "2. 사전규격", "본규격": "3. 본규격"}.get(str(rd.get("현재단계", "")))
                if not real_stage:
                    continue
                rd = dict(rd, 원본시트=real_stage)
            else:
                source_keys.add(key)
            if is_checked_fav(rd.get("발굴 등록", "")):
                if key in unstarred_in_fav:
                    continue
                checked_keys.add(key)
                source = favorite_source_data(rd, rd.get("원본시트", sname))
                if key not in existing_by_key:
                    record = {"발굴 등록": "★", "발굴 진행상태": "확인중", "발굴 등록일": today.strftime("%Y-%m-%d %H:%M"), **source}
                    fav_records.append(record)
                    existing_by_key[key] = record
                    newly_added += 1
                else:
                    merge_favorite_source(existing_by_key[key], source)
            else:
                unchecked_keys.add(key)

    removed_keys = (unchecked_keys - checked_keys) | unstarred_in_fav
    before_cnt = len(fav_records)
    fav_records = [r for r in fav_records if str(r.get("고유키", "")) not in removed_keys]
    removed_cnt = (before_cnt - len(fav_records)) + len(unstarred_in_fav)

    dedup_by_title = {}
    no_title_records = []
    for r in fav_records:
        t_key = norm_title_key(r.get("사업명", ""))
        if not t_key:
            no_title_records.append(r)
            continue
        cur_rank = stage_rank(r.get("원본시트", ""))
        cur_dt = date_sort_key(r.get("등록일시", ""))
        if t_key not in dedup_by_title:
            dedup_by_title[t_key] = r
        else:
            prev = dedup_by_title[t_key]
            prev_rank = stage_rank(prev.get("원본시트", ""))
            prev_dt = date_sort_key(prev.get("등록일시", ""))
            if (cur_rank > prev_rank) or (cur_rank == prev_rank and cur_dt > prev_dt):
                # 기존에 관리 중인 발굴 진행상태를 기본값으로 덮지 않습니다.
                if str(prev.get("발굴 진행상태", "")).strip() and str(r.get("발굴 진행상태", "")).strip() in ("", "확인중"):
                    r["발굴 진행상태"] = prev["발굴 진행상태"]
                if prev.get("발굴 등록일"):
                    r["발굴 등록일"] = min(str(prev["발굴 등록일"]), str(r.get("발굴 등록일") or prev["발굴 등록일"]))
                dedup_by_title[t_key] = r

    merged_favs = list(dedup_by_title.values()) + no_title_records
    df_fav = pd.DataFrame(merged_favs).drop_duplicates(subset=["고유키"], keep="first") if merged_favs else pd.DataFrame()
    fav_keys = set(df_fav["고유키"].astype(str).tolist()) if not df_fav.empty else set()
    fav_title_keys = {
        norm_title_key(t)
        for t in (df_fav["사업명"].astype(str).tolist() if not df_fav.empty and "사업명" in df_fav.columns else [])
        if norm_title_key(t)
    }
    print(f"   -> 발굴대상 사업 양방향 동기화 완료 (총 {len(df_fav)}건 / 신규 {newly_added}건 / 해제 {removed_cnt}건)")
    return df_fav, fav_keys, fav_title_keys


def refresh_favorite_details(df_favorites, sources):
    # 당일 API 수집 결과에 같은 공고가 있으면 새 정보를 즉시 반영합니다.
    if df_favorites.empty:
        return df_favorites
    index = {(name, extract_key_from_row(row)): row for name, rows in sources for row in rows if extract_key_from_row(row)}
    records = df_favorites.fillna("").to_dict("records")
    for record in records:
        sname = record.get("원본시트", "")
        rd = index.get((sname, record.get("고유키", "")))
        if rd is not None:
            merge_favorite_source(record, favorite_source_data(rd, sname))
    return pd.DataFrame(records)


# ==========================================
# 나라장터 API 호출 (타임아웃 30초 + 3회 재시도)
# ==========================================
UNQUOTED_KEY = requests.utils.unquote(DATA_GO_KR_KEY)


API_COMPLETE = {}
API_REASON = {}
API_GUARD = ApiGuard()
HISTORY_BATCH = max(0, min(5, int(os.environ.get("G2B_HISTORY_BATCH", "0") or "0")))

def fetch_g2b_api(base_url, api_path, category_name, extra_params=None, max_pages=10, *, session=None, max_attempts=3):
    api_key = (api_path, category_name)
    API_COMPLETE[api_key] = False
    params = {
        "serviceKey": UNQUOTED_KEY,
        "numOfRows": "999",
        "inqryDiv": "1",
        "inqryBgnDt": start_dt,
        "inqryEndDt": end_dt,
        "type": "json",
    }
    if extra_params:
        params.update(extra_params)
    rows, complete, reason = collect_pages(
        HTTP_SESSION if session is None else session, base_url, api_path, category_name,
        params, max_pages, API_GUARD, max_attempts=max_attempts)
    API_COMPLETE[api_key] = complete
    API_REASON[api_key] = reason
    print(f"   [{category_name}:{api_path}] 수집 {len(rows)}건 / {'완료' if complete else '불완전: '+reason}")
    return rows


keywords = (
    "방송", "음향", "영상", "ICT", "네트워크", "서버", "인프라", "장비", "기자재", "구축",
    "ODA", "코이카", "KOICA", "수출입은행", "EDCF", "무상원조", "대외경제협력기금", "개도국", "해외조달", "한국국제협력단",
    "시스템", "스튜디오", "강의실", "실험",
)


def additional_computing_kind(title):
    text = str(title or "").upper()
    compact = re.sub(r"[\s-]+", "", text)
    if any(k in compact for k in ("맥북", "맥미니", "맥스튜디오", "아이맥", "아이패드", "랩탑", "랩톱", "MACBOOK", "MACMINI", "MACSTUDIO", "IMAC", "IPAD")):
        return "컴퓨터·전산기기"
    return None


def additional_ict_classify(title):
    t = str(title or "").upper()
    compact = re.sub(r"[\s-]+", "", t)
    if any(k in compact for k in ("보조공학기기", "보조공학장비", "디지털보조기기")):
        return {"사업분야": "교육·연구장비", "세부분류": "실험·교육장비", "핵심키워드": "#보조공학 #교육장비"}
    if any(k in compact for k in ("스마트글래스", "스마트글라스", "스마트안경", "SMARTGLASSES", "SMARTGLASS", "웨어러블", "WEARABLE", "증강현실", "가상현실", "혼합현실", "확장현실")) or re.search(r"(?<![A-Z0-9])(?:AR|VR|XR|MR)(?![A-Z0-9])", t):
        return {"사업분야": "ICT·인프라", "세부분류": "통합시스템", "핵심키워드": "#스마트기기 #XR #ICT"}
    if any(k in compact for k in ("인공지능", "AI서버", "AI플랫폼", "AI스마트")) or re.search(r"(?<![A-Z0-9])AI(?![A-Z0-9])", t):
        return {"사업분야": "ICT·인프라", "세부분류": "서버" if "서버" in t else "통합시스템", "핵심키워드": "#AI #인공지능 #ICT"}
    for phrase, sub in (("노후전산자원교체", "서버"), ("연구환경성능개선", "서버"), ("전산실저장용량증설", "서버"), ("학내통신환경개선", "네트워크"), ("재해복구환경고도화", "통합시스템"), ("업무환경개선사업", "통합시스템")):
        if phrase in compact:
            return {"사업분야": "ICT·인프라", "세부분류": sub, "핵심키워드": "#ICT #인프라"}
    return None


def is_maintenance_title(title):
    text = re.sub(r"\s+", "", str(title or "")).upper()
    return any(k in text for k in ("유지보수", "유지관리", "통합유지")) or bool(re.search(r"(?<![A-Z])MAINTENANCE(?![A-Z])", text))


def computing_kind(title):
    text = str(title or "").upper()
    compact = re.sub(r"\s+", "", text)
    if any(k in compact for k in ("GPU", "스토리지", "저장장치", "그래픽카드")) or re.search(r"(?<![A-Z0-9])STORAGE(?![A-Z0-9])", text):
        return "서버"
    if any(k in compact for k in ("정보화기기", "전산기기", "데스크톱", "데스크탑", "컴퓨터", "노트북", "태블릿", "테블릿", "워크스테이션")) or re.search(r"(?<![A-Z0-9])(?:PC|COMPUTER|DESKTOP|LAPTOP|WORKSTATION|TABLET)(?![A-Z0-9])", text):
        return "컴퓨터·전산기기"
    return additional_computing_kind(title)


def plan_search_text(row):
    title = row.get("bizNm", "") or row.get("prdctClsfcNoNm", "")
    if row.get("업무구분") == "공사":
        return str(title)
    fields = ["prdctClsfcNoNm", "dtilPrdctClsfcNoNm", "specCntnts"]
    fields += [f"specItem{part}{i}" for i in range(1, 6) for part in ("Nm", "Cntnts")]
    parts = [str(title)] + [str(row.get(k, "") or "") for k in fields]
    for k in ("prdctClsfcNo", "dtilPrdctClsfcNo"):
        code = str(row.get(k, "") or "").strip()
        if re.fullmatch(r"432115(?:\d{2}){1,2}", code):
            parts.append("컴퓨터서버" if code.startswith("43211501") else "컴퓨터")
        elif re.fullmatch(r"432018(?:\d{2}){1,2}", code):
            parts.append("스토리지")
    return " ".join(dict.fromkeys(p.strip() for p in parts if p.strip()))


def ict_construction_classify(title):
    t = str(title or "").upper()
    for terms, field, sub, tags in (
        (("CCTV", "영상감시", "영상보안", "방범카메라"), "ICT·인프라", "CCTV", "#CCTV #영상감시"),
        (("LED 디스플레이", "LED디스플레이", "디스플레이", "전광판", "영상장비", "방송", "음향"), "방송·영상·음향", "방송·영상설비", "#방송 #영상"),
        (("정보통신", "통신공사", "통신설비", "네트워크", "무선랜", "WIFI", "WI-FI", "광케이블", "LAN공사", "구내통신", "통합배선", "ICT"), "ICT·인프라", "정보통신설비", "#ICT #통신"),
    ):
        if any(k in t for k in terms):
            return {"사업분야": field, "세부분류": sub, "핵심키워드": tags}
    return None


def match_keywords(title, org="", exclude_list=None, category=""):
    combined = f"{title} {org}".upper()
    ex_words = exclude_list if exclude_list is not None else ("유지보수", "감리")
    if is_maintenance_title(title) or any(str(ex).upper() in str(title).upper() for ex in ex_words if str(ex).strip()):
        return False
    if category == "공사":
        return bool(ict_construction_classify(title)) or any(k in str(title).upper() for k in ("서버", "스튜디오", "영상", "인프라", "시스템"))
    return any(k.upper() in combined for k in keywords) or bool(computing_kind(title)) or bool(additional_ict_classify(title))


def fallback_classify(title, org="", exclude_list=None):
    t = f"{title} {org}".upper()
    ex_words = exclude_list if exclude_list is not None else ("유지보수", "감리")
    if is_maintenance_title(title) or any(str(k).upper() in t for k in ex_words if str(k).strip()):
        return {"사업분야": "제외", "세부분류": "", "핵심키워드": ""}
    if any(k in t for k in ("ODA", "코이카", "KOICA", "수출입은행", "EDCF", "무상원조", "대외경제협력기금", "개도국", "해외조달", "한국국제협력단")):
        return {"사업분야": "ODA사업", "세부분류": "ODA조달", "핵심키워드": "#ODA #해외조달"}
    if any(k in t for k in ("서버", "GPU", "스토리지")):
        return {"사업분야": "ICT·인프라", "세부분류": "서버", "핵심키워드": "#서버 #인프라"}
    kind = computing_kind(title)
    if kind:
        return {"사업분야": "ICT·인프라", "세부분류": kind, "핵심키워드": "#전산기기 #ICT"}
    related = additional_ict_classify(title)
    if related:
        return related
    if any(k in t for k in ("네트워크", "스위치", "방화벽", "통신", "ICT")):
        return {"사업분야": "ICT·인프라", "세부분류": "네트워크", "핵심키워드": "#네트워크 #ICT"}
    if any(k in t for k in ("방송", "음향", "영상", "스튜디오", "전광판", "LED")):
        return {"사업분야": "방송·영상·음향", "세부분류": "방송·음향", "핵심키워드": "#방송 #영상"}
    if any(k in t for k in ("실험", "실습", "현미경", "분석기", "측정", "기자재", "강의실", "시뮬레이션")):
        return {"사업분야": "교육·연구장비", "세부분류": "실험·교육장비", "핵심키워드": "#기자재 #교육장비"}
    if any(k in t for k in ("의료", "검사", "진단", "병원", "X선")):
        return {"사업분야": "교육·연구장비", "세부분류": "의료·검사장비", "핵심키워드": "#의료장비"}
    if any(k in t for k in ("시스템", "플랫폼", "인프라", "구축")):
        return {"사업분야": "ICT·인프라", "세부분류": "통합시스템", "핵심키워드": "#시스템 #구축"}
    return {"사업분야": "확인필요", "세부분류": "기타장비", "핵심키워드": ""}


def computing_classify(title, org="", exclude_list=None, category=""):
    if category != "공사" and (computing_kind(title) or additional_ict_classify(title)):
        return fallback_classify(title, org, exclude_list)
    return None


ai_cache = {}


def _classify_batch(batch_texts):
    prompt = f"""
    공공조달 입찰 분석 전문가로서 아래 목록을 타겟 사업으로 분류하고 핵심키워드(2~3개)를 뽑아주세요.
    [타겟] 방송·영상·음향 / ICT·인프라 / 교육·연구장비 / ODA사업
    [제외] 단순 유지보수 용역, 감리 사업은 반드시 "제외"
    JSON 배열로만 답변: [{{"index": 0, "사업분야": "ICT·인프라", "세부분류": "서버", "핵심키워드": "#서버 #구축 #ICT"}}]
    [목록]
    {json.dumps(list(enumerate(batch_texts)), ensure_ascii=False)}
    """
    try:
        response = model.generate_content(prompt)
        text = response.text.strip()
        if "```" in text:
            text = text.split("```")[1]
            if text.startswith("json"):
                text = text[4:]
        parsed = json.loads(text.strip())
        return {
            batch_texts[item["index"]]: {
                "사업분야": item.get("사업분야", "확인필요"),
                "세부분류": item.get("세부분류", ""),
                "핵심키워드": item.get("핵심키워드", ""),
            }
            for item in parsed
            if item.get("index") is not None and 0 <= item["index"] < len(batch_texts)
        }
    except Exception:
        return {}


def populate_ai_cache_parallel(all_texts):
    uncached = list({t for t in all_texts if t and t not in ai_cache})
    if not uncached:
        return
    batches = [uncached[i:i + 200] for i in range(0, len(uncached), 200)]
    print(f"   -> AI 분류 {len(uncached)}건 ({len(batches)}회 분할) 처리 중...")
    for idx, batch in enumerate(batches):
        res = _classify_batch(batch)
        ai_cache.update(res)
        if idx < len(batches) - 1:
            time.sleep(4.5)


# ==========================================
# iOS 스타일 통합 웹 대시보드
# ==========================================
def bid_detail_url(number):
    # Use the same current KONEPS detail route as the existing award links.
    # A missing/invalid number or revision must never become a guessed link.
    match = re.fullmatch(r"(R[0-9]{2}BK[0-9]{8})-([0-9]{3})", str(number or "").strip())
    if match:
        return f"https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo={match.group(1)}&bidPbancOrd={match.group(2)}"
    return ""


def resolve_direct_bid_link(row, *, number_fallback=True):
    for key in ("공고링크", "바로가기링크", "링크"):
        val = str(row.get(key, "") or "").strip()
        if val.startswith("http") and "g2b.go.kr/link" in val:
            return val
    if number_fallback:
        for key in ("공고번호", "공고/등록번호"):
            url = bid_detail_url(row.get(key, ""))
            if url:
                return url
    return ""


def display_progress(val):
    s = str(val or "").strip()
    return {"투찰예정": "입찰예정", "영업보호 걸림": "영업보호걸림"}.get(s, s)

def status_badge_html(val):
    s = display_progress(val)
    if not s:
        return ""
    cls_map = {"확인중":"progress-check","견적중":"progress-quote","영업보호걸림":"progress-lock","입찰예정":"progress-bid","보류":"progress-hold","포기":"progress-drop","입찰완료":"progress-done","결과대기중":"progress-wait"}
    return f'<span class="st-badge {cls_map.get(s, "st-default")}">{html.escape(s)}</span>'


def dday_badge_html(val, as_of=None):
    d = parse_date_safe(val)
    if d is None:
        return ""
    diff = (d - (as_of or today_date)).days
    if diff < 0:
        return '<span class="dday d-end">마감</span>'
    if diff == 0:
        return '<span class="dday d-urgent">D-Day</span>'
    if diff <= 3:
        return f'<span class="dday d-soon">D-{diff}</span>'
    return f'<span class="dday d-normal">D-{diff}</span>'


def build_org_history_map(df_awards):
    org_map = {}
    if df_awards is None or df_awards.empty or "수요기관" not in df_awards.columns:
        return org_map
    df = df_awards.copy()
    df["_rate"] = df["투찰률(%)"].apply(parse_num_safe) if "투찰률(%)" in df.columns else 0.0
    df["_amt"] = df["낙찰금액"].apply(parse_num_safe) if "낙찰금액" in df.columns else 0.0
    if "개찰일시" in df.columns:
        df["_dt"] = df["개찰일시"].apply(parse_date_safe)
        df = df[df["_dt"].apply(lambda d: d is None or award_cutoff_date <= d <= today_date)].copy()

    for org, grp in df.groupby("수요기관"):
        org_s = str(org or "").strip()
        if not org_s:
            continue
        rates = grp["_rate"][grp["_rate"] > 0]
        avg_rate = round(float(rates.mean()), 2) if len(rates) > 0 else 0.0
        min_dt = str(grp["개찰일시"].dropna().min())[:10] if "개찰일시" in grp.columns and not grp["개찰일시"].dropna().empty else "알수없음"
        max_dt = str(grp["개찰일시"].dropna().max())[:10] if "개찰일시" in grp.columns and not grp["개찰일시"].dropna().empty else "알수없음"

        details = []
        grp_sorted = sorted_notice_frame(grp, "개찰일시") if "개찰일시" in grp.columns else grp
        for _, r in grp_sorted.iterrows():
            co_name = str(r.get("1순위낙찰업체", "") or "").strip() or "알수없음"
            title = str(r.get("공고명", "") or "").strip() or "알수없음"
            amt_v = parse_num_safe(r.get("낙찰금액", 0))
            amt_txt = format_amt_kr(amt_v) if amt_v > 0 else "알수없음"
            rate_v = parse_num_safe(r.get("투찰률(%)", 0))
            rate_txt = f"{rate_v:.2f}%" if rate_v > 0 else "알수없음"
            open_d = str(r.get("개찰일시", "") or "")[:10] or "알수없음"
            details.append({
                "company": co_name,
                "title": title,
                "amt": amt_txt,
                "rate": rate_txt,
                "date": open_d,
            })
        org_map[org_s] = {
            "count": int(len(grp)),
            "avg_rate": avg_rate,
            "period": f"{award_cutoff_date.strftime('%Y-%m-%d')} ~ {today_date.strftime('%Y-%m-%d')} (데이터 {min_dt} ~ {max_dt})" if min_dt != "알수없음" else f"{award_cutoff_date.strftime('%Y-%m-%d')} ~ {today_date.strftime('%Y-%m-%d')}",
            "details": details,
        }
    return org_map


def build_awards_stats_html(df_awards):
    if df_awards is None or df_awards.empty:
        return '<div class="info-card"><h2>낙찰 통계</h2><p>집계할 낙찰결과 데이터가 아직 없습니다.</p></div>'
    df = df_awards.copy()
    df["_rate"] = df["투찰률(%)"].apply(parse_num_safe) if "투찰률(%)" in df.columns else 0.0
    df["_cnt"] = df["참가업체수"].apply(parse_num_safe) if "참가업체수" in df.columns else 0.0
    df["_amt"] = df["낙찰금액"].apply(parse_num_safe) if "낙찰금액" in df.columns else 0.0

    top_rows_html = ""
    company_options = ""
    if "1순위낙찰업체" in df.columns:
        valid_co = df[df["1순위낙찰업체"].astype(str).str.strip() != ""]
        if not valid_co.empty:
            company_options = "".join(f'<option value="{html.escape(str(name), quote=True)}"></option>' for name in sorted(valid_co["1순위낙찰업체"].astype(str).unique()))
            grp = valid_co.groupby("1순위낙찰업체").agg(
                건수=("공고번호", "count"),
                총낙찰금액=("_amt", "sum"),
                평균투찰률=("_rate", "mean"),
            ).sort_values(["건수", "총낙찰금액"], ascending=False).head(10).reset_index()
            for idx, r in grp.iterrows():
                rate_str = f"{r['평균투찰률']:.2f}%" if r['평균투찰률'] > 0 else "알수없음"
                top_rows_html += f'<tr><td class="ctr" data-label="순위">{idx+1}</td><td data-label="업체명"><span class="company-val">{html.escape(str(r["1순위낙찰업체"]))}</span><button type="button" class="org-btn" data-company="{html.escape(str(r["1순위낙찰업체"]), quote=True)}" onclick="showCompanyHist(this.dataset.company)">이력</button></td><td class="ctr" data-label="건수">{int(r["건수"])}건</td><td class="num" data-label="총 낙찰금액">{int(r["총낙찰금액"]):,}</td><td class="ctr" data-label="평균 투찰률">{rate_str}</td></tr>'

    cat_rows_html = ""
    if "사업분야" in df.columns:
        grp_c = df.groupby("사업분야").agg(
            건수=("공고번호", "count"),
            평균투찰률=("_rate", lambda s: s[s > 0].mean() if (s > 0).any() else 0),
            평균참가업체=("_cnt", lambda s: s[s > 0].mean() if (s > 0).any() else 0),
        ).sort_values("건수", ascending=False).reset_index()
        for _, r in grp_c.iterrows():
            rate_str = f"{r['평균투찰률']:.2f}%" if r['평균투찰률'] > 0 else "알수없음"
            cnt_str = f"{r['평균참가업체']:.1f}개사" if r['평균참가업체'] > 0 else "알수없음"
            cat_rows_html += f'<tr><td class="ctr" data-label="사업분야">{html.escape(str(r["사업분야"]))}</td><td class="ctr" data-label="건수">{int(r["건수"])}건</td><td class="ctr" data-label="평균 투찰률">{rate_str}</td><td class="ctr" data-label="평균 참가업체">{cnt_str}</td></tr>'

    return f'''
    <div class="stat-grid">
      <div class="stat-panel">
        <h3>1순위 낙찰업체 TOP 10 (최대 {AWARD_KEEP_DAYS}일 누적)</h3>
        <div class="widget-head"><input id="companySearch" type="search" list="companyOptions" placeholder="업체명 검색" aria-label="업체명 검색"><datalist id="companyOptions">{company_options}</datalist><button type="button" class="org-btn" onclick="showCompanyHist(document.getElementById(\'companySearch\').value)">이력 조회</button></div>
        <div class="table-wrap" style="max-height:none;">
          <table class="card-table">
            <thead><tr><th>순위</th><th>업체명</th><th>낙찰건수</th><th>총 낙찰금액</th><th>평균 투찰률</th></tr></thead>
            <tbody>{top_rows_html or '<tr><td colspan="5" class="empty">데이터가 없습니다.</td></tr>'}</tbody>
          </table>
        </div>
      </div>
      <div class="stat-panel">
        <h3>사업분야별 평균 투찰률 / 참가업체수</h3>
        <div class="table-wrap" style="max-height:none;">
          <table class="card-table">
            <thead><tr><th>사업분야</th><th>건수</th><th>평균 투찰률</th><th>평균 참가업체</th></tr></thead>
            <tbody>{cat_rows_html or '<tr><td colspan="4" class="empty">데이터가 없습니다.</td></tr>'}</tbody>
          </table>
        </div>
      </div>
    </div>'''


def format_koica_scope(value):
    # Keep the source's paragraphs and indentation. Restore flattened list separators.
    text = str(value).strip()
    text = re.sub(r"(?<=\S)[ \t]+(?=[ㅇ○●▪■▲◆]|[-•][ \t])", "\n", text)
    if re.search(r"(?:^|\s)1[.)][ \t]", text):
        text = re.sub(r"(?<=\S)[ \t]+(?=\d{1,2}[.)][ \t])", "\n", text)
    return text


def koica_star(row):
    # Duplicate titles can describe different contracts. Ignore row order, dates and budget.
    def norm(column):
        return " ".join(str(clean_val(row.get(column, ""))).split())
    plan = ["2027", norm("수원국"), norm("입찰구분"), norm("발주명") or norm("사업명")]
    if not plan[-1]:
        return ""
    identity = json.dumps([*plan, norm("입찰범위")], ensure_ascii=False)
    key = hashlib.sha256(identity.encode()).hexdigest()
    meta = html.escape(json.dumps(plan, ensure_ascii=False), quote=True)
    return (f'<button type="button" class="home-star" disabled data-star="K:{key}" '
            f'data-plan="{meta}" aria-label="관심사업 연결 확인 중">☆</button>')


def format_koica_month(value):
    text = str(clean_val(value))
    digits = re.sub(r"[^0-9]", "", text)
    if len(digits) == 6 and 1 <= int(digits[4:]) <= 12:
        return f"{digits[:4]}년 {int(digits[4:])}월"
    return text


def update_notice_changes(state, raw_bids, relevant_rows, favorites, now):
    # Keep the last observed revision; never infer cancellation from disappearance.
    snapshots = state.setdefault("notice_snapshots", {})
    events = state.setdefault("notice_changes", {})
    relevant = {str(x.get("공고번호", "")).rsplit("-", 1)[0] for x in relevant_rows}
    relevant.update(str(x.get("공고/등록번호", "")).rsplit("-", 1)[0] for x in favorites)
    relevant.update(snapshots)
    fields = {"마감일시": "bidClseDt", "공고명": "bidNtceNm", "추정가격": "presmptPrce", "공고종류": "ntceKindNm"}
    def order(b):
        v = str(b.get("bidNtceOrd", ""))
        return int(v) if v.isdigit() else -1
    for b in sorted(raw_bids, key=order):
        no = str(b.get("bidNtceNo", "")).strip()
        if not no or no not in relevant:
            continue
        rev = order(b)
        if rev < 0:
            continue
        current = {k: str(b.get(v) or "").strip() for k, v in fields.items()}
        old = snapshots.get(no)
        if old and rev < old["rev"]:
            continue
        kind = current["공고종류"] + " " + str(b.get("rgstTyNm") or "")
        typ = next((t for t, words in (("취소", ("취소",)), ("재공고", ("재공고",)), ("정정", ("정정", "변경"))) if any(w in kind for w in words)), "")
        diffs = [[k, old["fields"].get(k, ""), v] for k, v in current.items() if old and v and old["fields"].get(k) and old["fields"][k] != v]
        if not typ and str(b.get("reNtceYn") or "").strip().upper() == "Y":
            typ = "재공고"
        if not typ and old and diffs:
            typ = "정정"
        if typ:
            key = no + "-" + str(rev) + "-" + typ + "-" + json.dumps(current, ensure_ascii=False, sort_keys=True)
            reason = str(b.get("chgNtceRsn") or "").strip()
            previous_no = str(b.get("befBidBbancNo") or "").strip()
            published = str(b.get("bidNtceDt") or b.get("rgstDt") or "").strip()
            if typ in ("정정", "취소"):
                published = str(b.get("chgDt") or published).strip()
            if not old or rev > old["rev"] or diffs or key in events:
                event = events.setdefault(key, {"type": typ, "title": current["공고명"], "no": no, "revision": rev, "org": str(b.get("ntceInsttNm") or b.get("dminsttNm") or ""), "date": now.isoformat(timespec="seconds"), "diffs": diffs, "url": str(b.get("bidNtceUrl") or "")})
                for field, value in (("published", published), ("reason", reason), ("previous_no", previous_no), ("budget", str(b.get("presmptPrce") or b.get("asignBdgtAmt") or "").strip())):
                    if value:
                        event[field] = value
                if diffs:
                    event["diffs"] = diffs
        snapshots[no] = {"rev": rev, "fields": current, "seen": now.date().isoformat()}
    cutoff = (now.date() - datetime.timedelta(days=365)).isoformat()
    state["notice_snapshots"] = {k:v for k,v in snapshots.items() if v.get("seen", "") >= cutoff}
    state["notice_changes"] = {k:v for k,v in events.items() if v.get("date", "")[:10] >= cutoff}


def long_watch_marker(row, state):
    key = watch_key(row)
    if not key:
        return ""
    track = state.get("long_watch", {}).get(key, {})
    records = current_stages(track)
    bids = [r for r in records if r["stage"]=="본규격"]
    pres = [r for r in records if r["stage"]=="사전규격"]
    stage = "본규격" if bids else "사전규격" if pres else row.get("원본시트","")[3:]
    current = bids or pres
    # Keep tracking and its diagnostic details, but only show verified publication badges.
    if not current:
        return ""
    label = stage+" 게시 →"
    fields = [["원본 공고/등록번호",key[2:]],["발주기관",row.get("발주/수요기관","")],
              ["발주예정월",track.get("order_month") or (row.get("마감/발주시기","") if key.startswith("1:") else "")],
              ["최근 정상 조회",track.get("checked_at","").replace("T"," ")[:16] or "아직 없음"],
              ["최근 조회 상태","조회 실패 · 기존 확인 이력 유지" if track.get("error") else "공식 연계정보 확인" if records else "후속 정보 미조회 (미게시로 단정하지 않음)" if track.get("checked_at") else "다음 정기 수집 시 조회"]]
    links = []
    files = []
    for record in records:
        fields.append([record["stage"],record["number"]+" · "+record.get("title","")])
        if record.get("published"):
            fields.append(["게시일시",record["published"]])
        if record.get("deadline"):
            fields.append(["마감일시",record["deadline"]])
        if record.get("budget"):
            fields.append(["확인 금액",record["budget"]])
        url = bid_detail_url(record["number"]) if record["stage"]=="본규격" else ""
        if url:
            links.append([record["number"]+" 원본 공고",url])
        for file in record.get("files",[]):
            if file not in files:
                files.append(file)
    if pres and not bids:
        links.append(["나라장터에서 사전규격번호 검색","https://www.g2b.go.kr/"])
    detail = {"title":row.get("사업명",""),"stage":stage,"fields":fields,"files":files,"links":links}
    payload = html.escape(json.dumps(detail,ensure_ascii=False,default=str),quote=True)
    return f'<button type="button" class="stage-next long-watch stage-{2 if bids else 1 if pres else 0}" data-detail="{payload}" onclick="showHomeDetail(this)" title="공식 계약과정 연계 및 장기 추적 이력">{html.escape(label)}</button>'


def long_watch_alert_html(e, active):
    esc = lambda x: html.escape(str(x),quote=True)
    number = e["number"]
    bid = e["stage"]=="본규격"
    no,rev = number.rsplit("-",1) if bid else (number,"-")
    url = bid_detail_url(number) if bid else ""
    fields = [["변경 사유","관심사업의 공식 후속 공고 확인"],["원본 공고/등록번호",e["watch_id"][2:]],
              ["원본 사업명",e.get("source_title","")],["후속 공고/등록번호",number],
              ["공고일시",e.get("published","") or "미확인"],["마감일시",e.get("deadline","")]]
    detail = {"title":e.get("title",""),"stage":e["stage"],"fields":fields,
              "files":e.get("files",[]),"links":[[number+" 원본 공고",url]] if url else []}
    payload = esc(json.dumps(detail,ensure_ascii=False))
    title = esc(e.get("title",""))
    if url:
        title = f'<a class="bid-link" href="{esc(url)}" target="_blank" rel="noopener">{title}<span class="ext-ico" aria-hidden="true">↗</span></a>'
    budget = e.get("budget","")
    try:
        budget = f"{int(float(str(budget).replace(',',''))):,}" if float(str(budget).replace(',',''))>0 else "-"
    except (ValueError,OverflowError):
        budget = "-"
    values = ['<span class="notice-kind-badge">'+esc(e["type"])+'</span>',esc(no),esc(rev),title,
        '<span class="org-val">'+esc(e.get("org",""))+'</span>',esc(budget),
        esc(e.get("published","") or "미확인"),esc(e["date"][:16].replace("T"," ")),
        '<div class="notice-change-preview" data-change-detail="'+payload+'">관심사업 공식 연계 · '+esc(e["watch_id"][2:])+'</div><button type="button" class="org-btn notice-change-detail" data-detail="'+payload+'" onclick="showHomeDetail(this)">전체보기</button>']
    labels = ["변경유형","공고번호","차수","사업명","발주기관","사업예산","공고일시","확인일시","변경내용"]
    cells = "".join('<td data-label="'+label+'" class="'+("card-title" if label=="사업명" else "")+'">'+v+'</td>' for label,v in zip(labels,values))
    # Long-watch alerts are not hideable by the normal bid-revision hide endpoint.
    return '<tr class="notice-event" data-watch-id="'+esc(e["watch_id"])+'" data-kind="'+esc(e["type"])+'" data-fav="'+("1" if e["watch_id"] in active else "0")+'" data-period-date="'+esc(e["date"][:10])+'">'+cells+'</tr>'


def notice_changes_html(state, favorites, bids=None, awards=None, exclude_keywords=None):
    esc = lambda x: html.escape(str(x), quote=True)
    favs = {str(r.get("공고/등록번호", "")).rsplit("-", 1)[0] for r in favorites}
    events = sorted((e for e in state.get("notice_changes", {}).values() if (datetime.datetime.now(KST).date()-datetime.timedelta(days=4)).isoformat() <= str(e.get("published") or "")[:10] <= datetime.datetime.now(KST).date().isoformat()), key=lambda x: date_sort_key(x.get("published")), reverse=True)
    active_watches = {watch_key(r) for r in favorites if watch_key(r)}
    for key in active_watches:
        favs.update(r["number"].rsplit("-",1)[0] for r in current_stages(state.get("long_watch",{}).get(key,{})) if r["stage"]=="본규격")
    events = sorted(events + recent_watch_events(state,datetime.datetime.now(KST)),key=lambda e:date_sort_key(e["date"] if e.get("watch_id") else e.get("published")),reverse=True)
    def index_rows(frame):
        result = {}
        if frame is not None:
            for row in frame.fillna("").to_dict("records"):
                number = str(row.get("공고번호", "")).strip()
                if "-" in number:
                    base, rev = number.rsplit("-", 1)
                    if rev.isdigit():
                        result.setdefault(base, []).append((int(rev), row))
        return result
    bid_index, award_index = index_rows(bids), index_rows(awards)
    cards = []
    for e in events:
        if e.get("watch_id"):
            cards.append(long_watch_alert_html(e,active_watches))
            continue
        if any(str(k).upper() in str(e.get("title", "")).upper() for k in (exclude_keywords or []) if str(k).strip()):
            continue
        typ = esc(e["type"])
        details = "".join("<div>" + esc(k) + ": " + esc(a) + " → " + esc(b) + "</div>" for k,a,b in e["diffs"])
        url = e.get("url", "")
        title = esc(e["title"])
        rid = "change-" + hashlib.sha256((str(e["no"]) + "-" + str(e["revision"])).encode()).hexdigest()[:20]
        title_html = '<a class="bid-link read-target" data-rid="' + rid + '" href="' + esc(url) + '" target="_blank" rel="noopener" onclick="markRead(this)">' + title + '<span class="ext-ico" aria-hidden="true">↗</span></a>' if url.startswith("https://") else '<span class="read-target" data-rid="' + rid + '">' + title + '</span>'
        stamp = e.get("published", "")
        expiry = new_expiry(parse_datetime_safe(stamp)) if is_in_new_slot(stamp, datetime.datetime.now(KST)) else None
        if expiry:
            title_html = f'<span class="new-badge" data-new-until="{int(expiry.timestamp()*1000)}">NEW</span>' + title_html
        no = str(e["no"])
        revision = int(e["revision"])
        fields = [["변경유형", e["type"]], ["현재 공고번호", no + "-" + str(revision)], ["공고일시", stamp or "미확인"], ["재공고·변경 사유", e.get("reason") or "공식 사유 미확인"]]
        previous = str(e.get("previous_no") or "").strip()
        if previous:
            fields.append(["API 제공 이전 공고번호", previous])
        candidates = [(rev, row) for rev, row in bid_index.get(no, []) if rev < revision]
        if previous and previous != no:
            base, _, suffix = previous.partition("-")
            candidates.extend((rev, row) for rev, row in bid_index.get(base, []) if not suffix or (suffix.isdigit() and rev == int(suffix)))
        seen = set()
        for rev, row in sorted(candidates, key=lambda pair: pair[0], reverse=True):
            number = str(row.get("공고번호", ""))
            if number in seen:
                continue
            seen.add(number)
            fields.append(["이전 공고", number + " · " + str(row.get("공고명", ""))])
            for label in ("공고일시", "마감일시", "추정가격"):
                if row.get(label) not in ("", None):
                    fields.append(["이전 " + label, str(row[label])])
        current_rows = [row for rev, row in bid_index.get(no, []) if rev == revision]
        if current_rows and current_rows[0].get("추정가격") not in ("", None):
            fields.append(["현재 추정가격", str(current_rows[0]["추정가격"])])
        prior_awards = [(rev, row) for rev, row in award_index.get(no, []) if rev < revision]
        if previous and previous != no:
            base, _, suffix = previous.partition("-")
            prior_awards.extend((rev, row) for rev, row in award_index.get(base, []) if not suffix or (suffix.isdigit() and rev == int(suffix)))
        for rev, row in prior_awards:
            fields.append(["이전 개찰 기록", str(row.get("공고번호", ""))])
            for label in ("개찰일시", "1순위낙찰업체", "낙찰금액", "참가업체수", "투찰률(%)"):
                if row.get(label) not in ("", None):
                    fields.append([label, str(row[label])])
        if not prior_awards:
            fields.append(["이전 입찰결과", "확인된 개찰·낙찰 기록 없음 (유찰 여부 미확인)"])
        for k, old, new in e.get("diffs", []):
            fields.append([k + " 변경", str(old) + " → " + str(new)])
        if not candidates and not previous:
            fields.append(["이전 공고", "공고번호로 연결된 이전 공고 없음"])
        payload = esc(json.dumps({"title": e["title"], "stage": e["type"], "fields": fields, "files": []}, ensure_ascii=False))
        title_html += '<button type="button" class="org-btn notice-history-btn" data-detail="' + payload + '" onclick="showHomeDetail(this)" title="입찰이력 조회">입찰이력</button>'
        budget = e.get("budget") or (current_rows[0].get("추정가격") if current_rows else "")
        if not budget:
            snapshot = state.get("notice_snapshots", {}).get(no, {})
            if snapshot.get("rev") == revision:
                budget = snapshot.get("fields", {}).get("추정가격", "")
        budget_text = str(budget or "").replace(",", "").strip()
        try:
            budget_display = f"{int(float(budget_text)):,}" if float(budget_text) > 0 else "-"
        except (ValueError, OverflowError):
            budget_display = "-"
        vals = ['<span class="notice-kind-badge">' + typ + '</span>', esc(e["no"]), esc(e["revision"]), title_html, '<span class="org-val">' + esc(e["org"]) + '</span>', esc(budget_display), esc(stamp or "미확인"), esc(e["date"][:16].replace("T"," ")), ("<div>" + esc(e["reason"]) + "</div>" if e.get("reason") else "<div>공식 사유 미제공</div>") + details]
        change_fields = [["변경 사유", e.get("reason") or "공식 사유 미제공"]] + [[str(k), str(a) + " → " + str(b)] for k, a, b in e.get("diffs", [])]
        change_payload = esc(json.dumps({"title": e["title"], "stage": e["type"], "fields": change_fields, "files": []}, ensure_ascii=False))
        vals[-1] = '<div class="notice-change-preview" data-change-detail="' + change_payload + '">' + vals[-1] + '</div><button type="button" class="org-btn notice-change-detail" data-detail="' + change_payload + '" onclick="showHomeDetail(this)">전체보기</button>'
        labels = ["변경유형","공고번호","차수","사업명","발주기관","사업예산","공고일시","확인일시","변경내용"]
        cells = "".join('<td data-label="' + label + '" class="' + ("card-title" if label == "사업명" else "") + '">' + val + '</td>' for label,val in zip(labels,vals))
        cards.append('<tr class="notice-event" data-web-note-id="' + esc("C:" + no + "-" + str(revision)) + '" data-kind="' + typ + '" data-fav="' + ("1" if e["no"] in favs else "0") + '" data-period-date="' + esc(stamp[:10]) + '">' + cells + '</tr>')
    ready = bool(state.get("notice_last_complete") or any(e.get("watch_id") for e in events))
    status = "" if ready else "첫 정상 수집 대기 중"
    if state.get("notice_scan_complete") is False:
        status = "최근 입찰공고 수집 실패, 기존 이력 유지"
    counts = "".join('<button type="button" class="notice-stat" data-filter="' + k + '" onclick="document.getElementById(\'noticeKind\').value=this.dataset.filter;filterNoticeChanges()"><span>' + label + '</span><strong>' + (str(sum(not k or e["type"] == k for e in events)) if ready else "—") + '</strong></button>' for k,label in (("", "전체"), ("정정", "정정"), ("취소", "취소"), ("재공고", "재공고")))
    return '<div class="notice-layout"><div class="notice-stats">' + counts + '</div><div class="toolbar notice-searchbar"><div class="filters notice-filters"><span class="period-controls"><select id="noticePeriod" aria-label="조회 기간" onchange="filterNoticeChanges()"><option value="5" selected>최근 5일</option><option value="">전체 기간</option><option value="7">1주</option><option value="1m">1개월</option><option value="3m">3개월</option><option value="6m">6개월</option><option value="12m">1년</option><option value="custom">직접 설정</option></select><input type="date" id="noticePeriodFrom" aria-label="시작일" hidden onchange="filterNoticeChanges()"><input type="date" id="noticePeriodTo" aria-label="종료일" hidden onchange="filterNoticeChanges()"></span><select id="noticeKind" onchange="filterNoticeChanges()"><option value="">전체 유형</option><option>정정</option><option>취소</option><option>재공고</option><option>사전규격 게시</option><option>본규격 게시</option></select><label><input id="noticeFav" type="checkbox" onchange="filterNoticeChanges()"> 발굴대상 사업만</label><div class="unified-search-row"><input type="search" id="noticeSearch" placeholder="사업명·발주기관 검색..." oninput="filterNoticeChanges()"><button type="button" class="period-search" onclick="filterNoticeChanges()">검색</button></div><span id="noticeCount"></span></div>' + ('<div class="notice-check-status muted">' + status + '</div>' if status else '') + '</div>' + '<div class="table-wrap"><table class="card-table"><thead><tr>' + "".join('<th>' + x + '</th>' for x in ["변경유형","공고번호","차수","사업명","발주기관","사업예산","공고일시","확인일시","변경내용"]) + '</tr></thead><tbody>' + "".join(cards) + '</tbody></table></div><div id="noticeEmpty" class="notice-empty">' + ("확인된 변경공고가 없습니다." if ready else "정상 수집 완료 후 변경공고가 표시됩니다.") + '</div></div>'


def generate_html_dashboard(tabs_dict, updated_at, sheet_url="", watch_keywords=None, exclude_keywords=None, df_koica=None, koica_links=None, df_ext=None, ext_links=None, cell_links=None, dashboard_state=None, koica_state=None):
    today = datetime.datetime.now(KST)
    today_date = today.date()
    live = bool(STAR_API)
    dashboard_state = dashboard_state if dashboard_state is not None else read_json(STATE)
    koica_state = koica_state if koica_state is not None else read_json(KOICA_STATE)
    koica_match_map = merge_koica_matches(df_koica.fillna("").to_dict("records"), koica_sheet_candidates(tabs_dict), dashboard_state.get("koica_matches", {})) if df_koica is not None and not df_koica.empty else {}
    change_events = [e for e in dashboard_state.get("notice_changes", {}).values() if (today.date() - datetime.timedelta(days=4)).isoformat() <= str(e.get("published") or "")[:10] <= today.date().isoformat()]
    change_events = [e for e in change_events if is_in_new_slot(e.get("published", ""), today)]
    watch_new = [e for e in recent_watch_events(dashboard_state,today) if is_in_new_slot(e["date"],today)]
    change_total = len(change_events)+len(watch_new) if dashboard_state.get("notice_last_complete") or watch_new else "—"
    change_counts = " · ".join(k + " " + str(sum(e.get("type") == k for e in change_events)) for k in ("정정", "취소", "재공고")) if dashboard_state.get("notice_last_complete") else "정상 수집 대기 중"
    if watch_new:
        change_counts += " · 관심사업 " + str(len(watch_new))
    changes_html = notice_changes_html(dashboard_state, tabs_dict.get("5. 발굴대상 사업", pd.DataFrame()).to_dict("records"), tabs_dict.get("3. 본규격"), tabs_dict.get("6. 낙찰결과"), exclude_keywords)
    market_json = json.dumps(market_payload(dashboard_state, today), ensure_ascii=False).replace("<", "\\u003c")
    bucket_json = json.dumps(BUCKETS, ensure_ascii=False)
    refresh = status_payload(dashboard_state, today, koica_state)
    refresh_json = json.dumps(refresh, ensure_ascii=False).replace("<", "\\u003c")
    g2b_label = html.escape(iso_label(dashboard_state.get("last_complete")))
    koica_label = html.escape(iso_label(koica_state.get("last_complete")))
    g2b_short = g2b_label[-5:] if re.search(r"\d{2}:\d{2}$", g2b_label) else "—"
    koica_short = koica_label[-5:] if re.search(r"\d{2}:\d{2}$", koica_label) else "—"
    cell_links = cell_links or {}
    # Restore the five-calendar-day display at the source, including home counts.
    cutoff = today_date - datetime.timedelta(days=4)
    # Preserve full award history independently of the five-day list.
    df_aw_history = tabs_dict.get("6. 낙찰결과", pd.DataFrame()).copy()
    def recent_display(name, df):
        field = NOTICE_DATE_FIELDS.get(name, "")
        if name == "5. 발굴대상 사업" or field not in df.columns:
            return df
        return df[df[field].map(lambda value: (lambda stamp: stamp is not None and cutoff <= stamp.date() <= today_date)(parse_datetime_safe(value)))].copy()
    # Home/trend remain strictly five calendar days. The pre-spec table also
    # retains older, already collected notices whose comment deadline is open.
    full_pre_display = tabs_dict.get("2. 사전규격", pd.DataFrame())
    tabs_dict = {name: sorted_notice_frame(recent_display(name, df), NOTICE_DATE_FIELDS.get(name, "")) for name, df in tabs_dict.items()}
    list_tabs = dict(tabs_dict)
    if not full_pre_display.empty and "규격공개일시" in full_pre_display.columns:
        pre_keep = full_pre_display.apply(lambda row: (
            (lambda stamp: stamp is not None and cutoff <= stamp.date() <= today_date)(parse_datetime_safe(row.get("규격공개일시", "")))
            or prespec_open_until(row, today) is not None), axis=1)
        list_tabs["2. 사전규격"] = sorted_notice_frame(full_pre_display[pre_keep], "규격공개일시")
    source_names = ("1. 발주계획", "2. 사전규격", "3. 본규격")
    stage_rows = [(name, {k: clean_val(v) for k,v in r.to_dict().items()}) for name in source_names for _,r in list_tabs.get(name,pd.DataFrame()).iterrows()]
    successors = stage_successors(stage_rows, extract_key_from_row)

    def stage_marker(name, row):
        # Favorites use the same successor and jump button as the source sheet.
        original = row.get("원본시트", "") if name == "5. 발굴대상 사업" else ({"발주계획":source_names[0],"사전규격":source_names[1],"본규격":source_names[2]}.get(row.get("현재단계", ""), "") if name == "4. 키워드 매칭 공고" else name)
        target = successors.get((original, extract_key_from_row(row)))
        if not target:
            return ""
        target_name, target_key = target
        idx = source_names.index(target_name)
        label = target_name.split(". ", 1)[1] + " 게시"
        return f'<button type="button" class="stage-next stage-{idx}" data-tab="{idx}" data-key="{html.escape(target_key, quote=True)}" onclick="jumpToStage(this)">{label} →</button>'
    def get_row_amount(row):
        for k in ("추정가격", "배정예산액", "예산금액", "예산/추정가격", "기초/추정금액"):
            if k in row and str(row[k]).strip() != "":
                return int(parse_num_safe(row[k]))
        return 0

    def is_row_new(row):
        for k in ("공고일시", "규격공개일시", "진행일자", "등록일시", "개찰일시"):
            if k in row and str(row[k]).strip():
                if is_in_new_slot(row[k], today):
                    return True
        return False

    df_aw_tmp = df_aw_history
    org_history_map = build_org_history_map(df_aw_tmp)
    company_history_map = {}
    for org, info in org_history_map.items():
        for detail in info["details"]:
            company = detail["company"]
            if company != "알수없음":
                company_history_map.setdefault(company, []).append(dict(detail, org=org))
    company_hist_json = json.dumps(company_history_map, ensure_ascii=False).replace("<", "\\u003c")

    def fmt_cell(tab_name, row, col, val):
        v = clean_val(val)
        if col == "발굴 등록":
            return star_html(tab_name, row)
        if col == "발굴 진행상태":
            return status_badge_html(v)
        if col in ("전환여부", "예산변화"):
            s = str(v or "").strip()
            if not s:
                return ""
            badge_cls = "st-bid" if "증가" in s or "전환" in s else ("st-lock" if "감소" in s else "st-hold")
            return f'<span class="st-badge {badge_cls}">{html.escape(s)}</span>'
        if col == "현재단계":
            stage_cls = {"본규격": "st-quote", "사전규격": "st-check", "발주계획": "st-hold"}.get(str(v).strip(), "st-default")
            return f'<span class="st-badge {stage_cls}">{html.escape(str(v))}</span>'
        if col == "1순위낙찰업체":
            company = str(v).strip()
            label = f'<span class="company-val" title="{html.escape(company, quote=True)}">{html.escape(company)}</span>'
            if company in company_history_map:
                label += f'<button type="button" class="org-btn" data-company="{html.escape(company, quote=True)}" onclick="showCompanyHist(this.dataset.company)">이력</button>'
            return label
        if col in ("발주/수요기관", "발주기관", "수요기관", "수요발주기관"):
            org_s = str(v).strip()
            if org_s in org_history_map:
                return (
                    f'<span class="org-val">{html.escape(org_s)}</span>'
                    f'<button type="button" class="org-btn" data-org="{html.escape(org_s, quote=True)}" onclick="showOrgHist(this)">이력</button>'
                )
            return f'<span class="org-val">{html.escape(org_s)}</span>'
        if col in ("마감일시", "의견등록마감일", "마감/발주시기"):
            base = f'<span class="date-val">{html.escape(str(v))}</span>'
            badge = dday_badge_html(v, today_date)
            return f'{base} {badge}' if badge else base
        if col == "공고번호" or (col == "공고/등록번호" and tab_name == "5. 발굴대상 사업" and row.get("원본시트") == "3. 본규격"):
            bid_no_s = str(v).strip()
            ord_match = re.search(r"-(\d{2})$", bid_no_s)
            if ord_match and int(ord_match.group(1)) > 0:
                return f'{html.escape(bid_no_s)} <span class="amend-badge">정정 {ord_match.group(1)}</span>'
            return html.escape(bid_no_s)
        if col == "규격서첨부":
            urls = [str(row.get(k, "") or "").strip() for k in ("규격서링크1", "규격서링크2", "규격서링크3")]
            urls = [u for u in urls if u.lower().startswith(("https://", "http://"))]
            if not urls:
                return "-"
            links = [f'<a class="dl-btn" href="{html.escape(u)}" target="_blank" rel="noopener">규격서{i+1}</a>' for i, u in enumerate(urls)]
            return f'<div class="spec-links">{" ".join(links)}</div>'
        if col in ("사업명", "품명/사업명", "공고명") and str(v).strip():
            title_str = str(v)
            full_title_attr = f' title="{html.escape(title_str, quote=True)}"' if tab_name in ("1. 발주계획", "2. 사전규격", "3. 본규격", "5. 발굴대상 사업", "6. 낙찰결과") else ""
            row_id = html.escape(str(extract_key_from_row(row) or title_str), quote=True)
            expiry = next((new_expiry(parse_datetime_safe(row[k])) for k in ("공고일시", "규격공개일시", "진행일자", "등록일시", "개찰일시") if k in row and is_in_new_slot(row[k], today)), None)
            new_badge = f'<span class="new-badge" data-new-until="{int(expiry.timestamp()*1000)}">NEW</span>' if expiry else ""
            kw_html = stage_marker(tab_name, row)
            if tab_name in ("1. 발주계획", "2. 사전규격") or (tab_name == "5. 발굴대상 사업" and row.get("원본시트") in ("1. 발주계획", "2. 사전규격")):
                escaped_js = html.escape(title_str, quote=True)
                return f'{new_badge}<span class="read-target" data-rid="{row_id}"{full_title_attr}>{html.escape(title_str)}</span><button type="button" class="copy-btn" data-copy="{escaped_js}" onclick="copyText(this)">복사</button>{kw_html}'
            url = resolve_direct_bid_link(row, number_fallback=tab_name != "6. 낙찰결과")
            if tab_name == "6. 낙찰결과" and not url:
                source = source_index.get((source_names[2], extract_key_from_row(row)), {})
                url = resolve_direct_bid_link(source, number_fallback=False) or bid_detail_url(row.get("공고번호", ""))
            if tab_name == fav_name and stage_of(tab_name, row) == source_names[2]:
                source = source_index.get((source_names[2], extract_key_from_row(row)), row)
                # Prefer existing source/favorite detail URLs over generated ones.
                if not resolve_direct_bid_link(source, number_fallback=False) and resolve_direct_bid_link(row, number_fallback=False):
                    source = row
                if not resolve_direct_bid_link(source):
                    source = row
                url = resolve_direct_bid_link(source)
                if url:
                    kw_html += share_button_html(source)
            if url:
                return f'{new_badge}<a class="bid-link read-target" data-rid="{row_id}"{full_title_attr} href="{html.escape(url)}" target="_blank" rel="noopener" onclick="markRead(this)">{html.escape(title_str)}<span class="ext-ico" aria-hidden="true">↗</span></a>{kw_html}'
            return f'{new_badge}<span class="read-target" data-rid="{row_id}"{full_title_attr}>{html.escape(title_str)}</span>{kw_html}'
        if "링크" in col and isinstance(v, str) and v.startswith("http"):
            label = "공고" if "g2b.go.kr/link" in v else "규격서"
            return f'<a class="dl-btn" href="{html.escape(v)}" target="_blank" rel="noopener">{label}</a>'
        if any(k in col for k in MONEY_KEYS) and "변화" not in col and isinstance(v, (int, float)):
            return f"{int(v):,}"
        return html.escape(str(v))

    df_plan_tmp = tabs_dict.get("1. 발주계획", pd.DataFrame())
    df_pre_tmp = tabs_dict.get("2. 사전규격", pd.DataFrame())
    df_bid_tmp = tabs_dict.get("3. 본규격", pd.DataFrame())
    df_track_tmp = tabs_dict.get("4. 키워드 매칭 공고", pd.DataFrame())
    df_fav_tmp = tabs_dict.get("5. 발굴대상 사업", pd.DataFrame())
    # Show long-term tracking only for work already present in the saved
    # tracking state. Ordinary favorites must not grow an unrequested marker.
    tracked_keys = dashboard_state.get("long_watch", {})
    long_watch_markers_json = json.dumps({watch_key(r):long_watch_marker(r,dashboard_state)
        for r in df_fav_tmp.fillna("").to_dict("records")
        if watch_key(r) and watch_key(r) in tracked_keys},ensure_ascii=False).replace("<","\\u003c")


    source_names = ("1. 발주계획", "2. 사전규격", "3. 본규격")
    stage_names = {name: name.split(". ", 1)[1] for name in source_names}
    source_index = {(name, extract_key_from_row(r)): r.to_dict() for name in source_names for _, r in list_tabs.get(name, pd.DataFrame()).iterrows()}
    match_name = "4. 키워드 매칭 공고"
    fav_name = "5. 발굴대상 사업"
    home_sections = {}
    fav_keys_home = {extract_key_from_row(r) for _, r in df_fav_tmp.iterrows()}
    selected = {star_id(r.get("원본시트"), r) for _, r in df_fav_tmp.iterrows()} if live else set()
    def stage_of(name, row):
        return row.get("원본시트", "") if name == fav_name else ({v: k for k, v in stage_names.items()}.get(row.get("현재단계", ""), "") if name == match_name else name)

    def star_html(name, row):
        key = extract_key_from_row(row)
        original = stage_of(name, row)
        if live:
            uid = star_id(original, row)
            active = uid in selected if uid else name == fav_name
            cls = "home-star registered" if active else "home-star"
            return (f'<button type="button" class="{cls}" data-star="{html.escape(uid, quote=True)}" '
                    f'disabled aria-pressed="{str(active).lower()}" aria-label="발굴 등록">'
                    f'{"★" if active else "☆"}</button>')
        target = (name, key)
        if name == match_name and (original, key) in cell_links:
            target = (original, key)
        checked = is_checked_fav(row.get("발굴 등록", "")) or key in fav_keys_home
        state = "★" if checked else "☆"
        label = "발굴 등록 해제" if checked else "발굴 등록"
        cls = "home-star registered" if checked else "home-star"
        link = cell_links.get(target, "")
        if link:
            return f'<a class="{cls}" href="{html.escape(link, quote=True)}" target="_blank" rel="noopener" aria-label="{label}: 구글 시트에서 체크 변경" title="{label} · 구글 시트에서 체크 변경">{state}</a>'
        return f'<span class="{cls}" title="관리자 시트에서 변경">{state}</span>'

    def home_item(name, row):
        row = {k: clean_val(v) for k, v in dict(row).items()}
        original = stage_of(name, row)
        stage = stage_names.get(original, str(row.get("현재단계", "")))
        raw = source_index.get((original, extract_key_from_row(row)), {})
        merged = dict(row)
        merged.update({k: clean_val(v) for k, v in raw.items() if str(clean_val(v)).strip()})
        info = favorite_source_data(merged, original)
        dt = info["등록일시"]
        deadline = info["마감/발주시기"] if stage != "발주계획" else ""
        badge_cls = {"발주계획": "st-hold", "사전규격": "st-check", "본규격": "st-quote"}.get(stage, "st-default")
        title = html.escape(info["사업명"])
        url = resolve_direct_bid_link(merged) if stage == "본규격" else ""
        files = [u for u in (info["규격서링크1"], info["규격서링크2"], info["규격서링크3"]) if u]
        detail = {"stage": stage, "title": info["사업명"], "fields": [["공고/등록번호", info["공고/등록번호"]], ["발주기관", info["발주/수요기관"]], ["사업분야", info["사업분야"]], ["세부분류", info["세부분류"]], ["업무구분", info["업무구분"]], ["담당자", info["담당자"]], ["핵심키워드", info["핵심키워드"]], ["예산", f'{get_row_amount(merged):,}원' if str(info["예산/추정가격"]).strip() else ""], ["등록일시", dt], ["마감/발주시기", info["마감/발주시기"]]], "files": files}
        payload = html.escape(json.dumps(detail, ensure_ascii=False, default=str), quote=True)
        t = f'<a class="home-title-link" href="{html.escape(url, quote=True)}" target="_blank" rel="noopener">{title}</a>' if url else f'<button class="home-title-link" type="button" data-detail="{payload}" onclick="showHomeDetail(this)">{title}</button>'
        kw = str(row.get("매칭키워드", ""))
        kw_html = f'<span class="home-keyword">{html.escape(kw)}</span>' if kw else ""
        status = status_badge_html(row.get("발굴 진행상태", "")) if name == fav_name else ""
        amount = f'{get_row_amount(merged):,}원' if str(info["예산/추정가격"]).strip() else "금액 미확인"
        expiry = new_expiry(parse_datetime_safe(dt))
        eligibility = f' data-latest-until="{int(expiry.timestamp()*1000)}" data-latest-stage="{html.escape(stage, quote=True)}"' if expiry and name in source_names else ""
        stage_badge = f'<span class="st-badge {badge_cls}">{html.escape(stage)}</span>'
        next_stage = stage_marker(name, row)
        if name == fav_name:
            meta = status
            title_cell = f'<div class="home-fav-title">{t}{next_stage}</div>'
        else:
            meta = stage_badge + next_stage
            title_cell = f'<div>{t}</div>'
        foot = f'<strong>{amount}</strong><span>{html.escape(dt[:16])}</span>{kw_html}'
        return f'<div class="home-item home-action-item"{eligibility}>{star_html(name, row)}<div class="home-item-body"><div class="home-item-meta">{meta}</div>{title_cell}<div class="home-item-sub">{html.escape(info["발주/수요기관"])}</div><div class="home-item-foot">{foot}</div></div></div>'

    latest_records = [(name, row) for name,row in stage_rows if name != source_names[2] and is_row_new(row) and (name,extract_key_from_row(row)) not in successors]
    latest_records.sort(key=lambda x: date_sort_key(favorite_source_data(x[1], x[0])["등록일시"]), reverse=True)
    seen_latest = set()
    latest_records = [(n,r) for n,r in latest_records if not ((n,extract_key_from_row(r)) in seen_latest or seen_latest.add((n,extract_key_from_row(r))))]
    new_list_keys = {(name, extract_key_from_row(row)) for name, row in latest_records}
    new_plan_cnt = sum(name == source_names[0] for name,_ in latest_records)
    new_pre_cnt = sum(name == source_names[1] for name,_ in latest_records)
    match_records = [(match_name, r.to_dict()) for _, r in df_track_tmp.iterrows()]
    match_records.sort(key=lambda x: date_sort_key(x[1].get("등록일시", "")), reverse=True)
    fav_records_home = [(fav_name, r.to_dict()) for _, r in df_fav_tmp.iterrows()]
    def actual_deadline(pair):
        name, r = pair
        return parse_date_safe(r.get("마감/발주시기", "")) if stage_of(name, r) != "1. 발주계획" and r.get("발굴 진행상태") != "포기" else None
    due_records = [pair for pair in fav_records_home if actual_deadline(pair) and 0 <= (actual_deadline(pair) - today_date).days <= 7]
    due_records.sort(key=actual_deadline)
    fav_records_home.sort(key=lambda pair: (actual_deadline(pair) is None, actual_deadline(pair) or datetime.date.max))
    def summary_pages(items, empty):
        if not items:
            return f'<div class="muted home-empty">{html.escape(empty)}</div>'
        return '<div class="home-page-list">' + "".join(items) + '</div><div class="home-pagination" hidden><button type="button" data-home-page="-1" aria-label="이전 페이지">‹</button><span class="home-page-number" aria-live="polite"></span><button type="button" data-home-page="1" aria-label="다음 페이지">›</button></div>'
    def item_list(records, empty):
        return summary_pages([home_item(*pair) for pair in records], empty)
    latest_html = '<div id="latestEligibleList">' + item_list(latest_records, "현재 NEW 대상 발주계획·사전규격이 없습니다.") + '</div>'
    track_today_html = item_list(match_records, "키워드에 매칭된 공고가 없습니다.")
    fav_home_html = item_list(fav_records_home, "등록된 발굴대상 사업이 없습니다.")

    p_cnt, s_cnt, b_cnt = {}, {}, {}
    for df_tmp, col_name, target in (
        (df_plan_tmp, "진행일자", p_cnt),
        (df_pre_tmp, "규격공개일시", s_cnt),
        (df_bid_tmp, "공고일시", b_cnt),
    ):
        if not df_tmp.empty and col_name in df_tmp.columns:
            for v in df_tmp[col_name]:
                d = parse_date_safe(v)
                if d:
                    target[d] = target.get(d, 0) + 1

    max_day_total = max(
        [p_cnt.get(today_date - datetime.timedelta(days=i), 0) + s_cnt.get(today_date - datetime.timedelta(days=i), 0) + b_cnt.get(today_date - datetime.timedelta(days=i), 0) for i in range(5)],
        default=1,
    ) or 1
    trend_html = '<div class="legend-row"><span><i class="lg-dot lg-plan"></i>발주계획</span><span><i class="lg-dot lg-pre"></i>사전규격</span><span><i class="lg-dot lg-bid"></i>본규격</span></div>'
    for i in range(4, -1, -1):
        d = today_date - datetime.timedelta(days=i)
        cp, cs, cb = p_cnt.get(d, 0), s_cnt.get(d, 0), b_cnt.get(d, 0)
        wp, ws_, wb = cp / max_day_total * 100, cs / max_day_total * 100, cb / max_day_total * 100
        wk = "월화수목금토일"[d.weekday()]
        trend_html += f'''
        <div class="bar-row">
          <div class="bar-label"><span>{d.strftime("%m/%d")} ({wk})</span><span class="muted">발주 <strong>{cp}</strong> · 사전 <strong>{cs}</strong> · 본규격 <strong>{cb}</strong></span></div>
          <div class="bar-track stacked">
            <div class="bar-seg lg-plan" style="width:{wp:.1f}%"></div>
            <div class="bar-seg lg-pre" style="width:{ws_:.1f}%"></div>
            <div class="bar-seg lg-bid" style="width:{wb:.1f}%"></div>
          </div>
        </div>'''

    status_counts = {}
    if not df_fav_tmp.empty and "발굴 진행상태" in df_fav_tmp.columns:
        for st in map(display_progress, STATUS_OPTIONS):
            status_counts[st] = int((df_fav_tmp["발굴 진행상태"].map(display_progress) == st).sum())
    fav_status_html = "".join(
        f'<div class="status-pill-row">{status_badge_html(st)}<span>{cnt}건</span></div>'
        for st, cnt in status_counts.items() if cnt > 0
    ) or '<div class="muted" style="padding:12px 0;">진행 중인 발굴대상 사업가 없습니다.</div>'
    quote_cnt = status_counts.get("견적중", 0)
    check_cnt = status_counts.get("확인중", 0)

    koica_posted_cnt = 0
    koica_items = []
    koica_stars = []
    if df_koica is not None and not df_koica.empty:
        if "나라장터상태" in df_koica.columns:
            koica_posted_cnt = int(df_koica["나라장터상태"].astype(str).str.contains("게시").sum())
        if live:
            koica_stars = [koica_star(row) for _, row in df_koica.iterrows()]
        positions = list(range(len(df_koica)))
        positions.sort(key=lambda i: ("게시" not in str(df_koica.iloc[i].get("나라장터상태", "")), str(df_koica.iloc[i].get("발주예정시기", ""))))
        for i in positions:
            r = df_koica.iloc[i]
            st_txt = str(clean_val(r.get("나라장터상태", "대기중")))
            st_cls = "st-bid" if "게시" in st_txt else "st-hold"
            name_col = next((c for c in df_koica.columns if "발주명" in c or "사업명" in c), df_koica.columns[0])
            title = str(clean_val(r.get(name_col, "")))
            month = format_koica_month(r.get("발주예정시기", ""))
            row_links = koica_links[i] if koica_links and i < len(koica_links) else {}
            url = str(row_links.get("나라장터링크") or clean_val(r.get("나라장터링크", "")))
            # Do not send users to a search page disguised as a project-specific link.
            if url.startswith(("https://www.g2b.go.kr/link/", "https://g2b.go.kr/link/")):
                title_html = f'<a class="home-title-link" href="{html.escape(url,quote=True)}" target="_blank" rel="noopener">{html.escape(title)}</a>'
            else:
                title_html = f'<button class="home-title-link" type="button" data-koica-row="{i}" onclick="jumpKoica(this)">{html.escape(title)}</button>'
            star = koica_stars[i] if live else ""
            budget = clean_val(r.get("입찰한도액(원)", r.get("입찰한도액", "")))
            budget_text = f'{int(parse_num_safe(budget)):,}원' if str(budget).strip() and parse_num_safe(budget) else ""
            koica_items.append(f'<div class="home-item">{star}<span class="st-badge {st_cls}">{html.escape(st_txt)}</span><div class="home-item-body">{title_html}<div class="home-item-sub">{html.escape(str(clean_val(r.get("수원국", ""))))} · 발주예정 {html.escape(month)}</div><div class="home-item-foot"><strong>{html.escape(budget_text)}</strong></div></div></div>')
    koica_hl_html = summary_pages(koica_items, "koica_plan.xlsx 데이터가 아직 없습니다.")

    weekly_lines = [f"[주간 활동 현황 - {today.strftime('%Y-%m-%d')}]", "", "1. 발굴대상 사업 진행 현황"]
    if live:
        weekly_lines.append("- 저장된 발굴대상 사업 확인 중")
    elif not df_fav_tmp.empty:
        for _, r in df_fav_tmp.head(10).iterrows():
            weekly_lines.append(f"- [{display_progress(r.get('발굴 진행상태', '확인중'))}] {r.get('사업명', '')} ({r.get('발주/수요기관', '')})")
    else:
        weekly_lines.append("- 등록된 발굴대상 사업 없음")
    weekly_lines.extend(["", "2. 주요 키워드 매칭 공고"])
    if not df_track_tmp.empty and "현재단계" in df_track_tmp.columns:
        for _, r in df_track_tmp.head(10).iterrows():
            weekly_lines.append(f"- [{r.get('현재단계', '')}] {r.get('사업명', '')} ({r.get('발주/수요기관', '')})")
    else:
        weekly_lines.append("- 키워드 매칭 공고 없음")
    weekly_text = "\n".join(weekly_lines)

    cal_events_list = []
    if not df_fav_tmp.empty and "마감/발주시기" in df_fav_tmp.columns:
        for _, r in df_fav_tmp.iterrows():
            d = parse_date_safe(r.get("마감/발주시기", ""))
            if d:
                cal_events_list.append({
                    "date": d.strftime("%Y-%m-%d"),
                    "title": str(r.get("사업명", "")),
                    "org": str(r.get("발주/수요기관", "")),
                    "status": display_progress(r.get("발굴 진행상태", "") or "확인중"),
                })
    cal_events_json = json.dumps([] if live else cal_events_list, ensure_ascii=False).replace("<", "\\u003c")

    track_dates = [parse_date_safe(v) for v in df_track_tmp.get("등록일시", [])]
    track_dates = [v for v in track_dates if v is not None]
    track_period = f"등록일 {min(track_dates).strftime('%m/%d')}~{max(track_dates).strftime('%m/%d')}" if track_dates else "등록일 기록 없음"
    star_note = ("☆ / ★는 발굴 등록 여부입니다. 관리자는 시트에서만 별표를 등록하거나 해제할 수 있습니다." if live else
                 "☆ / ★ 클릭 시 구글 시트의 발굴 등록 칸을 엽니다. 체크를 변경하고 다음 갱신 후 반영됩니다.")
    home_html = f'''
    <div class="home-summary">
      <button class="home-metric" onclick="openHomeList('new')"><div class="metric-label"><svg class="design-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h8l4 4v14H6zM14 3v5h4M9 12h6m-6 4h6"/></svg>신규 공고</div><div class="metric-value" id="newMetricValue">{new_plan_cnt+new_pre_cnt}<span>건</span></div><div class="metric-note" id="newMetricNote">현재 NEW · 발주 {new_plan_cnt} · 사전 {new_pre_cnt}<br>동일 사업 최신 단계만</div></button>
      <button class="home-metric" id="favMetric" onclick="openViewByName('g2b', 4)"><div class="metric-label"><svg class="design-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m12 3 2.8 5.8 6.4.9-4.6 4.5 1.1 6.4-5.7-3-5.7 3 1.1-6.4-4.6-4.5 6.4-.9z"/></svg>발굴대상 사업</div><div class="metric-value">{len(df_fav_tmp)}<span>건</span></div><div class="metric-note">전체 등록 사업 · 기간 제한 없음<br>확인중 {check_cnt} · 견적중 {quote_cnt}</div></button>
      <button class="home-metric" onclick="openViewByName('changes')"><div class="metric-label"><svg class="design-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg>변경된 공고<br>(재공고, 취소 등)</div><div class="metric-value" id="changeMetricValue">{change_total}<span>건</span></div><div class="metric-note" id="changeMetricNote">{change_counts}<br>현재 NEW · 동일 기준</div></button>
      <button class="home-metric" onclick="openViewByName('g2b', 3)"><div class="metric-label"><svg class="design-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10.5 4a6.5 6.5 0 1 0 0 13 6.5 6.5 0 1 0 0-13m5.5 12 5 5"/></svg>키워드 매칭 공고</div><div class="metric-value">{len(df_track_tmp)}<span>건</span></div><div class="metric-note">현재 키워드 매칭 목록 전체<br>{track_period}</div></button>
    </div>
    <div class="dashboard-home">
      <div class="dashboard-pair home-work">
        <section class="home-widget" id="home-latest"><div class="widget-head"><div style="display:flex;align-items:baseline;gap:8px;flex:1;min-width:0;flex-wrap:wrap"><h3 style="flex:none;margin:0">최신 신규 공고 <span id="latestCount">{len(latest_records)}건</span></h3><span class="market-sub" style="padding:0;margin:0;font-size:11px">발주계획·사전규격 중 NEW 공고만 표시합니다.</span></div><button class="link-btn" style="flex-shrink:0" onclick="openHomeList('new')">공고 목록 →</button></div>{latest_html}</section>
        <section class="home-widget" id="home-fav"><div class="widget-head"><h3>발굴대상 사업</h3><button class="link-btn" onclick="openViewByName('g2b', 4)">전체보기 →</button></div>{fav_home_html}</section>
        <section class="home-widget home-koica"><div class="widget-head"><h3>KOICA 발주계획</h3><button class="link-btn" onclick="openViewByName('koica')">전체보기 →</button></div><p class="market-sub">2027년 수집 발주계획 · 게시 사업 우선, 발주예정월 순</p>{koica_hl_html}</section>
        <section class="home-widget" id="home-keywords"><div class="widget-head"><h3>키워드 매칭 공고</h3><button class="link-btn" onclick="openViewByName('g2b', 3)">전체보기 →</button></div>{track_today_html}</section>
      </div>
      <div class="market-heading"><div class="market-periods" role="group" aria-label="시장 집계 기간"><button type="button" data-period="7" onclick="renderMarket(7)">7일</button><button type="button" data-period="30" onclick="renderMarket(30)">30일</button><button type="button" data-period="90" onclick="renderMarket(90)">90일</button><button type="button" data-period="365" onclick="renderMarket(365)">1년</button></div></div>
      <p class="market-coverage" id="marketCoverage">집계 기록을 불러오는 중</p>
      <div class="market-counts" id="marketCounts"><div>발주계획<b>—</b></div><div>사전규격<b>—</b></div><div>본규격<b>—</b></div></div>
      <div class="dashboard-pair">
        <section class="home-widget"><div class="widget-head"><h3>사업분야별 비중</h3></div><p class="market-sub">선택 기간 · 수집한 발주계획·사전규격·본규격 건수 합산</p><div id="marketCategories"></div><div class="legend-row design-stage-legend"><span><i class="lg-dot lg-plan"></i>발주계획</span><span><i class="lg-dot lg-pre"></i>사전규격</span><span><i class="lg-dot lg-bid"></i>본규격</span></div></section>
        <section class="home-widget"><div class="widget-head"><h3>예산 규모 (본규격)</h3></div><p class="market-sub">선택 기간 · 본규격 추정가격 기준, 금액 미확인 별도</p><div id="marketBudgets"></div></section>
      </div>
      <div class="dashboard-pair">
      <details open class="home-widget home-fold"><summary>최근 5일 공고 추이</summary><p class="market-sub">{(today_date-datetime.timedelta(days=4)).isoformat()} ~ {today_date.isoformat()} · 현재 1~3번 시트 데이터 기준 (미수집분 미포함)</p>{trend_html}</details>
      <details open class="home-widget home-fold"><summary>주간 활동 보고</summary><div class="widget-head"><span class="muted">업무 보고용</span><button class="copy-btn big" onclick="copyWeekly()">전체 복사</button></div><textarea id="weeklySummaryBox" readonly>{html.escape(weekly_text)}</textarea></details>
      </div>

    </div>'''

    kw_chip_list = "".join(f'<span class="kw-chip">{html.escape(k)}</span>' for k in (watch_keywords or []))
    ex_chip_list = "".join(f'<span class="kw-chip ex">{html.escape(k)}</span>' for k in (exclude_keywords or []))
    kw_banner_html = f'''
    <div class="kw-banner">
      <div class="kw-row">
        <div class="kw-banner-title">모니터링 키워드 ({len(watch_keywords or [])}개)</div>
        <div class="kw-chips">{kw_chip_list or '<span class="muted">없음</span>'}</div>
      </div>
    </div>'''

    tab_buttons = []
    tab_panels = []
    # Display aliases only: preserve original sheet headers, values and stage-specific semantics.
    display_aliases = {
        "1순위낙찰업체": "1순위 낙찰업체",
        "수요기관": "발주기관", "발주/수요기관": "발주기관", "수요발주기관": "발주기관",
        "품명/사업명": "사업명", "공고명": "사업명",
        "발주계획번호": "공고/등록번호", "사전규격등록번호": "공고/등록번호", "공고번호": "공고/등록번호",
        "진행일자": "등록일시", "규격공개일시": "등록일시", "공고일시": "등록일시",
        "예산금액": "예산/추정가격", "배정예산액": "예산/추정가격", "추정가격": "예산/추정가격",
    }
    def display_label(col):
        return display_aliases.get(col, col)
    HIDE_COLS = {"공고링크", "바로가기링크", "링크", "규격서링크1", "규격서링크2", "규격서링크3", "핵심키워드"}
    TITLE_COLS = {"사업명", "품명/사업명", "공고명"}
    def share_button_html(share_row):
        s_title = str(share_row.get("공고명") or share_row.get("품명/사업명") or share_row.get("사업명") or "")
        if not resolve_direct_bid_link(share_row):
            s_title += " (공고번호: " + str(share_row.get("공고/등록번호") or share_row.get("공고번호") or "") + " / 나라장터에서 검색)"
        s_cat = str(share_row.get("사업분야") or "")
        s_org = str(share_row.get("발주/수요기관") or share_row.get("발주기관") or share_row.get("수요기관") or "")
        s_amt = format_amt_kr(get_row_amount(share_row))
        s_dt = str(share_row.get("마감일시") or share_row.get("의견등록마감일") or share_row.get("발주시기") or share_row.get("마감/발주시기") or "-")
        s_url = resolve_direct_bid_link(share_row)
        if not s_url:
            s_url = "https://www.g2b.go.kr/"
        # Publish only details from public source notices, not favorite-only data.
        share_path = build_share_page(s_url, s_title, s_org, s_dt, s_amt) if (resolve_direct_bid_link(share_row) and
            (source_names[2], extract_key_from_row(share_row)) in source_index
        ) else ""
        return (
            f'<button type="button" class="copy-btn" '
            f'data-title="{html.escape(s_title, quote=True)}" '
            f'data-cat="{html.escape(s_cat, quote=True)}" '
            f'data-org="{html.escape(s_org, quote=True)}" '
            f'data-amt="{html.escape(s_amt, quote=True)}" '
            f'data-dt="{html.escape(s_dt, quote=True)}" '
            f'data-url="{html.escape(s_url, quote=True)}" '
            f'data-share-url="{html.escape(share_path, quote=True)}" '
            f'onclick="shareNotice(this)">공유</button>'
        )

    SHARE_TABS = {"3. 본규격"}
    SHARE_NOTICE_MAP = {"3. 본규격": ("ok", "공유 가능", "본공고 상세 URL이 포함되어 외부 공유가 가능합니다.")}

    for idx, (tab_name, df) in enumerate(list_tabs.items()):
        active = "active" if idx == 0 else ""
        if idx < 3:
            tab_buttons.append(f'<button class="tab-btn {active}" onclick="openTab({idx})">{html.escape(tab_name.split(". ", 1)[-1])} <span class="cnt">{len(df)}</span></button>')

        headers = [c for c in df.columns if c not in HIDE_COLS and not (tab_name == "6. 낙찰결과" and c == "기초/추정금액") and not (tab_name == "5. 발굴대상 사업" and c == "담당자")]
        if any(k in df.columns for k in ("규격서링크1", "규격서링크2", "규격서링크3")) and "규격서첨부" not in headers:
            headers.append("규격서첨부")
        if tab_name in SHARE_TABS:
            headers.append("공유")

        th_html = "".join(f'<th class="sortable" data-field="{html.escape(c, quote=True)}" title="{html.escape(c, quote=True)}" onclick="sortTable(this, {ci})">{html.escape(display_label(c))}</th>' for ci, c in enumerate(headers))
        rows_html = []
        for _, row in df.iterrows():
            tds = []
            for c in headers:
                if c == "공유":
                    tds.append(f'<td class="ctr" data-label="공유">{share_button_html(row)}</td>')
                    continue
                is_title = c in TITLE_COLS
                cls = "card-title" if is_title else ("num" if any(k in c for k in MONEY_KEYS) and "변화" not in c else ("ctr" if (c in ("발굴 등록", "발굴 진행상태", "현재단계", "전환여부", "예산변화") or "링크" in c or any(k in c for k in CENTER_KEYS)) else ""))
                val_to_fmt = "" if c == "규격서첨부" else row[c]
                if tab_name == "5. 발굴대상 사업" and c in ("담당자", "세부분류") and not str(clean_val(val_to_fmt)).strip():
                    val_to_fmt = "-"
                stamp = parse_datetime_safe(val_to_fmt) if c in ("진행일자", "규격공개일시", "공고일시", "등록일시", "개찰일시", "마감일시", "의견등록마감일", "발굴 등록일") else None
                sort_attr = f' data-sort-time="{int(stamp.timestamp())}"' if stamp else ""
                tds.append(f'<td class="{cls}" data-label="{html.escape(display_label(c), quote=True)}" data-field="{html.escape(c, quote=True)}"{sort_attr}>{fmt_cell(tab_name, row, c, val_to_fmt)}</td>')
            if tab_name == "3. 본규격" and "공유" in headers:
                share_cell = tds[headers.index("공유")]
                if "<button " in share_cell:
                    share_button = share_cell.split(">", 1)[1].rsplit("</td>", 1)[0].replace('class="copy-btn"', 'class="copy-btn desktop-inline-share"', 1)
                    title_idx = next((i for i, col in enumerate(headers) if col in TITLE_COLS), None)
                    if title_idx is not None:
                        tds[title_idx] = tds[title_idx].replace("</td>", share_button + "</td>", 1)
            cat = html.escape(str(row.get("사업분야", ""))) if "사업분야" in df.columns else ""
            amt_attr = get_row_amount(row)
            row_key = extract_key_from_row(row)
            latest_until = new_expiry(parse_datetime_safe(favorite_source_data(row, tab_name)["등록일시"])) if (tab_name, row_key) in new_list_keys else None
            expiry_attr = f' data-home-new-until="{int(latest_until.timestamp()*1000)}"' if latest_until else ""
            due_date = actual_deadline((tab_name, row)) if tab_name == fav_name else None
            due_attr = f' data-home-due="{due_date.isoformat()}"' if due_date else ""
            progress_attr = ""
            if tab_name == fav_name:
                progress = display_progress(row.get("발굴 진행상태", ""))
                progress_deadline = parse_date_safe(row.get("마감/발주시기", "")) if stage_of(tab_name, row) != "1. 발주계획" else None
                progress_attr = f' data-progress-status="{html.escape(progress, quote=True)}" data-progress-deadline="{progress_deadline.isoformat() if progress_deadline else ""}"'
            period_stamp = parse_datetime_safe(row.get(NOTICE_DATE_FIELDS.get(tab_name, ""), ""))
            period_date = period_stamp.date().isoformat() if period_stamp else ""
            pre_deadline = prespec_open_until(row, today) if tab_name == "2. 사전규격" else None
            pre_open_attr = f' data-prespec-open-until="{int(pre_deadline.timestamp()*1000)}"' if pre_deadline else ""
            rows_html.append(f'<tr data-period-date="{period_date}" data-key="{html.escape(row_key,quote=True)}" data-cat="{cat}" data-amt="{amt_attr}"{expiry_attr}{due_attr}{progress_attr}{pre_open_attr}>{"".join(tds)}</tr>')
        body_html = "".join(rows_html) if rows_html else f'<tr><td colspan="{max(len(headers),1)}" class="empty">표시할 데이터가 없습니다.</td></tr>'
        banner = kw_banner_html if tab_name == "4. 키워드 매칭 공고" else ""
        notice_info = SHARE_NOTICE_MAP.get(tab_name)
        share_notice_html = ""
        if notice_info:
            n_cls, n_tag, n_msg = notice_info
            share_notice_html = (
                f'<div class="share-notice {n_cls}">'
                f'<span class="share-notice-tag">{html.escape(n_tag)}</span>'
                f'<span>{n_msg}</span>'
                f'</div>'
            )
        tab_panels.append(f'''
        <div class="panel {active}" id="panel-{idx}">
          {banner}
          <div class="current-tab-cap">현재 보기: <strong>{html.escape(tab_name.split(". ", 1)[-1])}</strong> (총 {len(df)}건)</div>
          {share_notice_html}
          {'<div id="favoritesSyncStatus" role="status" aria-live="polite">저장된 발굴대상 사업을 확인하고 있습니다…</div><noscript><p>최신 발굴대상 사업을 보려면 자바스크립트를 켜 주세요.</p></noscript>' if live and tab_name == fav_name else ''}
          {'<div class="progress-view-switch" role="group" aria-label="발굴대상 사업 보기 방식"><button type="button" id="progressGrouped" aria-pressed="true" onclick="setProgressView(true)">진행상태별 보기</button><button type="button" id="progressFlat" aria-pressed="false" onclick="setProgressView(false)">전체 목록</button></div>' if tab_name == fav_name else ''}
          <div class="table-wrap">
            <table class="card-table">
              <thead><tr>{th_html}</tr></thead>
              <tbody>{body_html}</tbody>
            </table>
          </div>
        </div>''')

    def build_excel_section(df, links, title_text, empty_html):
        if df is None or df.empty:
            return empty_html
        hdrs = list(df.columns)
        is_koica = title_text.startswith("KOICA")
        show_stars = is_koica and live
        controls = ""
        if show_stars:
            controls = f'''<div class="koica-filters" role="group" aria-label="관심사업 필터">
              <button type="button" id="koicaAll" aria-pressed="true">전체 {len(df)}건</button>
              <button type="button" id="koicaOnly" aria-pressed="false" disabled>관심사업 <span id="koicaCount">–</span></button>
            </div><span class="muted" id="koicaNote" role="status">관심사업 확인 중…</span>'''
        th_s = '<th>관심</th>' if show_stars else ""
        def excel_header(c, ci):
            attr = ' data-g2b-link-column' if is_koica and c == "나라장터링크" else ""
            return f'<th{attr} class="sortable" onclick="sortTable(this, {ci + int(show_stars)})">{html.escape(c)}</th>'
        th_s += "".join(excel_header(c, ci) for ci, c in enumerate(hdrs))
        if is_koica:
            th_s += f'<th data-pmc-column class="sortable" onclick="sortTable(this, {len(hdrs) + int(show_stars)})">PMC 수행기관</th>'
        rows_s = []
        for r_i, (_, row) in enumerate(df.iterrows()):
            row_lk = links[r_i] if links and r_i < len(links) else {}
            plan_key = koica_plan_id(row) if is_koica else ""
            linked_stage = koica_match_map.get(plan_key) if is_koica else None
            tr_cls = f' data-koica-row="{r_i}" data-web-note-id="{html.escape(plan_key, quote=True)}"' if is_koica else ""
            tds = [f'<td class="ctr" data-label="관심">{koica_stars[r_i]}</td>'] if show_stars else []
            for c in hdrs:
                v = format_koica_month(row[c]) if c == "발주예정시기" else clean_val(row[c])
                cls = "num" if "입찰한도액" in c or "금액" in c else ("ctr" if any(k in c for k in CENTER_KEYS) or "링크" in c else "")
                if is_koica and c == "입찰범위":
                    cell_html = f'<div class="koica-scope">{html.escape(format_koica_scope(v))}</div>'
                elif is_koica and c == "발주명" and str(v).strip() and c not in row_lk:
                    escaped = html.escape(str(v), quote=True)
                    pc_title = f'<span class="koica-title-text koica-pc-title" title="{escaped}">{escaped}</span>'
                    if linked_stage:
                        stage_label = KOICA_STAGES[linked_stage["stage"]]
                        number = html.escape(linked_stage["number"], quote=True)
                        url = linked_stage.get("url", "")
                        if url:
                            pc_title = f'<a class="koica-title-text koica-pc-title" href="{html.escape(url, quote=True)}" target="_blank" rel="noopener" title="{escaped} · {stage_label} {number}">{escaped}</a>'
                        else:
                            details = {"stage": stage_label, "title": linked_stage["title"], "fields": [["공고/등록번호", linked_stage["number"]], ["발주기관", linked_stage["org"]], ["업무구분", linked_stage["category"]], ["등록일시", linked_stage["stamp"]], ["예산/추정가격", linked_stage["budget"]]], "files": linked_stage.get("files", [])}
                            payload = html.escape(json.dumps(details, ensure_ascii=False), quote=True)
                            pc_title = f'<a class="koica-title-text koica-pc-title" href="#koica" data-detail="{payload}" onclick="event.preventDefault();showHomeDetail(this)" title="{escaped} · {stage_label} {number} 상세">{escaped}</a>'
                    cell_html = f'<span class="koica-title-wrap"><span class="koica-title-text koica-mobile-title">{escaped}</span>{pc_title}<button type="button" class="copy-btn koica-title-copy" data-copy="{escaped}" onclick="copyText(this)">복사</button></span>'
                elif is_koica and c == "나라장터상태":
                    pc_status = KOICA_STAGES[linked_stage["stage"]] if linked_stage else "대기중"
                    cell_html = f'<span class="koica-mobile-status">{html.escape(str(v))}</span><span class="koica-pc-status">{html.escape(pc_status)}</span>'
                elif c in row_lk:
                    cell_html = f'<a class="dl-btn" href="{html.escape(row_lk[c])}" target="_blank" rel="noopener">{html.escape(str(v) if v else "바로가기")}</a>'
                elif isinstance(v, (int, float)) and ("입찰한도액" in c or "금액" in c):
                    cell_html = f"{int(v):,}"
                elif isinstance(v, str) and v.startswith("http"):
                    cell_html = f'<a class="dl-btn" href="{html.escape(v)}" target="_blank" rel="noopener">바로가기</a>'
                else:
                    cell_html = html.escape(str(v))

                attr = ' data-g2b-link-column' if is_koica and c == "나라장터링크" else ""
                tds.append(f'<td{attr} class="{cls}" data-label="{html.escape(c, quote=True)}">{cell_html}</td>')
            if is_koica:
                tds.append(f'<td data-pmc-column class="ctr" data-label="PMC 수행기관"><button type="button" class="pmc-edit empty" data-pmc="{html.escape(plan_key, quote=True)}" disabled title="구글 시트 연결 확인 중">−</button></td>')
            period_raw = next((row.get(c) for c in ("공고일시","등록일시","게시일","등록일","공고일","발주예정시기") if c in hdrs and clean_val(row.get(c))), "")
            period_stamp = parse_datetime_safe(period_raw)
            period_date = period_stamp.date().isoformat() if period_stamp else ""
            rows_s.append(f'<tr data-period-date="{period_date}"{tr_cls}>{"".join(tds)}</tr>')
        return f'''
        <div class="toolbar extra-list-toolbar"><div style="font-weight:700;color:var(--text);">{html.escape(title_text)} (총 {len(df)}건)</div>{controls}<span class="period-controls"><select id="{'koicaPeriod' if is_koica else 'extPeriod'}" aria-label="조회 기간" onchange="filterExtraPeriod(this.closest('.view'))"><option value="">전체 기간</option><option value="7">1주</option><option value="1m">1개월</option><option value="3m">3개월</option><option value="6m">6개월</option><option value="12m">1년</option><option value="custom">직접 설정</option></select><input type="date" id="{'koicaPeriod' if is_koica else 'extPeriod'}From" aria-label="시작일" hidden onchange="filterExtraPeriod(this.closest('.view'))"><input type="date" id="{'koicaPeriod' if is_koica else 'extPeriod'}To" aria-label="종료일" hidden onchange="filterExtraPeriod(this.closest('.view'))"></span><div class="unified-search-row"><input type="search" id="{'koicaSearch' if is_koica else 'extSearch'}" placeholder="사업명·기관 검색..." aria-label="사업명·기관 검색" oninput="filterExtraPeriod(this.closest('.view'))"><button type="button" class="period-search" onclick="filterExtraPeriod(this.closest('.view'))">검색</button></div></div>
        <div class="panel-pad"><div class="table-wrap"><table class="card-table"><thead><tr>{th_s}</tr></thead><tbody>{"".join(rows_s)}</tbody></table></div></div>'''

    koica_section_html = build_excel_section(
        df_koica, koica_links, "KOICA 2027년 기자재·구축 발주계획",
        '<div class="info-card"><h2>코이카 발주계획</h2><p>아직 자동 생성된 <code>koica_plan.xlsx</code> 파일이 없습니다.</p></div>'
    )
    ext_section_html = build_excel_section(
        df_ext, ext_links, "유관기관(EDCF·NIA·NIPA·KIAT) 공고",
        '''<div class="info-card"><h2>유관기관 공고 통합</h2><p>저장소에 <code>ext_orgs.xlsx</code> 파일이 생성되면 이곳에 자동으로 통합됩니다.</p></div>
        <div class="admin-grid">
          <div class="admin-card"><h3>한국수출입은행 (EDCF)</h3><p>대외경제협력기금 사업·입찰 정보 조회</p><a class="admin-btn primary" href="https://www.edcfkorea.go.kr/" target="_blank" rel="noopener">바로가기 ↗</a></div>
          <div class="admin-card"><h3>NIA (한국지능정보사회진흥원)</h3><p>국내·해외 디지털 정부 및 ICT 사업 입찰</p><a class="admin-btn primary" href="https://www.nia.or.kr/" target="_blank" rel="noopener">바로가기 ↗</a></div>
          <div class="admin-card"><h3>NIPA (정보통신산업진흥원)</h3><p>SW·AI·디지털 전환 및 글로벌 진출 사업</p><a class="admin-btn primary" href="https://www.nipa.kr/" target="_blank" rel="noopener">바로가기 ↗</a></div>
          <div class="admin-card"><h3>KIAT (한국산업기술진흥원)</h3><p>산업기술 ODA 및 국제공동기술개발 사업</p><a class="admin-btn primary" href="https://www.kiat.or.kr/" target="_blank" rel="noopener">바로가기 ↗</a></div>
        </div>'''
    )

    stats_html = build_awards_stats_html(df_aw_tmp)
    org_hist_json = json.dumps(org_history_map, ensure_ascii=False).replace("<", "\\u003c")

    sheet_admin_btn = f'<a class="admin-btn primary" data-admin-only {"hidden" if live else ""} href="{html.escape(sheet_url)}" target="_blank" rel="noopener">관리자시트 열기</a>' if sheet_url else '<span class="muted">구글 시트 URL이 연결되지 않았습니다.</span>'
    g2b_run_url = f"{GITHUB_REPO_URL}/actions/workflows/run_scan.yml"
    koica_run_url = f"{GITHUB_REPO_URL}/actions/workflows/run_koica.yml"

    spec_script = Path(__file__).with_name("spec_save.js").read_text(encoding="utf-8")
    notes_boot = ""
    star_script = ""
    star_admin = ""
    # Review-only, explicit public OAuth configuration. No production values by default.
    admin_client_id = os.environ.get("GOOGLE_ADMIN_CLIENT_ID", "").strip()
    admin_worker_url = os.environ.get("GOOGLE_ADMIN_WORKER_URL", "").strip()
    if bool(admin_client_id) != bool(admin_worker_url):
        raise ValueError("Google 관리자 인증: 클라이언트 ID와 Worker URL을 모두 지정하세요.")
    if os.environ.get("GOOGLE_ADMIN_REQUIRED") == "1" and not (admin_client_id and admin_worker_url):
        raise ValueError("Google 관리자 인증 설정 누락: 자동 갱신 시 관리자 로그인 없는 홈페이지가 게시되지 않도록 중단합니다.")
    if admin_client_id:
        if not re.fullmatch(r"[A-Za-z0-9-]+[.]apps[.]googleusercontent[.]com", admin_client_id):
            raise ValueError("Google 관리자 인증: OAuth 웹 클라이언트 ID 형식 오류.")
        if not re.fullmatch(r"https://[a-zA-Z0-9.-]+[.]workers[.]dev", admin_worker_url):
            raise ValueError("Google 관리자 인증: 무료 Worker의 HTTPS 주소만 지정하세요.")
    if live:
        notes_js = Path(__file__).with_name("web_notes.js").read_text(encoding="utf-8")
        notes_boot = f'<script>{notes_js}\nconst firstNotesRead = fetchWebNotes({json.dumps(STAR_API)});</script>'
        star_script = Path(__file__).with_name("quote_embed.js").read_text(encoding="utf-8") + "\n" + Path(__file__).with_name("stars.js").read_text(encoding="utf-8")
        if admin_client_id:
            # The source module is inlined into the single public dashboard script
            # after removing its sole ES-module export; credentials stay browser-memory only.
            client_js = Path(__file__).with_name("admin-auth-poc").joinpath("admin-client.mjs").read_text(encoding="utf-8")
            marker = "export function createAdminAuthClient"
            if client_js.count(marker) != 1:
                raise ValueError("Google 관리자 인증 모듈 구성을 확인하세요.")
            client_js = client_js.replace(marker, "function createAdminAuthClient", 1)
            dashboard_auth_js = Path(__file__).with_name("admin-auth-poc").joinpath("dashboard-auth.js").read_text(encoding="utf-8")
            public_config = json.dumps({"clientId":admin_client_id,"workerUrl":admin_worker_url}, ensure_ascii=False).replace("<","\\u003c")
            star_script = "window.__g2bGoogleAdminConfig = " + public_config + ";\n" + client_js + "\n" + dashboard_auth_js + "\n" + star_script
        star_admin = """<div class="info-card"><h3>별표 관리</h3><p id="starRole" role="status">Google 계정 인증과 별표 서버 연결 상태를 확인하고 있습니다…</p>
        <button type="button" class="copy-btn" id="starRetry">연결 상태 다시 확인</button></div>"""
    row_selection_js = "(()=>{\n const mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');\n const root=document.documentElement;\n const active=()=>mq.matches&&root.dataset.layout!=='mobile';\n const style=document.createElement('style');\n style.textContent='@media(min-width:1025px) and (hover:hover) and (pointer:fine){html:not([data-layout=\"mobile\"]) body section.view table.card-table > tbody > tr[data-row-selected] > td{background-color:#dceaff!important;}html:not([data-layout=\"mobile\"]) body.dark section.view table.card-table > tbody > tr[data-row-selected] > td{background-color:#344d6b!important;}}';\n document.head.append(style);\n let selected=null;\n function clear(){if(selected){selected.removeAttribute('data-row-selected');selected=null;}}\n document.addEventListener('click',e=>{\n  if(!active()){clear();return;}\n  if(!(e.target instanceof Element)){clear();return;}\n  if(window.webNotesSelection?.(e)){clear();return;}\n  const row=e.target.closest('section.view table.card-table > tbody > tr');\n  if(row&&!row.classList.contains('progress-group-row')&&row.cells.length>1){\n   if(selected!==row){clear();selected=row;row.setAttribute('data-row-selected','');}\n   return;\n  }\n  const wrap=e.target.closest('.table-wrap');\n  if(selected&&wrap&&wrap.contains(selected)&&e.target===wrap){\n   const r=wrap.getBoundingClientRect();\n   if(e.clientX>=r.left+wrap.clientLeft+wrap.clientWidth||e.clientY>=r.top+wrap.clientTop+wrap.clientHeight)return;\n  }\n  clear();\n },true);\n mq.addEventListener('change',clear);\n new MutationObserver(()=>{if(!active())clear();}).observe(root,{attributes:true,attributeFilter:['data-layout']});\n})();"
    column_resize_js = "(()=>{\nconst mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');\nconst states=new Map(); const active=()=>mq.matches&&document.documentElement.dataset.layout!=='mobile';\nconst style=document.createElement('style');style.textContent='.col-grip{display:none}@media(min-width:1025px) and (hover:hover) and (pointer:fine){html:not([data-layout=\"mobile\"]) .col-grip{display:block;position:absolute;right:0;top:0;bottom:0;width:9px;cursor:col-resize;z-index:3;touch-action:none;border-right:1px solid #b8c4d2}html:not([data-layout=\"mobile\"]) .col-grip:hover{background:#b9d0ed}}';style.textContent+=\"\\n@layer sheet-readability {@media(min-width:1025px) and (hover:hover) and (pointer:fine){html:not([data-layout=\\\"mobile\\\"]) body section.view:is(#view-g2b,#view-koica,#view-changes,#view-stats,*) table.card-table[data-column-resized] :is(th,td){overflow:hidden!important;text-overflow:clip!important;}}}\";document.head.append(style);\nfunction restore(st){for(const [el,props] of st.original)for(const [p,v,priority] of props){if(v)el.style.setProperty(p,v,priority);else el.style.removeProperty(p);}st.table.removeAttribute('data-column-resized');st.applied=false;st.mainDefaultWidth=0;st.protectedWidths=null;}\nfunction set(st,el,p,v){if(!st.original.has(el))st.original.set(el,[]);let a=st.original.get(el);if(!a.some(x=>x[0]===p))a.push([p,el.style.getPropertyValue(p),el.style.getPropertyPriority(p)]);el.style.setProperty(p,v,'important');}\nfunction minimum(st,h){const min=preWidth.minimum(st,h);if(min>0)return min;const f=h.dataset.field||h.textContent.trim();if(st.protectedWidths){const n=st.protectedWidths[st.hs.indexOf(h)];if(n>0)return n;}if(['마감일시','의견등록마감일','마감/발주시기'].includes(f))return 205;if(['등록일시','진행일자','공고일시','규격공개일시','개찰일시','발굴 등록일'].includes(f))return 165;if(st.table.closest('#panel-4')&&['발주/수요기관','발주기관','수요기관'].includes(f))return 190;return 36;}\nfunction alignMain(st){\n if(!st.table.closest('#panel-2')||st.applied||st.mainDefaultWidth===innerWidth)return;\n const refPanel=document.getElementById('panel-1'),refTable=refPanel?.querySelector('table.card-table');\n if(!refTable)return;\n restore(st);\n const originalStyle=refPanel.getAttribute('style');\n if(!refPanel.getClientRects().length){refPanel.style.setProperty('display','block','important');refPanel.style.setProperty('position','absolute','important');refPanel.style.setProperty('visibility','hidden','important');refPanel.style.setProperty('pointer-events','none','important');refPanel.style.setProperty('left','0','important');refPanel.style.setProperty('top','0','important');refPanel.style.setProperty('width',st.table.closest('#panel-2').getBoundingClientRect().width+'px','important');}\n const refState=states.get(refTable);if(refState&&refTable.hasAttribute('data-width-adjusted'))preWidth.hide(refState);if(refState?.saved&&!refState.applied)apply(refState,refState.saved);\n const reference=Array.from(refTable.tHead.rows[0].cells,h=>h.getBoundingClientRect().width);\n if(originalStyle===null)refPanel.removeAttribute('style');else refPanel.setAttribute('style',originalStyle);\n if(reference.length!==11||reference.some(x=>x<=0))return;\n const table=st.table,oldStyle=table.getAttribute('style');\n table.setAttribute('data-column-resized','');table.style.setProperty('table-layout','auto','important');table.style.setProperty('width','max-content','important');table.style.setProperty('min-width','0','important');table.style.setProperty('max-width','none','important');\n const natural=st.hs.map(h=>h.getBoundingClientRect().width);\n table.removeAttribute('data-column-resized');if(oldStyle===null)table.removeAttribute('style');else table.setAttribute('style',oldStyle);\n st.protectedWidths=natural.map((x,i)=>[0,1,2,3,4,7,8,9,10].includes(i)?Math.ceil(x)+1:0);\n const widths=reference.map((x,i)=>Math.max(Math.ceil(x),st.protectedWidths[i]||0));\n const total=widths.reduce((a,b)=>a+b,0);\n set(st,table,'table-layout','fixed');set(st,table,'width',total+'px');set(st,table,'min-width',total+'px');set(st,table,'max-width','none');\n st.hs.forEach((h,i)=>{if(widths[i]>0)set(st,h,'width',widths[i]+'px');});\n st.mainDefaultWidth=innerWidth;\n}\nfunction apply(st,w){\nif(!active()||!st.table.getBoundingClientRect().width)return;\nlet base=(st.applied&&parseFloat(st.table.style.width))||st.table.getBoundingClientRect().width;\nlet px=w.map((x,i)=>getComputedStyle(st.hs[i]).display==='none'?0:Math.max(base*x/100,st.protectedWidths?.[i]||0));\nif(st.protectedWidths)base=px.reduce((a,b)=>a+b,0);\nset(st,st.table,'table-layout','fixed');\nset(st,st.table,'width',base+'px');\nset(st,st.table,'min-width',base+'px');\nset(st,st.table,'max-width','none');\nst.hs.forEach((h,i)=>{if(w[i]>0&&getComputedStyle(h).display!=='none')set(st,h,'width',(st.protectedWidths?px[i]:base*w[i]/100)+'px');});\nst.table.setAttribute('data-column-resized','');\nst.applied=true;\n}\nfunction widths(st){let a=st.hs.map(h=>h.getBoundingClientRect().width),sum=a.reduce((x,y)=>x+y,0);return a.map(x=>100*x/sum);}\nfunction save(st,w){if(preWidth.save(st,w))return;st.saved=w;try{localStorage.setItem(st.key,JSON.stringify(w));}catch(e){}}\nconst preWidth=createAllSheetWidthController({active,restore,set,apply,schedule,alignMain});\nfunction init(){if(!active()){states.forEach(st=>{preWidth.hide(st);restore(st);});return;}document.querySelectorAll('section.view table.card-table').forEach((table,index)=>{\nif(states.has(table))return;let hs=Array.from(table.tHead?.rows[0]?.cells||[]);if(hs.length<2||hs.some(h=>h.colSpan!==1))return;\nlet scope=table.closest('.panel[id],section[id]')?.id||'table';let key=(scope==='panel-2'?'column-width-v3:':'column-width-v2:')+scope+':'+index+':'+hs.map(h=>h.dataset.field||h.textContent.trim()).join('|');let st={table,hs,key,original:new Map(),saved:null,applied:false};states.set(table,st);\ntry{let w=JSON.parse(localStorage.getItem(key));if(!w&&scope==='view-koica'&&hs.at(-1)?.hasAttribute('data-pmc-column')){const legacy=JSON.parse(localStorage.getItem(key.replace('|PMC 수행기관','')));if(Array.isArray(legacy)&&legacy.length===hs.length-1){const i=hs.findIndex(h=>h.hasAttribute('data-g2b-link-column'));if(i>=0){w=legacy.slice();w.push(w[i]);w[i]=0;}}}if(Array.isArray(w)&&w.length===hs.length&&w.every(x=>Number.isFinite(x)&&x>=0&&x<=100))st.saved=w;}catch(e){}\nhs.forEach((h,i)=>{if(i===hs.length-1)return;let grip=document.createElement('span');grip.className='col-grip';grip.title='드래그: 열 너비 조절 / 더블클릭: 자동 맞춤 / 우클릭: 이 표 초기화';h.append(grip);\ngrip.addEventListener('click',e=>{e.preventDefault();e.stopPropagation();});\ngrip.addEventListener('contextmenu',e=>{e.preventDefault();e.stopPropagation();preWidth.reset(st);restore(st);st.saved=null;try{localStorage.removeItem(key);}catch(e){}schedule();});\nfunction pair(){let j=i+1;while(j<hs.length&&!hs[j].getBoundingClientRect().width)j++;return j;}\nfunction change(w,j,delta){let total=w[i]+w[j],base=table.getBoundingClientRect().width,lo=100*minimum(st,hs[i])/base,hi=100*minimum(st,hs[j])/base;if(total<lo+hi)return w;w[i]=Math.max(lo,Math.min(total-hi,w[i]+delta));w[j]=total-w[i];apply(st,w);return w;}\ngrip.addEventListener('pointerdown',e=>{if(!active()||e.button!==0)return;let j=pair();if(j>=hs.length)return;e.preventDefault();e.stopPropagation();let base=widths(st),start=e.clientX,latest=null;grip.setPointerCapture(e.pointerId);let move=ev=>{latest=change(base.slice(),j,100*(ev.clientX-start)/table.getBoundingClientRect().width);};let end=()=>{grip.removeEventListener('pointermove',move);grip.removeEventListener('pointerup',end);grip.removeEventListener('pointercancel',end);if(latest)save(st,latest);};grip.addEventListener('pointermove',move);grip.addEventListener('pointerup',end);grip.addEventListener('pointercancel',end);});\ngrip.addEventListener('dblclick',e=>{e.preventDefault();e.stopPropagation();let j=pair();if(j>=hs.length)return;let w=widths(st),canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');ctx.font=getComputedStyle(h).font;let target=ctx.measureText(h.textContent.trim()).width+24;for(let row of table.tBodies[0]?.rows||[]){if(row.cells.length!==hs.length)continue;let c=row.cells[i];ctx.font=getComputedStyle(c).font;target=Math.max(target,ctx.measureText(c.textContent.trim()).width+28);}save(st,change(w,j,100*(target-h.getBoundingClientRect().width)/table.getBoundingClientRect().width));});\n});});states.forEach(st=>{const shown=st.table.getBoundingClientRect().width;if(shown)st.hs.forEach(h=>{if(getComputedStyle(h).position==='static')h.style.position='relative';});if(preWidth.isPre(st)){preWidth.sync(st);return;}if(shown&&!st.applied){alignMain(st);if(st.saved)apply(st,st.saved);}});}\nlet pending=false;function schedule(){if(pending)return;pending=true;requestAnimationFrame(()=>{pending=false;init();});}new MutationObserver(schedule).observe(document.body,{subtree:true,childList:true,attributes:true,attributeFilter:['class','data-layout','hidden']});mq.addEventListener('change',schedule);window.addEventListener('resize',schedule);schedule();\n})();"
    notice_scroll_js = "(()=>{\n const view=document.getElementById('view-changes');const layout=view?.querySelector('.notice-layout');const wrap=layout?.querySelector(':scope > .table-wrap');if(!wrap)return;\n const mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');let queued=false;\n function update(){if(!mq.matches||document.documentElement.dataset.layout==='mobile'||!wrap.getClientRects().length){wrap.style.removeProperty('--notice-available-height');return;}const top=wrap.getBoundingClientRect().top+window.scrollY;const padding=parseFloat(getComputedStyle(layout).paddingBottom)||0;const h=Math.max(80,Math.floor(innerHeight-top-Math.max(8,padding)))+'px';if(wrap.style.getPropertyValue('--notice-available-height')!==h)wrap.style.setProperty('--notice-available-height',h);}\n function schedule(){if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;update();});}\n const ro=new ResizeObserver(schedule);for(const el of [layout,document.querySelector('.main > header'),layout.querySelector('.notice-stats'),layout.querySelector('.notice-searchbar')])if(el)ro.observe(el);\n const mo=new MutationObserver(schedule);for(const el of [view,document.documentElement])mo.observe(el,{attributes:true,attributeFilter:['class','data-layout','hidden','style']});window.addEventListener('resize',schedule);mq.addEventListener('change',schedule);schedule();\n})();"
    notice_hover_js = "(()=>{\nconst mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');\nconst active=()=>mq.matches&&document.documentElement.dataset.layout!=='mobile';\nlet popup=null,anchor=null;\nfunction close(){popup?.remove();popup=null;anchor=null;}\nfunction show(el){close();if(!active())return;let data;try{data=JSON.parse(el.dataset.changeDetail);}catch(e){return;}anchor=el;popup=document.createElement('div');popup.className='notice-hover-popup';popup.setAttribute('role','tooltip');\nconst head=document.createElement('strong');head.className='notice-hover-title';head.textContent='변경내용';popup.append(head);\nfor(const field of data.fields||[]){const section=document.createElement('div');section.className='notice-hover-section';const title=document.createElement('strong');title.textContent=field[0];section.append(title);const value=String(field[1]??'');const split=field[0]!=='변경 사유'?value.indexOf(' → '):-1;if(split>=0){for(const [label,txt,cls] of [['기존',value.slice(0,split),'old'],['변경',value.slice(split+3),'new']]){const row=document.createElement('div');row.className='notice-hover-value '+cls;const tag=document.createElement('span');tag.textContent=label;const content=document.createElement('span');content.textContent=txt;row.append(tag,content);section.append(row);}}else{const body=document.createElement('div');body.className='notice-hover-reason';body.textContent=value;section.append(body);}popup.append(section);}\ndocument.body.append(popup);const r=el.getBoundingClientRect(),p=popup.getBoundingClientRect();popup.style.left=Math.max(8,Math.min(r.left,innerWidth-p.width-8))+'px';popup.style.top=Math.max(8,r.bottom+p.height+8<=innerHeight?r.bottom+5:r.top-p.height-5)+'px';}\ndocument.addEventListener('mouseover',e=>{const el=e.target.closest?.('#view-changes .notice-change-preview');if(el&&el!==anchor)show(el);});\ndocument.addEventListener('mouseout',e=>{if(anchor&&anchor.contains(e.target)&&!anchor.contains(e.relatedTarget))close();});\ndocument.addEventListener('scroll',close,true);window.addEventListener('resize',close);mq.addEventListener('change',close);\n})();"
    main_bid_scroll_js = "(()=>{\n const panel=document.querySelector('#view-g2b #panel-2');\n const wrap=panel?.querySelector(':scope > .table-wrap');\n if(!wrap)return;\n const view=panel.closest('.view');\n const mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');\n let queued=false;\n function update(){\n  if(!mq.matches||document.documentElement.dataset.layout==='mobile'||!wrap.getClientRects().length){wrap.style.removeProperty('--main-bid-available-height');return;}\n  const top=wrap.getBoundingClientRect().top+window.scrollY;\n  const padding=parseFloat(getComputedStyle(panel).paddingBottom)||0;\n  const height=Math.max(80,Math.floor(window.innerHeight-top-Math.max(8,padding)))+'px';\n  if(wrap.style.getPropertyValue('--main-bid-available-height')!==height)wrap.style.setProperty('--main-bid-available-height',height);\n }\n function schedule(){if(queued)return;queued=true;requestAnimationFrame(()=>{queued=false;update();});}\n const ro=new ResizeObserver(schedule);\n for(const el of [panel,document.querySelector('.main > header'),view.querySelector('.toolbar'),panel.querySelector('.current-tab-cap'),panel.querySelector('.share-notice')])if(el)ro.observe(el);\n const mo=new MutationObserver(schedule);\n for(const el of [panel,view,document.documentElement])mo.observe(el,{attributes:true,attributeFilter:['class','data-layout','hidden','style']});\n window.addEventListener('resize',schedule);mq.addEventListener('change',schedule);schedule();\n})();"
    koica_scope_hover_js = "(()=>{\nconst mq=matchMedia('(min-width:1025px) and (hover:hover) and (pointer:fine)');\nconst active=()=>mq.matches&&document.documentElement.dataset.layout!=='mobile';\nlet popup=null,anchor=null,timer=0;\nfunction close(){clearTimeout(timer);popup?.remove();popup=null;anchor=null;}\nfunction schedule(){clearTimeout(timer);timer=setTimeout(close,150);}\nfunction show(el){if(!active())return;if(anchor===el){clearTimeout(timer);return;}close();if(el.matches('.pmc-edit')&&!el.dataset.pmcValue)return;const value=el.textContent.trim();if(!value)return;anchor=el;popup=document.createElement('div');popup.className='koica-scope-popup';popup.setAttribute('role','tooltip');const heading=document.createElement('strong');heading.textContent=el.matches('.koica-title-text')?'발주명':el.matches('.pmc-edit')?'PMC 수행기관':'입찰범위';const content=document.createElement('div');content.textContent=value;popup.append(heading,content);document.body.append(popup);const r=el.getBoundingClientRect(),p=popup.getBoundingClientRect();popup.style.left=Math.max(12,Math.min(r.left,innerWidth-p.width-12))+'px';popup.style.top=Math.max(12,Math.min(r.bottom+5,innerHeight-p.height-12))+'px';popup.addEventListener('mouseenter',()=>clearTimeout(timer));popup.addEventListener('mouseleave',schedule);}\nconst selector='#view-koica .koica-scope, #view-koica .koica-title-text, #view-koica .pmc-edit';\ndocument.addEventListener('mouseover',e=>{const el=e.target.closest?.(selector);if(el)show(el);});\ndocument.addEventListener('mouseout',e=>{if(anchor&&anchor.contains(e.target)&&!anchor.contains(e.relatedTarget))schedule();});\ndocument.addEventListener('focusin',e=>{if(e.target.matches?.(selector))show(e.target);});\ndocument.addEventListener('focusout',e=>{if(e.target===anchor)schedule();});\ndocument.addEventListener('keydown',e=>{if(e.key==='Escape')close();});\ndocument.addEventListener('scroll',e=>{if(!popup?.contains(e.target))close();},true);window.addEventListener('resize',close);\nfunction sync(){document.querySelectorAll(selector).forEach(el=>{if(active())el.tabIndex=0;else el.removeAttribute('tabindex');});if(!active())close();}\nmq.addEventListener('change',sync);new MutationObserver(sync).observe(document.documentElement,{attributes:true,attributeFilter:['data-layout']});sync();\n})();"
    design_css = Path(__file__).with_name('design_v2.css').read_text(encoding='utf-8')
    design_css += '\n' + Path(__file__).with_name('prespec_width.css').read_text(encoding='utf-8')
    prespec_width_js = Path(__file__).with_name('prespec_width.js').read_text(encoding='utf-8')
    design_css += '\n' + Path(__file__).with_name('sheet_width.css').read_text(encoding='utf-8')
    design_css += '\n' + Path(__file__).with_name('web_notes.css').read_text(encoding='utf-8')
    design_css += """
/* Approved home text preview: headings removed; keep all existing home functions. */
#view-home .dashboard-home{padding-top:14px}
#view-home .dashboard-home .market-heading{display:flex;justify-content:flex-end;align-items:center}
.dashboard-home .widget-head h3,.dashboard-home #home-latest .market-sub{font-weight:700!important}
.dashboard-home .widget-head .link-btn{font-size:calc(11.5px - 1pt)!important;font-weight:700!important}
.dashboard-home #latestCount{font-size:calc(12px - 1pt)!important;font-weight:700!important}
.dashboard-home .market-periods button.active{font-weight:700;font-size:calc(12px - 1pt)}
@media(max-width:1024px){#view-home .dashboard-home{padding-top:12px}}
"""
    design_css += """
/* Separate desktop/tablet refresh times into three lines; preserve mobile. */
@media(min-width:641px){
html:not([data-layout="mobile"]) body header .refresh-details summary .refresh-times:not(.refresh-times-short){display:flex!important;flex-direction:column!important;align-items:flex-start;gap:0!important}
html:not([data-layout="mobile"]) body header .refresh-details summary .refresh-times:not(.refresh-times-short)>span{display:block!important;white-space:nowrap}
html:not([data-layout="mobile"]) body header .refresh-details summary .refresh-times:not(.refresh-times-short)>span+span::before{content:none!important}
}
/* Quote-only direct return to the dashboard. The embedded workspace is not reset. */
/* Approved header centering: keep existing font sizes, button geometry and spacing. */
html body header:has(#g2bInstantSearchTrigger) .header-left{align-items:center!important}
html body header:has(#g2bInstantSearchTrigger) .header-left :is(.menu-toggle,#pageTitle,#g2bInstantSearchTrigger){align-self:center!important;margin-block:0!important}
html body header:has(#g2bInstantSearchTrigger) .header-left #pageTitle{position:relative;top:-1px;line-height:var(--portal-height,32px)!important}
"""
    sheet_width_js = Path(__file__).with_name('sheet_width.js').read_text(encoding='utf-8')
    favorites_boot_attr = ' data-favorites-state="loading" data-notes-loading' if live else ''
    if live and admin_client_id:
        favorites_boot_attr += ' data-favorites-admin-required'
        design_css += """
/* Private discovery navigation is closed before the first authentication response. */
html[data-favorites-admin-required]:not([data-favorites-admin]) :is(.nav-btn[data-view="g2b"][data-tab="4"],#favMetric,#home-fav,#panel-4){display:none!important}
html[data-favorites-admin-required]:not([data-favorites-admin]) #view-home .home-summary{grid-template-columns:repeat(3,minmax(0,1fr))}
html[data-favorites-admin-required]:not([data-favorites-admin]) #view-home .home-work{grid-template-areas:"latest latest" "keywords koica"}
@media(max-width:780px){
  html[data-favorites-admin-required]:not([data-favorites-admin]) #view-home .home-summary{grid-template-columns:repeat(2,minmax(0,1fr))}
  html[data-favorites-admin-required]:not([data-favorites-admin]) #view-home .home-work{grid-template-areas:"latest" "keywords" "koica"}
}
"""
    if live:
        design_css += """
/* Saved favorites are restored by stars.js before these private-state views appear. */
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #panel-4 :is(.current-tab-cap,.table-wrap,.progress-view-switch),
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #favMetric :is(.metric-value,.metric-note),
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #home-fav > :not(.widget-head),
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #calGridBody .cal-ev,
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #calSideList { display:none!important; }
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) [data-star],
html:is([data-favorites-state="loading"],[data-favorites-state="error"]) #weeklySummaryBox { visibility:hidden!important; }
html[data-favorites-state="loading"] :is(#favMetric,#home-fav)::after { content:"저장된 목록 확인 중…"; display:block; padding:12px 0; color:var(--muted); font-size:13px; }
html[data-favorites-state="error"] :is(#favMetric,#home-fav)::after { content:"목록 연결을 다시 확인하고 있습니다."; display:block; padding:12px 0; color:var(--muted); font-size:13px; }
#favoritesSyncStatus { margin:10px 0; padding:12px 14px; border:1px solid var(--border); background:var(--card); color:var(--text-sub); font-size:14px; line-height:1.5; }
#favoritesSyncStatus[hidden] { display:none!important; }
"""
    design_css += """
/* Approved mobile/tablet header v2. Desktop styling and existing admin routes are unchanged. */
header .refresh-label-compact,header .refresh-times-short,header .refresh-pop-last{display:none}
#mobileGoogleLoginDialog{width:330px;max-width:calc(100vw - 28px);padding:22px;border:1px solid var(--border);border-radius:12px;background:var(--card);color:var(--text);box-shadow:0 12px 40px #0002}
#mobileGoogleLoginDialog::backdrop{background:#17243b66}
#mobileGoogleLoginDialog h3{margin:0 0 10px;font-size:17px}
#mobileGoogleLoginDialog p{font-size:13px;color:var(--muted);margin:0 0 17px}
#mobileGoogleLoginDialog #mobileGoogleOfficialButton{display:flex;justify-content:center;min-height:40px;margin:16px 0}
#mobileGoogleLoginDialog .mobile-google-close{display:block;margin-left:auto;padding:8px 12px;border:1px solid var(--border);border-radius:6px;background:var(--card);color:var(--text);font:inherit;cursor:pointer}
@media(max-width:1024px), (hover:none) and (pointer:coarse){
html:not([data-layout="pc"]) header[data-google-admin-header]{display:flex;align-items:center;flex-wrap:nowrap;justify-content:space-between;gap:8px;width:100%;min-height:56px;padding:8px 14px}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-left{display:flex;align-items:center;gap:10px;flex:0 1 auto;min-width:0;order:0}
html:not([data-layout="pc"]) header[data-google-admin-header] .header-left #pageTitle{font-size:20px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;line-height:1.25}
html:not([data-layout="pc"]) header[data-google-admin-header] .header-left .menu-toggle{width:34px;height:34px;padding:0;flex:none;border:0;background:transparent;border-radius:7px}
html:not([data-layout="pc"]) header[data-google-admin-header].home-header>.home-search-toggle{display:flex;align-items:center;justify-content:center;order:1;flex:none;width:34px;height:34px;margin:0;padding:0;border:1px solid var(--border);border-radius:7px;background:var(--card)}
html:not([data-layout="pc"]) header[data-google-admin-header]:not(.home-header)>.home-search-toggle{display:none}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-right{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex:1 1 0;min-width:0;width:auto;max-width:100%;flex-wrap:nowrap;margin:0;order:2}
html:not([data-layout="pc"]) header[data-google-admin-header] .admin-refresh{display:none!important}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-details{position:relative;min-width:0;width:auto;max-width:none;text-align:right;flex:0 1 auto}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-details summary{font-size:11px;line-height:1.35;white-space:nowrap;text-align:right}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-status{display:flex;align-items:center;justify-content:flex-end;gap:3px;white-space:nowrap;font-weight:650}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-dot{width:6px;height:6px;margin:0;flex:none}
html:not([data-layout="pc"]) header[data-google-admin-header] #refreshLabel{display:none}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-label-compact{display:inline}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times{display:block;font-size:10px;line-height:1.35;white-space:nowrap;color:var(--muted)}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times span+span::before{content:" · "}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times-short{display:none}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-pop-last{display:block}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-details .refresh-pop{position:absolute;right:0;left:auto;top:calc(100% + 12px);width:278px;max-width:calc(100vw - 24px);min-width:0;white-space:normal;z-index:70}
html:not([data-layout="pc"]) header[data-google-admin-header]>#g2bGoogleAdminBox{display:flex;order:3;align-items:center;justify-content:flex-end;flex:none;gap:0;max-width:none;margin:0;white-space:nowrap}
html:not([data-layout="pc"]) header[data-google-admin-header] #g2bGoogleLoginStatus{position:absolute!important;width:1px!important;height:1px!important;min-width:0!important;max-width:1px!important;padding:0!important;border:0!important;overflow:hidden!important;clip-path:inset(50%);white-space:nowrap!important}
html:not([data-layout="pc"]) header[data-google-admin-header] #g2bGoogleLoginStatus::before{display:none!important}
html:not([data-layout="pc"]) header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout){display:flex;align-items:center;justify-content:center;flex:none;height:34px;min-height:34px;width:76px;min-width:76px;padding:0 10px;border:1px solid #cbd4e1;background:var(--card);border-radius:6px;color:var(--text);font-size:12px;font-weight:700;white-space:nowrap;cursor:pointer}
html:not([data-layout="pc"]) header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout):hover{background:var(--row-hover)}
html:not([data-layout="pc"]) header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout)[hidden]{display:none!important}
html:not([data-layout="pc"]) header[data-google-admin-header]>.home-header-search{display:none!important;position:absolute;left:12px;right:12px;top:calc(100% + 6px);width:auto;max-width:none;min-width:0;height:42px;margin:0;z-index:65;background:var(--card);border:1px solid var(--border);border-radius:8px;box-shadow:0 4px 14px #0001;overflow:hidden}
html:not([data-layout="pc"]) header[data-google-admin-header].home-header.search-open>.home-header-search{display:flex!important}
html:not([data-layout="pc"]) header[data-google-admin-header] .home-header-search input{font-size:16px}
html:not([data-layout="pc"]) header[data-google-admin-header] .home-header-search button{height:40px;width:40px}
}
@media(max-width:640px){
html:not([data-layout="pc"]) header[data-google-admin-header]{padding:7px 9px;gap:6px;min-height:49px}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-left{gap:5px}
html:not([data-layout="pc"]) header[data-google-admin-header] .header-left #pageTitle{font-size:17px;max-width:76px}
html:not([data-layout="pc"]) header[data-google-admin-header] .header-left .menu-toggle{width:28px;height:32px}
html:not([data-layout="pc"]) header[data-google-admin-header].home-header>.home-search-toggle{width:32px;height:32px}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-right{gap:6px}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-status{font-size:10.5px}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times{font-size:10px}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times:not(.refresh-times-short){display:none}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times-short{display:block}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-details{position:static}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-details .refresh-pop{right:9px;left:auto;top:calc(100% + 5px);max-width:calc(100vw - 18px)}
html:not([data-layout="pc"]) header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout){height:33px;min-height:33px;width:73px;min-width:73px;padding:0 8px}
html:not([data-layout="pc"]) header[data-google-admin-header] #g2bGoogleLogout{min-width:73px}
}
@media(max-width:360px){
html:not([data-layout="pc"]) header[data-google-admin-header]{padding:7px;gap:4px}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-left{gap:3px}
html:not([data-layout="pc"]) header[data-google-admin-header] .header-left #pageTitle{font-size:16px;max-width:55px}
html:not([data-layout="pc"]) header[data-google-admin-header]>.header-right{gap:4px}
html:not([data-layout="pc"]) header[data-google-admin-header].home-header>.home-search-toggle{width:30px}
html:not([data-layout="pc"]) header[data-google-admin-header] :is(#g2bMobileLogin,#g2bGoogleLogout){padding:0 6px;width:66px;min-width:66px;font-size:11.5px}
html:not([data-layout="pc"]) header[data-google-admin-header] #g2bGoogleLogout{min-width:66px}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-status{font-size:10px}
html:not([data-layout="pc"]) header[data-google-admin-header] .refresh-times{font-size:9.5px}
}
"""
    page = f'''<!DOCTYPE html>
<html lang="ko"{favorites_boot_attr}>
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
<title>입찰 모니터링 통합 대시보드</title>
{notes_boot}
<style id="dashboardCss">
  :root {{
    --bg: #f2f2f7; --card: #ffffff; --text: #1c1c1e; --text-sub: #3a3a3c; --muted: #8e8e93;
    --border: rgba(60, 60, 67, 0.12); --border-light: rgba(60, 60, 67, 0.07);
    --primary: #007aff; --primary-hover: #0066d6; --indigo: #5856d6; --green: #34c759; --orange: #ff9500; --red: #ff3b30;
    --seg-bg: rgba(118, 118, 128, 0.12);
    --row-alt: #f9f9fb; --row-hover: #f2f7ff; --header-bg: rgba(255, 255, 255, 0.82);
    --shadow: 0 2px 10px rgba(0, 0, 0, 0.045), 0 0 1px rgba(0, 0, 0, 0.06);
  }}
  body.dark {{
    --bg: #000000; --card: #1c1c1e; --text: #f2f2f7; --text-sub: #d1d1d6; --muted: #8e8e93;
    --border: rgba(84, 84, 88, 0.55); --border-light: rgba(84, 84, 88, 0.3);
    --primary: #0a84ff; --primary-hover: #409cff; --indigo: #5e5ce6; --green: #30d158; --orange: #ff9f0a; --red: #ff453a;
    --seg-bg: rgba(118, 118, 128, 0.24);
    --row-alt: #242426; --row-hover: #2c2c2e; --header-bg: rgba(28, 28, 30, 0.82);
    --shadow: 0 2px 12px rgba(0, 0, 0, 0.45);
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; max-width: 100%; overflow-x: hidden; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "Apple SD Gothic Neo", "Pretendard", "Malgun Gothic", sans-serif; background: var(--bg); color: var(--text); min-height: 100vh; -webkit-text-size-adjust: 100%; }}
  .backdrop {{ display: none; position: fixed; inset: 0; background: rgba(0, 0, 0, 0.38); backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px); z-index: 90; }}
  .backdrop.open {{ display: block; }}
  .sidebar {{ position: fixed; top: 0; left: 0; bottom: 0; height: auto; width: 300px; max-width: 100%; background: var(--card); color: var(--text); border-right: 1px solid var(--border); display: flex; flex-direction: column; padding: 16px 12px; transform: translateX(-100%); transition: transform 0.26s cubic-bezier(0.25, 0.8, 0.25, 1); z-index: 100; box-shadow: 6px 0 28px rgba(0,0,0,0.14); }}
  .sidebar.open {{ transform: translateX(0); }}
  .sidebar-head {{ display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 6px 4px 14px; border-bottom: 1px solid var(--border-light); margin-bottom: 12px; }}
  .sidebar .brand {{ white-space: nowrap; flex-shrink: 0; font-size: 16px; font-weight: 800; color: var(--text); letter-spacing: -0.02em; }}
  .close-btn {{ border: none; background: transparent; color: var(--muted); font-size: 24px; cursor: pointer; padding: 2px 6px; border-radius: 8px; }}
  .nav-btn {{ border: none; background: transparent; color: var(--text-sub); text-align: left; padding: 14px 16px; margin-bottom: 5px; font-size: 17px; font-weight: 600; cursor: pointer; border-radius: 12px; transition: all 0.16s ease; }}
  .nav-btn:hover {{ background: var(--seg-bg); color: var(--text); }}
  .nav-btn.active {{ background: rgba(0, 122, 255, 0.15); color: var(--primary); font-size: 17.5px; font-weight: 800; box-shadow: inset 4px 0 0 var(--primary); }}
  body.dark .nav-btn.active {{ background: rgba(10, 132, 255, 0.22); }}
  .sidebar-footer {{ flex-shrink: 0; margin-top: auto; padding-top: 12px; border-top: 1px solid var(--border-light); display: flex; flex-direction:column; align-items:stretch; gap: 4px; }}
  .sidebar {{ overflow-y:auto; }}
  .sidebar > .nav-btn, .sidebar-head, .nav-separator {{ flex-shrink:0; }}
  .sidebar-actions {{ display:flex; flex-shrink:0; align-items:center; gap:2px; }}
  .sidebar-actions .theme-btn {{ padding:5px; border:0; box-shadow:none; }}
  .sidebar-footer .nav-btn {{ margin:0; padding:10px 14px; flex-shrink:0; }}
  .sidebar-footer .nav-btn[data-view="admin"], .sidebar-footer .nav-btn[data-view="admin"] > span {{ font-size:14px; }}
  .sidebar-actions #themeToggle {{ display:inline-flex; align-items:center; justify-content:center; color:var(--text); padding:5px; }}
  #themeToggle .theme-sun {{ display:none; }}
  body.dark #themeToggle .theme-moon {{ display:none; }}
  body.dark #themeToggle .theme-sun {{ display:block; }}
  .admin-sheet-link {{ text-decoration:none; display:flex; align-items:center; gap:8px; }}
  .admin-sheet-link span:last-child {{ margin-left:auto; }}
  [data-admin-only][hidden] {{ display:none!important; }}
  td[data-label="발주기관"], td[data-label="수요기관"], td[data-label="발주/수요기관"] {{ text-align:left!important; }}
  #orgModal {{ z-index:201; }}
  .main {{ width: 100%; max-width: 100%; min-width: 0; overflow-x: hidden; display: flex; flex-direction: column; }}
  header {{ background: var(--header-bg); backdrop-filter: blur(20px); -webkit-backdrop-filter: blur(20px); color: var(--text); border-bottom: 1px solid var(--border); padding: 14px 22px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; width: 100%; position: sticky; top: 0; z-index: 50; }}
  .header-left {{ display: flex; align-items: center; gap: 14px; }}
  .menu-toggle, .theme-btn {{ border: 1px solid var(--border); background: var(--card); color: var(--text); font-size: 16px; line-height: 1; padding: 8px 11px; border-radius: 12px; cursor: pointer; box-shadow: 0 1px 2px rgba(0,0,0,0.04); transition: transform 0.12s; flex-shrink: 0; }}
  .menu-toggle:active, .theme-btn:active {{ transform: scale(0.95); }}
  header h1 {{ margin: 0; font-size: 22px; font-weight: 800; letter-spacing: -0.025em; }}
  .header-right {{ display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }}
  header .meta {{ font-size: 11.5px; color: var(--muted); text-align: right; line-height: 1.4; }}
  .sheet-btn {{ display: inline-block; padding: 9px 14px; background: var(--primary); color: #fff !important; text-decoration: none; border-radius: 12px; font-size: 13px; font-weight: 700; white-space: nowrap; box-shadow: 0 2px 8px rgba(0,122,255,0.28); transition: background 0.15s; }}
  .sheet-btn:hover {{ background: var(--primary-hover); }}
  .view {{ display: none; width: 100%; max-width: 100%; overflow-x: hidden; }}
  .view.active {{ display: block; }}
  .home-search-bar {{ display: flex; gap: 10px; padding: 18px 22px 6px; }}
  .home-search-bar input {{ flex: 1; min-width: 0; padding: 12px 16px; border: 1px solid var(--border); border-radius: 14px; font-size: 14.5px; background: var(--card); color: var(--text); box-shadow: var(--shadow); outline: none; }}
  .home-search-bar button {{ padding: 0 22px; border: none; border-radius: 14px; background: var(--primary); color: #fff; font-size: 14px; font-weight: 700; cursor: pointer; white-space: nowrap; box-shadow: 0 2px 8px rgba(0,122,255,0.25); }}
  .home-split {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; padding: 0 22px 26px; align-items: stretch; }}
  .home-col {{ display: flex; flex-direction: column; gap: 16px; min-width: 0; }}
  .home-sub-split {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; min-width: 0; }}
  .home-widget {{ background: var(--card); border-radius: 18px; padding: 18px; min-width: 0; box-shadow: var(--shadow); }}
  .widget-fill {{ flex: 1; display: flex; flex-direction: column; }}
  .widget-head {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 12px; padding-bottom: 9px; border-bottom: 1px solid var(--border-light); }}
  .widget-head h3 {{ margin: 0; font-size: 15.5px; font-weight: 700; color: var(--text); letter-spacing: -0.015em; }}
  .link-btn {{ border: none; background: transparent; color: var(--primary); font-size: 12.5px; font-weight: 600; cursor: pointer; padding: 2px 4px; }}
  .home-item {{ display: flex; align-items: flex-start; gap: 10px; padding: 10px 0; border-bottom: 1px solid var(--border-light); }}
  .home-item:last-child {{ border-bottom: none; }}
  .home-item-body {{ min-width: 0; flex: 1; }}
  .home-item-title {{ font-size: 13.5px; font-weight: 600; color: var(--text); line-height: 1.4; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  .home-item-sub {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}
  .legend-row {{ display: flex; gap: 12px; font-size: 11.5px; color: var(--muted); margin-bottom: 10px; }}
  .lg-dot {{ display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 4px; }}
  .lg-plan {{ background: #8e8e93; }}
  .lg-pre {{ background: #ff9500; }}
  .lg-bid {{ background: #007aff; }}
  .bar-row {{ margin-bottom: 11px; }}
  .bar-label {{ display: flex; justify-content: space-between; font-size: 12px; color: var(--text-sub); margin-bottom: 5px; gap: 8px; }}
  .bar-track {{ height: 9px; background: var(--seg-bg); border-radius: 999px; overflow: hidden; }}
  .bar-track.stacked {{ display: flex; gap: 1.5px; }}
  .bar-seg {{ height: 100%; }}
  .bar-fill {{ height: 100%; background: var(--primary); border-radius: 999px; }}
  .bar-fill.indigo {{ background: var(--indigo); }}
  .status-pill-row {{ display: flex; justify-content: space-between; align-items: center; padding: 8px 0; border-bottom: 1px solid var(--border-light); font-size: 13.5px; font-weight: 600; }}
  #weeklySummaryBox {{ width: 100%; flex: 1; min-height: 185px; padding: 14px; border: 1px solid var(--border); border-radius: 12px; font-size: 12.5px; line-height: 1.55; font-family: inherit; resize: vertical; background: var(--row-alt); color: var(--text); }}

  .toolbar {{ background: var(--header-bg); backdrop-filter: blur(18px); -webkit-backdrop-filter: blur(18px); padding: 12px 22px; border-bottom: 1px solid var(--border); display: flex; flex-wrap: wrap; gap: 12px; align-items: center; width: 100%; max-width: 100%; }}
  .tabs-scroll {{ display: inline-flex; flex-wrap: wrap; gap: 4px; align-items: center; background: var(--seg-bg); padding: 4px; border-radius: 14px; max-width: 100%; }}
  .tab-btn {{ border: none; background: transparent; color: var(--muted); padding: 8px 13px; border-radius: 10px; font-size: 13px; cursor: pointer; font-weight: 600; white-space: nowrap; flex-shrink: 0; transition: all 0.2s cubic-bezier(0.25, 0.8, 0.25, 1); }}
  .tab-btn:hover {{ color: var(--text); }}
  .tab-btn .cnt {{ display: inline-block; margin-left: 4px; padding: 1px 6px; border-radius: 999px; font-size: 11px; background: rgba(142,142,147,0.16); color: inherit; }}
  .tab-btn.active {{ background: var(--primary); color: #fff; font-weight: 700; transform: scale(1.03); box-shadow: 0 3px 10px rgba(0, 122, 255, 0.35); }}
  .tab-btn.active .cnt {{ background: rgba(255, 255, 255, 0.26); color: #fff; }}
  .current-tab-cap {{ font-size: 12.5px; color: var(--muted); margin: 0 2px 10px; }}
  .current-tab-cap strong {{ color: var(--primary); }}

  .filters {{ margin-left: auto; display: flex; gap: 8px; flex-wrap: wrap; }}
  .unified-search-row {{display:flex;align-items:stretch;gap:8px;flex:0 1 360px;width:360px;min-width:260px;max-width:100%;}}
  .extra-list-toolbar > .unified-search-row {{margin-left:auto;}}

  .unified-search-row > input[type="search"] {{flex:1 1 0!important;width:0!important;min-width:0!important;box-sizing:border-box;}}
  .unified-search-row > button.period-search {{flex:0 0 auto;min-width:54px;padding:0 12px;box-sizing:border-box;font-size:13px;}}
  @media(max-width:1024px) {{
    .unified-search-row {{flex:0 0 100%;width:100%;min-width:0;}}
    .extra-list-toolbar > .unified-search-row {{margin-left:0;}}

    .unified-search-row > input[type="search"],.unified-search-row > button.period-search {{height:34px!important;min-height:34px!important;}}
  }}

  .notice-searchbar {{padding:10px 0;border-radius:0;background:transparent;backdrop-filter:none;}}
  .notice-filters {{margin-left:0;width:100%;align-items:center;}}
  .notice-filters label {{display:flex;align-items:center;gap:4px;font-size:13px;white-space:nowrap;}}
  .notice-check-status {{font-size:11px;color:var(--muted);}}
  @media(max-width:1024px) {{
    .notice-filters > select,.notice-filters > .period-controls {{flex:1;min-width:0;}}
    .notice-filters .period-controls select {{width:100%;}}

    .notice-filters label {{order:1;}}
    .notice-filters #noticeCount {{order:2;font-size:12px;}}
    .notice-searchbar {{padding:0 0 8px;gap:4px;}}
  }}

  input[type="search"], select {{ padding: 8px 12px; border: 1px solid var(--border); border-radius: 11px; font-size: 13px; background: var(--card); color: var(--text); }}
  input[type="search"] {{ width: 210px; }}
  .kw-banner {{ background: var(--card); border-radius: 14px; padding: 13px 16px; margin-bottom: 12px; box-shadow: var(--shadow); }}
  .kw-row {{ display:grid; grid-template-columns: 150px minmax(0,1fr); align-items:center; gap:8px; margin-bottom:8px; overflow-wrap:anywhere; }}
  .kw-row + .kw-row {{ border-top:1px solid var(--border); padding-top:8px; }}
  @media(max-width:640px) {{ .kw-row {{ grid-template-columns: minmax(0,1fr); }} }}
  .kw-banner-title {{ font-size: 12.5px; font-weight: 700; color: var(--text); }}
  .kw-chips {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  .kw-chip {{ display: inline-block; padding: 4px 10px; background: rgba(0,122,255,0.1); color: var(--primary); border-radius: 999px; font-size: 12px; font-weight: 600; }}
  .kw-chip.ex {{ background: rgba(255,59,48,0.1); color: var(--red); }}
  .panel {{ display: none; padding: 14px 22px; width: 100%; max-width: 100%; }}
  .panel.active {{ display: block; }}
  .panel-pad {{ padding: 14px 22px; width: 100%; max-width: 100%; }}
  .table-wrap {{ width: 100%; max-width: 100%; background: var(--card); border-radius: 16px; overflow-x: auto; overflow-y: auto; max-height: calc(100vh - 190px); box-shadow: var(--shadow); -webkit-overflow-scrolling: touch; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12.5px; }}
  thead th {{ position: sticky; top: 0; background: var(--row-alt); color: var(--muted); font-weight: 700; padding: 11px 10px; border-bottom: 1px solid var(--border); white-space: nowrap; z-index: 1; text-align: center; }}
  thead th.sortable {{ cursor: pointer; user-select: none; }}
  tbody td {{ padding: 10px; border-bottom: 1px solid var(--border-light); vertical-align: middle; color: var(--text); }}
  tbody tr:nth-child(even) {{ background: var(--row-alt); }}
  tbody tr:hover {{ background: var(--row-hover); }}
  tbody tr.hl-row {{ background: rgba(255, 204, 0, 0.14) !important; }}
  .ctr {{ text-align: center; white-space: nowrap; }}
  .num {{ text-align: right; white-space: nowrap; font-variant-numeric: tabular-nums; }}
  .bid-link {{ color: inherit; text-decoration: none; font-weight: 600; cursor: pointer; }}
  .bid-link:hover {{ color: var(--primary); text-decoration: underline; }}
  .is-read {{ opacity: 0.45 !important; }}
  .ext-ico {{ margin-left: 4px; font-size: 11px; color: var(--muted); font-weight: 700; }}
  .copy-btn, .org-btn {{ margin-left: 6px; padding: 2px 8px; font-size: 10.5px; border: 1px solid var(--border); background: var(--row-alt); color: var(--primary); font-weight: 600; border-radius: 7px; cursor: pointer; vertical-align: middle; white-space: nowrap; }}
  .notice-layout button.org-btn.notice-history-btn {{ margin-left: 6px; padding: 2px 8px; font-size: 10.5px; line-height: normal; height: auto; min-height: 0; }}
  .copy-btn.big {{ padding: 6px 12px; font-size: 12px; background: var(--primary); color: #fff; border-color: var(--primary); border-radius: 9px; }}
  .new-badge {{ display: inline-block; margin-right: 5px; padding: 2px 6px; font-size: 10px; font-weight: 800; color: #fff; background: var(--red); border-radius: 6px; vertical-align: middle; }}
  .amend-badge {{ display: inline-block; margin-left: 4px; padding: 2px 6px; font-size: 10px; font-weight: 700; color: #c2410c; background: #ffedd5; border-radius: 5px; }}
  .dday {{ display: inline-block; margin-left: 4px; padding: 2px 7px; border-radius: 6px; font-size: 10.5px; font-weight: 700; }}
  .d-urgent {{ background: rgba(255,59,48,0.14); color: var(--red); }}
  .d-soon {{ background: rgba(255,149,0,0.16); color: #c2410c; }}
  .d-normal {{ background: var(--seg-bg); color: var(--text-sub); }}
  .d-end {{ background: var(--seg-bg); color: var(--muted); }}
  .st-badge {{ display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; white-space: nowrap; }}
  .st-quote {{ background: rgba(0,122,255,0.14); color: var(--primary); }}
  .st-check {{ background: rgba(255,149,0,0.16); color: #c96a00; }}
  .st-lock {{ background: rgba(255,59,48,0.14); color: var(--red); }}
  .st-bid {{ background: rgba(52,199,89,0.16); color: #1b8a3b; }}
  .st-hold {{ background: var(--seg-bg); color: var(--text-sub); }}
  .st-drop {{ background: var(--seg-bg); color: var(--muted); }}
  .dl-btn {{ display: inline-block; padding: 5px 10px; background: var(--primary); color: #fff !important; text-decoration: none; border-radius: 8px; font-size: 11px; font-weight: 600; white-space: nowrap; }}
  .spec-links {{ display: flex; gap: 4px; flex-wrap: nowrap; white-space: nowrap; align-items: center; justify-content: flex-start; }}
  .empty {{ text-align: center; padding: 36px; color: var(--muted); }}
  .info-card {{ margin: 16px 22px; padding: 22px; background: var(--card); border-radius: 18px; line-height: 1.65; box-shadow: var(--shadow); }}
  .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(175px, 1fr)); gap: 12px; padding: 14px 22px; }}
  .kpi-card {{ background: var(--card); border-radius: 16px; padding: 16px; box-shadow: var(--shadow); border-left: 4px solid var(--muted); }}
  .kpi-card.indigo {{ border-left-color: var(--indigo); }}
  .kpi-card.blue {{ border-left-color: var(--primary); }}
  .kpi-card.green {{ border-left-color: var(--green); }}
  .kpi-card.amber {{ border-left-color: var(--orange); }}
  .kpi-label {{ font-size: 12px; color: var(--muted); font-weight: 600; margin-bottom: 6px; }}
  .kpi-val {{ font-size: 22px; font-weight: 800; color: var(--text); letter-spacing: -0.025em; }}
  .kpi-val span {{ font-size: 12.5px; font-weight: 600; color: var(--muted); }}
  .stat-grid, .admin-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(260px, 1fr)); gap: 16px; padding: 16px 22px; }}
  .stat-panel, .admin-card {{ background: var(--card); border-radius: 18px; padding: 20px; box-shadow: var(--shadow); }}
  .admin-card {{ display: flex; flex-direction: column; gap: 10px; }}
  .admin-card h3, .stat-panel h3 {{ margin: 0 0 8px; font-size: 15.5px; color: var(--text); }}
  .admin-card p {{ margin: 0; font-size: 13px; color: var(--muted); flex: 1; }}
  .admin-btn {{ display: inline-block; text-align: center; padding: 11px 14px; border-radius: 12px; font-size: 13.5px; font-weight: 700; text-decoration: none; }}
  .admin-btn.primary {{ background: var(--primary); color: #fff !important; }}
  .admin-btn.green {{ background: var(--green); color: #fff !important; }}
  .admin-btn.amber {{ background: var(--orange); color: #fff !important; }}
  #view-admin [data-admin-locked][hidden] {{ display:none!important; }}
  #view-admin .admin-btn[data-admin-locked] {{ border:1px solid var(--border); background:var(--row-hover); color:var(--muted); cursor:not-allowed; opacity:0.85; }}
  @media(max-width:640px) {{ #view-admin .admin-grid {{ grid-template-columns:minmax(0,1fr); padding:12px 14px; gap:12px; }} #view-admin .admin-card {{ padding:16px; }} }}

  .cal-layout {{ display: grid; grid-template-columns: 1fr 310px; gap: 16px; padding: 16px 22px 24px; min-height: calc(100vh - 96px); }}
  .cal-main-card, .cal-side-card {{ background: var(--card); border-radius: 18px; padding: 18px; box-shadow: var(--shadow); display: flex; flex-direction: column; min-width: 0; }}
  .cal-toolbar {{ display: flex; align-items: center; justify-content: space-between; margin-bottom: 14px; gap: 10px; }}
  .cal-nav {{ display: flex; align-items: center; gap: 6px; }}
  .cal-nav button {{ border: 1px solid var(--border); background: var(--row-alt); color: var(--text); padding: 6px 12px; border-radius: 10px; font-size: 13px; font-weight: 700; cursor: pointer; }}
  .cal-grid-table {{ width: 100%; border-collapse: collapse; table-layout: fixed; flex: 1; height: calc(100vh - 210px); }}
  .cal-grid-table th {{ padding: 8px; font-size: 12px; color: var(--muted); border-bottom: 1px solid var(--border); }}
  .cal-grid-table th.sun {{ color: var(--red); }}
  .cal-grid-table th.sat {{ color: var(--primary); }}
  .cal-grid-table td {{ vertical-align: top; padding: 7px; border: 1px solid var(--border-light); height: 110px; }}
  .cal-day-num {{ display: inline-flex; align-items: center; justify-content: center; width: 24px; height: 24px; font-size: 12.5px; font-weight: 700; border-radius: 50%; margin-bottom: 4px; }}
  .cal-day-num.sun {{ color: var(--red); }}
  .cal-day-num.sat {{ color: var(--primary); }}
  .cal-day-num.today {{ background: var(--primary); color: #fff !important; }}
  .cal-ev {{ font-size: 10.5px; background: rgba(0,122,255,0.12); color: var(--primary); border-radius: 6px; padding: 3px 6px; margin-bottom: 3px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; }}
  .cal-side-item {{ padding: 10px 0; border-bottom: 1px solid var(--border-light); }}
  .cal-side-item:last-child {{ border-bottom: none; }}

  .modal-bg {{ display: none; position: fixed; inset: 0; background: rgba(0,0,0,0.45); backdrop-filter: blur(4px); -webkit-backdrop-filter: blur(4px); z-index: 200; align-items: center; justify-content: center; padding: 16px; }}
  .modal-bg.open {{ display: flex; }}
  .modal-box {{ background: var(--card); color: var(--text); border-radius: 20px; max-width: 560px; width: 100%; max-height: 82vh; overflow-y: auto; padding: 22px; box-shadow: 0 24px 48px rgba(0,0,0,0.28); }}
  .modal-box h3 {{ margin: 0 0 12px; font-size: 18px; font-weight: 800; }}
  .modal-close {{ float: right; border: none; background: var(--seg-bg); width: 28px; height: 28px; border-radius: 50%; font-size: 18px; cursor: pointer; color: var(--text-sub); line-height: 1; }}
  .org-stat-box {{ background: var(--row-alt); border-radius: 12px; padding: 12px 14px; margin-bottom: 14px; font-size: 13px; line-height: 1.6; }}
  .org-detail-item {{ padding: 10px 0; border-bottom: 1px solid var(--border-light); font-size: 12.5px; line-height: 1.5; }}
  .org-detail-item:last-child {{ border-bottom: none; }}
  .muted {{ color: var(--muted); font-size: 12px; }}

  .share-notice {{
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 10px 14px;
    margin-bottom: 10px;
    border-radius: 12px;
    font-size: 12.5px;
    line-height: 1.45;
    box-shadow: var(--shadow);
  }}
  .share-notice.warn {{
    background: rgba(255, 149, 0, 0.14);
    border: 1px solid rgba(255, 149, 0, 0.35);
    color: var(--text);
  }}
  .share-notice.ok {{
    background: rgba(52, 199, 89, 0.12);
    border: 1px solid rgba(52, 199, 89, 0.32);
    color: var(--text);
  }}
  .share-notice-tag {{
    flex-shrink: 0;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    font-weight: 800;
  }}
  .share-notice.warn .share-notice-tag {{
    background: var(--orange);
    color: #fff;
  }}
  .share-notice.ok .share-notice-tag {{
    background: var(--green);
    color: #fff;
  }}

  /* 맨 위로 플로팅 버튼 (↑) */
  .scroll-top-btn {{
    position: fixed;
    right: 16px;
    bottom: 22px;
    width: 42px;
    height: 42px;
    border-radius: 50%;
    border: 1px solid var(--border);
    background: var(--card);
    color: var(--primary);
    font-size: 18px;
    font-weight: 800;
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.16);
    cursor: pointer;
    z-index: 80;
    display: flex;
    align-items: center;
    justify-content: center;
    opacity: 0;
    pointer-events: none;
    transform: translateY(10px);
    transition: opacity 0.18s ease, transform 0.18s ease;
  }}
  .scroll-top-btn.show {{
    opacity: 1;
    pointer-events: auto;
    transform: translateY(0);
  }}

  @media (max-width: 960px) {{
    .home-split, .home-sub-split, .cal-layout {{ grid-template-columns: 1fr; }}
    .cal-grid-table {{ height: auto; }}
  }}
  @media (max-width: 1024px) {{
    header {{
      position: fixed;
      top: 0;
      left: 0;
      right: 0;
      z-index: 60;
      padding: 10px 14px;
      gap: 4px;
    }}
    .main {{
      padding-top: var(--header-h, 86px);
    }}
    header h1 {{ font-size: 18px; }}
    .header-right {{ width: 100%; justify-content: flex-start; }}
    header .meta {{ font-size: 10px; line-height: 1.25; text-align: left; }}
    .home-search-bar {{ padding: 12px 14px 0; }}
    .kpi-grid {{ padding: 12px 14px; grid-template-columns: 1fr 1fr; gap: 8px; }}
    .kpi-card {{ padding: 13px; }}
    .kpi-val {{ font-size: 18px; }}
    .home-split {{ padding: 0 14px 18px; gap: 12px; }}
    .toolbar {{ padding: 10px 14px; gap: 8px; flex-direction: column; align-items: stretch; }}
    .tabs-scroll {{ display: flex; flex-wrap: nowrap; overflow-x: auto; width: 100%; max-width: 100%; scrollbar-width: none; }}
    .tabs-scroll::-webkit-scrollbar {{ display: none; }}
    .tab-btn {{ padding: 7px 11px; font-size: 12px; }}
    .filters {{ margin-left: 0; width: 100%; }}
    select {{ flex: 1; min-width: 0; font-size: 12px; padding: 7px 6px; }}
    input[type="search"] {{ width: 100%; font-size: 13px; padding: 8px 10px; }}
    .panel, .panel-pad, .cal-layout {{ padding: 10px 14px; }}
    .share-notice {{ flex-wrap: wrap; font-size: 12px; padding: 9px 12px; }}
    .table-wrap {{ background: transparent; box-shadow: none; max-height: none; overflow: visible; }}
    table.card-table, table.card-table thead, table.card-table tbody, table.card-table th, table.card-table td, table.card-table tr {{ display: block; width: 100%; }}
    table.card-table thead {{ display: none; }}
    table.card-table tbody tr {{
      display: block;
      margin-bottom: 8px;
      padding: 8px 10px;
      border-radius: 10px;
      border: 1px solid var(--border);
      background: var(--card);
    }}
    table.card-table tbody td {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 2.5px 2px;
      font-size: 12px;
      line-height: 1.3;
      border-bottom: none;
    }}
    table.card-table tbody td[data-label="발주기관"],
    table.card-table tbody td[data-label="수요기관"],
    table.card-table tbody td[data-label="발주/수요기관"],
    table.card-table tbody td[data-label="의견등록마감일"],
    table.card-table tbody td[data-label="마감일시"],
    table.card-table tbody td[data-label="마감/발주시기"] {{
      flex-wrap: nowrap;
      gap: 8px;
    }}
    table.card-table tbody td[data-label="발주기관"] .org-val,
    table.card-table tbody td[data-label="수요기관"] .org-val,
    table.card-table tbody td[data-label="발주/수요기관"] .org-val {{ flex:1; min-width:0; text-align:left; overflow-wrap:anywhere; }}
    table.card-table tbody td[data-label="의견등록마감일"] .date-val,
    table.card-table tbody td[data-label="마감일시"] .date-val,
    table.card-table tbody td[data-label="마감/발주시기"] .date-val {{
      margin-left: auto;
      text-align: right;
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }}
    table.card-table tbody td[data-label="발주기관"] > .org-btn,
    table.card-table tbody td[data-label="수요기관"] > .org-btn,
    table.card-table tbody td[data-label="발주/수요기관"] > .org-btn,
    table.card-table tbody td[data-label="의견등록마감일"] > .dday,
    table.card-table tbody td[data-label="마감일시"] > .dday,
    table.card-table tbody td[data-label="마감/발주시기"] > .dday {{
      flex-shrink: 0;
    }}
    table.card-table tbody td::before {{
      content: attr(data-label);
      flex-shrink: 0;
      font-size: 11px;
      font-weight: 600;
      color: var(--muted);
      margin-right: 8px;
    }}
    table.card-table tbody td.card-title {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 8px;
      text-align: left !important;
      font-size: 14.5px;
      font-weight: 700;
      line-height: 1.35;
      padding: 5px 2px 6px 2px;
      margin: 2px 0 4px 0;
      border-bottom: 1px solid var(--border-light);
      color: var(--text);
    }}
    table.card-table tbody td[data-label="발주기관"] .org-val,
    table.card-table tbody td[data-label="1순위 낙찰업체"] .company-val {{
      flex: 1; min-width: 0; text-align: right; overflow-wrap: anywhere;
    }}
    table.card-table tbody td[data-label="1순위 낙찰업체"] > .org-btn {{ flex-shrink: 0; }}
    table.card-table tbody td.card-title::before {{ display: none; }}
    table.card-table tbody td.card-title > .new-badge {{
      flex: 0 0 auto;
      margin: 0;
      line-height: 1.35;
      margin-top: 1px;
    }}
    table.card-table tbody td.card-title > .read-target {{
      flex: 1 1 auto;
      min-width: 0;
      text-align: left;
      overflow-wrap: anywhere;
    }}
    table.card-table tbody td.card-title button {{
      flex-shrink: 0;
      margin-top: 1px;
    }}
    table.card-table tbody td[data-label="규격서첨부"] {{
      justify-content: flex-end;
      flex-wrap: wrap;
      gap: 5px;
    }}
    table.card-table tbody td[data-label="규격서첨부"]::before {{
      margin-right: auto;
    }}
    .pager {{
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 10px;
      padding: 12px 0 28px 0;
    }}
    .load-more-btn {{
      width: 100%;
      max-width: 360px;
      border: 1px solid var(--primary);
      background: var(--card);
      color: var(--primary);
      padding: 11px 16px;
      border-radius: 12px;
      font-size: 13.5px;
      font-weight: 700;
      cursor: pointer;
      box-shadow: var(--shadow);
    }}
    .load-more-btn:active {{
      transform: scale(0.98);
    }}
    .pager-info {{
      font-size: 11.5px;
      color: var(--muted);
    }}
    table.card-table tbody td[data-label="발굴 등록"]:empty {{ display: none; }}
    .cal-grid-table td {{ height: 68px; padding: 4px; }}
  }}

  .home-header-search, .home-search-toggle {{ display:none; }}
  header.home-header .home-header-search, .work-heading .home-header-search {{ display:flex; align-items:center; flex:0 1 290px; min-width:180px; height:36px; margin-left:auto; border:1px solid var(--border); border-radius:9px; background:var(--card); overflow:hidden; }}
  .home-header-search input {{ width:100%; min-width:0; flex:1; padding:7px 10px; border:0; outline:none; background:transparent; color:var(--text); font:inherit; font-size:12px; }}
  .home-header-search:focus-within {{ outline:2px solid var(--primary); outline-offset:1px; }}
  .home-header-search button, .home-search-toggle {{ background:transparent; border:0; color:var(--text-sub); cursor:pointer; align-items:center; justify-content:center; flex-shrink:0; }}
  .home-header-search button {{ display:flex; width:36px; height:34px; }}
  .home-summary {{ display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); margin:16px 22px 0; padding:13px 0; background:var(--card); border-radius:14px; box-shadow:var(--shadow); }}
  .home-metric {{ display:flex; flex-direction:column; justify-content:center; align-items:center; min-width:0; padding:4px 10px; gap:3px; border:0; border-right:1px solid var(--border); background:transparent; color:var(--text); font:inherit; cursor:pointer; text-align:center; }}
  .home-metric:last-child {{ border-right:0; }}
  .home-metric:hover {{ background:var(--row-hover); }}
  .home-metric:focus-visible {{ outline:2px solid var(--primary); outline-offset:-2px; }}
  .metric-label {{ color:var(--muted); font-size:12px; font-weight:600; line-height:1.4; }}
  .metric-value {{ color:var(--text); font-size:24px; font-weight:800; line-height:1.2; font-variant-numeric:tabular-nums; }}
  .metric-value span {{ color:var(--muted); font-size:12px; font-weight:500; margin-left:3px; }}
  .metric-note {{ color:var(--muted); font-size:10.5px; line-height:1.3; }}
  @media(max-width:1024px) {{
    .home-summary {{ margin:12px 14px 0; padding:10px 0; }}
    .home-metric {{ padding:4px 5px; }}
    .metric-value {{ font-size:21px; }}
    header.home-header .home-header-search {{ flex:0 1 270px; }}
  }}
  @media(max-width:640px) {{
    header.home-header .header-left {{ gap:9px; min-width:0; }}
    header.home-header h1 {{ font-size:17px; }}
    header.home-header .home-search-toggle {{ display:flex; width:38px; height:38px; margin-left:auto; border:1px solid var(--border); border-radius:10px; background:var(--card); }}
    header.home-header .home-header-search {{ display:none; flex:1 0 100%; height:38px; min-width:0; margin:4px 0; }}
    header.home-header.search-open .home-header-search {{ display:flex; }}
    .home-header-search input {{ font-size:16px; }}
    .home-summary {{ grid-template-columns:repeat(6,minmax(0,1fr)); padding:10px 10px 5px; }}
    .home-metric {{ grid-column:span 2; padding:5px 3px 10px; }}
    .home-metric:nth-child(3) {{ border-right:0; }}
    .home-metric:nth-child(n+4) {{ grid-column:span 3; border-top:1px solid var(--border); flex-direction:row; align-items:center; justify-content:center; gap:7px; padding:10px 3px 6px; }}
    .metric-label {{ font-size:11px; }}
    .metric-value {{ font-size:22px; }}
    .home-metric:nth-child(n+4) .metric-value {{ font-size:17px; }}
    .metric-note {{ display:none; }}
  }}

  .dashboard-home {{ padding: 0 22px 26px; }}
  .dashboard-home h2 {{ font-size:18px; margin:18px 0 12px; letter-spacing:-.02em; }}
  .dashboard-pair {{ display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:16px; align-items:stretch; }}
  .dashboard-kpis {{ grid-template-columns:repeat(5,minmax(0,1fr)); }}
  .dashboard-kpis .kpi-card {{ text-align:left; cursor:pointer; min-width:0; color:var(--text); font:inherit; border-top:0; border-right:0; border-bottom:0; }}
  .dashboard-kpis .kpi-card:hover {{ outline:1px solid var(--primary); }}
  .home-action-item {{ gap:10px; }}
  .home-star {{ color:var(--muted); font-size:23px; text-decoration:none!important; line-height:1; display:inline-flex; align-items:center; justify-content:center; min-width:30px; min-height:32px; }}
  button.home-star {{ background:none; padding:0; border:0; cursor:pointer; }}
  button.home-star:disabled {{ opacity:1; cursor:default; }}
  #starRetry {{ margin:0 4px 6px 0; padding:8px 12px; font-size:13px; }}
  #starMessage {{ position:fixed; bottom:24px; left:50%; transform:translateX(-50%); background:#182435; color:white; padding:12px 18px; border-radius:12px; z-index:10000; width:max-content; max-width:90vw; font-size:14px; }}
  .home-star.registered {{ color:#d29b10; }}
  .home-title-link {{ display:inline; padding:0; background:none; border:0; text-align:left; color:var(--text); text-decoration:none; font:inherit; font-size:14px; font-weight:600; line-height:1.5; overflow-wrap:anywhere; cursor:pointer; }}
  .home-title-link:hover {{ color:var(--text); text-decoration:none; }}
  .home-item-meta, .home-item-foot {{ display:flex; align-items:center; flex-wrap:wrap; gap:7px; margin:3px 0; }}
  .home-due {{ margin-left:auto; }}
  .home-item-foot {{ font-size:11.5px; color:var(--muted); }}
  .home-item-foot strong {{ color:var(--text); font-size:13px; }}
  .home-keyword {{ background:var(--seg-bg); padding:2px 5px; border-radius:4px; }}
  .home-empty {{ padding:18px 0; }}
  .home-fold summary {{ cursor:pointer; font-weight:700; color:var(--text); padding:7px 0; }}
  .home-work .home-widget, #latestEligibleList {{ display:flex; flex-direction:column; }}
  #latestEligibleList {{ flex:1; }}
  .home-toggle {{ margin-top:auto; min-height:42px; background:none; border:0; font:inherit; font-size:13px; font-weight:700; color:var(--primary); cursor:pointer; }}
  .home-toggle::after {{ content:""; display:inline-block; width:6px; height:6px; margin:0 0 3px 8px; border:solid currentColor; border-width:0 1.5px 1.5px 0; transform:rotate(45deg); }}
  .home-toggle[aria-expanded="true"]::after {{ transform:rotate(225deg); margin-bottom:0; }}
  .home-fold {{ margin-top:16px; }}
  .market-counts {{ display:flex; background:var(--card); border-radius:12px; margin-bottom:16px; }}
  .market-counts button {{ flex:1; border:0; border-right:1px solid var(--border-light); background:none; color:var(--text); padding:12px; cursor:pointer; font:inherit; }}
  .market-counts button:last-child {{ border:0; }}
  .home-note {{ font-size:11.5px; color:var(--muted); }}
  #homeDetailStage {{ margin-bottom:8px; font-size:12px; }}
  .home-detail-row {{ display:grid; grid-template-columns:110px 1fr; gap:10px; padding:10px 0; border-top:1px solid var(--border-light); overflow-wrap:anywhere; font-size:13px; }}
  .home-detail-row span:first-child {{ color:var(--muted); }}
  #home-due,#home-latest {{ scroll-margin-top:120px; }}
  @media(max-width:1024px) {{ .dashboard-home {{ padding:0 14px 18px; }} .dashboard-kpis {{ grid-template-columns:repeat(3,minmax(0,1fr)); }} .dashboard-pair {{ gap:12px; }} }}
  @media(max-width:640px) {{ .dashboard-kpis {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .dashboard-kpis .kpi-card:last-child {{ grid-column:1/-1; }} .dashboard-pair {{ grid-template-columns:minmax(0,1fr); }} .dashboard-home h2 {{ font-size:16px; }} .home-action-item .home-star {{ min-width:36px; min-height:40px; }} .market-counts button {{ font-size:11px; padding:9px 3px; }} .market-counts b {{ display:block; font-size:16px; }} }}

{THEME_CSS}
{design_css}
@media (max-width:1024px), (pointer:coarse) {{
  html:not([data-layout="pc"]) #sidebar {{
    bottom:auto; height:100vh; height:100dvh; max-height:100dvh;
    padding-bottom:max(16px, env(safe-area-inset-bottom, 0px));
    overflow-y:auto; overscroll-behavior-y:contain; -webkit-overflow-scrolling:touch;
  }}
  html:not([data-layout="pc"]) #adminMenuFooter {{
    margin-top:6px; padding-top:6px; flex-shrink:0;
  }}
  html:not([data-layout="pc"]) #adminMenuFooter .nav-btn {{
    margin:2px 0; padding:10px 12px;
  }}
  html:not([data-layout="pc"]) #adminMenuFooter .nav-btn,
  html:not([data-layout="pc"]) #adminMenuFooter .nav-btn > span {{font-size:14px;}}
}}
.new-badge[hidden] {{ display:none!important; }}
html[data-restoring-view] body {{opacity:0!important;}}
</style>
<script>
if(location.hash&&location.hash!=='#home'){{document.documentElement.setAttribute('data-restoring-view','');window.addEventListener('DOMContentLoaded',()=>{{requestAnimationFrame(()=>document.documentElement.removeAttribute('data-restoring-view'));}},{{once:true}});}}
function layoutCssForMode(css, mode) {{
  if(mode!=='pc'&&mode!=='mobile')return css;
  const width=mode==='pc'?1440:420;
  return css.replace(/@media\\s*([^\\x7b]+)(?=\\x7b)/g,(all,query)=>{{
    if(!/\\((?:min|max)-width:/.test(query))return all;
    const branches=query.split(',').map(branch=>{{
      const checks=[...branch.matchAll(/\\((min|max)-width:\\s*(\\d+)px\\)/g)];
      if(!checks.length)return mode==='pc'&&/pointer:\\s*coarse/.test(branch)?'not all':branch.trim();
      const pass=checks.every(m=>m[1]==='min'?width>=Number(m[2]):width<=Number(m[2]));
      return pass?'all':'not all';
    }});
    return '@media '+branches.join(', ')+' ';
  }});
}}
function preferredLayout() {{
  try {{ const v=localStorage.getItem('g2b_layout');return v==='pc'||v==='mobile'?v:'auto'; }} catch(e){{return 'auto';}}
}}
const displayLayout=preferredLayout();
if(displayLayout!=='auto'){{
  document.documentElement.dataset.layout=displayLayout;
  if(displayLayout==='pc')document.querySelector('meta[name="viewport"]').content='width=1440';
  const style=document.getElementById('dashboardCss');
  style.textContent=layoutCssForMode(style.textContent,displayLayout);
}}
function layoutIsMobile(limit=1024){{
  return displayLayout==='pc'?false:displayLayout==='mobile'?420<=limit:window.innerWidth<=limit;
}}
function toggleLayout(){{
  try {{localStorage.setItem('g2b_layout',layoutIsMobile()?'pc':'mobile');}}
  catch(e){{return;}}
  location.reload();
}}
</script>
</head>
<body>
<div id="backdrop" class="backdrop" onclick="toggleMenu(false)"></div>
<nav id="sidebar" class="sidebar">
  <div class="sidebar-head">
    <div class="brand">사업발굴 대시보드</div>
    <div class="sidebar-actions"><button type="button" class="theme-btn" id="themeToggle" onclick="toggleTheme()" title="다크모드 전환" aria-label="다크모드 전환"><svg class="theme-moon" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20.985 12.486a9 9 0 1 1-9.473-9.472 7 7 0 0 0 9.473 9.472Z"/></svg><svg class="theme-sun" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/></svg></button><button type="button" class="theme-btn layout-btn" id="layoutToggle" onclick="toggleLayout()" title="PC·모바일 보기 전환" aria-label="PC·모바일 보기 전환"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><rect x="2" y="3" width="16" height="12" rx="1.5"/><path d="M6 19h8M10 15v4"/><rect x="16" y="10" width="6" height="11" rx="1.5"/></svg></button><button class="close-btn" onclick="toggleMenu(false)" aria-label="메뉴 닫기">×</button></div>
  </div>
  <button class="nav-btn active" data-view="home" onclick="openView('home', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 10l9-7 9 7v10H3z M9 20v-7h6v7"/></svg><span>홈</span></button>
  <button class="nav-btn" data-view="g2b" data-tab="0" onclick="openViewByName('g2b',0)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 5h18v16H3z M7 3v4 M17 3v4 M3 10h18"/></svg><span>나라장터 공고</span></button>
  <button class="nav-btn" data-view="g2b" data-tab="4" onclick="openViewByName('g2b',4)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l2.8 5.8 6.4.9-4.6 4.5 1.1 6.3-5.7-3-5.7 3 1.1-6.3-4.6-4.5 6.4-.9z"/></svg><span>발굴대상 사업</span></button>
  <button class="nav-btn" data-view="changes" onclick="openView('changes', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9M10 21h4"/></svg><span>공고 변경 알림</span></button>
  <button class="nav-btn" data-view="g2b" data-tab="3" onclick="openViewByName('g2b',3)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 15l6 6 M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0"/></svg><span>키워드 매칭 공고</span></button>
  <button class="nav-btn" data-view="g2b" data-tab="5" onclick="openViewByName('g2b',5)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 12l5 5L20 6"/></svg><span>낙찰결과</span></button>
  <div class="nav-separator"></div>
  <button class="nav-btn" data-view="koica" onclick="openView('koica', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20a10 10 0 1 0 0-20 M2 12h20 M12 2c-6 5-6 15 0 20 M12 2c6 5 6 15 0 20"/></svg><span>KOICA 발주계획</span></button>
  <button class="nav-btn" data-view="ext" onclick="openView('ext', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 21V3h16v18 M9 7h1 M14 7h1 M9 12h1 M14 12h1 M10 21v-5h4v5"/></svg><span>유관기관 공고</span></button>
  <div class="nav-separator"></div>
  <button class="nav-btn" data-view="calendar" onclick="openView('calendar', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 5h18v16H3z M7 3v4 M17 3v4 M3 10h18"/></svg><span>일정 캘린더</span></button>
  <button class="nav-btn" data-view="stats" onclick="openView('stats', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v18h18 M7 16v-5 M12 16V6 M17 16v-8"/></svg><span>낙찰 통계</span></button>
  <button class="nav-btn" type="button" id="quoteMenu" data-view="quote" data-admin-only hidden><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 3h12a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z M8 7h8 M8 11h1 M12 11h1 M16 11h.1 M8 15h1 M12 15h1 M16 15h.1 M8 18h1 M12 18h1 M16 18h.1"/></svg><span>견적관리</span></button>
  <div class="sidebar-footer" id="adminMenuFooter" data-admin-only {"hidden" if live else ""}>
    <button class="nav-btn" data-view="admin" onclick="openView('admin', this)"><svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M12 2v4m0 12v4M2 12h4m12 0h4M5 5l3 3m8 8 3 3M19 5l-3 3M8 16l-3 3"/></svg><span>관리자 메뉴</span></button>
  </div>
</nav>
<div class="main">
  <header class="home-header" {"data-google-admin-header" if live and admin_client_id else ""}>
    <div class="header-left">
     <button class="menu-toggle" onclick="toggleMenu()" aria-label="메뉴 열기"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true" style="display:block;margin:auto"><path d="M4 6h16M4 12h16M4 18h16"/></svg></button>
     <h1 id="pageTitle" onclick="openView('home')" title="클릭하면 홈으로 이동" style="cursor:pointer;">홈</h1>
    </div>
    <button class="home-search-toggle" id="homeSearchToggle" type="button" onclick="toggleHomeSearch()" aria-label="공고 검색" aria-expanded="false" aria-controls="homeHeaderSearch"><svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/></svg></button>
    <form id="homeHeaderSearch" class="home-header-search" onsubmit="jumpToSearch(); return false;" role="search">
      <input type="search" id="homeQuickSearch" placeholder="사업명·발주기관 검색 (본규격)" aria-label="본규격 사업명 또는 발주기관 검색">
      <button type="submit" aria-label="공고 검색"><svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4.5 4.5"/></svg></button>
    </form>
    <div class="header-right">
        <details class="refresh-details"><summary><span class="refresh-status"><i id="refreshDot" class="refresh-dot"></i><span id="refreshLabel">갱신 정보</span><span id="refreshLabelCompact" class="refresh-label-compact" aria-hidden="true">갱신 정보</span> ▾</span><span class="refresh-times"><span>나라장터 {g2b_label}</span><span>KOICA {koica_label}</span></span><span class="refresh-times refresh-times-short" aria-hidden="true">{g2b_short} · {koica_short}</span></summary><div class="refresh-pop"><strong>최근 갱신 결과 (KST)</strong><div class="refresh-schedule"><b>나라장터</b><span id="g2bRefreshStatus">—</span><span class="refresh-pop-last">{g2b_label}</span><span id="g2bAttemptDetails" hidden></span><span id="g2bStageDetails" hidden></span><span id="g2bApiReason" hidden></span><a id="g2bRunLink" target="_blank" rel="noopener noreferrer" hidden></a><span id="g2bRetryAfter" hidden></span><b>다음 나라장터 수집 예정</b><span id="nextRefresh">—</span><b>KOICA</b><span id="koicaRefreshStatus">—</span><span class="refresh-pop-last">{koica_label}</span><span id="nextKoicaRefresh">—</span></div><strong>운영시간 및 갱신주기 (KST)</strong><div class="refresh-schedule"><b>나라장터 평일 (공휴일 제외)</b><span>08:13~23:43 · 30분마다</span><b>주말</b><span>09:05 / 17:05 · 하루 2회</span><b>월~금요일이 공휴일인 경우</b><span>09:13 / 09:43 / 17:13 / 17:43 · 하루 4회</span><b>KOICA</b><span>매일 09:07 · 실패 시 09:37</span></div></div></details>
    </div>
  </header>

  <section id="view-home" class="view active">{home_html}</section>
  <section id="view-g2b" class="view">
    <div class="toolbar">
      <div class="tabs-scroll">{"".join(tab_buttons)}</div>
      <div class="filters">
        <select id="catFilter" onchange="applyFilter()">
          <option value="">전체 분야</option>
          <option value="ICT·인프라">ICT·인프라</option>
          <option value="방송·영상·음향">방송·영상·음향</option>
          <option value="교육·연구장비">교육·연구장비</option>
          <option value="ODA사업">ODA사업</option>
          <option value="확인필요">확인필요</option>
        </select>
        <select id="amtFilter" onchange="applyFilter()">
          <option value="0">전체 금액</option>
          <option value="100000000">1억 이상</option>
          <option value="500000000">5억 이상</option>
          <option value="1000000000">10억 이상</option>
        </select>
        <span class="period-controls"><select id="listPeriod" aria-label="조회 기간" onchange="applyFilter()"><option value="5" selected>최근 5일</option><option value="">전체 기간</option><option value="7">1주</option><option value="1m">1개월</option><option value="3m">3개월</option><option value="6m">6개월</option><option value="12m">1년</option><option value="custom">직접 설정</option></select><input type="date" id="listPeriodFrom" aria-label="시작일" hidden onchange="applyFilter()"><input type="date" id="listPeriodTo" aria-label="종료일" hidden onchange="applyFilter()"></span><div class="unified-search-row"><input type="search" id="searchBox" placeholder="사업명·발주기관 검색..." oninput="applyFilter()"><button type="button" class="period-search" onclick="applyFilter()">검색</button></div>
      </div>
    </div>
    <div id="homeListFilter" hidden role="status"><span id="homeListLabel"></span><button type="button" class="link-btn" onclick="clearHomeList()">필터 해제 ×</button></div>
    {"".join(tab_panels)}
  </section>
  <section id="view-changes" class="view">{changes_html}</section>
  <section id="view-calendar" class="view">
    <div class="cal-layout">
      <div class="cal-main-card">
        <div class="cal-toolbar">
          <h3 id="calMonthTitle" style="margin:0;font-size:18px;font-weight:800;"></h3>
          <div class="cal-nav">
            <button type="button" onclick="moveCalMonth(-1)">‹ 이전 달</button>
            <button type="button" onclick="goCalToday()">오늘</button>
            <button type="button" onclick="moveCalMonth(1)">다음 달 ›</button>
          </div>
        </div>
        <table class="cal-grid-table">
          <thead><tr><th class="sun">일</th><th>월</th><th>화</th><th>수</th><th>목</th><th>금</th><th class="sat">토</th></tr></thead>
          <tbody id="calGridBody"></tbody>
        </table>
      </div>
      <div class="cal-side-card">
        <div class="widget-head"><h3 id="calSideTitle">해당 월 마감 일정</h3><button class="link-btn" onclick="openViewByName('g2b', 4)">목록</button></div>
        <div id="calSideList" style="overflow-y:auto;flex:1;"></div>
      </div>
    </div>
  </section>
  <section id="view-koica" class="view">{koica_section_html}</section>
  <section id="view-ext" class="view">{ext_section_html}</section>
  <section id="view-quote" class="view" aria-label="견적관리"><p id="quoteFrameStatus" role="status">관리자 인증을 확인하고 있습니다.</p><button type="button" id="quoteRetry" hidden>다시 연결</button><a id="quoteFrameFallback" target="_blank" rel="noopener noreferrer" hidden>별도 창에서 열기</a><iframe id="quoteFrame" title="견적관리 작업 화면" referrerpolicy="no-referrer" hidden></iframe></section>
  <section id="view-stats" class="view">{stats_html}</section>
  <section id="view-admin" class="view">
    {star_admin}
    <div class="info-card"><h2 style="margin-top:0;">관리자 메뉴</h2><p style="margin-bottom:0;">Google 관리자 인증 후 수정·실행할 수 있습니다. 외부 관리자 시트와 GitHub 실행 페이지는 해당 계정 권한도 필요합니다.</p></div>
    <div class="admin-grid">
      <div class="admin-card"><h3>1. 나라장터 관리자</h3><p>{"홈페이지에서 발굴 등록과 발굴 진행상태," if live else "시트에서 발굴 등록 체크박스, 발굴 진행상태,"} 모니터링/제외키워드를 관리합니다.</p>{sheet_admin_btn}<button type="button" class="admin-btn" data-admin-locked {"hidden" if not live else ""} disabled title="상단 Google 관리자 로그인 필요">관리자시트 열기</button><button type="button" class="admin-btn primary" id="keywordAdmin" data-admin-only hidden>키워드 관리</button><button type="button" class="admin-btn" data-admin-locked {"hidden" if not live else ""} disabled title="상단 Google 관리자 로그인 필요">키워드 관리</button></div>
      <div class="admin-card"><h3>2. 나라장터 강제 갱신</h3><p>즉시 수동 실행합니다.</p><a class="admin-btn amber" data-admin-only {"hidden" if live else ""} href="{html.escape(g2b_run_url)}" target="_blank" rel="noopener">나라장터 강제 갱신</a><button type="button" class="admin-btn" data-admin-locked {"hidden" if not live else ""} disabled title="상단 Google 관리자 로그인 필요">나라장터 강제 갱신</button></div>
      <div class="admin-card"><h3>3. 코이카 강제 갱신</h3><p>즉시 수동 실행합니다.</p><a class="admin-btn green" data-admin-only {"hidden" if live else ""} href="{html.escape(koica_run_url)}" target="_blank" rel="noopener">코이카 강제 갱신</a><button type="button" class="admin-btn" data-admin-locked {"hidden" if not live else ""} disabled title="상단 Google 관리자 로그인 필요">코이카 강제 갱신</button></div>
    </div>
  </section>
</div>

<button type="button" id="scrollTopBtn" class="scroll-top-btn" onclick="window.scrollTo({{top:0, behavior:'smooth'}})" title="맨 위로 이동">↑</button>

<dialog id="specSave" aria-labelledby="specHeading">
  <form method="dialog"><button class="modal-close" aria-label="닫기">×</button></form>
  <h3 id="specHeading">다른 방식으로 저장</h3>
  <p id="specStatus" role="status"></p><div id="specActions"></div>
</dialog>
<div id="homeDetail" class="modal-bg" onclick="if(event.target===this) closeHomeDetail()">
  <div class="modal-box" role="dialog" aria-modal="true" aria-labelledby="homeDetailTitle">
    <button class="modal-close" onclick="closeHomeDetail()" aria-label="닫기">×</button>
    <span id="homeDetailStage" class="st-badge"></span><h3 id="homeDetailTitle"></h3><div id="homeDetailBody"></div>
  </div>
</div>
<div id="orgModal" class="modal-bg" onclick="if(event.target===this) closeOrgModal()">
  <div class="modal-box">
    <button class="modal-close" onclick="closeOrgModal()">×</button>
    <h3 id="orgModalTitle">기관 낙찰 이력</h3>
    <div id="orgModalBody"></div>
  </div>
</div>

<script>

  function jumpToStage(btn) {{
    const idx=Number(btn.dataset.tab), key=btn.dataset.key;
    document.getElementById('searchBox').value='';
    document.getElementById('catFilter').value='';
    document.getElementById('amtFilter').value='';
    openViewByName('g2b',idx);
    const rows=[...document.querySelectorAll('#panel-'+idx+' tbody tr')];
    const pos=rows.findIndex(r=>r.dataset.key===key);
    if(pos<0)return;
    rangeEndPage=Math.max(1,Math.ceil((pos+1)/PAGE_SIZE));applyFilter(false);
    rows[pos].classList.add('stage-highlight');
    rows[pos].scrollIntoView({{block:'center',behavior:'smooth'}});
    setTimeout(()=>rows[pos].classList.remove('stage-highlight'),2500);
  }}
  function jumpKoica(btn) {{
    document.getElementById('koicaAll')?.click();
    openViewByName('koica');
    const row=document.querySelector('#view-koica tr[data-koica-row="'+Number(btn.dataset.koicaRow)+'"]');
    if(row){{row.classList.add('stage-highlight');row.scrollIntoView({{block:'center',behavior:'smooth'}});setTimeout(()=>row.classList.remove('stage-highlight'),2500);}}
  }}
  function jumpHomeSection(id) {{ document.getElementById(id)?.scrollIntoView({{behavior:'smooth',block:'start'}}); }}
  function closeHomeDetail() {{ document.getElementById('homeDetail').classList.remove('open'); }}
  function showHomeDetail(btn) {{
    const d=JSON.parse(btn.dataset.detail);
    const stage = document.getElementById('homeDetailStage');
    const cardBody = btn.closest('.home-item-body');
    const stageClass = {{'발주계획':'st-hold','사전규격':'st-check','본규격':'st-quote'}};
    stage.className = 'st-badge '+(stageClass[d.stage] || 'st-default');
    stage.textContent = d.stage;
    stage.hidden = !d.stage;
    document.getElementById('homeDetailTitle').textContent=d.title;
    const body=document.getElementById('homeDetailBody'); body.replaceChildren();
    d.fields.forEach(([k,v])=>{{ if(v===''||v==null)return; const row=document.createElement('div'); row.className='home-detail-row'; const a=document.createElement('span'), b=document.createElement('span'); a.textContent=k;b.textContent=String(v); row.append(a,b); if (['기관','발주기관','수요기관','발주/수요기관'].includes(k)) {{ const historyBtn=document.createElement('button'); historyBtn.type='button'; historyBtn.className='org-btn'; historyBtn.textContent='이력'; historyBtn.dataset.org=String(v); historyBtn.onclick=()=>showOrgHist(historyBtn); b.append(' ',historyBtn); }} body.append(row); }});
    appendSpecs(body, d.files);
    for (const pair of d.links||[]) {{
      if(!Array.isArray(pair)||!/^https:\/\/www\.g2b\.go\.kr\/(?:link\/PNPE027_01\/single\/\?bidPbancNo=R[0-9]{{2}}BK[0-9]{{8}}&bidPbancOrd=[0-9]{{3}})?$/.test(pair[1]))continue;
      const a=document.createElement('a');a.className='dl-btn';a.textContent=pair[0];a.href=pair[1];a.target='_blank';a.rel='noopener';body.append(a);
    }}
    document.getElementById('homeDetail').classList.add('open');
  }}
  document.addEventListener('keydown',e=>{{if(e.key==='Escape'){{ if(document.getElementById('orgModal').classList.contains('open')) closeOrgModal(); else closeHomeDetail(); }}}});

  const ORG_HISTORY = {org_hist_json};
  const COMPANY_HISTORY = {company_hist_json};
  const CAL_EVENTS = {cal_events_json};
  const LONG_WATCH_MARKERS = {long_watch_markers_json};
  const TODAY_Y = {today_date.year}, TODAY_M = {today_date.month - 1}, TODAY_D = {today_date.day};
  let calYear = TODAY_Y, calMonth = TODAY_M;

  const titles = {{ changes: '공고 변경 알림', home: '홈', g2b: '나라장터 공고 모니터링', calendar: '일정 캘린더', koica: '코이카 발주계획', ext: '유관기관 공고', stats: '낙찰 통계', quote: '견적관리', admin: '관리자 메뉴' }};
  let currentTabIdx = 0;
  let homeListMode = "";

  function escaped(value) {{
    const text = document.createElement('span');
    text.textContent = String(value);
    return text.innerHTML.replaceAll('"', '&quot;');
  }}

  function renderCalendar() {{
    const mStr = String(calMonth + 1).padStart(2, '0');
    document.getElementById('calMonthTitle').textContent = `${{calYear}}년 ${{calMonth + 1}}월`;
    document.getElementById('calSideTitle').textContent = `${{calMonth + 1}}월 마감 일정`;
    const firstDay = new Date(calYear, calMonth, 1).getDay();
    const lastDate = new Date(calYear, calMonth + 1, 0).getDate();
    const monthPrefix = `${{calYear}}-${{mStr}}-`;
    const monthEvents = CAL_EVENTS.filter(e => e.date && e.date.startsWith(monthPrefix));
    const byDay = {{}};
    monthEvents.forEach(e => {{
      const d = parseInt(e.date.slice(8, 10), 10);
      if (!byDay[d]) byDay[d] = [];
      byDay[d].push(e);
    }});

    let html = '';
    let day = 1;
    for (let r = 0; r < 6; r++) {{
      if (day > lastDate) break;
      html += '<tr>';
      for (let c = 0; c < 7; c++) {{
        if ((r === 0 && c < firstDay) || day > lastDate) {{
          html += '<td></td>';
        }} else {{
          const isToday = (calYear === TODAY_Y && calMonth === TODAY_M && day === TODAY_D);
          const dayCls = isToday ? 'today' : (c === 0 ? 'sun' : (c === 6 ? 'sat' : ''));
          const evs = (byDay[day] || []).map(e => `<div class="cal-ev" title="${{escaped(e.title)}}">[${{escaped(e.status)}}] ${{escaped(e.title)}}</div>`).join('');
          html += `<td><div class="cal-day-num ${{dayCls}}">${{day}}</div>${{evs}}</td>`;
          day++;
        }}
      }}
      html += '</tr>';
    }}
    document.getElementById('calGridBody').innerHTML = html;

    const sideBox = document.getElementById('calSideList');
    if (!monthEvents.length) {{
      sideBox.innerHTML = '<div class="muted" style="padding:14px 0;">이 달에 예정된 발굴대상 사업 마감이 없습니다.</div>';
    }} else {{
      monthEvents.sort((a, b) => a.date.localeCompare(b.date));
      sideBox.innerHTML = monthEvents.map(e => `
        <div class="cal-side-item">
          <div style="font-size:11.5px;color:var(--primary);font-weight:700;">${{e.date}} · [${{escaped(e.status)}}]</div>
          <div style="font-size:13px;font-weight:700;margin:2px 0;">${{escaped(e.title)}}</div>
          <div class="muted">${{escaped(e.org)}}</div>
        </div>
      `).join('');
    }}
  }}
  function moveCalMonth(delta) {{
    calMonth += delta;
    if (calMonth < 0) {{ calMonth = 11; calYear--; }}
    if (calMonth > 11) {{ calMonth = 0; calYear++; }}
    renderCalendar();
  }}
  function goCalToday() {{ calYear = TODAY_Y; calMonth = TODAY_M; renderCalendar(); }}

  function readLocal(key) {{ try {{ return localStorage.getItem(key); }} catch (_) {{ return null; }} }}
  function writeLocal(key, value) {{ try {{ localStorage.setItem(key, value); }} catch (_) {{}} }}
  function toggleTheme() {{
    const isDark = document.body.classList.toggle('dark');
    writeLocal('g2b_theme', isDark ? 'dark' : 'light');
  }}
  if (readLocal('g2b_theme') === 'dark') {{
    document.body.classList.add('dark');
  }}

  function getReadSet() {{
    try {{ return new Set(JSON.parse(readLocal('g2b_read_ids') || '[]')); }} catch {{ return new Set(); }}
  }}
  function markRead(el) {{
    const id = el.getAttribute('data-rid');
    if (!id) return;
    const s = getReadSet();
    s.add(id);
    writeLocal('g2b_read_ids', JSON.stringify(Array.from(s).slice(-500)));
    el.classList.add('is-read');
  }}
  function applyReadMarks() {{
    const s = getReadSet();
    document.querySelectorAll('.read-target').forEach(el => {{
      if (s.has(el.getAttribute('data-rid'))) el.classList.add('is-read');
    }});
  }}

  function showCompanyHist(name) {{
    name = String(name || '').trim();
    const names = Object.keys(COMPANY_HISTORY);
    const exact = names.find(n => n === name);
    const matches = name ? names.filter(n => n.toLowerCase().includes(name.toLowerCase())) : [];
    document.getElementById('orgModalTitle').textContent = '업체 낙찰 이력';
    const body = document.getElementById('orgModalBody');
    if (!exact && matches.length !== 1) {{
      body.replaceChildren();
      if (!matches.length) body.textContent = '조회할 업체명이 없거나 수집된 이력이 없습니다.';
      else matches.forEach(n => {{ const b=document.createElement('button'); b.className='org-btn'; b.textContent=n; b.onclick=()=>showCompanyHist(n); const row=document.createElement('div'); row.append(b); body.append(row); }});
    }} else {{
      const company = exact || matches[0];
      const items = COMPANY_HISTORY[company].slice().sort((a,b)=>String(b.date).localeCompare(String(a.date)));
      document.getElementById('orgModalTitle').textContent = company + ' 낙찰 이력';
      const rates = items.map(d=>parseFloat(d.rate)).filter(v=>Number.isFinite(v)&&v>0);
      body.innerHTML = `<div class="org-stat-box"><div>수집된 1순위 낙찰 이력 · 최대 {AWARD_KEEP_DAYS}일</div><div>낙찰건수: ${{items.length}}건</div><div>평균 투찰률: ${{rates.length ? (rates.reduce((a,b)=>a+b,0)/rates.length).toFixed(2)+'%' : '알수없음'}}</div></div><div style="max-height:46vh;overflow-y:auto">${{items.map(d=>`<div class="org-detail-item"><strong>${{escaped(d.title)}}</strong><div>${{escaped(d.org)}} · ${{escaped(d.date)}}</div><div class="muted">낙찰금액: ${{escaped(d.amt)}} · 투찰률: ${{escaped(d.rate)}}</div></div>`).join('')}}</div>`;
    }}
    document.getElementById('orgModal').classList.add('open');
  }}
  function showOrgHist(btn) {{
    const org = btn.getAttribute('data-org');
    const info = ORG_HISTORY[org];
    document.getElementById('orgModalTitle').textContent = org + ' 낙찰 이력';
    if (!info) {{
      document.getElementById('orgModalBody').innerHTML = '<p class="muted">누적 수집된 낙찰 이력이 없습니다.</p>';
    }} else {{
      const itemsHtml = info.details.map(d => `
        <div class="org-detail-item">
          <div><strong>${{escaped(d.company)}}</strong> <span class="muted">(${{escaped(d.date)}})</span></div>
          <div>${{escaped(d.title)}}</div>
          <div class="muted">낙찰금액: <strong>${{escaped(d.amt)}} 원</strong> · 낙찰률: <strong>${{escaped(d.rate)}}</strong></div>
        </div>
      `).join('');
      const cleanPeriod = (info.period || '').split('(')[0].trim();
      document.getElementById('orgModalBody').innerHTML = `
        <div class="org-stat-box">
          <div><strong>조회 기간:</strong> 최근 1년 (${{escaped(cleanPeriod)}})</div>
          <div><strong>최근 1년 낙찰 건수:</strong> ${{escaped(info.count)}}건</div>
          <div><strong>평균 낙찰률:</strong> ${{info.avg_rate ? info.avg_rate + '%' : '알수없음'}} <span class="muted">(예정가격 대비 실제 낙찰금액 비율)</span></div>
        </div>
        <div style="font-weight:700;font-size:13.5px;margin-bottom:6px;">낙찰 상세 내역 (${{info.details.length}}건)</div>
        <div style="max-height:46vh; overflow-y:auto; padding-right:6px;">${{itemsHtml || '<div class="muted">알수없음</div>'}}</div>
      `;
    }}
    document.getElementById('orgModal').classList.add('open');
  }}
  function closeOrgModal() {{ document.getElementById('orgModal').classList.remove('open'); }}

  function shareNotice(btn) {{
    const title = btn.getAttribute('data-title') || '';
    const cat = btn.getAttribute('data-cat') || '-';
    const org = btn.getAttribute('data-org') || '-';
    const amt = btn.getAttribute('data-amt') || '알수없음';
    const dt = btn.getAttribute('data-dt') || '-';
    const preview = btn.getAttribute('data-share-url');
    const url = preview ? new URL(preview, document.baseURI).href : (btn.getAttribute('data-url') || 'https://www.g2b.go.kr');
    const text = `[ ${{title}} ]\n- 사업분야: ${{cat}}\n- 발주기관: ${{org}}\n- 예산/추정가격: ${{amt}}\n- 마감/일정: ${{dt}}\n- 링크: ${{url}}`;
    if (navigator.share) {{
      navigator.share({{ text: text }}).catch(() => {{}});
    }} else {{
      navigator.clipboard.writeText(text).then(() => {{
        const orig = btn.textContent;
        btn.textContent = '복사됨';
        setTimeout(() => {{ btn.textContent = orig; }}, 1200);
      }});
    }}
  }}

  function toggleMenu(forceState) {{
    const sb = document.getElementById('sidebar');
    const bd = document.getElementById('backdrop');
    const willOpen = (typeof forceState === 'boolean') ? forceState : !sb.classList.contains('open');
    sb.classList.toggle('open', willOpen);
    bd.classList.toggle('open', willOpen);
  }}
  function periodMatch(id, stamp) {{
    const select=document.getElementById(id), from=document.getElementById(id+'From'), to=document.getElementById(id+'To');
    const v=select.value; from.hidden=to.hidden=v!=='custom';
    if(!v)return true;
    if(!stamp)return false;
    const today=new Date(Date.now()+9*3600000).toISOString().slice(0,10);
    if(v==='custom')return (!from.value||stamp>=from.value)&&(!to.value||stamp<=to.value);
    const d=new Date(today+'T00:00:00Z');
    if(v==='7'||v==='5')d.setUTCDate(d.getUTCDate()-Number(v)+1);
    else {{const day=d.getUTCDate();d.setUTCDate(1);d.setUTCMonth(d.getUTCMonth()-parseInt(v));const last=new Date(Date.UTC(d.getUTCFullYear(),d.getUTCMonth()+1,0)).getUTCDate();d.setUTCDate(Math.min(day,last));}}
    return stamp>=d.toISOString().slice(0,10)&&stamp<=today;
  }}
  function filterExtraPeriod(view) {{
    const koica=view.id==='view-koica';
    const id=koica?'koicaPeriod':'extPeriod';
    const q=(document.getElementById(koica?'koicaSearch':'extSearch')?.value||'').trim().toLowerCase();
    view.querySelectorAll('tbody tr[data-period-date]').forEach(tr=>{{const hiddenMode=koica&&window.webNotesHiddenMode?.(tr);tr.classList.toggle('period-excluded',(koica&&window.webNotesAllows?.(tr)===false)||(!hiddenMode&&!periodMatch(id,tr.dataset.periodDate))||Boolean(q&&!tr.textContent.toLowerCase().includes(q)));}});
    if(koica)window.webNotesRefresh?.();
  }}
  function filterNoticeChanges() {{
    const kind=document.getElementById('noticeKind').value, fav=document.getElementById('noticeFav').checked;
    const q=document.getElementById('noticeSearch').value.trim().toLowerCase();
    let count=0;
    const totals={{'':0,'정정':0,'취소':0,'재공고':0}};
    document.querySelectorAll('.notice-event').forEach(el=>{{if(!(el.dataset.watchId&&window.webNotesHiddenMode?.(el))&&window.webNotesAllows?.(el)!==false&&(window.webNotesHiddenMode?.(el)||periodMatch('noticePeriod',el.dataset.periodDate))){{totals['']++;if(el.dataset.kind in totals)totals[el.dataset.kind]++;}}}});
    document.querySelectorAll('.notice-stat').forEach(el=>{{if(el.querySelector('strong').textContent!=='—')el.querySelector('strong').textContent=totals[el.dataset.filter]||0;}});
    document.querySelectorAll('.notice-event').forEach(el=>{{const hiddenMode=window.webNotesHiddenMode?.(el);const show=!(el.dataset.watchId&&hiddenMode)&&window.webNotesAllows?.(el)!==false&&(hiddenMode||(periodMatch('noticePeriod',el.dataset.periodDate)&&(!kind||el.dataset.kind===kind)&&(!fav||el.dataset.fav==='1')))&&(!q||el.textContent.toLowerCase().includes(q));el.style.display=show?'':'none';if(show){{el.classList.toggle('visible-even',count%2===1);count++;}}}});
    document.getElementById('noticeCount').textContent=count+'건';
    document.getElementById('noticeEmpty').style.display=count?'none':'';
    window.webNotesRefresh?.();
  }}
  // Gate the discovery menu independently of the live favorites data connection.
  function favoritesAllowed() {{
    return !document.documentElement.hasAttribute('data-favorites-admin-required') || window.g2bGoogleAdmin?.isAdmin()===true;
  }}
  function denyFavoriteNavigation() {{
    pendingFavoriteRestore=false;
    homeListMode='';
    currentTabIdx=0;
    history.replaceState({{view:'home',tab:null,mode:''}}, '', '#home');
    renderView('home',null);
  }}
  let pendingFavoriteRestore=false, leavingFavoritePage=false;
  function syncFavoritesAccess() {{
    const root=document.documentElement;
    if(!root.hasAttribute('data-favorites-admin-required'))return;
    const allowed=favoritesAllowed();
    root.toggleAttribute('data-favorites-admin',allowed);
    if(leavingFavoritePage)return;
    const unresolved=['checking','unavailable'].includes(window.g2bGoogleAdmin?.snapshot?.().phase);
    if(pendingFavoriteRestore){{
      const target=parseHash(location.hash);
      if(target.view!=='g2b'||target.tab!==4)pendingFavoriteRestore=false;
      else if(allowed){{pendingFavoriteRestore=false;renderView('g2b',4);return;}}
      else if(!unresolved){{denyFavoriteNavigation();return;}}
    }}
    if(!allowed&&!unresolved&&document.getElementById('view-g2b').classList.contains('active')&&currentTabIdx===4)denyFavoriteNavigation();
  }}
  // The authentication adapter clears its in-memory session on pagehide;
  // do not rewrite the current URL while a verified administrator reloads.
  window.addEventListener('pagehide',()=>{{leavingFavoritePage=true;}});
  window.addEventListener('pageshow',()=>{{leavingFavoritePage=false;}});
  window.addEventListener('g2b-google-admin-updated',syncFavoritesAccess);
  function renderView(name, tabIdx) {{
    if(name==='g2b'&&Number(tabIdx)===4&&!favoritesAllowed()){{denyFavoriteNavigation();return;}}
    if (!titles[name]) name = 'home';
    document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.getAttribute('data-view') === name));
    document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
    document.getElementById('view-' + name).classList.add('active');
    document.getElementById('pageTitle').textContent = titles[name] || '';
    document.querySelector('header').classList.toggle('home-header', name === 'home');
    toggleHomeSearch(false);
    syncHeaderOffset();
    if (name === 'g2b') renderTab(tabIdx ?? 0);
    if (name === 'calendar') renderCalendar();
    if (name === 'changes') filterNoticeChanges();
    toggleMenu(false);
    window.scrollTo(0, 0);
  }}
  function pushViewState(name, tabIdx) {{
    const hash = (name==='g2b'&&typeof tabIdx==='number') ? `#g2b-${{tabIdx}}${{homeListMode?'-'+homeListMode:''}}` : `#${{name}}`;
    if(location.hash!==hash)history.pushState({{view:name,tab:typeof tabIdx==='number'?tabIdx:null,mode:homeListMode}},'',hash);
  }}
  function resetListInputs() {{
    document.getElementById('searchBox').value='';
    document.getElementById('catFilter').value='';
    document.getElementById('amtFilter').value='0';
  }}
  function openView(name) {{ openViewByName(name,name==='g2b'?currentTabIdx:null); }}
  function openViewByName(name,tabIdx) {{
    const t=typeof tabIdx==='number'?tabIdx:(name==='g2b'?currentTabIdx:null);
    if(homeListMode)resetListInputs();
    homeListMode='';pushViewState(name,t);renderView(name,t);
  }}
  function listPeriodMatch(tr) {{
    if(periodMatch('listPeriod',tr.dataset.periodDate))return true;
    return document.getElementById('listPeriod').value==='5' && Number(tr.dataset.prespecOpenUntil||0)>=Date.now();
  }}
  function isHomeListMatch(tr) {{
    if(homeListMode==='new')return Number(tr.dataset.homeNewUntil)>Date.now();
    if(homeListMode==='due'){{
      const today=new Date(Date.now()+9*3600000).toISOString().slice(0,10);
      const days=(Date.parse(tr.dataset.homeDue||'')-Date.parse(today))/86400000;
      return Number.isFinite(days)&&days>=0&&days<=7;
    }}
    return true;
  }}
  function openHomeList(mode) {{
    if(!['new','due'].includes(mode))return;
    resetListInputs();homeListMode=mode;
    const tab=mode==='due'?4:([...document.querySelectorAll('#panel-0 tr[data-home-new-until]')].some(isHomeListMatch)?0:1);
    pushViewState('g2b',tab);renderView('g2b',tab);
  }}
  function clearHomeList() {{ homeListMode='';resetListInputs();pushViewState('g2b',currentTabIdx);renderTab(currentTabIdx); }}
  function refreshHomeListLabel() {{
    const box=document.getElementById('homeListFilter');box.hidden=!homeListMode;
    if(!homeListMode)return;
    const count=i=>[...document.querySelectorAll('#panel-'+i+' tbody tr')].filter(isHomeListMatch).length;
    document.getElementById('homeListLabel').textContent=homeListMode==='new'?'NEW 최신 단계 · 발주 '+count(0)+'건 / 사전 '+count(1)+'건 (탭 선택)':'마감 임박 · D-7 이내 '+count(4)+'건';
  }}
  const mobileSearch = window.matchMedia('(max-width:640px)');
  const tabletSearch = window.matchMedia('(max-width:1024px), (hover:none) and (pointer:coarse)');
  function compactHeaderSearch() {{
    const hd=document.querySelector('header');
    return hd?.hasAttribute('data-google-admin-header') ?
      (layoutIsMobile(1024) || (displayLayout!=='pc' && tabletSearch.matches)) : layoutIsMobile(640);
  }}
  document.querySelectorAll('.table-wrap td .org-val,.table-wrap td.card-title .read-target').forEach(el => el.title ||= el.textContent.trim());
  function positionHomeSearch() {{
    const form = document.getElementById('homeHeaderSearch');
    // The external portal is the single header shortcut. Keep internal search on the home page.
    if (compactHeaderSearch() && !document.querySelector('header[data-google-admin-header]')) document.getElementById('homeSearchToggle').after(form);
    else document.querySelector('.home-summary').before(form);
  }}
  mobileSearch.addEventListener('change', positionHomeSearch);
  tabletSearch.addEventListener('change', positionHomeSearch);
  positionHomeSearch();

  function toggleHomeSearch(force) {{
    const hd = document.querySelector('header');
    const toggle = document.getElementById('homeSearchToggle');
    const open = typeof force === 'boolean' ? force : !hd.classList.contains('search-open');
    hd.classList.toggle('search-open', open);
    toggle.setAttribute('aria-expanded', String(open));
    syncHeaderOffset();
    if (open && compactHeaderSearch()) document.getElementById('homeQuickSearch').focus();
  }}
  function jumpToSearch() {{
    const q = (document.getElementById('homeQuickSearch')?.value || '').trim();
    openViewByName('g2b', 2);
    document.getElementById('searchBox').value = q;
    applyFilter();
  }}
  function renderTab(idx) {{
    if(Number(idx)===4&&!favoritesAllowed()){{denyFavoriteNavigation();return;}}
    if (!document.getElementById('panel-' + idx)) idx = 0;
    currentTabIdx = idx;
    const navIndex = idx < 3 ? 0 : idx;
    document.querySelector('#view-g2b .tabs-scroll').style.display = idx < 3 ? '' : 'none';
    document.getElementById('pageTitle').textContent = document.querySelector('.nav-btn[data-tab="'+navIndex+'"] span').textContent;
    document.querySelectorAll('.nav-btn[data-view="g2b"]').forEach(b => b.classList.toggle('active', Number(b.dataset.tab) === navIndex));
    document.querySelectorAll('.tab-btn').forEach((b, i) => {{ b.classList.toggle('active', i === idx); b.setAttribute('aria-pressed', String(i === idx)); }});
    document.querySelectorAll('.panel').forEach((p, i) => p.classList.toggle('active', i === idx));
    const listPeriod = document.getElementById('listPeriod');
    if(idx===5) listPeriod.value='5';
    listPeriod.disabled=idx===5;
    const recentOption=listPeriod.querySelector('option[value="5"]');
    if(recentOption)recentOption.textContent=idx===1?'최근 5일 + 의견접수중':'최근 5일';
    applyFilter();
  }}
  // NEW from the home summary is a drill-down, not the default five-day list.
  // Re-selecting a tab resets the drill-down; switching NEW between plan/pre-spec preserves it.
  function openTab(idx) {{
    if(homeListMode && (idx===currentTabIdx || (homeListMode==='new' && ![0,1].includes(idx)) || (homeListMode==='due' && idx!==4))){{
      homeListMode='';
      resetListInputs();
    }}
    pushViewState('g2b',idx);
    renderTab(idx);
  }}
  function parseHash(hashStr) {{
    const h = (hashStr || '').replace(/^#/, '');
    if (!h) return {{ view: 'home', tab: null }};
    if(h.startsWith('g2b-')){{const n=parseInt(h.slice(4),10),mode=h.endsWith('-new')&&[0,1].includes(n)?'new':h.endsWith('-due')&&n===4?'due':'';return {{view:'g2b',tab:isNaN(n)?0:n,mode}};}}
    return {{ view: titles[h] ? h : 'home', tab: null }};
  }}
  window.addEventListener('popstate', e => {{ const st=parseHash(location.hash);homeListMode=st.mode||'';resetListInputs();renderView(st.view||'home',st.tab); }});
  window.addEventListener('DOMContentLoaded', () => {{
    const initial = parseHash(location.hash);
    // A refresh returns to the normal five-day list, even after a NEW/due drill-down.
    homeListMode='';
    const initialHash=initial.view==='g2b'&&initial.mode?'#g2b-'+(initial.tab??0):(location.hash||'#home');
    history.replaceState({{view:initial.view,tab:initial.tab,mode:''}}, '', initialHash);
    syncFavoritesAccess();
    if(initial.view==='g2b'&&initial.tab===4&&!favoritesAllowed()&&['checking','unavailable'].includes(window.g2bGoogleAdmin?.snapshot?.().phase)){{
      pendingFavoriteRestore=true;
      renderView('home',null);
    }}else renderView(initial.view, initial.tab);
    applyReadMarks();
    renderCalendar();
  }});

  // ==========================================
  // 모바일/태블릿: ↓ 이어보기 + ↑ 맨 위로
  // ==========================================
  const PAGE_SIZE = 10;
  let rangeStartPage = 1;
  let rangeEndPage = 1;


  const progressGroups = [
    ['확인중','check'],['견적중','quote'],['영업보호걸림','lock'],['입찰예정','bid'],
    ['입찰완료','done'],['결과대기중','wait'],['보류','hold'],['포기','drop'],['미지정','hold']
  ];
  let groupedProgress = true;
  try {{ groupedProgress = localStorage.getItem('g2b-progress-view') !== 'flat'; }} catch (_) {{}}
  const collapsedProgress = new Set();
  function revealProgressGroup(status) {{
    collapsedProgress.delete(status);
  }}
  function clearProgressHeaders(panel) {{
    panel.querySelectorAll('.progress-group-row').forEach(row=>row.remove());
  }}
  function updateProgressSwitch() {{
    document.getElementById('progressGrouped')?.setAttribute('aria-pressed',String(groupedProgress));
    document.getElementById('progressFlat')?.setAttribute('aria-pressed',String(!groupedProgress));
  }}
  function setProgressView(grouped, refresh=true) {{
    groupedProgress=Boolean(grouped);
    try {{ localStorage.setItem('g2b-progress-view',groupedProgress?'grouped':'flat'); }} catch (_) {{}}
    updateProgressSwitch();
    if(refresh) applyFilter();
  }}
  function progressGroupOf(row) {{
    const status=row.dataset.progressStatus==='영업보호 걸림'?'영업보호걸림':row.dataset.progressStatus;
    return progressGroups.some(([s])=>s===status)?status:'미지정';
  }}
  function progressDeadlineCompare(a,b) {{
    const today=new Date(Date.now()+9*3600000).toISOString().slice(0,10);
    const rank=row=>{{
      const date=row.dataset.progressDeadline||'';
      if(!/^\d{{4}}-\d{{2}}-\d{{2}}$/.test(date))return [2,0];
      return [date<today?1:0,Date.parse(date)];
    }};
    const x=rank(a),y=rank(b);
    return x[0]-y[0] || x[1]-y[1] || Number(a.dataset.flatIndex)-Number(b.dataset.flatIndex);
  }}
  function renderProgressGroups(panel,matchedRows,isMobile) {{
    const body=panel.querySelector('tbody');
    const columns=panel.querySelectorAll('thead th').length;
    let visibleIndex=0;
    const limit=isMobile?rangeEndPage*PAGE_SIZE:Infinity;
    for(const [status,color] of progressGroups) {{
      const rows=matchedRows.filter(row=>progressGroupOf(row)===status).sort(progressDeadlineCompare);
      if(!rows.length) continue;
      const collapsed=collapsedProgress.has(status);
      const tr=document.createElement('tr'),td=document.createElement('td'),button=document.createElement('button');
      tr.className='progress-group-row';
      td.colSpan=columns;button.type='button';button.className='progress-group-toggle progress-'+color;
      button.dataset.progressGroup=status;button.setAttribute('aria-expanded',String(!collapsed));
      const arrow=document.createElement('span');arrow.className='progress-group-arrow';arrow.setAttribute('aria-hidden','true');arrow.textContent=collapsed?'▸':'▾';
      const label=document.createElement('span');label.textContent=status;
      const count=document.createElement('span');count.className='progress-group-count';count.textContent=rows.length+'건';
      button.append(arrow,label,count);td.append(button);tr.append(td);body.append(tr);
      rows.forEach((row,i)=>{{
        const visible=!collapsed && visibleIndex<limit;
        row.style.display=visible?'':'none';
        row.classList.toggle('visible-even',i%2===1);
        body.append(row);
        if(!collapsed)visibleIndex++;
      }});
    }}
    return visibleIndex;
  }}
  document.addEventListener('click',event=>{{
    const button=event.target.closest('[data-progress-group]');
    if(!button)return;
    const status=button.dataset.progressGroup;
    if(collapsedProgress.has(status))collapsedProgress.delete(status);else collapsedProgress.add(status);
    applyFilter(false);
  }});

  function applyFilter(resetPage = true) {{
    if (resetPage) {{
      rangeStartPage = 1;
      rangeEndPage = 1;
    }}
    const q = document.getElementById('searchBox').value.trim().toLowerCase();
    const cat = document.getElementById('catFilter').value;
    const minAmt = parseFloat(document.getElementById('amtFilter').value || '0');
    const panel = document.querySelector('#view-g2b .panel.active');
    if (!panel) return;

    const isFav = panel.id==='panel-4';
    if(isFav) {{ clearProgressHeaders(panel);updateProgressSwitch(); }}
    const allRows = Array.from(panel.querySelectorAll('tbody tr'));
    if(isFav) allRows.forEach((tr,i)=>{{ if(tr.dataset.flatIndex===undefined)tr.dataset.flatIndex=String(i); }});
    if(isFav&&!groupedProgress) {{
      allRows.sort((a,b)=>Number(a.dataset.flatIndex)-Number(b.dataset.flatIndex));
      allRows.forEach(tr=>tr.parentNode.append(tr));
    }}
    const matchedRows = [];
    allRows.forEach(tr => {{
      const txt = (isFav ? Array.from(tr.cells).map(td=>td.dataset.label==='발굴 진행상태'?(tr.dataset.progressStatus||''):td.textContent).join(' ') : tr.textContent).toLowerCase();
      const rowCat = tr.getAttribute('data-cat') || '';
      const rowAmt = parseFloat(tr.getAttribute('data-amt') || '0');
      const hiddenMode=window.webNotesHiddenMode?.(tr);
      const ok = window.webNotesAllows?.(tr)!==false && (hiddenMode || ((isFav || listPeriodMatch(tr)) && isHomeListMatch(tr) && (!cat || rowCat === cat) && (minAmt === 0 || rowAmt >= minAmt))) && (!q || txt.includes(q));
      if (ok) {{
        matchedRows.push(tr);
      }} else {{
        tr.style.display = 'none';
      }}
    }});

    document.querySelectorAll(".tab-btn .cnt").forEach((el,i)=>{{const p=document.getElementById("panel-"+i);if(p)el.textContent=[...p.querySelectorAll("tbody tr[data-period-date]")].filter(tr=>window.webNotesAllows?.(tr)!==false&&(window.webNotesHiddenMode?.(tr)||listPeriodMatch(tr))).length;}});
    const cap=panel.querySelector(".current-tab-cap");if(cap){{const title=cap.querySelector("strong")?.textContent||"";cap.replaceChildren(document.createTextNode("현재 보기: "),Object.assign(document.createElement("strong"),{{textContent:title}}),document.createTextNode(" (총 "+matchedRows.length+"건)"));}}
    refreshHomeListLabel();
    matchedRows.forEach((tr,i) => tr.classList.toggle('visible-even', i % 2 === 1));
    const isMobile = layoutIsMobile();
    let pager = panel.querySelector('.pager');

    if(isFav && groupedProgress && allRows.some(tr=>tr.hasAttribute('data-progress-status'))) {{
      allRows.forEach(tr=>tr.style.display='none');
      const total=renderProgressGroups(panel,matchedRows.filter(tr=>tr.hasAttribute('data-progress-status')),isMobile);
      if(!pager) {{ pager=document.createElement('div');pager.className='pager';panel.appendChild(pager); }}
      const remain=Math.max(0,total-rangeEndPage*PAGE_SIZE);
      pager.style.display=isMobile&&remain?'flex':'none';
      pager.replaceChildren();
      if(isMobile&&remain) {{
        const more=document.createElement('button');more.type='button';more.className='load-more-btn';
        more.textContent='↓ 더 보기 ('+Math.min(PAGE_SIZE,remain)+'건 추가 · 남은 '+remain+'건)';
        more.onclick=loadMoreItems;pager.append(more);
      }}
      return;
    }}

    if (!isMobile) {{
      matchedRows.forEach(tr => tr.style.display = '');
      if (pager) pager.style.display = 'none';
      window.webNotesRefresh?.();
      return;
    }}

    const totalPages = Math.max(1, Math.ceil(matchedRows.length / PAGE_SIZE));
    if (rangeStartPage > totalPages) rangeStartPage = totalPages;
    if (rangeStartPage < 1) rangeStartPage = 1;
    if (rangeEndPage > totalPages) rangeEndPage = totalPages;
    if (rangeEndPage < rangeStartPage) rangeEndPage = rangeStartPage;

    const startIdx = (rangeStartPage - 1) * PAGE_SIZE;
    const endIdx = rangeEndPage * PAGE_SIZE;
    matchedRows.forEach((tr, i) => {{
      tr.style.display = (i >= startIdx && i < endIdx) ? '' : 'none';
    }});

    if (!pager) {{
      pager = document.createElement('div');
      pager.className = 'pager';
      panel.appendChild(pager);
    }}

    const remainCnt = Math.max(0, matchedRows.length - endIdx);
    const loadMoreHtml = remainCnt > 0
      ? `<button type="button" class="load-more-btn" onclick="loadMoreItems()">↓ 더 보기 (${{Math.min(PAGE_SIZE, remainCnt)}}건 추가 · 남은 ${{remainCnt}}건)</button>`
      : '';

    const shownFrom = matchedRows.length ? startIdx + 1 : 0;
    const shownTo = Math.min(endIdx, matchedRows.length);
    pager.style.display = 'flex';
    pager.innerHTML = `
      ${{loadMoreHtml}}
      <div class="pager-info">${{shownFrom}}–${{shownTo}} / 총 ${{matchedRows.length}}건</div>
    `;
  }}

  function loadMoreItems() {{
    rangeEndPage += 1;
    applyFilter(false);
  }}

  function updateScrollTopBtn() {{
    const btn = document.getElementById('scrollTopBtn');
    if (!btn) return;
    if (window.scrollY > 360) {{
      btn.classList.add('show');
    }} else {{
      btn.classList.remove('show');
    }}
  }}
  window.addEventListener('scroll', updateScrollTopBtn, {{ passive: true }});

  function copyText(btn) {{
    const txt = btn.getAttribute('data-copy') || '';
    if (!txt) return;
    navigator.clipboard.writeText(txt).then(() => {{ const orig = btn.textContent; btn.textContent = '복사됨'; setTimeout(() => {{ btn.textContent = orig; }}, 1200); }});
  }}
  function copyWeekly() {{
    const box = document.getElementById('weeklySummaryBox');
    if (box) navigator.clipboard.writeText(box.value).then(() => alert('주간 활동 현황이 복사되었습니다.'));
  }}
  function sortTable(th, colIdx) {{
    const table = th.closest('table');
    const tbody = table.querySelector('tbody');
    const isFav=Boolean(table.closest('#panel-4'));
    if(isFav) {{clearProgressHeaders(table);setProgressView(false,false);}}
    const rows = Array.from(tbody.querySelectorAll('tr'));
    if (rows.length <= 1) {{if(isFav)applyFilter(false);return;}}
    const curDir = th.getAttribute('data-sort') === 'asc' ? 'desc' : 'asc';
    table.querySelectorAll('th').forEach(h => h.removeAttribute('data-sort'));
    th.setAttribute('data-sort', curDir);
    rows.sort((a, b) => {{
      const da=a.children[colIdx]?.dataset.sortTime, db=b.children[colIdx]?.dataset.sortTime;
      if(da!==undefined || db!==undefined){{
        if(da===undefined)return 1;if(db===undefined)return -1;
        return curDir==='asc'?Number(da)-Number(db):Number(db)-Number(da);
      }}
      const ta = (a.children[colIdx]?.innerText || '').trim();
      const tb = (b.children[colIdx]?.innerText || '').trim();
      const na = parseFloat(ta.replace(/,/g, '').replace(/[^0-9.-]/g, ''));
      const nb = parseFloat(tb.replace(/,/g, '').replace(/[^0-9.-]/g, ''));
      const isNum = !isNaN(na) && !isNaN(nb) && /^[0-9,.\s원%]+$/.test(ta) && /^[0-9,.\s원%]+$/.test(tb);
      if (isNum) return curDir === 'asc' ? na - nb : nb - na;
      return curDir === 'asc' ? ta.localeCompare(tb, 'ko') : tb.localeCompare(ta, 'ko');
    }});
    rows.forEach((r,i) => {{tbody.appendChild(r);if(isFav)r.dataset.flatIndex=String(i);}});
    if (table.closest('#view-g2b')) applyFilter(false);
  }}
  function syncHeaderOffset() {{
    const hd = document.querySelector('header');
    if (!hd) return;
    document.documentElement.style.setProperty('--header-h', hd.offsetHeight + 'px');
  }}
  window.addEventListener('DOMContentLoaded', syncHeaderOffset);
  window.addEventListener('resize', syncHeaderOffset);
  const MARKET_DATA = {market_json};
  const MARKET_BUCKETS = {bucket_json};
  const REFRESH_DATA = {refresh_json};
  const dashboardApi = {json.dumps(STAR_API)};
  {MARKET_JS}
  {spec_script}
  {star_script}
</script>
<script>{prespec_width_js}</script>
<script>{sheet_width_js}</script>
<script>{column_resize_js}</script>
<script>{notice_hover_js}</script>
<script>{koica_scope_hover_js}</script>
<script>{main_bid_scroll_js}</script>
<script>{notice_scroll_js}</script>
<script>{row_selection_js}</script>
</body>
</html>'''
    with open("index.html", "w", encoding="utf-8") as f:
        f.write(page)
    # All three publishing workflows include share/. Publish only public timestamps.
    marker = Path("share/refresh.json")
    marker.parent.mkdir(exist_ok=True)
    write_json(marker, {key: refresh[key] for key in ("attempt", "last", "koica")})
    print("   -> 통합 대시보드 index.html 생성 완료")


# ==========================================
# 실행 시작
# ==========================================
TRACK_COLS = ["발굴 등록", "매칭키워드", "현재단계", "전환여부", "예산변화", "업무구분", "공고/등록번호", "사업명", "발주/수요기관", "예산/추정가격", "등록일시", "마감일시", "바로가기링크", "규격서링크1", "규격서링크2", "규격서링크3"]
FAV_COLS = ["발굴 등록", "발굴 진행상태", "사업분야", "세부분류", "업무구분", "공고/등록번호", "사업명", "핵심키워드", "발주/수요기관", "담당자", "예산/추정가격", "등록일시", "마감/발주시기", "규격서링크1", "규격서링크2", "규격서링크3", "발굴 등록일", "원본시트", "링크"]


def run_scan():
    print("0. 구글 시트 연결 및 모니터링/제외키워드/찜 양방향 동기화 중...")
    sh = connect_gsheet()
    if not STAR_API and any(r["name"] == STAR_VERSION for r in sh.list_named_ranges()):
        raise RuntimeError("별표 보호가 활성화된 시트입니다. STAR_API 설정을 복구하세요.")
    if is_ui_only:
        worksheets = {ws.title: ws for ws in sh.worksheets()}
        names = set(worksheets)
        if any(old in names for old in LEGACY_SHEETS):
            raise RuntimeError("최초 1회는 나라장터 전체 갱신을 실행해 시트 명칭을 변경해야 합니다. UI 전용 실행은 시트를 수정하지 않습니다.")
        tabs = {}
        source_rows = {}
        for name in FINAL_SHEET_ORDER[:6]:
            ws = worksheets[name]
            rows = read_favorite_rows(sh, ws)
            source_rows[name] = rows
            tabs[name] = pd.DataFrame(rows, columns=list(rows[0]) if rows else ws.row_values(1)).fillna("")
        if STAR_API:
            tabs["5. 발굴대상 사업"] = pd.DataFrame(live_favorites(source_rows["5. 발굴대상 사업"]))
        tabs["5. 발굴대상 사업"] = tabs["5. 발굴대상 사업"].reindex(columns=FAV_COLS, fill_value="").fillna("")
        def read_keywords(name):
            return [str(row[0]).strip() for row in worksheets[name].get_all_values()[1:] if row and str(row[0]).strip()]
        koica, koica_links_ui = load_excel_with_links(KOICA_EXCEL_PATH)
        ext, ext_links_ui = load_excel_with_links(EXT_ORGS_EXCEL_PATH)
        generate_html_dashboard(tabs, datetime.datetime.now(KST).strftime("%Y-%m-%d %H:%M"), sh.url,
            read_keywords("모니터링 키워드"), read_keywords("제외키워드"), koica, koica_links_ui, ext, ext_links_ui,
            cell_links=sheet_cell_links(sh, tabs, worksheets, source_rows))
        return
    migrate_dashboard_names(sh)
    prev_tracking_map = load_prev_tracking_stages(sh)
    watch_keywords = load_and_style_watch_keywords(sh)
    exclude_keywords = load_and_style_exclude_keywords(sh)
    df_favorites, fav_keys, fav_title_keys = load_and_sync_favorites_gsheet(sh)

    print("1. 나라장터 API 수집 중 (동시 2개, 오류 유형별 제한 재시도)...")
    plan_base = "https://apis.data.go.kr/1230000/ao/OrderPlanSttusService"
    plan_extra = {"orderBgnYm": start_ym, "orderEndYm": end_ym}
    prespec_base = "https://apis.data.go.kr/1230000/ao/HrcspSsstndrdInfoService"
    bid_base = "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02"
    scs_base = "https://apis.data.go.kr/1230000/as/ScsbidInfoService"

    tasks = {
        "plan_thng": (plan_base, "getOrderPlanSttusListThng", "물품", plan_extra, 10),
        "plan_servc": (plan_base, "getOrderPlanSttusListServc", "용역", plan_extra, 10),
        "plan_cnstwk": (plan_base, "getOrderPlanSttusListCnstwk", "공사", plan_extra, 10),
        "plan_frgcpt": (plan_base, "getOrderPlanSttusListFrgcpt", "외자", plan_extra, 10),
        "pre_thng": (prespec_base, "getPublicPrcureThngInfoThng", "물품", None, 10),
        "pre_servc": (prespec_base, "getPublicPrcureThngInfoServc", "용역", None, 10),
        "pre_frgcpt": (prespec_base, "getPublicPrcureThngInfoFrgcpt", "외자", None, 10),
        "pre_cnstwk": (prespec_base, "getPublicPrcureThngInfoCnstwk", "공사", None, 10),
        "bid_thng": (bid_base, "getBidPblancListInfoThng02", "물품", None, 10),
        "bid_servc": (bid_base, "getBidPblancListInfoServc02", "용역", None, 10),
        "bid_cnstwk": (bid_base, "getBidPblancListInfoCnstwk02", "공사", None, 10),
        "bid_frgcpt": (bid_base, "getBidPblancListInfoFrgcpt02", "외자", None, 10),
    }

    results_map = {}
    with ThreadPoolExecutor(max_workers=2) as executor:
        future_to_key = {executor.submit(fetch_g2b_api, *args): key for key, args in tasks.items()}
        for future in as_completed(future_to_key):
            key = future_to_key[future]
            try:
                results_map[key] = future.result()
            except Exception:
                results_map[key] = []

    # First-pass workers have stopped. Retry only transient failed operations
    # with fresh connections and a single attempt per page.
    def recover_fetch(*args):
        with requests.Session() as fresh:
            return fetch_g2b_api(*args, session=fresh, max_attempts=1)
    recover_primary_tasks(tasks, results_map, API_COMPLETE, API_REASON, API_GUARD, recover_fetch)

    primary_complete = {
        group: all(API_COMPLETE.get((args[1], args[2]), False)
                   for key, args in tasks.items() if key.startswith(group + "_"))
        for group in ("plan", "pre", "bid")
    }
    raw_plans = results_map.get("plan_thng", []) + results_map.get("plan_servc", []) + results_map.get("plan_frgcpt", []) + results_map.get("plan_cnstwk", [])
    raw_prespec = results_map.get("pre_thng", []) + results_map.get("pre_servc", []) + results_map.get("pre_frgcpt", []) + results_map.get("pre_cnstwk", [])
    raw_bids = results_map.get("bid_thng", []) + results_map.get("bid_servc", []) + results_map.get("bid_frgcpt", []) + results_map.get("bid_cnstwk", [])


    df_old_awards = load_existing_sheet_df(sh, "6. 낙찰결과")
    award_full_scan = df_old_awards.empty or os.environ.get("AWARD_FULL_SCAN") == "1"

    def fetch_awards_1year(base_url, api_path, category_name):
        api_key = (api_path, category_name)
        def fetch_window(first, last):
            ep = {"inqryBgnDt": first.strftime("%Y%m%d0000"),
                  "inqryEndDt": last.strftime("%Y%m%d2359")}
            rows = fetch_g2b_api(base_url, api_path, category_name, extra_params=ep, max_pages=30)
            return rows, API_COMPLETE.get(api_key, False), API_REASON.get(api_key, "")
        rows, complete = collect_award_windows(
            fetch_window, today.date(), award_cutoff_date, award_full_scan,
            blocked=lambda: API_GUARD.blocked(base_url, api_path))
        API_COMPLETE[api_key] = complete
        return rows


    print("   -> 낙찰결과 수집: " + ("최근 1년 전체" if award_full_scan else "최근 7일 증분 갱신 (기존 1년 데이터 유지)"))
    award_tasks = [
        (scs_base, "getScsbidListSttusThng", "물품"),
        (scs_base, "getScsbidListSttusServc", "용역"),
        (scs_base, "getScsbidListSttusFrgcpt", "외자"),
        (scs_base, "getScsbidListSttusCnstwk", "공사"),
    ]
    raw_awards = []
    with ThreadPoolExecutor(max_workers=2) as executor:
        futs = [executor.submit(fetch_awards_1year, *args) for args in award_tasks]
        for fut in as_completed(futs):
            try:
                raw_awards.extend(fut.result())
            except Exception as e:
                print(f"   -> 낙찰결과 1년치 수집 중 오류: {e}")

    print("   -> 낙찰결과 수집 상태: " + ", ".join(f"{cat}: {'완료' if API_COMPLETE.get((path, cat), False) else '불완전'}" for _, path, cat in award_tasks))
    print("2. 타겟 사업 분류 중...")
    filtered_plans = [p for p in raw_plans if match_keywords(plan_search_text(p), p.get("orderInsttNm", "") or p.get("dminsttNm", ""), exclude_keywords, p.get("업무구분", ""))]
    filtered_prespec = [p for p in raw_prespec if match_keywords(p.get("bizNm", "") or p.get("prdctClsfcNoNm", ""), p.get("orderInsttNm", ""), exclude_keywords, p.get("업무구분", ""))]
    filtered_bids = [b for b in raw_bids if match_keywords(b.get("bidNtceNm", ""), b.get("ntceInsttNm", "") or b.get("dminsttNm", ""), exclude_keywords, b.get("업무구분", ""))]

    plan_texts = [f"{plan_search_text(p)} (기관: {p.get('orderInsttNm', '') or p.get('dminsttNm', '')})" for p in filtered_plans]
    pre_texts = [f"{p.get('bizNm', '') or p.get('prdctClsfcNoNm', '')} (기관: {p.get('orderInsttNm', '')})" for p in filtered_prespec]
    bid_texts = [f"{b.get('bidNtceNm', '')} (기관: {b.get('ntceInsttNm', '') or b.get('dminsttNm', '')})" for b in filtered_bids]

    populate_ai_cache_parallel(plan_texts + pre_texts + bid_texts)

    plan_results = []
    for p, txt in zip(filtered_plans, plan_texts):
        title = p.get("bizNm", "") or p.get("prdctClsfcNoNm", "")
        org = p.get("orderInsttNm", "") or p.get("dminsttNm", "")
        search_title = plan_search_text(p)
        info = (ict_construction_classify(title) if p.get("업무구분") == "공사" else None) or computing_classify(search_title, org, exclude_keywords, p.get("업무구분", "")) or ai_cache.get(txt) or fallback_classify(search_title, org, exclude_keywords)
        if info.get("사업분야") != "제외":
            raw_amt = str(p.get("sumOrderAmt", "") or p.get("asignBdgtAmt", "")).replace(",", "").strip()
            amt_val = int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt
            plan_no = p.get("orderPlanNo", "") or p.get("orderPlanUntyNo", "")
            row_key = extract_key_from_row({"발주계획번호": plan_no, "사업명": title})
            plan_results.append({
                "발굴 등록": is_favorited(row_key, title, fav_keys, fav_title_keys),
                "사업분야": info.get("사업분야", ""),
                "세부분류": info.get("세부분류", ""),
                "업무구분": p.get("업무구분", ""),
                "발주계획번호": plan_no,
                "사업명": title,
                "핵심키워드": info.get("핵심키워드", ""),
                "수요기관": org,
                "담당자": p.get("ofclNm", ""),
                "진행일자": str(p.get("nticeDt", "") or p.get("rgstDt", "")).strip(),
                "발주시기": f"{p.get('orderYear', '')}/{p.get('orderMnth', '')}".strip("/"),
                "예산금액": amt_val,
            })
    plan_results.sort(key=lambda x: date_sort_key(x.get("진행일자", "")), reverse=True)

    prespec_results = []
    for p, txt in zip(filtered_prespec, pre_texts):
        title = p.get("bizNm", "") or p.get("prdctClsfcNoNm", "")
        org = p.get("orderInsttNm", "")
        info = (ict_construction_classify(title) if p.get("업무구분") == "공사" else None) or computing_classify(title, org, exclude_keywords, p.get("업무구분", "")) or ai_cache.get(txt) or fallback_classify(title, org, exclude_keywords)
        if info.get("사업분야") != "제외":
            raw_amt = str(p.get("asignBdgtAmt", "")).replace(",", "").strip()
            amt_val = int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt
            reg_no = str(p.get("bfSpecRgstNo", "")).strip()
            row_key = extract_key_from_row({"사전규격등록번호": reg_no, "품명/사업명": title})
            prespec_results.append({
                "발굴 등록": is_favorited(row_key, title, fav_keys, fav_title_keys),
                "사업분야": info.get("사업분야", ""),
                "세부분류": info.get("세부분류", ""),
                "업무구분": p.get("업무구분", ""),
                "사전규격등록번호": reg_no,
                "품명/사업명": title,
                "핵심키워드": info.get("핵심키워드", ""),
                "발주기관": org,
                "배정예산액": amt_val,
                "규격공개일시": str(p.get("rgstDt", "")).strip(),
                "의견등록마감일": str(p.get("opninRgstClseDt", "")).strip(),
                "규격서링크1": str(p.get("specDocFileUrl1", "")).strip(),
                "규격서링크2": str(p.get("specDocFileUrl2", "")).strip(),
                "규격서링크3": str(p.get("specDocFileUrl3", "")).strip(),
            })
    # Carry forward already collected open pre-specs only after they age out
    # of the API query window. Never resurrect a record returned by today's API
    # but intentionally excluded, or a record with a closed/unknown deadline.
    if prespec_results:
        pre_query_start = datetime.datetime.strptime(start_dt, "%Y%m%d%H%M").replace(tzinfo=KST)
        observed_pre_ids = {str(p.get("bfSpecRgstNo") or "").strip() for p in raw_prespec}
        old_pre = load_existing_sheet_df(sh, "2. 사전규격")
        carried = 0
        for old_row in old_pre.to_dict("records"):
            old_id = str(old_row.get("사전규격등록번호") or "").strip()
            old_stamp = parse_datetime_safe(old_row.get("규격공개일시", ""))
            old_title = str(old_row.get("품명/사업명") or "")
            if not old_id or old_id in observed_pre_ids or old_stamp is None or old_stamp >= pre_query_start:
                continue
            if not prespec_open_until(old_row, today) or not match_keywords(old_title, old_row.get("발주기관", ""), exclude_keywords, old_row.get("업무구분", "")):
                continue
            row_key = extract_key_from_row(old_row)
            old_row["발굴 등록"] = is_favorited(row_key, old_title, fav_keys, fav_title_keys)
            prespec_results.append({k: old_row.get(k, "") for k in prespec_results[0]})
            observed_pre_ids.add(old_id)
            carried += 1
        if carried:
            print(f"   -> 의견접수중인 기존 사전규격 {carried}건 유지")
    prespec_results.sort(key=lambda x: date_sort_key(x.get("규격공개일시", "")), reverse=True)

    bid_results = []
    for b, txt in zip(filtered_bids, bid_texts):
        title = str(b.get("bidNtceNm", ""))
        org = str(b.get("ntceInsttNm", "") or b.get("dminsttNm", ""))
        info = (ict_construction_classify(title) if b.get("업무구분") == "공사" else None) or computing_classify(title, org, exclude_keywords, b.get("업무구분", "")) or ai_cache.get(txt) or fallback_classify(title, org, exclude_keywords)
        if info.get("사업분야") != "제외":
            raw_amt = str(b.get("presmptPrce", "") or b.get("asignBdgtAmt", "")).replace(",", "").strip()
            amt_val = int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt
            bid_no = f"{b.get('bidNtceNo', '')}-{b.get('bidNtceOrd', '')}"
            row_key = extract_key_from_row({"공고번호": bid_no, "공고명": title})
            bid_results.append({
                "발굴 등록": is_favorited(row_key, title, fav_keys, fav_title_keys),
                "사업분야": info.get("사업분야", ""),
                "세부분류": info.get("세부분류", ""),
                "업무구분": b.get("업무구분", ""),
                "공고번호": bid_no,
                "공고명": title,
                "핵심키워드": info.get("핵심키워드", ""),
                "발주/수요기관": org,
                "추정가격": amt_val,
                "공고일시": str(b.get("bidNtceDt", "")).strip(),
                "마감일시": str(b.get("bidClseDt", "")).strip(),
                "공고링크": str(b.get("bidNtceUrl", "")).strip(),
                "규격서링크1": str(b.get("ntceSpecDocUrl1", "")).strip(),
                "규격서링크2": str(b.get("ntceSpecDocUrl2", "")).strip(),
                "규격서링크3": str(b.get("ntceSpecDocUrl3", "")).strip(),
            })
    bid_results.sort(key=lambda x: date_sort_key(x.get("공고일시", "")), reverse=True)

    tracking_results = []
    if watch_keywords:
        for p in raw_plans:
            title = str(p.get("bizNm", "") or p.get("prdctClsfcNoNm", ""))
            org = str(p.get("orderInsttNm", "") or p.get("dminsttNm", ""))
            matched_kw = [kw for kw in watch_keywords if kw.upper() in f"{title} {org}".upper()]
            if matched_kw:
                raw_amt = str(p.get("sumOrderAmt", "") or p.get("asignBdgtAmt", "")).replace(",", "").strip()
                tracking_results.append({
                    "매칭키워드": ", ".join(matched_kw),
                    "현재단계": "발주계획",
                    "전환여부": "",
                    "예산변화": "",
                    "업무구분": p.get("업무구분", ""),
                    "공고/등록번호": str(p.get("orderPlanNo", "") or p.get("orderPlanUntyNo", "")).strip(),
                    "사업명": title,
                    "발주/수요기관": org,
                    "예산/추정가격": int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt,
                    "등록일시": str(p.get("nticeDt", "") or p.get("rgstDt", "")).strip(),
                    "마감일시": f"{p.get('orderYear', '')}/{p.get('orderMnth', '')}".strip("/"),
                    "바로가기링크": "",
                })

        for p in raw_prespec:
            title = str(p.get("bizNm", "") or p.get("prdctClsfcNoNm", ""))
            org = str(p.get("orderInsttNm", ""))
            matched_kw = [kw for kw in watch_keywords if kw.upper() in f"{title} {org}".upper()]
            if matched_kw:
                raw_amt = str(p.get("asignBdgtAmt", "")).replace(",", "").strip()
                tracking_results.append({
                    "매칭키워드": ", ".join(matched_kw),
                    "현재단계": "사전규격",
                    "전환여부": "",
                    "예산변화": "",
                    "업무구분": p.get("업무구분", ""),
                    "공고/등록번호": str(p.get("bfSpecRgstNo", "")).strip(),
                    "사업명": title,
                    "발주/수요기관": org,
                    "예산/추정가격": int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt,
                    "등록일시": str(p.get("rgstDt", "")).strip(),
                    "마감일시": str(p.get("opninRgstClseDt", "")).strip(),
                    "바로가기링크": "",
                    "규격서링크1": str(p.get("specDocFileUrl1", "")).strip(),
                    "규격서링크2": str(p.get("specDocFileUrl2", "")).strip(),
                    "규격서링크3": str(p.get("specDocFileUrl3", "")).strip(),
                })

        for b in raw_bids:
            title = str(b.get("bidNtceNm", ""))
            org = str(b.get("ntceInsttNm", "") or b.get("dminsttNm", ""))
            matched_kw = [kw for kw in watch_keywords if kw.upper() in f"{title} {org}".upper()]
            if matched_kw:
                raw_amt = str(b.get("presmptPrce", "") or b.get("asignBdgtAmt", "")).replace(",", "").strip()
                tracking_results.append({
                    "매칭키워드": ", ".join(matched_kw),
                    "현재단계": "본규격",
                    "전환여부": "",
                    "예산변화": "",
                    "업무구분": b.get("업무구분", ""),
                    "공고/등록번호": f"{b.get('bidNtceNo', '')}-{b.get('bidNtceOrd', '')}",
                    "사업명": title,
                    "발주/수요기관": org,
                    "예산/추정가격": int(float(raw_amt)) if raw_amt.replace(".", "", 1).isdigit() else raw_amt,
                    "등록일시": str(b.get("bidNtceDt", "")).strip(),
                    "마감일시": str(b.get("bidClseDt", "")).strip(),
                    "바로가기링크": str(b.get("bidNtceUrl", "")).strip(),
                    "규격서링크1": str(b.get("ntceSpecDocUrl1", "")).strip(),
                    "규격서링크2": str(b.get("ntceSpecDocUrl2", "")).strip(),
                    "규격서링크3": str(b.get("ntceSpecDocUrl3", "")).strip(),
                })

    dedup_track = {}
    no_title_track = []
    for item in tracking_results:
        t_key = norm_title_key(item.get("사업명", ""))
        if not t_key:
            no_title_track.append(item)
            continue
        cur_rank = stage_rank(item.get("현재단계", ""))
        cur_dt = date_sort_key(item.get("등록일시", ""))
        if t_key not in dedup_track:
            dedup_track[t_key] = item
        else:
            prev = dedup_track[t_key]
            prev_rank = stage_rank(prev.get("현재단계", ""))
            prev_dt = date_sort_key(prev.get("등록일시", ""))
            if (cur_rank > prev_rank) or (cur_rank == prev_rank and cur_dt > prev_dt):
                prev_amt = parse_num_safe(prev.get("예산/추정가격", 0))
                cur_amt = parse_num_safe(item.get("예산/추정가격", 0))
                if prev_amt > 0 and cur_amt > 0 and abs(cur_amt - prev_amt) >= 10000:
                    diff = cur_amt - prev_amt
                    item["예산변화"] = f"증가 +{format_amt_kr(diff)}" if diff > 0 else f"감소 -{format_amt_kr(abs(diff))}"
                dedup_track[t_key] = item

    tracking_results = list(dedup_track.values()) + no_title_track
    for item in tracking_results:
        tk = norm_title_key(item.get("사업명", ""))
        prev_info = prev_tracking_map.get(tk)
        if prev_info:
            cur_st = item.get("현재단계", "")
            if stage_rank(cur_st) > stage_rank(prev_info.get("stage", "")):
                item["전환여부"] = f"{cur_st} 전환"
            if not item.get("예산변화") and prev_info.get("amt", 0) > 0:
                cur_amt = parse_num_safe(item.get("예산/추정가격", 0))
                diff = cur_amt - prev_info["amt"]
                if cur_amt > 0 and abs(diff) >= 10000:
                    item["예산변화"] = f"증가 +{format_amt_kr(diff)}" if diff > 0 else f"감소 -{format_amt_kr(abs(diff))}"

    stage_order = {"본규격": 0, "사전규격": 1, "발주계획": 2}
    tracking_results.sort(key=lambda x: date_sort_key(x.get("등록일시", "")), reverse=True)


    # 6. 낙찰결과 누적 DB화 (최근 365일 보관)
    bid_no_set = {str(b.get("공고번호", "")).strip() for b in bid_results if b.get("공고번호")}
    plan_prespec_keys = (
        {norm_title_key(x.get("사업명", "")) for x in plan_results}
        | {norm_title_key(x.get("품명/사업명", "")) for x in prespec_results}
        | {norm_title_key(x.get("공고명", "")) for x in bid_results}
    ) - {""}

    new_awards = []
    for a in raw_awards:
        title = str(a.get("bidNtceNm", ""))
        org = str(a.get("dminsttNm", "") or a.get("ntceInsttNm", ""))
        bid_no = f"{a.get('bidNtceNo', '')}-{a.get('bidNtceOrd', '')}"
        t_key = norm_title_key(title)

        if bid_no in bid_no_set:
            match_source = "본규격일치"
        elif t_key and t_key in plan_prespec_keys:
            match_source = "발주/사전/본일치"
        elif match_keywords(title, org, exclude_keywords, a.get("업무구분", "")):
            match_source = "키워드"
        else:
            continue

        info = (ict_construction_classify(title) if a.get("업무구분") == "공사" else None) or fallback_classify(title, org, exclude_keywords)
        if match_source == "키워드" and info.get("사업분야") == "제외":
            continue

        raw_suc_amt = str(a.get("sucsfbidAmt", "")).replace(",", "").strip()
        raw_base_amt = str(a.get("bssamt", "") or a.get("presmptPrce", "")).replace(",", "").strip()
        open_dt = str(a.get("rlOpengDt", "") or a.get("opengDt", "") or a.get("fnlSucsfDate", "")).strip()

        d_open = parse_date_safe(open_dt)
        if d_open is not None and d_open < award_cutoff_date:
            continue

        new_awards.append({
            "공고번호": bid_no,
            "개찰일시": open_dt,
            "매칭출처": match_source,
            "사업분야": info.get("사업분야", ""),
            "업무구분": a.get("업무구분", ""),
            "공고명": title,
            "수요기관": org,
            "기초/추정금액": int(float(raw_base_amt)) if raw_base_amt.replace(".", "", 1).isdigit() else raw_base_amt,
            "1순위낙찰업체": a.get("bidwinnrNm", ""),
            "낙찰금액": int(float(raw_suc_amt)) if raw_suc_amt.replace(".", "", 1).isdigit() else raw_suc_amt,
            "투찰률(%)": a.get("sucsfbidRate", ""),
            "참가업체수": a.get("prtcptCnum", ""),
        })

    df_new_awards = pd.DataFrame(new_awards) if new_awards else pd.DataFrame()
    if not df_old_awards.empty and not df_new_awards.empty:
        df_awards = pd.concat([df_old_awards, df_new_awards], ignore_index=True)
    elif not df_new_awards.empty:
        df_awards = df_new_awards
    else:
        df_awards = df_old_awards

    if not df_awards.empty and "공고번호" in df_awards.columns:
        df_awards = df_awards.drop_duplicates(subset=["공고번호"], keep="last")
        if "개찰일시" in df_awards.columns:
            df_awards["_tmp_dt"] = df_awards["개찰일시"].apply(parse_date_safe)
            df_awards = df_awards[df_awards["_tmp_dt"].apply(lambda d: d is None or d >= award_cutoff_date)].copy()
            df_awards = sorted_notice_frame(df_awards.drop(columns=["_tmp_dt"]), "개찰일시")

    print("3. 구글 시트(1~6번 + 모니터링/제외키워드) 업데이트 및 정렬 중...")


    df_plan_out = pd.DataFrame(plan_results) if plan_results else pd.DataFrame()
    df_pre_out = pd.DataFrame(prespec_results) if prespec_results else pd.DataFrame()
    df_bid_out = pd.DataFrame(bid_results) if bid_results else pd.DataFrame()
    for item in tracking_results:
        item["발굴 등록"] = is_favorited(extract_key_from_row(item), item.get("사업명", ""), fav_keys, fav_title_keys)
    df_track_out = pd.DataFrame(tracking_results).reindex(columns=TRACK_COLS).fillna("")

    if not STAR_API:
        df_favorites = refresh_favorite_details(df_favorites, (
            ("1. 발주계획", plan_results), ("2. 사전규격", prespec_results), ("3. 본규격", bid_results),
        ))

    if not df_favorites.empty:
        df_fav_out = df_favorites.drop(columns=["고유키"], errors="ignore")
        for c in FAV_COLS:
            if c not in df_fav_out.columns:
                df_fav_out[c] = ""
        df_fav_out = df_fav_out[FAV_COLS].fillna("")
    else:
        df_fav_out = pd.DataFrame(columns=FAV_COLS)

    # A partial response must not replace a previously complete sheet.
    # Keep prior notices and add observed results without regressing tracked stages.
    def keep_partial(new, name, complete):
        if complete or new.empty:
            return new
        old = load_existing_sheet_df(sh, name)
        if old.empty:
            return new
        if name == "4. 키워드 매칭 공고":
            key = lambda row: norm_title_key(row.get("사업명", "")) or extract_key_from_row(row)
            rank = lambda row: (stage_rank(row.get("현재단계", "")), date_sort_key(row.get("등록일시", "")))
        else:
            def key(row):
                ident = extract_key_from_row(row)
                return (str(row.get("업무구분", "")), ident) if ident else None
            rank = None
        merged = preserve_partial_rows(old.fillna("").to_dict("records"),
                                       new.fillna("").to_dict("records"), key, rank)
        print(f"   -> [부분수집 보호] {name}: 기존 {len(old)}건 + 관측 {len(new)}건 -> {len(merged)}건")
        return pd.DataFrame(merged).reindex(columns=new.columns, fill_value="").fillna("")

    df_plan_out = keep_partial(df_plan_out, "1. 발주계획", primary_complete["plan"])
    df_pre_out = keep_partial(df_pre_out, "2. 사전규격", primary_complete["pre"])
    df_bid_out = keep_partial(df_bid_out, "3. 본규격", primary_complete["bid"])
    df_track_out = keep_partial(df_track_out, "4. 키워드 매칭 공고", all(primary_complete.values()))

    df_plan_out = sorted_notice_frame(df_plan_out, "진행일자")
    df_pre_out = sorted_notice_frame(df_pre_out, "규격공개일시")
    df_bid_out = sorted_notice_frame(df_bid_out, "공고일시")
    df_track_out = sorted_notice_frame(df_track_out, "등록일시")
    df_fav_out = sorted_notice_frame(df_fav_out, "등록일시")

    if plan_results:
        write_and_style_sheet(sh, "1. 발주계획", df_plan_out, use_checkbox=True)
    else:
        print("   -> [안전장치] 1. 발주계획 0건 수집되어 기존 시트 데이터를 유지합니다.")
        df_plan_out = load_existing_sheet_df(sh, "1. 발주계획")

    if prespec_results:
        write_and_style_sheet(sh, "2. 사전규격", df_pre_out, use_checkbox=True)
    else:
        print("   -> [안전장치] 2. 사전규격 0건 수집되어 기존 시트 데이터를 유지합니다.")
        df_pre_out = load_existing_sheet_df(sh, "2. 사전규격")

    if bid_results:
        write_and_style_sheet(sh, "3. 본규격", df_bid_out, use_checkbox=True)
    else:
        print("   -> [안전장치] 3. 본규격 0건 수집되어 기존 시트 데이터를 유지합니다.")
        df_bid_out = load_existing_sheet_df(sh, "3. 본규격")

    if tracking_results:
        write_and_style_sheet(sh, "4. 키워드 매칭 공고", df_track_out, min_rows=30, use_checkbox=True)
    else:
        print("   -> [안전장치] 4. 키워드 매칭 공고 0건 수집되어 기존 시트 데이터를 유지합니다.")
        df_track_out = load_existing_sheet_df(sh, "4. 키워드 매칭 공고")

    if not STAR_API:
        write_and_style_sheet(sh, "5. 발굴대상 사업", df_fav_out, min_rows=30, use_checkbox=True, status_dropdown=True)

    if not df_awards.empty:
        write_and_style_sheet(sh, "6. 낙찰결과", df_awards)

    cleanup_and_reorder_sheets(sh)

    df_koica, koica_links = load_excel_with_links(KOICA_EXCEL_PATH)
    df_ext, ext_links = load_excel_with_links(EXT_ORGS_EXCEL_PATH)

    dashboard_tabs = {
        "1. 발주계획": df_plan_out,
        "2. 사전규격": df_pre_out,
        "3. 본규격": df_bid_out,
        "4. 키워드 매칭 공고": df_track_out,
        "5. 발굴대상 사업": df_fav_out,
        "6. 낙찰결과": df_awards if not df_awards.empty else pd.DataFrame(),
    }
    scan_complete = all(primary_complete.values()) and all((plan_results, prespec_results, bid_results))
    if STAR_API:
        # A star may have changed during collection. Never publish the early snapshot.
        current, _, _ = load_and_sync_favorites_gsheet(sh)
        dashboard_tabs[FINAL_SHEET_ORDER[4]] = current.reindex(columns=FAV_COLS, fill_value="").fillna("")
    finished = datetime.datetime.now(KST)
    next_state = update_state((df_plan_out, df_pre_out, df_bid_out), today, scan_complete)
    # Read-only, bounded lookup independent of the five-day source tables.
    if raw_plans or raw_prespec or raw_bids or any(primary_complete.values()):
        collect_long_watch(next_state,dashboard_tabs[FINAL_SHEET_ORDER[4]].fillna("").to_dict("records"),
            UNQUOTED_KEY,finished,raw_prespec,raw_bids)
    else:
        print("   -> 핵심 API 전체 수집 불완전: 장기 관심사업 추가 조회 보류 (기존 이력 보존)")
    if df_koica is not None and not df_koica.empty:
        next_state["koica_matches"] = merge_koica_matches(df_koica.fillna("").to_dict("records"), koica_raw_candidates(raw_plans, raw_prespec, raw_bids), next_state.get("koica_matches", {}))
    bid_complete = all(API_COMPLETE.get((tasks[k][1], tasks[k][2]), False) for k in ("bid_thng", "bid_servc", "bid_frgcpt", "bid_cnstwk"))
    notice_rows = raw_bids
    if bid_complete and not next_state.get("notice_backfill_30_complete"):
        notice_rows = []
        for offset in range(0, 30, 5):
            window_end = today - datetime.timedelta(days=offset)
            window_start = window_end - datetime.timedelta(days=4)
            params = {"inqryBgnDt": window_start.strftime("%Y%m%d0000"), "inqryEndDt": window_end.strftime("%Y%m%d2359")}
            for k in ("bid_thng", "bid_servc", "bid_frgcpt", "bid_cnstwk"):
                base, path, category, _, pages = tasks[k]
                notice_rows.extend(fetch_g2b_api(base, path, category, extra_params=params, max_pages=pages))
                if not API_COMPLETE.get((path, category), False):
                    bid_complete = False
                    break
            if not bid_complete:
                break
        if bid_complete:
            next_state["notice_backfill_30_complete"] = True
    next_state["notice_scan_complete"] = bid_complete
    if bid_complete:
        notice_relevant = [{"공고번호": b.get("bidNtceNo", "")} for b in notice_rows if match_keywords(b.get("bidNtceNm", ""), b.get("ntceInsttNm", "") or b.get("dminsttNm", ""), exclude_keywords, b.get("업무구분", ""))]
        notice_relevant += [{"공고번호":r["number"]} for track in next_state.get("long_watch",{}).values()
            for r in current_stages(track) if r["stage"]=="본규격"]
        update_notice_changes(next_state, notice_rows, notice_relevant, dashboard_tabs[FINAL_SHEET_ORDER[4]].to_dict("records"), finished)
        next_state["notice_last_complete"] = finished.isoformat(timespec="seconds")
    next_state["api_health"] = dict(API_GUARD.summary(), primary_complete=primary_complete,
                                    empty_preserved=[k for k, rows in (("plan", plan_results), ("pre", prespec_results), ("bid", bid_results)) if primary_complete[k] and not rows],
                                    attempted_at=finished.isoformat(timespec="seconds"))
    next_state.update(run_metadata(os.environ))
    print("   -> API 진단:", json.dumps(next_state["api_health"], ensure_ascii=False))
    next_state["last_attempt"] = finished.isoformat(timespec="seconds")
    if scan_complete:
        next_state["last_complete"] = finished.isoformat(timespec="seconds")
    generate_html_dashboard(dashboard_tabs, finished.strftime("%Y-%m-%d %H:%M"), sh.url,
        watch_keywords, exclude_keywords, df_koica, koica_links, df_ext, ext_links,
        cell_links=sheet_cell_links(sh, dashboard_tabs), dashboard_state=next_state)
    write_json(STATE, next_state)

    print(f"\n전체 완료! 총 소요시간: {time.time() - t_start_all:.1f}초")


if __name__ == "__main__":
    run_scan()

