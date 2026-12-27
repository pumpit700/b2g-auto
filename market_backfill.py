"""Read-only historical market backfill; persist aggregates, never raw notices."""
import argparse
import datetime as dt
import os
import time
import requests
import pandas as pd
import scan_g2b_sheet as scanner
from dashboard_support import STATE,KST,read_json,write_json,snapshots,date_value,FIELDS,IDS

TASKS = [
    (0,"ao/OrderPlanSttusService","getOrderPlanSttusList"+kind)
    for kind in ("Thng","Servc","Frgcpt")
] + [
    (1,"ao/HrcspSsstndrdInfoService","getPublicPrcureThngInfo"+kind)
    for kind in ("Thng","Servc","Frgcpt")
] + [
    (2,"ad/BidPublicInfoService02","getBidPblancListInfo"+kind+"02")
    for kind in ("Thng","Servc","Frgcpt")
]

class CollectionStop(Exception):
    pass

def windows(existing, today, days):
    # The live scan owns the most recent six dates; do not replace its results.
    end=today-dt.timedelta(days=6)
    floor=today-dt.timedelta(days=days-1)
    while end>=floor:
        start=max(floor,end-dt.timedelta(days=5))
        if any((start+dt.timedelta(days=i)).isoformat() not in existing
               for i in range((end-start).days+1)):
            yield start,end
        end=start-dt.timedelta(days=1)

def normalize(stage, item):
    if stage==0:
        title=item.get("bizNm") or item.get("prdctClsfcNoNm") or ""
        org=item.get("orderInsttNm") or item.get("dminsttNm") or ""
        number=item.get("orderPlanNo") or item.get("orderPlanUntyNo")
        date=item.get("nticeDt") or item.get("rgstDt")
        amount=None
    elif stage==1:
        title=item.get("bizNm") or item.get("prdctClsfcNoNm") or ""
        org=item.get("orderInsttNm") or ""
        number=item.get("bfSpecRgstNo")
        date=item.get("rgstDt")
        amount=None
    else:
        title=item.get("bidNtceNm") or ""
        org=item.get("ntceInsttNm") or item.get("dminsttNm") or ""
        number=str(item["bidNtceNo"])+"-"+str(item.get("bidNtceOrd","")) if item.get("bidNtceNo") else None
        date=item.get("bidNtceDt")
        amount=item.get("presmptPrce") or item.get("asignBdgtAmt")
    return str(title),str(org),number,date,amount

class Client:
    def __init__(self, limit):
        self.limit=limit
        self.calls=0
        self.session=requests.Session()

    def fetch(self, stage, service, operation, start, end):
        params={"serviceKey":scanner.UNQUOTED_KEY,"numOfRows":999,"inqryDiv":"1",
                "inqryBgnDt":start.strftime("%Y%m%d0000"),"inqryEndDt":end.strftime("%Y%m%d2359"),"type":"json"}
        if stage==0:
            params.update(orderBgnYm=start.strftime("%Y%m"),orderEndYm=(end+dt.timedelta(days=180)).strftime("%Y%m"))
        all_items=[]
        expected=None
        for page in range(1,101):
            if self.calls>=self.limit:
                raise CollectionStop("요청 한도 도달 — 완료된 날짜만 저장")
            self.calls+=1
            try:
                response=self.session.get("https://apis.data.go.kr/1230000/"+service+"/"+operation,
                    params=dict(params,pageNo=page),timeout=(10,45))
                response.raise_for_status()
                result=response.json()["response"]
                header=result["header"]
                if str(header.get("resultCode")) not in ("00","0"):
                    raise CollectionStop(operation+" API 응답코드 "+str(header.get("resultCode")))
                body=result["body"]
                total=int(body["totalCount"])
                if expected is None:
                    expected=total
                if expected!=total:
                    raise CollectionStop(operation+" 조회 건수 변경 — 다음 실행에서 재시도")
                items=body.get("items") or []
                if isinstance(items,dict):
                    items=[items]
                if not isinstance(items,list):
                    raise ValueError("unexpected items")
                if any(not isinstance(i,dict) for i in items):
                    raise ValueError("unexpected item")
                all_items.extend(items)
            except CollectionStop:
                raise
            except (requests.RequestException,ValueError,KeyError,TypeError) as exc:
                # Do not print request URLs or secrets.
                raise CollectionStop(operation+" 응답 확인 실패: "+type(exc).__name__) from None
            if len(all_items)==expected:
                return all_items
            if not items or len(all_items)>expected:
                raise CollectionStop(operation+" 페이지 누락 또는 중복 응답")
            time.sleep(.2)
        raise CollectionStop(operation+" 페이지 한도 초과")

