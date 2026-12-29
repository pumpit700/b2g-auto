"""Long-lived official procurement linkage for starred plans/pre-specs.

Independent of the recent five-day collection and the authoritative favorites sheet.
Only official number matches become links; failures and empty responses never erase
previously confirmed links. No credentials or raw responses enter dashboard state.
"""
import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor
import requests

BASE = "https://apis.data.go.kr/1230000/ao/CntrctProcssIntgOpenService/getCntrctProcssIntgOpen"
CATEGORIES = {"물품":"Thng", "용역":"Servc", "공사":"Cnstwk", "외자":"Frgcpt"}
STAGES = {"1. 발주계획":("1", "3", "orderPlanNo", r"R[0-9]{2}DD[0-9]{8}"),
          "2. 사전규격":("2", "2", "bfSpecRgstNo", r"R[0-9]{2}BD[0-9]{8}")}
MAX_PER_SCAN = 16
MAX_PER_DAY = 400


def val(v):
    s = str(v if v is not None else "").strip()
    return "" if s.lower() in ("nan", "none", "<na>", "nat") else s


def watch_key(row):
    stage = STAGES.get(val(row.get("원본시트")))
    no = val(row.get("공고/등록번호"))
    if stage and re.fullmatch(stage[3], no) and val(row.get("업무구분")) in CATEGORIES:
        return stage[0] + ":" + no
    return ""


def fetch_links(row, api_key):
    stage = STAGES[val(row.get("원본시트"))]
    number = val(row.get("공고/등록번호"))
    # One bounded request per watch. Do not silently accept truncated results.
    response = requests.get(BASE + CATEGORIES[val(row.get("업무구분"))], params={
        "serviceKey": api_key, "pageNo":1, "numOfRows":100, "inqryDiv":stage[1],
        stage[2]:number, "type":"json"}, timeout=(3, 10))
    response.raise_for_status()
    result = response.json()["response"]
    if val(result["header"].get("resultCode")) not in ("00", "0"):
        raise ValueError("API result not successful")
    body = result["body"]
    items = body.get("items") or []
    if isinstance(items, dict):
        items = items.get("item") or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or int(body["totalCount"]) != len(items):
        raise ValueError("Incomplete linkage response")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Invalid linkage row")
        matched = val(item.get(stage[2]))
        if stage[0] == "1" and not matched:
            matched = val(item.get("orderPlanUntyNo"))
        if matched != number:
            raise ValueError("Unexpected source number in linkage response")
    return items


def official_stages(items, row, raw_index):
    records = {}
    for item in items:
        pre = val(item.get("bfSpecRgstNo"))
        bid, revision = val(item.get("bidNtceNo")), val(item.get("bidNtceOrd"))
        if re.fullmatch(r"R[0-9]{2}BD[0-9]{8}", pre) and pre != val(row.get("공고/등록번호")):
            raw = raw_index.get(("pre",pre), {})
            records["pre:"+pre] = {
                "stage":"사전규격", "number":pre, "title":val(item.get("bfSpecBizNm")) or val(raw.get("bizNm")) or val(row.get("사업명")),
                "org":val(item.get("bfSpecDminsttNm")) or val(item.get("bfSpecNtceInsttNm")) or val(row.get("발주/수요기관")),
                "published":val(raw.get("rgstDt")), "deadline":val(item.get("opninRgstClseDt")) or val(raw.get("opninRgstClseDt")),
                "budget":val(raw.get("asignBdgtAmt")),
                "files":[val(raw.get("specDocFileUrl"+str(i))) for i in (1,2,3) if val(raw.get("specDocFileUrl"+str(i))).startswith("https://")]}
        if re.fullmatch(r"R[0-9]{2}BK[0-9]{8}", bid) and re.fullmatch(r"[0-9]{3}", revision):
            number = bid+"-"+revision
            raw = raw_index.get(("bid",number), {})
            records["bid:"+number] = {
                "stage":"본규격", "number":number, "title":val(item.get("bidNtceNm")) or val(raw.get("bidNtceNm")) or val(row.get("사업명")),
                "org":val(item.get("bidDminsttNm")) or val(raw.get("dminsttNm")) or val(row.get("발주/수요기관")),
                "published":val(item.get("bidNtceDt")) or val(raw.get("bidNtceDt")),
                "deadline":val(raw.get("bidClseDt")), "budget":val(raw.get("presmptPrce") or raw.get("asignBdgtAmt")),
                "files":[val(raw.get("ntceSpecDocUrl"+str(i))) for i in (1,2,3) if val(raw.get("ntceSpecDocUrl"+str(i))).startswith("https://")]}
    return records


