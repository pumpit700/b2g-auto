"""Regression for missing detail URLs in real generated dashboard and live favorites."""
import datetime as dt
import shutil
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from playwright.sync_api import sync_playwright, expect
import scan_g2b_sheet as d
from test_stars import Book, SOURCES, FAVORITES, MATCH, COLUMNS


class BidLinks(unittest.TestCase):
    no = "R26BK01928016-000"
    url = "https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=R26BK01928016&bidPbancOrd=000"

    def test_existing_url_first_and_exact_revision(self):
        self.assertEqual(d.resolve_direct_bid_link({"공고번호":self.no,"공고링크":""}),self.url)
        self.assertEqual(d.resolve_direct_bid_link({"공고/등록번호":self.no,"바로가기링크":"https://www.g2b.go.kr/"}),self.url)
        self.assertEqual(d.resolve_direct_bid_link({"공고번호":self.no,"공고링크":self.url.replace("/single/","/")}),self.url.replace("/single/","/"))
        self.assertEqual(d.bid_detail_url("R26BK01928016-002"),self.url.replace("Ord=000","Ord=002"))
        for no in ("R26BK01928016","R26BK01928016-","R26BK01928016-00","R26DD20986347","R26BD00320624","B1","R26BK01928016-000&x=1"):
            self.assertEqual(d.resolve_direct_bid_link({"공고번호":no}),"")
        self.assertEqual(d.resolve_direct_bid_link({"공고번호":self.no},number_fallback=False),"")

    def test_dashboard_title_share_and_live_favorite(self):
        book=Book()
        sample=book.data[SOURCES[2]][0]
        stamp=dt.datetime.now(d.KST).strftime("%Y-%m-%d %H:%M:%S")
        title="강릉영동대학교 토목건설과 현장미러형 교육인프라 구축 공사(건축)"
        existing="https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=R26BK01928017&bidPbancOrd=001"
        book.data[SOURCES[2]]=[
            dict(sample, 공고번호=self.no, 공고명=title, 공고일시=stamp, 공고링크="https://www.g2b.go.kr/"),
            dict(sample, 공고번호="R26BK01928017-001", 공고일시=stamp, 공고링크=existing),
            dict(sample, 공고번호="R26BK01928018", 공고일시=stamp, 공고링크=""),
        ]
        book.data[MATCH]=[{"발굴 등록":False,"현재단계":"본규격","공고/등록번호":self.no,
                          "사업명":title,"등록일시":stamp,"바로가기링크":""}]
        old_no="R26BK01928019-003"
        old_url=self.url.replace("01928016","01928019").replace("Ord=000","Ord=003")
        def favorite(no,name):
            r={k:"" for k in COLUMNS}
            r.update({"발굴 등록":"TRUE","발굴 진행상태":"확인중","원본시트":SOURCES[2],
                      "공고/등록번호":no,"사업명":name,"발주/수요기관":"시범기관",
                      "등록일시":stamp,"마감/발주시기":sample["마감일시"],"예산/추정가격":"100000"})
            return r
        records=[favorite(self.no,title),favorite(old_no,"과거 등록 공고")]
        book.data[FAVORITES]=records
        frames={name:pd.DataFrame(rows,columns=COLUMNS if name==FAVORITES else None)
                for name,rows in book.data.items()}
        api="http://127.0.0.1:8601"
        with patch.object(d,"STAR_API",api),tempfile.TemporaryDirectory() as directory,chdir(directory):
            d.generate_html_dashboard(frames,"test",dashboard_state={})
            html=Path("index.html").read_text()
            from html import escape
            self.assertTrue(any(escape(self.url) in f.read_text() for f in Path("share").glob("*.html")))
        def service(route):
            url=route.request.url
            if "action=webNotes" in url:
                result={"webNotes":1,"revision":"empty","entries":[]}
            elif "action=keywords" in url:
                result={"watch":[],"exclude":[]}
            else:
                result={"device":"test","tag":"test","version":"test","records":records,"koicaIds":[]}
            route.fulfill(headers={"Access-Control-Allow-Origin":"*"},json=result)
        site="http://127.0.0.1:8501/"
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            for width,touch in ((1440,False),(390,True)):
                page=browser.new_page(viewport={"width":width,"height":900},has_touch=touch,is_mobile=touch)
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.route(site+"**",lambda r:r.fulfill(content_type="text/html",body=html))
                page.route(api+"/**",service)
                page.goto(site+"#g2b-2")
                row=page.locator('#panel-2 tr[data-key="NO:'+self.no+'"]')
                expect(row.locator("a.bid-link")).to_have_attribute("href",self.url)
                for btn in row.locator("button[data-url]").all():
                    expect(btn).to_have_attribute("data-url",self.url)
                    self.assertTrue(btn.get_attribute("data-share-url").startswith("share/"))
                self.assertGreater(row.locator("button[data-url]").count(),0)
                expect(page.locator('#panel-2 tr[data-key="NO:R26BK01928017-001"] a.bid-link')).to_have_attribute("href",existing)
                expect(page.locator('#panel-2 tr[data-key="NO:R26BK01928018"] a.bid-link')).to_have_count(0)
                expect(page.locator('#panel-3 tr[data-key="NO:'+self.no+'"] a.bid-link')).to_have_attribute("href",self.url)
                # The live favorites renderer must not drop a restored link.
                expect(page.locator('#panel-4 tr[data-key="NO:'+old_no+'"] a.bid-link')).to_have_attribute("href",old_url)
                expect(page.locator('#panel-4 tr[data-key="NO:'+self.no+'"] a.bid-link')).to_have_attribute("href",self.url)
                expect(page.locator('#panel-4 tr[data-key="NO:'+old_no+'"] button[data-url]')).to_have_attribute("data-url",old_url)
                self.assertEqual(errors,[])
                page.close()
            browser.close()
