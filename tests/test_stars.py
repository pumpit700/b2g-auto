import datetime as dt
import json
import subprocess
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from contextlib import chdir
from unittest.mock import Mock, patch

import pandas as pd
from flask import Flask, request, jsonify
from playwright.sync_api import sync_playwright, expect
from flask import Flask
from werkzeug.serving import make_server

import scan_g2b_sheet as d
COLUMNS = d.FAV_COLS
SOURCES = d.FINAL_SHEET_ORDER[:3]
MATCH, FAVORITES = d.FINAL_SHEET_ORDER[3:5]


class Book:
    """Small in-memory stand-in for Sheets grid reads and atomic writes."""
    def __init__(self):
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

    def page(self):
        frames = {name:pd.DataFrame(rows, columns=COLUMNS if name == FAVORITES else None)
                  for name, rows in self.data.items()}
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            d.generate_html_dashboard(frames, "test")
            return Path("index.html").read_text()


class Stars(unittest.TestCase):
    def test_scan_during_change(self):
        book = Book()
        def change(number, value):
            rows = book.data[FAVORITES]
            row = next((r for r in rows if r['공고/등록번호']==number),None)
            if row is None:
                row = {'공고/등록번호':number, '원본시트':SOURCES[2], '사업명':'테스트'}
                rows.append(row)
            row['발굴 등록'] = value
            book.writes += 1
        change("B1", True)
        sh = Mock()
        sh.worksheet.return_value.title = FAVORITES
        sh.worksheet.return_value.get_all_records.side_effect = lambda: [
            r.copy() for r in book.data[FAVORITES]]
        written = []

        def write(sh, name, df, **kwargs):
            written.append(name)

        def during_scan(sh):
            change("B1", False)
            change("B2", True)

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

    def test_browser(self):
        book = Book()
        proc = subprocess.Popen(['node','tests/apps_script.cjs'],stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)
        def call(obj):
            proc.stdin.write(json.dumps(obj)+'\n')
            proc.stdin.flush()
            return json.loads(proc.stdout.readline())
        tables = {}
        for name,rows in book.data.items():
            headers = COLUMNS if name==FAVORITES else list(rows[0]) if rows else []
            tables[name] = [headers] + [[r.get(k,'') for k in headers] for r in rows]
        code = call({'tabs':tables})
        api = Flask("sheet")
        @api.route("/", methods=["GET","POST"])
        def sheet():
            result = call({'post':request.get_data(as_text=True)} if request.method=='POST' else request.args.to_dict())
            return jsonify(result),200,{'Access-Control-Allow-Origin':'*'}
        site = Flask("dashboard")
        site.add_url_rule("/", view_func=lambda:page)
        web = make_server("127.0.0.1", 0, site)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{web.server_port}"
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
                def register(width):
                    # Each new_page uses a separate browser profile with its own IndexedDB.
                    page = open_page(width, "admin")
                    page.wait_for_function("document.querySelector('#panel-2 [data-star]').title === '보기 전용'")
                    page.locator("#starSetup").click()
                    expect(page.locator("#starCode")).to_be_visible()
                    page.fill("#starCode", code)
                    page.locator("#starSetup").click()
                    expect(page.locator("#starRole")).to_contain_text("관리할 수 있습니다")
                    page.goto(origin+"/#g2b-2")
                    page.reload()
                    expect(page.locator('#panel-2 [data-star="3:B1"]')).to_be_enabled()
                    return page

                admin = register(1440)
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
                self.assertEqual(client.post("/",json=payload).json['error'],409)
                payload["message"] = payload["message"].replace("B1","B2")
                self.assertEqual(client.post("/",json=payload).json['error'],403)
                self.assertEqual(client.post("/",json={}).json['error'],403)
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
                stats = call({'stats':True})
                self.assertEqual(stats['writes'], 2)
                self.assertEqual(len(stats['tabs'][FAVORITES]),2)
                self.assertFalse(stats['tabs'][FAVORITES][1][0])
                admin.evaluate("openViewByName('g2b',2)")
                button.click()
                expect(admin.locator('#panel-4 [data-star]')).to_have_count(1)
                restored = call({'stats':True})['tabs'][FAVORITES]
                self.assertEqual(len(restored),2)
                self.assertEqual(restored[1][1:],stats['tabs'][FAVORITES][1][1:])
                for width, count in [(820, 0), (390, 1)]:
                    other = register(width)
                    other.locator('#panel-2 [data-star="3:B1"]').click()
                    expect(other.locator('#panel-4 [data-star]')).to_have_count(count)
                    other.close()
                admin.reload()
                expect(button).to_be_enabled()
                button.click()
                expect(admin.locator('#panel-4 [data-star]')).to_have_count(0)
                self.assertEqual(call({'stats':True})['writes'], 6)
                viewer.reload()
                expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
                self.assertEqual(errors, [])
                browser.close()