def raw_records(prespecs, bids):
    result = {}
    for r in prespecs:
        result["pre",val(r.get("bfSpecRgstNo"))] = r
    for r in bids:
        result["bid",val(r.get("bidNtceNo"))+"-"+val(r.get("bidNtceOrd"))] = r
    return result


def due_at(row, old, now):
    stamp = old.get("attempted_at")
    if not stamp:
        return True
    try:
        attempted = dt.datetime.fromisoformat(stamp)
        elapsed = now - attempted
    except (ValueError, TypeError):
        return True
    # Far-off plans get six-hour checks; near/overdue plans and pre-specs
    # get hourly checks while the existing scanner is operating.
    interval = dt.timedelta(hours=1)
    if not old.get("error") and row.get("원본시트") == "1. 발주계획":
        m = re.match(r"^(\d{4})[-/.](\d{1,2})", val(row.get("마감/발주시기")))
        if m:
            try:
                if dt.date(int(m[1]),int(m[2]),1) > now.date()+dt.timedelta(days=30):
                    interval = dt.timedelta(hours=6)
            except ValueError:
                pass
    return elapsed >= interval


def collect_long_watch(state, favorites, api_key, now, prespecs=(), bids=(), fetcher=fetch_links):
    active = {watch_key(r):r for r in favorites if watch_key(r)}
    old = state.get("long_watch", {})
    tracks = {k:dict(old.get(k, {})) for k in active}
    events = state.get("long_watch_events", {})
    cutoff = (now.date()-dt.timedelta(days=365)).isoformat()
    events = {k:v for k,v in events.items() if v.get("date","")[:10]>=cutoff}
    day = now.date().isoformat()
    quota = state.get("long_watch_quota", {})
    used = int(quota.get("used",0)) if quota.get("day")==day else 0
    due = sorted((k for k in active if due_at(active[k], tracks[k], now)),
                 key=lambda k:(tracks[k].get("attempted_at",""), k))
    due = due[:min(MAX_PER_SCAN,max(0,MAX_PER_DAY-used))] if api_key else []
    raw_index = raw_records(prespecs,bids)
    stamp = now.isoformat(timespec="seconds")

    def run(k):
        try:
            return k, fetcher(active[k],api_key), False
        except Exception:
            # Requests exceptions can contain the secret-bearing URL; never log them.
            return k, [], True

    with ThreadPoolExecutor(max_workers=3) as executor:
        for k,items,failed in executor.map(run,due):
            track = tracks[k]
            track["attempted_at"] = stamp
            track["error"] = bool(failed)
            if failed:
                continue
            track["checked_at"] = stamp
            row = active[k]
            stages = dict(track.get("stages",{}))
            existing_bases = {s.split("-",1)[0] for s in stages if s.startswith("bid:")}
            for ident,record in official_stages(items,row,raw_index).items():
                is_new = ident not in stages
                old_record = stages.get(ident,{})
                # Retain exact prior detail when a field is missing on later lookups.
                stages[ident] = dict(old_record, **{key:v for key,v in record.items() if v not in ("",[],None)})
                event_key = k+"|"+(ident.split("-",1)[0] if ident.startswith("bid:") else ident)
                if is_new and (not ident.startswith("bid:") or ident.split("-",1)[0] not in existing_bases):
                    events.setdefault(event_key, dict(stages[ident], watch_id=k, date=stamp,
                        type=record["stage"]+" 게시", source_title=val(row.get("사업명"))))
                    if ident.startswith("bid:"):
                        existing_bases.add(ident.split("-",1)[0])
            track["stages"] = stages
            months = sorted({val(i.get("orderYm")) for i in items if re.fullmatch(r"\d{4}[-/]\d{2}",val(i.get("orderYm")))})
            if len(months)==1:
                track["order_month"] = months[0]
    state["long_watch"] = tracks
    state["long_watch_events"] = events
    state["long_watch_quota"] = {"day":day,"used":used+len(due)}
    if due:
        print("   -> 장기 관심사업 조회:",len(due),"건 / 정상",sum(not tracks[k].get("error") for k in due),"건")


def current_stages(track):
    # Different bids stay distinct. Keep only the highest revision per bid
    # for current display, while retaining all observations in state.
    records = {}
    for r in track.get("stages",{}).values():
        key = r["number"].rsplit("-",1)[0] if r["stage"]=="본규격" else r["number"]
        old = records.get((r["stage"],key))
        if not old or r["number"]>old["number"]:
            records[r["stage"],key]=r
    return sorted(records.values(),key=lambda r:(r["stage"]=="본규격",r.get("published",""),r["number"]),reverse=True)


def recent_events(state, now):
    start = (now.date()-dt.timedelta(days=4)).isoformat()
    return [e for e in state.get("long_watch_events",{}).values()
            if start<=e.get("date","")[:10]<=now.date().isoformat()]
