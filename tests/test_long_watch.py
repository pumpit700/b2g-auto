import datetime as dt
import json
import re
import shutil
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from playwright.sync_api import sync_playwright, expect

import long_watch as lw
import scan_g2b_sheet as d
from test_stars import Book, SOURCES, FAVORITES, COLUMNS, GOOGLE_PROGRESS

P1="R26DD20986836"
P2="R26DD20986835"
PRE="R26BD00320624"
BID="R26BK01928016"
def favorite(no, budget, stage=SOURCES[0]):
    r={k:"" for k in COLUMNS}
    r.update({"발굴 등록":"TRUE","발굴 진행상태":"견적중","원본시트":stage,"공고/등록번호":no,
              "사업명":"네트워크 스위치 구매","발주/수요기관":"서울특별시 송파구","업무구분":"물품",
              "예산/추정가격":str(budget),"등록일시":"2026-12-29 16:28:02","마감/발주시기":"2027/03"})
    return r

def record(no=P1, revision="000", bid=BID, pre=PRE):
    return {"orderPlanNo":no,"orderPlanUntyNo":no,"orderYm":"2027-03","bfSpecRgstNo":pre,
            "bfSpecBizNm":"네트워크 스위치 구매","bidNtceNo":bid,"bidNtceOrd":revision,
            "bidNtceNm":"네트워크 스위치 구매","bidNtceDt":"2027-03-03 10:00:00"}

