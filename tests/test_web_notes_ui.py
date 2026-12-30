"""Exercise the actual generated dashboard, not the standalone HTML preview."""
import base64
import datetime as dt
import hashlib
import hmac
import json
import shutil
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch

import pandas as pd
from playwright.sync_api import sync_playwright, expect
import scan_g2b_sheet as d
from koica_stage import plan_id
from test_stars import Book, SOURCES, FAVORITES, COLUMNS
from google_admin_mock import install_mock_google_admin


class WebNotesUI(unittest.TestCase):
    def test_desktop_admin_and_viewer(self):
        book = Book()
        stamp = dt.datetime.now(d.KST).strftime("%Y-%m-%d %H:%M:%S")
        bid = book.data[SOURCES[2]][0]
        book.data[SOURCES[2]] += [dict(bid, 공고번호="B3"), dict(bid, 공고번호="B4")]
        plans = pd.DataFrame([
            {"번호":str(i+1), "입찰구분":"물품", "수원국":country,
             "발주명":country+" 학교 디지털교육 네트워크 구축 기자재 공급",
             "입찰한도액(원)":200000000, "계약방법":"일반경쟁",
             "낙찰자선정방식":"협상", "발주예정시기":"202701", "입찰범위":"네트워크 장비",
             "나라장터상태":"대기중", "나라장터링크":"", "ODA도서관링크":"", "PMC검색링크":""}
            for i,country in enumerate(("페루","몽골","가나"))
        ])
        title = plans.iloc[0]["발주명"]
        book.data[SOURCES[0]] = [
            {"발굴 등록":False, "발주계획번호":"P1", "사업명":title,
             "수요기관":"한국국제협력단", "업무구분":"물품", "진행일자":stamp,
             "발주시기":"2027/01","예산금액":200000000},
            {"발굴 등록":False,"발주계획번호":"P2","사업명":"서버 구매",
             "수요기관":"시범기관","업무구분":"물품","진행일자":stamp,
             "발주시기":"2027/01","예산금액":300000000},
        ]
        book.data[SOURCES[1]] = [
            {"발굴 등록":False,"사전규격등록번호":"S1","품명/사업명":"네트워크 장비",
             "발주기관":"시범기관","업무구분":"물품","규격공개일시":stamp,
             "의견등록마감일":bid["마감일시"],"배정예산액":100000000},
        ]
        state = {"notice_last_complete":stamp, "notice_scan_complete":True,
                 "notice_changes":{"one":{"type":"정정","no":"R26BK12345678","revision":1,
                   "title":"서버 설치 정정","org":"시범기관","published":stamp,
                   "date":stamp,"reason":"시범","diffs":[],"budget":100000000,"url":""}}}
        frames = {name:pd.DataFrame(rows,columns=COLUMNS if name==FAVORITES else None)
                  for name,rows in book.data.items()}
        endpoint = "http://127.0.0.1:8601"
        with patch.object(d,"STAR_API",endpoint), tempfile.TemporaryDirectory() as directory, chdir(directory):
            d.generate_html_dashboard(frames,"test",df_koica=plans,dashboard_state=state)
            html = Path("index.html").read_text()
        code = "test-only-webnotes-admin"
        fingerprint = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
        entries = {}
        revision = [0]
        writes = []
        def service(route):
            query = parse_qs(urlsplit(route.request.url).query)
            if query.get("action")==["webNotes"]:
                if route.request.method=="POST":
                    body=json.loads(route.request.post_data)
                    expected=base64.b64encode(hmac.new(code.encode(),body["message"].encode(),hashlib.sha256).digest()).decode()
                    self.assertEqual(body["signature"],expected)
                    op=json.loads(body["message"])
                    self.assertEqual(op["notesRevision"],str(revision[0]))
                    self.assertEqual(op["origin"],"google-admin-worker-v1")
                    writes.append(op)
                    for edit in op["edits"]:
                        key=(edit["kind"],edit["id"])
                        if edit["value"]: entries[key]=dict(edit,stamp=stamp)
                        else: entries.pop(key,None)
                    revision[0]+=1
                result={"webNotes":1,"revision":str(revision[0]),"entries":list(entries.values())}
            elif query.get("action")==["keywords"]:
                result={"watch":[],"exclude":[]}
            else:
                result={"device":fingerprint,"tag":"test","version":"test","records":[],"koicaIds":[],"statusOptions":[]}
            route.fulfill(headers={"Access-Control-Allow-Origin":"*"},json=result)
        site="http://127.0.0.1:8501/"
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            errors=[]
            def open_page(width,path,touch=False,clock=False,authorized=False):
                page=browser.new_page(viewport={"width":width,"height":900},has_touch=touch,is_mobile=touch)
                if clock: page.clock.install()
                if authorized: install_mock_google_admin(page,endpoint,code)
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.route(site+"**",lambda r:r.fulfill(content_type="text/html",body=html))
                page.route(endpoint+"/**",service)
                page.goto(site+"#"+path)
                return page
            admin=open_page(1791,"admin",authorized=True)
            expect(admin.locator("#starRole")).to_contain_text("Google 관리자 인증 완료")
            self.assertEqual(admin.locator("#starSetup").count(),0)
            self.assertEqual(admin.locator("#starCode").count(),0)
            admin.evaluate("openViewByName('g2b',2)")
            actions=admin.locator("#view-g2b .web-hide-action")
            toggle=admin.locator("#view-g2b .web-hide-toggle")
            expect(actions).to_be_visible()
            expect(actions).to_be_disabled()
            rows=admin.locator("#panel-2 tr[data-key]")
            expect(rows).to_have_count(4)
            # Independent touch browsers stay open while the PC changes the shared
            # record. Advance their clocks instead of reloading or regenerating HTML.
            phone=open_page(390,"g2b-2",True,True)
            tablet=open_page(1194,"g2b-2",True,True)
            devices=(phone,tablet)
            def verify_devices(selector,count,view):
                expect(admin.locator(".web-hide-controls[aria-busy=true]")).to_have_count(0)
                for device in devices:
                    device.clock.fast_forward(31000)
                    expect(device.locator(selector+":visible")).to_have_count(count)
                    expect(device.locator(view+" .web-hide-controls")).to_be_hidden()
            verify_devices("#panel-2 tr[data-key]",4,"#view-g2b")
            # Hold the server response. Both actions must paint before the first write returns.
            pending=[]
            api=endpoint+"/**"
            def hold(route):
                if parse_qs(urlsplit(route.request.url).query).get('action')==['webNotes']:
                    pending.append(route)
                else:
                    service(route)
            def take(page):
                for _ in range(80):
                    if pending:return pending.pop(0)
                    page.wait_for_timeout(25)
                self.fail("missing notes request")
            def saved():
                expect(admin.locator(".web-hide-controls[aria-busy=true]")).to_have_count(0)
            admin.route(api,hold)
            rows.first.locator("td").nth(1).click()
            actions.click()
            expect(rows.first).to_be_hidden()
            post=take(admin)
            self.assertEqual(post.request.method,"POST")
            toggle.click()
            rows.first.locator("td").nth(1).click()
            actions.click()
            expect(rows.first).to_be_hidden()
            toggle.click()
            expect(rows.first).to_be_visible()
            self.assertEqual(len(writes),0)
            service(post)
            service(take(admin))
            saved()
            self.assertEqual(len(writes),2)
            self.assertEqual(entries,{})
            # A conflict must roll back, then re-read rather than claiming success.
            rows.first.locator("td").nth(1).click()
            actions.click()
            expect(rows.first).to_be_hidden()
            take(admin).fulfill(headers={"Access-Control-Allow-Origin":"*"},json={"error":409})
            expect(rows.first).to_be_visible()
            service(take(admin))
            saved()
            admin.unroute(api,hold)
            rows.nth(0).locator("td").nth(1).click()
            rows.nth(2).locator("td").nth(1).click(modifiers=["Control"])
            expect(actions).to_have_text("선택 공고 숨기기 (2)")
            rows.nth(3).locator("td").nth(1).click(modifiers=["Shift"])
            expect(actions).to_have_text("선택 공고 숨기기 (2)")
            actions.click()
            expect(toggle).to_have_text("숨긴 사업 2건")
            expect(admin.locator("#panel-2 tr[data-key]:visible")).to_have_count(2)
            verify_devices("#panel-2 tr[data-key]",2,"#view-g2b")
            # A warm reload uses confirmed IDs. On first use nothing leaks before the read.
            saved()
            device=devices[0]
            device.route(api,hold)
            for cold in (False,True):
                if cold:device.evaluate("localStorage.clear()")
                device.reload()
                delayed=take(device)
                self.assertEqual(device.locator("#panel-2 tr[data-key]:visible").count(),0 if cold else 2)
                for kind,record_id in entries:
                    if kind=="hide":
                        self.assertTrue(device.locator(f'#panel-2 [data-star="{record_id}"]').is_hidden())
                service(delayed)
                expect(device.locator("#panel-2 tr[data-key]:visible")).to_have_count(2)
            device.unroute(api,hold)
            toggle.click()
            expect(admin.locator("#panel-2 tr[data-key]:visible")).to_have_count(2)
            hidden=admin.locator("#panel-2 tr[data-key]:visible")
            hidden.first.locator("td").nth(1).click()
            hidden.last.locator("td").nth(1).click(modifiers=["Shift"])
            expect(actions).to_have_text("선택 공고 복원 (2)")
            actions.click()
            toggle.click()
            expect(admin.locator("#panel-2 tr[data-key]:visible")).to_have_count(4)
            verify_devices("#panel-2 tr[data-key]",4,"#view-g2b")
            for index,count in ((0,2),(1,1)):
                panel="#panel-%d tr[data-key]"%index
                for device in devices:
                    device.evaluate("openViewByName('g2b',%d)"%index)
                admin.evaluate("openViewByName('g2b',%d)"%index)
                expect(actions).to_be_visible()
                verify_devices(panel,count,"#view-g2b")
                admin.locator(panel).first.locator("td").nth(1).click()
                actions.click()
                expect(admin.locator(panel+":visible")).to_have_count(count-1)
                verify_devices(panel,count-1,"#view-g2b")
                toggle.click()
                admin.locator(panel+":visible").first.locator("td").nth(1).click()
                actions.click()
                toggle.click()
                expect(admin.locator(panel+":visible")).to_have_count(count)
                verify_devices(panel,count,"#view-g2b")
            admin.evaluate("openViewByName('g2b',4)")
            expect(actions).to_be_hidden()
            for device in devices:
                device.evaluate("openViewByName('changes')")
            admin.evaluate("openViewByName('changes')")
            verify_devices("#view-changes tr.notice-event",1,"#view-changes")
            change=admin.locator("#view-changes tr.notice-event")
            expect(change).to_have_count(1)
            change.locator("td").nth(1).click()
            expect(admin.locator("#view-changes .web-hide-action")).to_have_text("선택 공고 숨기기 (1)")
            admin.locator("#view-changes .web-hide-action").click()
            expect(change).to_be_hidden()
            verify_devices("#view-changes tr.notice-event",0,"#view-changes")
            admin.locator("#view-changes .web-hide-toggle").click()
            change.locator("td").nth(1).click()
            admin.locator("#view-changes .web-hide-action").click()
            admin.locator("#view-changes .web-hide-toggle").click()
            verify_devices("#view-changes tr.notice-event",1,"#view-changes")
            for device in devices:
                device.evaluate("openViewByName('koica')")
            admin.evaluate("openViewByName('koica')")
            verify_devices("#view-koica tr[data-koica-row]",3,"#view-koica")
            koica_rows=admin.locator("#view-koica tr[data-koica-row]")
            koica_rows.last.locator("td").nth(1).click()
            admin.locator("#view-koica .web-hide-action").click()
            expect(admin.locator("#view-koica tr[data-koica-row]:visible")).to_have_count(2)
            verify_devices("#view-koica tr[data-koica-row]",2,"#view-koica")
            admin.locator("#view-koica .web-hide-toggle").click()
            admin.locator("#view-koica tr[data-koica-row]:visible").first.locator("td").nth(1).click()
            admin.locator("#view-koica .web-hide-action").click()
            admin.locator("#view-koica .web-hide-toggle").click()
            verify_devices("#view-koica tr[data-koica-row]",3,"#view-koica")
            for device in devices:
                expect(device.locator("#view-koica [data-pmc-column]").first).to_be_hidden()
                expect(device.locator("#view-koica .koica-mobile-title").first).to_be_visible()
            pmc=admin.locator("#view-koica .pmc-edit").first
            expect(pmc).to_be_enabled()
            self.assertEqual(pmc.evaluate("el=>getComputedStyle(el).textAlign"),"center")
            expect(admin.locator("#view-koica [data-g2b-link-column]").first).to_be_hidden()
            expect(admin.locator("#view-koica .koica-pc-status").first).to_have_text("발주계획")
            link=admin.locator("#view-koica a.koica-pc-title").first
            expect(link).to_be_visible()
            link.click()
            expect(admin.locator("#homeDetailStage")).to_have_text("발주계획")
            admin.keyboard.press("Escape")
            pmc.click()
            editor=admin.locator("#view-koica .pmc-input")
            editor.fill("테스트 수행기관")
            self.assertEqual(editor.evaluate("el=>getComputedStyle(el).textAlign"),"center")
            editor.press("Enter")
            expect(pmc).to_have_text("테스트 수행기관")
            saved()
            self.assertEqual(entries[("pmc",plan_id(plans.iloc[0]))]["value"],"테스트 수행기관")
            admin.fill("#koicaSearch","테스트 수행기관")
            expect(admin.locator("#view-koica tr[data-koica-row]:visible")).to_have_count(1)
            admin.fill("#koicaSearch","")
            admin.reload()
            expect(admin.locator("#view-koica .pmc-edit").first).to_have_text("테스트 수행기관")
            viewer=open_page(1791,"koica")
            expect(viewer.locator("#view-koica .pmc-edit").first).to_have_text("테스트 수행기관")
            expect(viewer.locator("#view-koica .pmc-edit").first).to_be_disabled()
            expect(viewer.locator("#view-koica .web-hide-controls")).to_be_hidden()
            mobile=open_page(390,"koica",True)
            expect(mobile.locator("#view-koica [data-pmc-column]").first).to_be_hidden()
            expect(mobile.locator("#view-koica .web-hide-controls")).to_be_hidden()
            expect(mobile.locator("#view-koica .koica-mobile-title").first).to_be_visible()
            admin.set_viewport_size({"width":1366,"height":900})
            expect(admin.locator("#view-koica .web-hide-action")).to_be_visible()
            search=admin.locator("#koicaSearch").bounding_box()
            action=admin.locator("#view-koica .web-hide-action").bounding_box()
            self.assertGreater(search["width"],100)
            self.assertLess(search["x"],action["x"])
            self.assertLessEqual(action["x"]+action["width"],1367)
            admin.locator("#view-koica .pmc-edit").first.click()
            admin.locator("#view-koica .pmc-input").fill("")
            admin.locator("#view-koica .pmc-input").press("Enter")
            expect(admin.locator("#view-koica .pmc-edit").first).to_have_text("−")
            saved()
            self.assertNotIn(("pmc",plan_id(plans.iloc[0])),entries)
            self.assertGreaterEqual(len(writes),5)
            self.assertEqual(errors,[])
            browser.close()