def collect_window(client,start,end,exclude,classify):
    rows=[[],[],[]]
    for stage,service,op in TASKS:
        items=client.fetch(stage,service,op,start,end)
        # Query semantics must agree with publication dates; don't count empty results
        # created by filtering a nonempty unrelated response.
        dated=0
        for item in items:
            title,org,number,date,amount=normalize(stage,item)
            day=date_value(date)
            if day is None:
                raise CollectionStop(op+" 등록일 누락 — 집계 보류")
            if not start<=day<=end:
                continue
            dated+=1
            if not scanner.match_keywords(title,org,exclude):
                continue
            if not number:
                raise CollectionStop(op+" 공고 식별번호 누락 — 집계 보류")
            rows[stage].append((title,org,number,date,amount))
        if items and not dated:
            raise CollectionStop(op+" 등록일 조회 범위 불일치 — 집계 보류")
    texts=[f"{title} (기관: {org})" for group in rows for title,org,*_ in group]
    classify(texts)
    frames=[]
    for stage,group in enumerate(rows):
        records=[]
        for title,org,number,date,amount in group:
            info=scanner.ai_cache.get(f"{title} (기관: {org})") or scanner.fallback_classify(title,org,exclude)
            if info.get("사업분야")=="제외":
                continue
            records.append({FIELDS[stage]:date,IDS[stage]:number,"사업분야":info.get("사업분야","확인필요"),"추정가격":amount})
        frames.append(pd.DataFrame(records))
    result=snapshots(frames,dt.datetime.combine(end,dt.time(),tzinfo=KST))
    return {k:v for k,v in result.items() if start.isoformat()<=k<=end.isoformat()}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--days",type=int,choices=(30,90,365),default=365)
    parser.add_argument("--max-requests",type=int,default=400)
    args=parser.parse_args()
    if not 9<=args.max_requests<=600:
        parser.error("max-requests must be 9..600")
    if not scanner.UNQUOTED_KEY or not scanner.GEMINI_API_KEY:
        raise SystemExit("기존 API 키 설정을 확인하세요.")
    # Read the existing exclusion rules without calling any sheet-write functions.
    sheet=scanner.connect_gsheet()
    values=sheet.worksheet("제외키워드").get_all_values()
    exclude=[str(r[0]).strip() for r in values[1:] if r and str(r[0]).strip()]
    exclude=exclude or ["유지보수","감리","청소","방역","급식","인쇄"]
    import google.generativeai as genai
    genai.configure(api_key=scanner.GEMINI_API_KEY)
    scanner.model=genai.GenerativeModel("gemini-2.5-flash")
    state=read_json(STATE)
    days=state.setdefault("days",{})
    now=dt.datetime.now(KST).date()
    client=Client(args.max_requests)
    saved=0
    for start,end in windows(days,now,args.days):
        try:
            scanner.ai_cache.clear()
            batch=collect_window(client,start,end,exclude,scanner.populate_ai_cache_parallel)
        except CollectionStop as exc:
            print("중단:",exc,flush=True)
            break
        for key,entry in batch.items():
            if key not in days:
                days[key]=dict(entry,backfill=True)
                saved+=1
        write_json(STATE,state)
        print(f"{start} ~ {end}: 누적 신규 {saved}일, 요청 {client.calls}회",flush=True)
    remaining=sum((now-dt.timedelta(days=i)).isoformat() not in days for i in range(args.days))
    print(f"추가 확보 {saved}일 / 선택 기간 미확보 {remaining}일 / API 요청 {client.calls}회",flush=True)
    if not saved and remaining>6:
        raise SystemExit("새로운 기록을 확보하지 못했습니다. API 응답 또는 한도를 확인하세요.")

if __name__=="__main__":
    main()
