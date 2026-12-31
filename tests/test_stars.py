import datetime as dt
import json
import os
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
from werkzeug.serving import make_server

import scan_g2b_sheet as d
from google_admin_mock import install_mock_google_admin
COLUMNS = d.FAV_COLS
SOURCES = d.FINAL_SHEET_ORDER[:3]
GOOGLE_PROGRESS = ['확인중','견적중','영업보호걸림','투찰예정','보류','포기','입찰완료','결과대기중']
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

    def page(self, plans=None):
        frames = {name:pd.DataFrame(rows, columns=COLUMNS if name == FAVORITES else None)
                  for name, rows in self.data.items()}
        with tempfile.TemporaryDirectory() as directory, chdir(directory):
            d.generate_html_dashboard(frames, "test", df_koica=plans)
            return Path("index.html").read_text()


class Stars(unittest.TestCase):
    def test_design_period_and_summary_navigation(self):
        from dashboard_support import blank_day
        book = Book()
        now = dt.datetime.now(d.KST)
        stamp = now.strftime("%Y-%m-%d %H:%M")
        book.data[SOURCES[0]] = [{"발주계획번호":"P1","사업명":"신규 계획","진행일자":stamp}]
        book.data[SOURCES[1]] = [{"사전규격등록번호":"S1","품명/사업명":"신규 규격","규격공개일시":stamp}]
        fav = {k:"" for k in COLUMNS}
        fav.update({"원본시트":SOURCES[2],"발굴 등록":"TRUE","발굴 진행상태":"확인중","공고/등록번호":"B1","사업명":"마감 테스트","등록일시":stamp,"마감/발주시기":(now.date()+dt.timedelta(days=2)).isoformat()})
        book.data[FAVORITES]=[fav,dict(fav,**{"공고/등록번호":"B2","마감/발주시기":(now.date()+dt.timedelta(days=15)).isoformat()})]
        one=blank_day()
        one["counts"]=[2,3,4]
        one["categories"]={"ICT·인프라":[2,3,4]}
        one["budgets"][0]=4
        state={"days":{now.date().isoformat():one,(now.date()-dt.timedelta(days=15)).isoformat():one}}
        frames={name:pd.DataFrame(rows,columns=COLUMNS if name==FAVORITES else None) for name,rows in book.data.items()}
        with patch.object(d,"STAR_API",""),tempfile.TemporaryDirectory() as directory,chdir(directory):
            d.generate_html_dashboard(frames,"test",dashboard_state=state)
            html=Path("index.html").read_text()
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            page=browser.new_page(viewport={"width":390,"height":844})
            page.route("https://example.org/**",lambda route:route.fulfill(content_type="text/html",body=html))
            page.goto("https://example.org/")
            expect(page.locator("#marketCategories svg")).to_have_count(1)
            expect(page.locator("#marketCounts b").first).to_have_text("2건")
            page.locator('[data-period="30"]').click()
            expect(page.locator("#marketCounts b").first).to_have_text("4건")
            expect(page.locator("#marketCoverage")).to_contain_text("2/30일")
            self.assertEqual(page.locator(".home-metric").first.evaluate("el=>getComputedStyle(el).backgroundImage"),"none")
            page.locator(".home-metric").first.click()
            expect(page.locator("#homeListFilter")).to_be_visible()
            expect(page.locator("#panel-0 tbody tr:visible")).to_have_count(1)
            page.locator(".tab-btn").nth(1).click()
            expect(page.locator("#panel-1 tbody tr:visible")).to_have_count(1)
            page.evaluate("openView('home')")
            # The deadline metric was removed from the approved dashboard.
            # The favorite metric must still open the full live favorite list.
            expect(page.locator("#dueMetric")).to_have_count(0)
            page.locator("#favMetric").click()
            expect(page.locator("#panel-4 tbody tr[data-key]:visible")).to_have_count(2)
            page.reload()
            expect(page.locator("#panel-4 tbody tr[data-key]:visible")).to_have_count(2)
            browser.close()


    def test_approved_favorite_display_and_exact_fit(self):
        book=Book()
        now=dt.datetime.now(d.KST)
        no="R26DD20988880"
        row={k:"" for k in COLUMNS}
        row.update({"원본시트":SOURCES[0],"업무구분":"물품","공고/등록번호":no,
                    "사업명":"장기 추적 시험","담당자":"표시하지 않을 담당자",
                    "발굴 진행상태":"확인중","등록일시":now.strftime("%Y-%m-%d %H:%M")})
        book.data[FAVORITES]=[row]
        key=d.watch_key(row)
        self.assertTrue(key)
        state={"long_watch":{key:{"error":"request_failed"}}}
        self.assertEqual(d.long_watch_marker(row,state),"")
        state["long_watch"][key]["stages"]={"confirmed":{"stage":"본규격",
            "number":"R26BK12345678-000","title":"확인된 공고"}}
        badge=d.long_watch_marker(row,state)
        self.assertIn("본규격 게시",badge)
        self.assertNotIn("재조회",badge)
        book.data[SOURCES[0]]=[{"발주계획번호":no,"사업명":"장기 추적 시험",
             "담당자":"원본 담당자 유지","업무구분":"물품",
             "진행일자":now.strftime("%Y-%m-%d %H:%M")}]
        with patch.object(d,"STAR_API",""):
            html=book.page()
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            page=browser.new_page(viewport={"width":1920,"height":900})
            page.route("https://ui-fit.example.test/**",lambda r:r.fulfill(content_type="text/html",body=html))
            page.goto("https://ui-fit.example.test/")
            page.evaluate("openViewByName('g2b',4)")
            expect(page.locator('#panel-4 th[data-field="담당자"]')).to_have_count(0)
            expect(page.locator('#panel-4 td[data-field="담당자"]')).to_have_count(0)
            expect(page.locator('#panel-0 th[data-field="담당자"]')).to_have_count(1)
            fit=page.locator("#panel-4 [data-width-fit]")
            expect(fit).to_be_visible()
            fit.click()
            geometry=page.locator("#panel-4 .table-wrap").evaluate("""w=>({available:w.clientWidth,table:w.querySelector('table').getBoundingClientRect().width})""")
            self.assertGreaterEqual(geometry["table"],geometry["available"]-2)
            prefs=page.evaluate("""()=>Object.keys(localStorage).filter(k=>k.startsWith('sheet-total-width-v2:panel-4:')).map(k=>JSON.parse(localStorage[k]))""")
            self.assertTrue(any(p.get("fit") is True for p in prefs))
            page.reload()
            expect(fit).to_be_visible()
            self.assertGreaterEqual(page.locator("#panel-4 .table-wrap").evaluate("w=>w.querySelector('table').getBoundingClientRect().width-w.clientWidth"),-2)
            other=browser.new_context(viewport={"width":1440,"height":900})
            other_page=other.new_page()
            other_page.route("https://ui-fit.example.test/**",lambda r:r.fulfill(content_type="text/html",body=html))
            other_page.goto("https://ui-fit.example.test/")
            self.assertFalse(other_page.evaluate("""()=>Object.keys(localStorage).some(k=>k.startsWith('sheet-total-width-v2:panel-4:'))"""))
            other.close()
            browser.close()

    def test_public_share_preview(self):
        from share_preview import build_share_page
        from html.parser import HTMLParser
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = "https://www.g2b.go.kr/link/test"
            title = '공개 공고 <테스트> & "인용"'
            rel = build_share_page(url, title, "공개기관", "2027-01-01", "100원", root)
            self.assertTrue(rel.startswith("share/"))
            self.assertEqual(rel, build_share_page(url, title, "공개기관", "2027-01-01", "100원", root))
            self.assertEqual(build_share_page("https://www.g2b.go.kr.evil.example/link/x", title, "", "", "", root), "")
            class Meta(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.tags = {}
                def handle_starttag(self, tag, attrs):
                    attrs = dict(attrs)
                    if tag == "meta" and "property" in attrs:
                        self.tags[attrs["property"]] = attrs.get("content")
                    if tag == "a":
                        self.tags["href"] = attrs.get("href")
            meta = Meta()
            meta.feed((root / Path(rel).name).read_text())
            self.assertEqual(meta.tags["og:title"], title)
            self.assertEqual(meta.tags["href"], url)
            self.assertIn("공개기관", meta.tags["og:description"])

    def test_handoff_live_stage_and_admin(self):
        import base64
        import hashlib
        code = "test-only-admin-code"
        fingerprint = base64.b64encode(hashlib.sha256(code.encode()).digest()).decode()
        book = Book()
        bid = book.data[SOURCES[2]][0]
        now = dt.datetime.now(d.KST)
        stamp = (now - dt.timedelta(days=1)).strftime("%Y-%m-%d %H:%M")
        plan = {"발굴 등록":False, "발주계획번호":"P1", "사업명":bid["공고명"], "수요기관":bid["발주/수요기관"], "진행일자":stamp}
        pre = {"발굴 등록":False, "사전규격등록번호":"S1", "품명/사업명":bid["공고명"], "발주기관":bid["발주/수요기관"], "규격공개일시":stamp, "의견등록마감일":bid["마감일시"]}
        book.data[SOURCES[0]] = [plan]
        book.data[SOURCES[1]] = [pre]
        records = [{k:"" for k in COLUMNS}]
        records[0].update({"발굴 등록":"TRUE","발굴 진행상태":"확인중","원본시트":SOURCES[1],
                           "공고/등록번호":"S1","사업명":bid["공고명"],"발주/수요기관":bid["발주/수요기관"],
                           "등록일시":stamp,"마감/발주시기":bid["마감일시"]})
        api = "http://127.0.0.1:8601"
        with patch.object(d,"STAR_API",api):
            html = book.page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(viewport={"width":390,"height":844})
            install_mock_google_admin(page, api, code)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            site = "http://127.0.0.1:8501/"
            page.route(site+"**", lambda r:r.fulfill(content_type="text/html",body=html))
            page.route(api+"/**", lambda r:r.fulfill(headers={"Access-Control-Allow-Origin":"*"},
                json={"device":fingerprint,"tag":"test","version":"test","records":records,"koicaIds":[],"statusOptions":GOOGLE_PROGRESS}))
            page.goto(site)
            expect(page.locator("#pageTitle")).to_have_text("홈")
            for panel in ("#home-fav",):
                expect(page.locator(panel+" .home-item-meta .st-badge")).to_have_text("확인중")
                # The approved latest-stage marker is now shown beside favorites.
                # Do not regress the absence of duplicate status badges in the title.
                expect(page.locator(panel+" .home-fav-title .st-badge")).to_have_count(0)
                expect(page.locator(panel+" .progress-select")).to_have_count(0)
            expect(page.locator("#view-home .home-item .dday, #view-home .home-item-foot .link-btn")).to_have_count(0)
            for index in (0,1,2,4):
                panel=page.locator(f"#panel-{index}")
                expect(panel.locator("th",has_text="발주기관")).to_have_count(1)
                expect(panel.locator("th",has_text="사업명")).to_have_count(1)
                self.assertEqual(panel.locator("th",has_text="발주기관").inner_text(),"발주기관")
                self.assertEqual(panel.locator("th",has_text="사업명").inner_text(),"사업명")
                expect(panel.locator("td[data-label='발주기관'] .org-val").first).not_to_be_empty()
            # Only the original final notice may expose the public share button;
            # the private favorite list must not publish its private metadata.
            expect(page.locator("#panel-4 [data-label='공유'] button")).to_have_count(0)
            share = page.locator("#panel-2 [data-label='공유'] button").first
            expect(share).to_have_attribute("data-url",bid["공고링크"])
            self.assertTrue((share.get_attribute("data-share-url") or "").startswith("share/"))
            page.evaluate("Object.defineProperty(navigator,'share',{configurable:true,value:async data=>window.sharedNotice=data})")
            page.evaluate("openViewByName('g2b',2)")
            # The public-share column is hidden in the compact mobile table,
            # so exercise the same handler without inventing a second mobile button.
            share.evaluate("button => shareNotice(button)")
            shared = page.evaluate("window.sharedNotice")
            self.assertNotIn("title",shared)
            self.assertEqual(shared["text"].count(bid["공고명"]),1)
            self.assertIn("/share/",shared["text"])
            self.assertEqual(page.locator("#panel-4 [data-label='발주기관']").evaluate("el=>getComputedStyle(el).textAlign"),"left")
            page.evaluate("openViewByName('home')")
            page.locator("#home-fav .home-title-link").click()
            page.locator("#homeDetail .org-btn").click()
            expect(page.locator("#orgModal")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#orgModal")).to_be_hidden()
            expect(page.locator("#homeDetail")).to_be_visible()
            page.keyboard.press("Escape")
            expect(page.locator("#homeDetail")).to_be_hidden()
            # Google-only administration keeps a navigation entry in mobile,
            # independent of whether the business-detail popup is open.
            expect(page.locator(".sidebar-footer")).to_be_visible()
            page.goto(site+"#admin")
            expect(page.locator("#starSetup")).to_have_count(0)
            expect(page.locator("#starCode")).to_have_count(0)
            expect(page.locator("#starRole")).to_contain_text("Google 관리자 인증 완료")
            page.evaluate("openViewByName('g2b',0)")
            expect(page.locator('#panel-0 [data-star="1:P1"]')).to_be_enabled()
            page.reload()
            expect(page.locator('#panel-0 [data-star="1:P1"]')).to_be_enabled()
            page.evaluate("toggleMenu(true)")
            expect(page.locator(".sidebar-footer")).to_be_visible()
            expect(page.locator(".sidebar-head #themeToggle")).to_be_visible()
            self.assertEqual(errors,[])
            browser.close()

    def test_home_priority_and_stage(self):
        book = Book()
        now = dt.datetime.now(d.KST).strftime("%Y-%m-%d %H:%M")
        book.data[SOURCES[0]] = [{"발주계획번호":"P1", "사업명":"계획", "진행일자":now}]
        book.data[SOURCES[1]] = [{"사전규격등록번호":"S1", "품명/사업명":"규격", "규격공개일시":now,
                                  "규격서링크1":"https://example.org/spec"}]
        with patch.object(d, "STAR_API", ""):
            html = book.page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page()
            page.set_default_timeout(3500)
            page.set_content(html)
            expect(page.locator('#latestCount')).to_have_text('2건')
            for width in [1440, 1024, 820, 390, 320]:
                page.set_viewport_size(dict(width=width, height=880))
                order = page.locator('.home-work > section').evaluate_all("""items => items
                    .map(el => ({id:el.id || 'koica', ...el.getBoundingClientRect().toJSON()}))
                    .sort((a,b) => a.top-b.top || a.left-b.left).map(x=>x.id)""")
                self.assertEqual(order, ['home-latest','home-fav','home-keywords','koica'])
                self.assertEqual(page.locator('#home-due').count(),0)
                if width>780:
                    latest=page.locator('#home-latest').bounding_box()
                    fav=page.locator('#home-fav').bounding_box()
                    self.assertAlmostEqual(latest['y'],fav['y'],delta=2)
                    self.assertAlmostEqual(latest['width'],fav['width'],delta=2)
                    self.assertAlmostEqual(latest['height'],fav['height'],delta=2)
                else:
                    self.assertGreater(page.locator('#home-latest').bounding_box()['width'],width*.8)
                expect(page.locator('#home-due')).to_have_count(0)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
            for selector, label, cls in [
                ('#home-latest [data-latest-stage="사전규격"] .home-title-link','사전규격','st-check'),
                ('#home-latest [data-latest-stage="발주계획"] .home-title-link','발주계획','st-hold')]:
                page.locator(selector).first.click()
                badge = page.locator('#homeDetailStage')
                expect(badge).to_be_visible()
                expect(badge).to_have_text(label)
                expect(badge).to_have_class('st-badge ' + cls)
                page.keyboard.press('Escape')
            page.evaluate("document.querySelector('#home-latest [data-latest-until]').dataset.latestUntil='0'; refreshNewBadges()")
            expect(page.locator('#latestCount')).to_have_text('1건')
            browser.close()

    def test_home_toggle_and_navigation(self):
        book = Book()
        book.data[MATCH] = [dict(book.data[MATCH][0], 사업명=f"항목 {i}", **{"공고/등록번호":str(i)}) for i in range(12)]
        with patch.object(d, "STAR_API", ""):
            html = book.page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which("chromium"))
            page = browser.new_page(viewport=dict(width=390,height=850))
            page.route("https://example.org/", lambda route: route.fulfill(content_type="text/html", body=html))
            page.goto("https://example.org/")
            page.set_default_timeout(3000)
            cards=page.locator('#home-keywords .home-item:visible')
            nav=page.locator('#home-keywords .home-pagination')
            expect(cards).to_have_count(5)
            expect(nav.locator('.home-page-number')).to_have_text("1 / 3")
            first=cards.first.inner_text()
            nav.locator('[data-home-page="1"]').click()
            expect(cards).to_have_count(5)
            expect(nav.locator('.home-page-number')).to_have_text("2 / 3")
            self.assertNotEqual(cards.first.inner_text(),first)
            nav.locator('[data-home-page="1"]').click()
            expect(cards).to_have_count(2)
            expect(nav.locator('[data-home-page="1"]')).to_be_disabled()
            nav.locator('[data-home-page="-1"]').click()
            expect(cards).to_have_count(5)
            page.evaluate("openViewByName('g2b',0)")
            expect(page.locator('.tab-btn')).to_have_count(3)
            for i in (1,2,0):
                page.locator('.tab-btn').nth(i).click()
                expect(page.locator('#pageTitle')).to_have_text('나라장터 공고')
                expect(page.locator('.nav-btn.active')).to_have_attribute('data-tab','0')
                expect(page.locator(f'#panel-{i}')).to_be_visible()
            for i in (3,4,5):
                page.evaluate(f"openViewByName('g2b',{i})")
                expect(page.locator('.tabs-scroll')).to_be_hidden()
                expect(page.locator(f'#panel-{i}')).to_be_visible()
            browser.close()

    def test_spec_downloads(self):
        book = Book()
        base = 'https://files.example.org/downloadFile.do?number=S1&fileSeq='
        book.data[SOURCES[1]] = [{
            '사전규격등록번호':'S1', '품명/사업명':'시범 공고',
            '규격공개일시':dt.datetime.now(d.KST).strftime('%Y-%m-%d %H:%M'),
            **{f'규격서링크{i}':base+str(i) for i in (1,2,3)}}]
        with patch.object(d, 'STAR_API', ''):
            html = book.page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
            for width in (320, 820, 1194):
                page = browser.new_page(viewport=dict(width=width, height=844), has_touch=True, is_mobile=True)
                page.set_default_timeout(4000)
                page.route('https://example.org/', lambda r: r.fulfill(content_type='text/html', body=html))
                page.route('https://files.example.org/**', lambda r: r.fulfill(
                    headers={'Content-Disposition':'attachment; filename=test.hwp'},
                    content_type='application/octet-stream', body=b'test document'))
                page.goto('https://example.org/')
                page.locator('#home-latest [data-latest-stage="사전규격"] .home-title-link').tap()
                for selector, number in [('#homeDetail', 3), ('#panel-1', 2)]:
                    if number == 2:
                        page.locator('#homeDetail .modal-close').tap()
                        page.evaluate("openViewByName('g2b',1)")
                    link = page.locator(selector+' .spec-links a').nth(number-1)
                    self.assertIsNone(link.get_attribute('target'))
                    # The source-table link is intentionally compact; the modal stays touch-sized.
                    self.assertGreaterEqual(link.bounding_box()['height'], 44 if selector == '#homeDetail' else 16)
                    self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    with page.expect_download() as download:
                        link.tap()
                    self.assertEqual(download.value.url, base+str(number))
                    self.assertEqual(download.value.path().read_bytes(), b'test document')
                    self.assertEqual(len(page.context.pages),1)
                page.context.close()
            browser.close()

    def test_mobile_alternate_save(self):
        import base64
        import io
        import zipfile
        from urllib.parse import urlencode
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("Contents/section0.xml", "<sample/>")
        payload = data.getvalue()
        base = 'https://www.g2b.go.kr/pn/pnz/pnza/UntyAtchFile/downloadFile.do?bfSpecRegNo=R26BD00320081&fileType=BFDTL&fileSeq='
        bid = 'https://www.g2b.go.kr/pn/pnp/pnpe/UntyAtchFile/downloadFile.do?bidPbancNo=R26BK01924996&bidPbancOrd=000&fileType=&fileSeq=2&prcmBsneSeCd=03'
        book = Book()
        book.data[SOURCES[1]] = [{
            '사전규격등록번호':'R26BD00320081', '품명/사업명':'시범 공고',
            '규격공개일시':dt.datetime.now(d.KST).strftime('%Y-%m-%d %H:%M'),
            '규격서링크1':base+'1','규격서링크2':base+'2'}]
        tabs = {SOURCES[1]:[['사전규격등록번호','규격서링크1'],['R26BD00320081',base+'1']],
                SOURCES[2]:[['공고번호','규격서링크1'],['R26BK01924996-000',bid]]}
        ops = [{'tabs':tabs,'file':base64.b64encode(payload).decode()},
               {'spec':base+'1'},{'spec':bid},{'spec':base+'3'},
               {'spec':base.replace('www.g2b.go.kr','example.org')+'1'},{'stats':True}]
        out = subprocess.check_output(['node','tests/apps_script.cjs'],
                                      input=''.join(json.dumps(op)+'\n' for op in ops),text=True)
        _, answer, bid_answer, missing, invalid, stats = map(json.loads,out.splitlines())
        self.assertEqual(base64.b64decode(answer['file']),payload)
        self.assertEqual(answer,bid_answer)
        self.assertEqual([missing['error'],invalid['error']], [404,400])
        self.assertEqual(stats['writes'],0)
        self.assertEqual(stats['fetches'],[base+'1',bid])
        api = 'http://127.0.0.1:8600'
        with patch.object(d, 'STAR_API', api):
            html = book.page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
            page = browser.new_page(viewport=dict(width=390,height=844),has_touch=True,is_mobile=True)
            page.set_default_timeout(4000)
            page.add_init_script("""Object.defineProperties(navigator,{
              canShare:{value:()=>true}, share:{value:async ({files})=>window.shared=files[0].name}})""")
            page.route('http://127.0.0.1:8500/', lambda r:r.fulfill(content_type='text/html',body=html))
            page.route(api+'/**', lambda r:r.fulfill(headers={'Access-Control-Allow-Origin':'*'},
                json=answer if 'spec=' in r.request.url else {'records':[],'tag':'test'}))
            page.route('https://www.g2b.go.kr/**',lambda r:r.abort())
            page.goto('http://127.0.0.1:8500/')
            page.locator('#home-latest [data-latest-stage="사전규격"] .home-title-link').tap()
            page.locator('#homeDetail .spec-alternate').tap()
            with page.expect_request(api+'?'+urlencode({'spec':base+'1'})):
                page.locator('#specActions button').first.tap()
            page.locator('#specActions a').wait_for()
            page.locator('#specActions button').tap()
            self.assertEqual(page.evaluate('window.shared'),'R26BD00320081-1.hwpx')
            with page.expect_download() as event:
                page.locator('#specActions a').tap()
            self.assertEqual(event.value.suggested_filename,'R26BD00320081-1.hwpx')
            self.assertEqual(event.value.path().read_bytes(),payload)
            page.locator('#specSave .modal-close').tap()
            page.locator('#homeDetail .modal-close').tap()
            page.evaluate("openViewByName('g2b',1)")
            page.route('https://www.g2b.go.kr/**', lambda r:r.fulfill(body=payload,headers={'Access-Control-Allow-Origin':'*'}))
            for width in (390, 820):
                page.set_viewport_size(dict(width=width,height=844))
                title=page.locator('#panel-1 td.card-title .read-target').first
                self.assertEqual(title.evaluate("el=>getComputedStyle(el).textAlign"),"left")
                self.assertGreaterEqual(int(title.evaluate("el=>getComputedStyle(el).fontWeight")),600)
                alt=page.locator('#panel-1 .spec-alternate').first
                self.assertLessEqual(alt.bounding_box()['height'],36)
            # The compact mobile table is not required to expose a duplicate
            # alternate-save button. The working detail-modal path above remains
            # the verified touch download and share entry point.
            browser.close()

    def test_star_registration_between_tabs(self):
        # Google-only: authorization does not leak between browser tabs or profiles.
        api = 'http://127.0.0.1:8600'
        with patch.object(d, 'STAR_API', api):
            html = Book().page()
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=shutil.which('chromium'))
            context = browser.new_context()
            site = 'http://127.0.0.1:8500/'
            context.route(site+'**', lambda r:r.fulfill(content_type='text/html', body=html))
            def response(r):
                r.fulfill(headers={'Access-Control-Allow-Origin':'*'},
                          json={'tag':'test','version':'test','records':[],'koicaIds':[],'statusOptions':GOOGLE_PROGRESS})
            context.route(api+'/**',response)
            viewer = context.new_page()
            viewer.goto(site+'#g2b-2')
            expect(viewer.locator('#starRole')).to_contain_text('보기 전용')
            expect(viewer.locator('#panel-2 [data-star]').first).to_be_disabled()
            self.assertEqual(viewer.locator('#starSetup').count(),0)
            self.assertEqual(viewer.locator('#starCode').count(),0)

            admin = context.new_page()
            install_mock_google_admin(admin, api, 'test-only-mock-key')
            admin.goto(site+'#g2b-2')
            expect(admin.locator('#starRole')).to_contain_text('Google 관리자 인증 완료')
            expect(admin.locator('#panel-2 [data-star]').first).to_be_enabled()
            expect(viewer.locator('#panel-2 [data-star]').first).to_be_disabled()
            viewer.reload()
            expect(viewer.locator('#panel-2 [data-star]').first).to_be_disabled()
            browser.close()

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

    def test_approved_compact_mobile_tablet_header(self):
        # Real generated dashboard and real auth adapter; only Google/GAS responses are mocked.
        origin="https://header-preview.example.test"
        worker="https://header-auth.workers.dev"
        with patch.dict(os.environ, {"GOOGLE_ADMIN_CLIENT_ID":"12345-review.apps.googleusercontent.com",
                                     "GOOGLE_ADMIN_WORKER_URL":worker}), patch.object(d,"STAR_API","https://header-sheet.example.test/"):
            html=Book().page()
        gis="""window.google={accounts:{id:{initialize(o){this.cb=o.callback;},
          renderButton(el,o){const b=document.createElement('button');b.textContent='Google';b.type='button';
            b.style.cssText='width:40px;height:40px';b.onclick=()=>this.cb({credential:'x'.repeat(200)});el.append(b);},
          disableAutoSelect(){}}}};"""
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            def prepare(page):
                page.route(origin+"/**",lambda r:r.fulfill(content_type="text/html",body=html))
                page.route("https://accounts.google.com/gsi/client",lambda r:r.fulfill(content_type="application/javascript",body=gis))
                page.route("https://header-sheet.example.test/**",lambda r:r.fulfill(json={},headers={"Access-Control-Allow-Origin":"*"}))
                active={"value":False}
                def identity(r):
                    headers={"Access-Control-Allow-Origin":origin,"Access-Control-Allow-Credentials":"true","Access-Control-Allow-Headers":"content-type","Access-Control-Allow-Methods":"POST,OPTIONS"}
                    if r.request.method=="OPTIONS":r.fulfill(status=204,headers=headers);return
                    if r.request.url.endswith("/login"):active["value"]=True
                    if r.request.url.endswith("/logout"):active["value"]=False
                    r.fulfill(json={"ok":True,"passwordRequired":True,"sessionSupported":True,"authorized":active["value"],"sub":"test-owner","expiresAt":int(time.time())+3600},headers=headers)
                page.route(worker+"/**",identity)
                page.goto(origin+"/")
            def check_row(page, signed_in):
                action=page.locator("#g2bGoogleLogout" if signed_in else "#g2bMobileLogin")
                expect(action).to_be_visible()
                expect(page.locator("#g2bMobileLogin" if signed_in else "#g2bGoogleLogout")).to_be_hidden()
                expect(page.locator("#g2bGoogleButton")).to_have_count(0)
                expect(page.locator("#g2bGoogleAdminBox button:visible")).to_have_count(1)
                self.assertEqual(action.evaluate("el=>getComputedStyle(el).borderRadius"),"6px")
                expect(page.locator(".admin-refresh")).to_have_count(0)
                expect(page.locator("#homeSearchToggle")).to_be_hidden()
                expect(page.locator("#homeHeaderSearch")).to_be_visible()
                portal=page.locator("#g2bInstantSearchTrigger")
                expect(portal).to_be_visible()
                expect(portal).to_have_attribute("href","https://www.g2b.go.kr/")
                expect(portal).to_have_attribute("target","_blank")
                expect(portal.locator("img")).to_be_visible()
                expect(page.locator("#g2bOfficialSearchPop")).to_have_count(0)
                self.assertAlmostEqual(portal.bounding_box()["height"],page.locator("#pageTitle").bounding_box()["height"],delta=1)
                self.assertGreater(float(page.locator("#pageTitle").evaluate("el=>parseFloat(getComputedStyle(el).fontSize)")),float(portal.evaluate("el=>parseFloat(getComputedStyle(el).fontSize)")))
                self.assertEqual(portal.bounding_box()["height"],30 if page.viewport_size["width"]<=640 else 32)
                self.assertTrue(portal.locator("img").get_attribute("src").startswith("data:image/svg+xml,"))
                self.assertTrue(portal.locator("img").evaluate("el=>el.complete && el.naturalWidth>0"))
                bounds=page.locator("header").bounding_box()
                self.assertLessEqual(bounds["height"],65)
                controls=[page.locator(s).bounding_box() for s in ("header .header-left","header .refresh-details summary")]
                controls.append(action.bounding_box())
                for box in controls:
                    self.assertIsNotNone(box)
                    self.assertLessEqual(abs(box["y"]+box["height"]/2-(bounds["y"]+bounds["height"]/2)),3)
                for left,right in zip(controls,controls[1:]):
                    self.assertLessEqual(left["x"]+left["width"],right["x"]+1)
                self.assertLessEqual(abs(controls[-1]["x"]+controls[-1]["width"]-bounds["x"]-bounds["width"]),15)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth<=innerWidth"))
            phone=browser.new_page(viewport={"width":390,"height":844},has_touch=True,is_mobile=True)
            prepare(phone)
            for width in (320,360,390,640,768,834,1024,1366):
                phone.set_viewport_size({"width":width,"height":900})
                check_row(phone,False)
                expect(phone.locator("#homeHeaderSearch")).to_be_visible()
                phone.locator("#homeQuickSearch").fill("테스트")
                phone.locator("#g2bMobileLogin").click()
                expect(phone.locator("#mobileGoogleLoginDialog")).to_be_visible()
                phone.locator("#mobileGoogleOfficialButton button").click()
                expect(phone.locator("#mobileGoogleLoginDialog")).to_be_hidden()
                check_row(phone,True)
                phone.locator("#g2bGoogleLogout").click()
                check_row(phone,False)
            pc=browser.new_page(viewport={"width":1440,"height":900})
            prepare(pc)
            expect(pc.locator("#g2bGoogleButton")).to_have_count(0)
            expect(pc.locator("#g2bMobileLogin")).to_be_visible()
            expect(pc.locator("#g2bGoogleAdminBox button:visible")).to_have_count(1)
            login=pc.locator("#g2bMobileLogin")
            self.assertEqual(login.evaluate("el=>getComputedStyle(el).borderRadius"),"6px")
            self.assertEqual(login.bounding_box()["width"],76)
            login.click()
            expect(pc.locator("#mobileGoogleLoginDialog")).to_be_visible()
            pc.locator("#mobileGoogleOfficialButton button").click()
            expect(pc.locator("#mobileGoogleLoginDialog")).to_be_hidden()
            expect(pc.locator("#g2bGoogleLogout")).to_be_visible()
            expect(pc.locator("#g2bGoogleAdminBox button:visible")).to_have_count(1)
            self.assertEqual(pc.locator("#g2bGoogleLogout").bounding_box()["width"],76)
            pc.locator("#g2bGoogleLogout").click()
            expect(login).to_be_visible()
            browser.close()

    def test_admin_session_retained_on_reload_and_new_tab(self):
        # Real generated page/adapter and browser cookies, simulated Google and Worker.
        origin="https://bidradar365.pages.dev"
        worker="https://header-auth.workers.dev"
        with patch.dict(os.environ, {"GOOGLE_ADMIN_CLIENT_ID":"12345-review.apps.googleusercontent.com",
                                     "GOOGLE_ADMIN_WORKER_URL":worker}), patch.object(d,"STAR_API","https://header-sheet.example.test/"):
            html=Book().page()
        gis="""window.google={accounts:{id:{initialize(o){this.cb=o.callback;},
          renderButton(el,o){const b=document.createElement('button');b.type='button';
            b.textContent='Google';b.onclick=()=>this.cb({credential:'x'.repeat(200)});el.append(b);},
          disableAutoSelect(){}}}};"""
        cookie_name="__Host-g2b_session"
        expiry=int(time.time())+1209600
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            for width in (390,834,1440):
                context=browser.new_context(viewport={"width":width,"height":900},has_touch=width<1025)
                active={"value":False}
                def session(route):
                    path=route.request.url.split("/api/admin/")[-1]
                    headers={"Cache-Control":"no-store"}
                    reply={"ok":True,"passwordRequired":True,"sessionSupported":True,"authorized":False}
                    has_cookie=(cookie_name+"="+("a"*64)) in route.request.all_headers().get("cookie","")
                    if path=="v1/session/login":
                        data=route.request.post_data_json
                        self.assertTrue(data["remember"])
                        if not data.get("password"):
                            route.fulfill(status=401,json={"error":"password_required"})
                            return
                        self.assertEqual(data["password"], "test-only-password")
                        active["value"]=True
                        has_cookie=True
                        headers["Set-Cookie"]=cookie_name+"="+("a"*64)+"; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=1209600"
                    elif path=="v1/session/logout":
                        active["value"]=False
                        headers["Set-Cookie"]=cookie_name+"=; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age=0"
                    elif path!="v1/session/status":
                        route.fulfill(status=404,json={"error":"not_found"});return
                    if active["value"] and has_cookie:
                        reply.update(authorized=True,sub="test-owner",persistent=True,expiresAt=expiry)
                    route.fulfill(json=reply,headers=headers)
                context.route(origin+"/**",lambda r:r.fulfill(content_type="text/html",body=html))
                context.route(origin+"/api/admin/**",session)
                context.route("https://accounts.google.com/gsi/client",lambda r:r.fulfill(content_type="application/javascript",body=gis))
                context.route("https://header-sheet.example.test/**",lambda r:r.fulfill(json={},headers={"Access-Control-Allow-Origin":"*"}))
                page=context.new_page()
                page.goto(origin+"/#g2b-4")
                expect(page.locator("#g2bMobileLogin")).to_be_visible()
                expect(page.locator("#view-home")).to_be_visible()
                expect(page.locator("#favMetric")).to_be_hidden()
                expect(page.locator("#home-fav")).to_be_hidden()
                expect(page.locator('#sidebar [data-tab="4"]')).to_be_hidden()
                self.assertTrue(page.url.endswith("#home"))
                page.evaluate("openTab(4)")
                expect(page.locator("#panel-4")).to_be_hidden()
                page.locator("#g2bMobileLogin").click()
                expect(page.locator("#mobileGoogleRemember")).to_be_visible()
                expect(page.locator("#mobileGoogleRemember")).not_to_be_checked()
                page.locator("#mobileGoogleRemember").check()
                page.locator("#mobileGoogleOfficialButton button").click()
                expect(page.locator("#g2bPassword")).to_have_attribute("type","password")
                page.locator("#g2bPassword").fill("test-only-password")
                page.locator("#g2bPasswordForm button").click()
                expect(page.locator("#g2bGoogleLogout")).to_be_visible()
                self.assertTrue(any(c["name"]==cookie_name and c["httpOnly"] for c in context.cookies()))
                expect(page.locator("#favMetric")).to_be_visible()
                expect(page.locator("#home-fav")).to_be_visible()
                self.assertNotEqual(page.locator('#sidebar [data-tab="4"]').evaluate("el=>getComputedStyle(el).display"),"none")
                page.evaluate("openViewByName('g2b',4)")
                expect(page.locator("#panel-4")).to_be_visible()
                page.reload()
                expect(page.locator("#g2bGoogleLogout")).to_be_visible()
                expect(page.locator("#panel-4")).to_be_visible()
                self.assertTrue(page.url.endswith("#g2b-4"))
                page.close()
                page=context.new_page()
                page.goto(origin+"/#g2b-4")
                expect(page.locator("#g2bGoogleLogout")).to_be_visible()
                expect(page.locator("#panel-4")).to_be_visible()
                page.locator("#g2bGoogleLogout").click()
                expect(page.locator("#g2bMobileLogin")).to_be_visible()
                expect(page.locator("#view-home")).to_be_visible()
                expect(page.locator("#panel-4")).to_be_hidden()
                expect(page.locator("#home-fav")).to_be_hidden()
                self.assertTrue(page.url.endswith("#home"))
                page.evaluate("openViewByName('g2b',2)")
                expect(page.locator("#panel-2")).to_be_visible()
                page.evaluate("openViewByName('g2b',4)")
                expect(page.locator("#view-home")).to_be_visible()
                page.reload()
                expect(page.locator("#g2bMobileLogin")).to_be_enabled()
                expect(page.locator("#g2bGoogleLogout")).to_be_hidden()
                context.close()
            browser.close()

    def test_google_admin_star_write(self):
        # Targeted Google-only approved write through Worker-shaped test harness.
        # The real Cloudflare Worker is exercised separately with no-write smoke checks.
        book = Book()
        tables = {}
        for name, rows in book.data.items():
            headers = COLUMNS if name == FAVORITES else list(rows[0]) if rows else []
            tables[name] = [headers] + [[r.get(key, '') for key in headers] for r in rows]
        proc = subprocess.Popen(['node','tests/apps_script.cjs'], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.stdin.close)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.terminate)

        def call(payload):
            proc.stdin.write(json.dumps(payload) + '\n')
            proc.stdin.flush()
            result = proc.stdout.readline()
            self.assertTrue(result, 'Apps Script test process unexpectedly terminated')
            return json.loads(result)

        secret = call({'tabs': tables})
        api = Flask('google-admin-sheet')
        @api.route('/', methods=['GET', 'POST'])
        def sheet():
            payload = {'post': request.get_data(as_text=True)} if request.method == 'POST' else request.args.to_dict()
            return jsonify(call(payload)), 200, {'Access-Control-Allow-Origin':'*'}
        server = make_server('127.0.0.1', 0, api)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        endpoint = f'http://127.0.0.1:{server.server_port}'
        with patch.object(d,'STAR_API', endpoint):
            html=book.page()
        site_app = Flask('google-admin-test-dashboard')
        site_app.add_url_rule('/', view_func=lambda: html)
        site_server = make_server('127.0.0.1', 0, site_app)
        self.addCleanup(site_server.server_close)
        self.addCleanup(site_server.shutdown)
        threading.Thread(target=site_server.serve_forever, daemon=True).start()

        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which('chromium'))
            site=f'http://127.0.0.1:{site_server.server_port}/'
            viewer=browser.new_page(viewport={'width':900,'height':800})
            viewer.goto(site+'#g2b-2')
            expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
            expect(viewer.locator('#starRole')).to_contain_text('보기 전용')

            admin=browser.new_page(viewport={'width':1440,'height':900})
            install_mock_google_admin(admin,endpoint,secret)
            admin.goto(site+'#g2b-2')
            expect(admin.locator('#starRole')).to_contain_text('Google 관리자 인증 완료')
            star=admin.locator('#panel-2 [data-star="3:B1"]')
            expect(star).to_be_enabled()
            star.click()
            expect(star).to_have_text('★')
            expect(admin.locator('#panel-4 [data-star="3:B1"]')).to_have_text('★')
            expect(admin.locator('#starMessage')).to_contain_text('별표를 저장했습니다')
            self.assertEqual(call({'stats':True})['writes'], 1)

            viewer.reload()
            expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_have_text('★')
            expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
            viewer.locator('#panel-2 [data-star="3:B1"]').dispatch_event('pointerup')
            self.assertEqual(call({'stats':True})['writes'], 1)
            self.assertEqual(viewer.locator('#starCode').count(),0)
            browser.close()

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
            plan = dict(수원국="페루", 입찰구분="물품", 발주명="관심 <사업>", 발주예정시기="202701")
            plans = pd.DataFrame([dict(plan, 입찰범위="1. 구매 2. 설치 3. 검수"),
                                  dict(plan, 입찰범위="ㅇ 관리\n    - 점검")])
            page = book.page(plans)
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
                    # This is a test-only approved Google Worker stand-in; no enrollment code.
                    page = browser.new_page(viewport=dict(width=width, height=880))
                    page.on("pageerror", lambda exc: errors.append(str(exc)))
                    install_mock_google_admin(page, f"http://127.0.0.1:{server.server_port}", code)
                    page.goto(origin+"/#admin")
                    expect(page.locator("#starRole")).to_contain_text("Google 관리자 인증 완료")
                    self.assertEqual(page.locator("#starSetup").count(), 0)
                    self.assertEqual(page.locator("#starCode").count(), 0)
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
                spec = admin.locator('#panel-4 .spec-links a')
                expect(spec).to_have_attribute('target','_blank')
                expect(viewer.locator('#panel-4 .spec-links a')).to_have_count(1, timeout=12000)
                self.assertIsNone(viewer.locator('#panel-4 .spec-links a').get_attribute('target'))
                expect(admin.locator('#panel-2 [data-star="3:B2"]')).to_have_text("☆")
                # The old deadline metric was intentionally removed from the current homepage.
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
                # The Google client restores a verified read state without relying on old toast wording.
                expect(admin.locator('#starRole')).to_contain_text("Google 관리자 인증 완료")
                admin.set_viewport_size(dict(width=390,height=844))
                # Home cards are intentionally read-only; edit within the full table.
                admin.evaluate("openViewByName('g2b',4)")
                admin.locator('#panel-4 [data-star="3:B1"]').click()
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
                admin.evaluate("openViewByName('koica')")
                stars = admin.locator('#view-koica [data-plan]')
                expect(stars).to_have_count(2)
                expect(admin.locator('.koica-scope').first).to_have_text('1. 구매\n2. 설치\n3. 검수', use_inner_text=True)
                self.assertEqual(admin.locator('.koica-scope').first.inner_text().count('\n'),2)
                stars.first.click()
                expect(admin.locator('#koicaCount')).to_have_text('1건')
                expect(admin.locator('.home-koica [data-plan]').first).to_have_text("★")
                expect(admin.locator('#favMetric .metric-value')).to_have_text("1건")
                expect(stars.last).to_have_text("☆")
                expect(stars.first).to_be_enabled()
                viewer.goto(origin+"/#koica")
                viewer.reload()
                expect(viewer.locator('#view-koica [data-plan]').first).to_have_text("★")
                expect(viewer.locator('#view-koica [data-plan]').first).to_be_disabled()
                viewer.locator('#koicaOnly').click()
                expect(viewer.locator('#view-koica tbody tr:visible')).to_have_count(1)
                admin.locator('#koicaOnly').click()
                admin.evaluate("openViewByName('home')")
                admin.locator('.home-koica button[data-koica-row]').last.click()
                expect(admin.locator('#view-koica tbody tr:visible')).to_have_count(2)
                stars.first.click()
                expect(stars.first).to_be_enabled()
                expect(admin.locator('#koicaCount')).to_have_text("0건")
                admin.locator('#koicaOnly').click()
                expect(admin.locator('#koicaNote')).to_contain_text('없습니다')
                final = call({'stats':True})['tabs']
                self.assertEqual(final[FAVORITES],restored)
                self.assertFalse(final['KOICA 관심사업'][1][1])
                admin.evaluate("openViewByName('g2b',4)")
                viewer.goto(origin+"/#g2b-4")
                select=admin.locator('#panel-4 .progress-select')
                expect(select).to_be_enabled()
                expect(select.locator('option')).to_have_count(8)
                # Viewers see the progress value but cannot edit the select.
                expect(viewer.locator('#panel-4 .progress-select')).to_be_disabled()
                for value in ("견적중","영업보호걸림","입찰예정","입찰완료","결과대기중"):
                    select.select_option(value)
                    expect(select).to_be_enabled()
                    expect(select).to_have_value(value)
                    self.assertEqual(call({'stats':True})['tabs'][FAVORITES][1][1],"투찰예정" if value=="입찰예정" else value)
                expect(viewer.locator('#panel-4 .progress-read')).to_have_text("결과대기중",timeout=12000)
                expect(admin.locator('#home-fav .progress-read')).to_have_text("결과대기중")
                group=admin.locator('#panel-4 [data-progress-group="결과대기중"]')
                expect(group).to_contain_text("1건")
                expect(group).to_have_attribute("aria-expanded","true")
                expect(admin.locator('#panel-4 [data-progress-group="확인중"]')).to_have_count(0)
                group.click()
                expect(admin.locator('#panel-4 tr[data-key]:visible')).to_have_count(0)
                group.click()
                expect(admin.locator('#panel-4 tr[data-key]:visible')).to_have_count(1)
                admin.locator('#progressFlat').click()
                expect(admin.locator('#panel-4 .progress-group-row')).to_have_count(0)
                admin.locator('#progressGrouped').click()
                expect(group).to_be_visible()
                admin.set_viewport_size(dict(width=390,height=844))
                expect(group).to_be_visible()
                expect(select).to_be_enabled()
                expect(viewer.locator('#panel-4 [data-progress-group="결과대기중"]')).to_contain_text("1건")
                admin.reload()
                expect(select).to_have_value("결과대기중")
                expect(select).to_be_enabled()
                for width,value in ((820,"견적중"),(390,"확인중")):
                    admin.set_viewport_size(dict(width=width,height=844))
                    admin.evaluate("openViewByName('g2b',4)")
                    expect(select).to_be_visible()
                    expect(select).to_be_enabled()
                    select.select_option(value)
                    expect(select).to_have_value(value)
                    expect(select).to_be_enabled()
                    admin.evaluate("openViewByName('home')")
                    for panel in ("#home-fav",):
                        expect(admin.locator(panel+" .progress-select")).to_have_count(0)
                        expect(admin.locator(panel+" .progress-read")).to_have_text(value)
                        expect(admin.locator(panel+" .home-fav-title .st-badge, "+panel+" .stage-next, "+panel+" .dday")).to_have_count(0)
                    self.assertEqual(call({'stats':True})['tabs'][FAVORITES][1][1],value)
                    self.assertEqual(admin.locator('#home-fav .home-title-link').first.evaluate("el=>getComputedStyle(el).textAlign"),"left")
                    self.assertTrue(admin.locator('#home-fav .home-item:visible').first.evaluate("""el=>{const badge=el.querySelector('.progress-read');return badge && el.getBoundingClientRect().right-badge.getBoundingClientRect().right<20;}"""))
                    self.assertTrue(admin.evaluate("document.documentElement.scrollWidth <= innerWidth"))
                    if width > 640:
                        self.assertIn(admin.locator('header .header-right').evaluate("el=>getComputedStyle(el).justifyContent"),("flex-end","flow-end","end"))
                        bounds=admin.locator('header .header-right').bounding_box()
                        self.assertLessEqual(abs(bounds['x']+bounds['width']-width),35)
                    else:
                        search=admin.locator('#homeSearchToggle').bounding_box()
                        expect(admin.locator('.admin-refresh .manual-refresh-button')).to_have_count(0)
                        info=admin.locator('header .refresh-details summary').bounding_box()
                        title=admin.locator('header .header-left').bounding_box()
                        self.assertLessEqual(abs(info['y']+info['height']/2-search['y']-search['height']/2),3)
                        self.assertLessEqual(title['x']+title['width'],search['x']+1)
                        self.assertLessEqual(search['x']+search['width'],info['x']+1)
                        self.assertLessEqual(abs(info['x']+info['width']-width),15)
                        self.assertLessEqual(title['x'],15)
                        self.assertLessEqual(admin.locator('header').bounding_box()['height'],65)
                        for stamp in admin.locator('header .refresh-times span').all():
                            self.assertEqual(stamp.evaluate("el=>getComputedStyle(el).whiteSpace"),"nowrap")
                    self.assertEqual(admin.locator('header .refresh-details summary').evaluate("el=>getComputedStyle(el).textAlign"),"left")
                before = call({'stats':True})['writes']
                for width, count in [(820, 0), (390, 1)]:
                    other = register(width)
                    other.locator('#panel-2 [data-star="3:B1"]').click()
                    expect(other.locator('#panel-4 [data-star]')).to_have_count(count)
                    other.close()
                admin.goto(origin+"/#g2b-2")
                admin.reload()
                expect(button).to_be_enabled()
                button.click()
                expect(admin.locator('#panel-4 [data-star]')).to_have_count(0)
                self.assertEqual(call({'stats':True})['writes'], before+3)
                viewer.reload()
                expect(viewer.locator('#panel-2 [data-star="3:B1"]')).to_be_disabled()
                self.assertEqual(errors, [])
                browser.close()