class Watch(unittest.TestCase):
    def setUp(self):
        self.favorites=[favorite(P1,12720000),favorite(P2,26315000)]
        self.now=dt.datetime(2027,3,3,12,tzinfo=d.KST)

    def test_exact_api_request_and_reject_unrelated_or_incomplete(self):
        response={"response":{"header":{"resultCode":"00"},"body":{"totalCount":1,"items":[record()]}}}
        with patch.object(lw.requests,"get") as get:
            get.return_value.json.return_value=response
            self.assertEqual(lw.fetch_links(self.favorites[0],"secret"),[record()])
            params=get.call_args.kwargs["params"]
            self.assertEqual((params["inqryDiv"],params["orderPlanNo"]),("3",P1))
            self.assertTrue(get.call_args.args[0].endswith("Thng"))
            with self.assertRaises(ValueError):
                lw.fetch_links(self.favorites[1],"secret")
            response["response"]["body"]["totalCount"]=2
            with self.assertRaises(ValueError):
                lw.fetch_links(self.favorites[0],"secret")
            pre=favorite(PRE,1,SOURCES[1])
            response["response"]["body"]["totalCount"]=1
            lw.fetch_links(pre,"secret")
            self.assertEqual(get.call_args.kwargs["params"]["inqryDiv"],"2")

    def test_separate_identity_persistence_new_events_and_quota(self):
        state={}
        def first(row,key):
            return [record()] if row["공고/등록번호"]==P1 else []
        lw.collect_long_watch(state,self.favorites,"secret",self.now,fetcher=first)
        self.assertEqual(len(state["long_watch"]),2)
        self.assertEqual(len(lw.current_stages(state["long_watch"]["1:"+P1])),2)
        self.assertEqual(lw.current_stages(state["long_watch"]["1:"+P2]),[])
        self.assertEqual(len(state["long_watch_events"]),2)
        self.assertEqual(state["long_watch_quota"]["used"],2)
        # 90 days later, source rows are absent and the API returns zero:
        # confirmed links remain, and same-title P2 cannot inherit P1.
        later=self.now+dt.timedelta(days=90)
        lw.collect_long_watch(state,self.favorites,"secret",later,fetcher=lambda r,k:[])
        self.assertEqual(len(lw.current_stages(state["long_watch"]["1:"+P1])),2)
        self.assertEqual(len(state["long_watch_events"]),2)
        self.assertEqual(len(lw.recent_events(state,later)),0)
        def revision(row,key):
            if row["공고/등록번호"]==P2:
                raise RuntimeError("secret must not be printed")
            return [record(revision="002"),record(bid="R26BK01928017",pre="")]
        lw.collect_long_watch(state,self.favorites,"secret",later+dt.timedelta(hours=2),fetcher=revision)
        rec=lw.current_stages(state["long_watch"]["1:"+P1])
        self.assertEqual({r["number"] for r in rec},{PRE,BID+"-002","R26BK01928017-000"})
        self.assertEqual(len(state["long_watch_events"]),3)
        self.assertTrue(state["long_watch"]["1:"+P2]["error"])
        before=state["long_watch_quota"]["used"]
        lw.collect_long_watch(state,self.favorites[:1],"secret",later+dt.timedelta(hours=2,minutes=1),fetcher=lambda r,k:self.fail("not due"))
        self.assertEqual(state["long_watch_quota"]["used"],before)
        self.assertNotIn("1:"+P2,state["long_watch"])
        self.assertEqual(self.favorites[0]["발굴 진행상태"],"견적중")
        state["long_watch_quota"]["used"]=lw.MAX_PER_DAY
        lw.collect_long_watch(state,self.favorites,"secret",later+dt.timedelta(hours=4),fetcher=lambda r,k:self.fail("daily limit"))
        self.assertEqual(state["long_watch_quota"]["used"],lw.MAX_PER_DAY)

    def test_real_generated_desktop_mobile_after_recent_rows_expired(self):
        now=dt.datetime.now(d.KST)
        state={"notice_last_complete":now.isoformat()}
        def query(row,key):
            return [record()] if row["공고/등록번호"]==P1 else []
        lw.collect_long_watch(state,self.favorites,"secret",now,fetcher=query)
        book=Book()
        book.data[FAVORITES]=self.favorites
        frames={name:pd.DataFrame(rows,columns=COLUMNS if name==FAVORITES else None) for name,rows in book.data.items()}
        api="http://127.0.0.1:8601"
        with patch.object(d,"STAR_API",api),tempfile.TemporaryDirectory() as directory,chdir(directory):
            d.generate_html_dashboard(frames,"test",dashboard_state=state)
            html=Path("index.html").read_text()
        site="http://127.0.0.1:8501/"
        def service(route):
            url=route.request.url
            if "action=webNotes" in url:
                result={"webNotes":1,"revision":"empty","entries":[]}
            elif "action=keywords" in url:
                result={"watch":[],"exclude":[]}
            else:
                result={"tag":"test","version":"test","records":self.favorites,
                        "koicaIds":[],"statusOptions":GOOGLE_PROGRESS}
            route.fulfill(headers={"Access-Control-Allow-Origin":"*"},json=result)
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium"))
            for width,touch in ((1440,False),(390,True),(1194,True)):
                page=browser.new_page(viewport={"width":width,"height":900},has_touch=touch,is_mobile=touch)
                errors=[]
                page.on("pageerror",lambda e:errors.append(str(e)))
                page.route(site+"**",lambda r:r.fulfill(content_type="text/html",body=html))
                page.route(api+"/**",service)
                page.goto(site+"#g2b-4")
                a=page.locator('#panel-4 tr[data-key="NO:'+P1+'"]')
                b=page.locator('#panel-4 tr[data-key="NO:'+P2+'"]')
                expect(a.locator(".long-watch")).to_have_text("본규격 게시 →")
                expect(b.locator(".long-watch")).to_have_text("후속 미조회")
                expect(a.locator(".progress-read")).to_have_text("견적중")
                expect(a.locator('[data-star]')).to_have_attribute("data-star","1:"+P1)
                expect(page.locator('#panel-2 tr[data-key="NO:'+BID+'-000"]')).to_have_count(0)
                page.evaluate("openViewByName('g2b',4)")
                a.locator(".long-watch").click()
                expect(page.locator("#homeDetail")).to_have_class(re.compile(r"\bopen\b"))
                expect(page.locator('#homeDetailBody a[href*="bidPbancNo='+BID+'"]')).to_have_count(1)
                page.evaluate("closeHomeDetail();openViewByName('changes')")
                page.locator("#noticeKind").select_option("본규격 게시")
                expect(page.locator('.notice-event[data-kind="본규격 게시"]')).to_be_visible()
                expect(page.locator('.notice-event[data-kind="사전규격 게시"]')).not_to_be_visible()
                page.evaluate("window.savedHiddenMode=window.webNotesHiddenMode;window.webNotesHiddenMode=()=>true;filterNoticeChanges()")
                expect(page.locator('.notice-event[data-kind="본규격 게시"]')).not_to_be_visible()
                page.evaluate("window.webNotesHiddenMode=window.savedHiddenMode;filterNoticeChanges()")
                expect(page.locator('.notice-event[data-kind="본규격 게시"]')).to_be_visible()
                self.assertEqual(errors,[])
                page.close()
            browser.close()
