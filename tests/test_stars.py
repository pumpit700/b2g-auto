"""Exercise the real page, signing, API and batch builder without a Google account."""
import base64
import datetime as dt
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import chdir
from unittest.mock import Mock, patch

import pandas as pd
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from playwright.sync_api import sync_playwright, expect
from flask import Flask
from werkzeug.serving import make_server

import scan_g2b_sheet as d
from stars_api import COLUMNS, FAVORITES, SOURCES, MATCH, SheetStore, Conflict, create_app


class Book:
    """Small in-memory stand-in for Sheets grid reads and atomic writes."""
    def __init__(self):
        self.version = ""
        self.writes = 0
        now = dt.datetime.now(d.KST)
        bid = {"발굴 등록": False, "공고번호": "B1", "공고명": "같은 제목 <시범>",
               "공고일시": now.strftime("%Y-%m-%d %H:%M"), "발주/수요기관": "기관 가",
               "마감일시": (now + dt.timedelta(days=2)).strftime("%Y-%m-%d"),
               "규격서링크1": "https://example.org/test", "추정가격": 123456,
               "공고링크": "https://www.g2b.go.kr/link/test"}
        self.data = {SOURCES[0]: [], SOURCES[1]: [], SOURCES[2]: [
            bid, dict(bid, 공고번호="B2", **{"발주/수요기관": "기관 나"})],
            MATCH: [{"발굴 등록": False, "현재단계":"본규격", "공고/등록번호":"B1",
                     "사업명":bid["공고명"], "등록일시":bid["공고일시"]}],
            FAVORITES: [], d.FINAL_SHEET_ORDER[5]: []}

    def fetch_sheet_metadata(self, params):
        name = params["ranges"][0].split("'")[1]
        rows = self.data[name]
        headers = COLUMNS if name == FAVORITES else list(rows[0]) if rows else ["공고번호"]
        values = [headers] + [[r.get(k, "") for k in headers] for r in rows]
        return {"namedRanges":[{"name":d.STAR_VERSION, "namedRangeId":self.version}] if self.version else [],
                "sheets":[{"properties":{"sheetId":list(self.data).index(name), "title":name,
                                         "gridProperties":{"rowCount":1}},
                           "data":[{"rowData":[{"values":[{"formattedValue":str(v)} for v in row]} for row in values]}]}]}

    def batch_update(self, body):
        requests = body["requests"]
        if self.version:
            assert requests[0]["deleteNamedRange"]["namedRangeId"] == self.version
        self.version = next(r["addNamedRange"]["namedRange"]["namedRangeId"] for r in requests if "addNamedRange" in r)
        update = requests[-1]["updateCells"]
        assert update["start"]["sheetId"] == 4
        index = update["start"]["rowIndex"] - 1
        if index == len(self.data[FAVORITES]):
            self.data[FAVORITES].append({})
        for key, cell in zip(COLUMNS, update["rows"][0]["values"]):
            self.data[FAVORITES][index][key] = next(iter(cell["userEnteredValue"].values()))
        self.writes += 1

    def page(self):
        frames = {name:pd.DataFrame(rows, columns=COLUMNS if name == FAVORITES else None)
                  for name, rows in self.data.items()}
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            d.generate_html_dashboard(frames, "test")
            return Path("index.html").read_text()


class Stars(unittest.TestCase):
    def test_scan_during_change(self):
        book = Book()
        store = SheetStore(book)
        store.change("3:B1", True, "")
        sh = Mock()
        sh.worksheet.return_value.title = FAVORITES
        sh.worksheet.return_value.get_all_records.side_effect = lambda: [
            r.copy() for r in book.data[FAVORITES]]
        written = []

        def write(sh, name, df, **kwargs):
            written.append(name)

        def during_scan(sh):
            store.change("3:B1", False, book.version)
            store.change("3:B2", True, book.version)

        with patch.multiple(d, STAR_API="https://example.org", is_ui_only=False,
                            connect_gsheet=lambda:sh, load_prev_tracking_stages=lambda sh:{},
                            migrate_dashboard_names=Mock(), cleanup_and_reorder_sheets=during_scan,
                            load_and_style_watch_keywords=lambda sh:[], load_and_style_exclude_keywords=lambda sh:[],
                            fetch_g2b_api=Mock(return_value=[]), populate_ai_cache_parallel=Mock(),
                            load_existing_sheet_df=Mock(return_value=pd.DataFrame()),
                            write_and_style_sheet=write, write_json=Mock(), update_state=Mock(return_value={}),
                            load_excel_with_links=Mock(return_value=(None, None)),
                            generate_html_dashboard=Mock()):
            d.run_scan()
            self.assertNotIn(FAVORITES, written)
            snapshot = d.generate_html_dashboard.call_args.args[0][FAVORITES]
            self.assertEqual(snapshot["공고/등록번호"].tolist(), ["B2"])
            self.assertEqual(book.writes, 3)
            sh.worksheet.return_value.clear.assert_not_called()
        sh.list_named_ranges.return_value = [{"name":d.STAR_VERSION}]
        with patch.multiple(d, STAR_API="", connect_gsheet=lambda:sh):
            with self.assertRaises(RuntimeError):
                d.run_scan()

    def test_store(self):
        book = Book()
        store = SheetStore(book)
        store.change("3:B1", True, "")
        first = book.data[FAVORITES][0]
        self.assertEqual(first["규격서링크1"], "https://example.org/test")
        first["발굴 진행상태"] = "견적중"
        initial = first.copy()
        with self.assertRaises(Conflict):
            store.change("3:B2", True, "")
        store.change("3:B1", True, book.version)
        self.assertEqual(book.writes, 1)
        store.change("3:B2", True, book.version)
        book.data[FAVORITES].reverse()
        book.data[SOURCES[2]].clear()
        store.change("3:B1", False, book.version)
        self.assertEqual(len(d.live_favorites(book.data[FAVORITES])), 1)
        self.assertEqual(d.live_favorites(book.data[FAVORITES])[0]["공고/등록번호"], "B2")
        store.change("3:B1", True, book.version)
        self.assertEqual(first, initial)
        self.assertEqual(len(book.data[FAVORITES]), 2)
        with self.assertRaises(Conflict):
            store.change("3:missing", True, book.version)

    def test_browser(self):
        book = Book()
        key = ec.generate_private_key(ec.SECP256R1()).public_key()
        raw = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        site = Flask("dashboard")
        site.add_url_rule("/", view_func=lambda:page)
        web = make_server("127.0.0.1", 0, site)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{web.server_port}"
        with patch.dict(os.environ, STAR_ORIGIN=origin, STAR_PUBLIC_KEY=base64.b64encode(raw).decode()):
            store = SheetStore(book)
            api = create_app(store)
            server = make_server("127.0.0.1", 0, api)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            with patch.object(d, "STAR_API", f"http://127.0.0.1:{server.server_port}"):
                page = book.page()
                self.assertNotIn("구글 시트에서 체크 변경", page)
                with sync_playwright() as pw:
                    browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
                    errors = []
                    def open_page(width, path):
                        p = browser.new_page(viewport=dict(width=width, height=880))
                        p.on("pageerror", lambda exc: errors.append(str(exc)))
                        p.goto(origin+"/#"+path)
                        return p
                    admin = open_page(1440, "admin")
                    admin.locator("#starSetup").click()
                    expect(admin.locator("#starCode")).to_be_visible()
                    os.environ["STAR_PUBLIC_KEY"] = admin.input_value("#starCode")
                    server.app = create_app(store)
                    admin.goto(origin+"/#g2b-2")
                    admin.reload()
                    button = admin.locator('#panel-2 [data-star="3:B1"]')
                    expect(button).to_be_enabled(timeout=3500)
                    viewer = open_page(390, "g2b-2")
                    expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
                    start = time.monotonic()
                    with admin.expect_request(lambda req:req.method=="POST") as event:
                        button.click()
                    expect(admin.locator('#panel-4 [data-star]')).to_have_count(1)
                    expect(admin.locator('#panel-3 [data-star]')).to_have_text("★")
                    expect(admin.locator('#panel-2 [data-star="3:B2"]')).to_have_text("☆")
                    expect(admin.locator('#home-due [data-star]')).to_have_text("★")
                    expect(admin.locator('#favMetric .metric-value')).to_have_text("1건")
                    expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_have_text("★",timeout=12000)
                    print("Viewer sync seconds", round(time.monotonic()-start,2))
                    expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
                    client = server.app.test_client()
                    payload = event.value.post_data_json
                    headers = {"Origin":origin}
                    self.assertEqual(client.post("/stars",json=payload,headers=headers).status_code,409)
                    payload["message"] = payload["message"].replace("B1","B2")
                    self.assertEqual(client.post("/stars",json=payload,headers=headers).status_code,403)
                    self.assertEqual(client.post("/stars",json={},headers=headers).status_code,403)
                    admin.set_viewport_size(dict(width=820,height=1000))
                    admin.reload()
                    expect(button).to_be_enabled()
                    expect(button).to_have_text("★")
                    admin.context.set_offline(True)
                    button.click()
                    expect(admin.locator('#starMessage')).to_contain_text("저장을 확인하지")
                    expect(button).to_have_text("★")
                    admin.context.set_offline(False)
                    expect(admin.locator('#starMessage')).to_contain_text("최신 별표")
                    admin.set_viewport_size(dict(width=390,height=844))
                    admin.evaluate("openViewByName('home')")
                    admin.locator('#home-fav [data-star]').click()
                    expect(admin.locator('#panel-4 [data-star]')).to_have_count(0)
                    expect(admin.locator('#favMetric .metric-value')).to_have_text("0건")
                    self.assertEqual(book.writes, 2)
                    self.assertEqual(errors, [])
                    browser.close()
