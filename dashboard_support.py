"""Small, independent dashboard helpers. No network calls or raw archive."""
import datetime as dt
import html
import json
import math
import re
from pathlib import Path
from functools import lru_cache

KST = dt.timezone(dt.timedelta(hours=9))
STATE = Path('dashboard_state.json')
KOICA_STATE = Path('koica_scan_status.json')
STAGES = ('plan', 'pre', 'bid')
LABELS = ('발주계획', '사전규격', '본규격')
FIELDS = ('진행일자', '규격공개일시', '공고일시')
IDS = ('발주계획번호', '사전규격등록번호', '공고번호')
BUCKETS = ('1억 미만', '1억 ~ 5억', '5억 ~ 10억', '10억 이상', '금액 미확인')

@lru_cache(maxsize=8)
def holiday_calendar(year):
    import holidays
    return holidays.country_holidays('KR', years=[year], observed=True)

def business_day(day):
    return day.weekday() < 5 and day not in holiday_calendar(day.year)

def new_expiry(stamp):
    if stamp is None:
        return None
    stamp = stamp.astimezone(KST)
    day = stamp.date()
    if business_day(day) and 8 <= stamp.hour < 18:
        return stamp + dt.timedelta(hours=12)
    if business_day(day) and stamp.hour < 8:
        return dt.datetime.combine(day, dt.time(12), KST)
    day += dt.timedelta(days=1)
    while not business_day(day):
        day += dt.timedelta(days=1)
    return dt.datetime.combine(day, dt.time(12), KST)

def read_json(path):
    if not path.exists():
        return {}
    with path.open(encoding='utf-8') as f:
        obj = json.load(f)
    if not isinstance(obj, dict):
        raise ValueError(f'Invalid state: {path}')
    return obj

def write_json(path, obj):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    tmp.replace(path)

def date_value(v):
    s = re.sub(r'[^0-9]', '', str(v or ''))
    try:
        return dt.datetime.strptime(s[:8], '%Y%m%d').date()
    except ValueError:
        return None

def blank_day():
    return {'counts': [0,0,0], 'categories': {}, 'budgets': [0]*len(BUCKETS)}

def budget_index(value):
    try:
        n = float(str(value).replace(',', '').strip())
        if not math.isfinite(n) or n <= 0:
            return 4
        return 0 if n < 100000000 else 1 if n < 500000000 else 2 if n < 1000000000 else 3
    except (ValueError, TypeError):
        return 4

def snapshots(frames, now):
    """Aggregate only dated rows in the existing 6-calendar-day query window.
    Dedupe within each stage by source ID, latest row wins. No raw titles/links saved.
    """
    end = now.date()
    start = end - dt.timedelta(days=5)
    days = {(start+dt.timedelta(days=i)).isoformat(): blank_day() for i in range(6)}
    for i, frame in enumerate(frames):
        seen = {}
        for row in frame.to_dict('records'):
            d = date_value(row.get(FIELDS[i], ''))
            if d is None or not start <= d <= end:
                continue
            key = str(row.get(IDS[i], '') or '').strip()
            if key and key.lower() not in ('nan','none'):
                seen[key] = (d, row)
        for d, row in seen.values():
            entry = days[d.isoformat()]
            entry['counts'][i] += 1
            cat = str(row.get('사업분야', '') or '').strip()
            if not cat or cat.lower() == 'nan':
                cat = '미분류'
            entry['categories'].setdefault(cat, [0,0,0])[i] += 1
            if i == 2:
                entry['budgets'][budget_index(row.get('추정가격', ''))] += 1
    return days

def update_state(frames, now, complete):
    state = read_json(STATE)
    state['last_attempt'] = now.isoformat(timespec='seconds')
    state['complete'] = bool(complete)
    if complete:
        state['last_complete'] = now.isoformat(timespec='seconds')
        days = state.setdefault('days', {})
        fresh = snapshots(frames, now)
        # Refresh today's provisional totals every successful run; earlier dates once/day.
        day = now.date().isoformat()
        if state.get('archive_day') != day:
            days.update(fresh)
            state['archive_day'] = day
        else:
            days[day] = fresh[day]
        cutoff = (now.date()-dt.timedelta(days=364)).isoformat()
        state['days'] = {k:v for k,v in days.items() if cutoff <= k <= day}
    return state

def market_payload(state, now):
    days = state.get('days', {})
    end = now.date()
    out = {}
    for n in (7,30,90,365):
        start = end - dt.timedelta(days=n-1)
        selected = [(k,v) for k,v in sorted(days.items()) if start.isoformat() <= k <= end.isoformat()]
        total = blank_day()
        for _, v in selected:
            for i,x in enumerate(v['counts']): total['counts'][i] += x
            for c, nums in v['categories'].items():
                target=total['categories'].setdefault(c,[0,0,0])
                for i,x in enumerate(nums): target[i]+=x
            for i,x in enumerate(v['budgets']): total['budgets'][i] += x
        out[str(n)] = dict(total, start=start.isoformat(), end=end.isoformat(), covered=len(selected), first=selected[0][0] if selected else '', last=selected[-1][0] if selected else '', period=n)
    return out

def iso_label(value):
    try:
        return dt.datetime.fromisoformat(value).astimezone(KST).strftime('%m.%d %H:%M')
    except (ValueError, TypeError):
        return '기록 없음'

def status_payload(state, now, koica=None):
    # Only scheduled times, not guarantees of Actions execution.
    times=[]
    for i in range(-2,9):
        day=now.date()+dt.timedelta(days=i)
        if business_day(day):
            slots=[(h,m) for h in range(8,24) for m in (13,43)]
        elif day.weekday()>=5:
            slots=[(9,5),(17,5)]
        else:
            slots=[(h,m) for h in (9,17) for m in (13,43)]
        times.extend(dt.datetime.combine(day,dt.time(h,m),KST) for h,m in slots)
    future=[x for x in times if x>now]
    return {'last':state.get('last_complete',''), 'attempt':state.get('last_attempt',''), 'complete':state.get('complete'), 'koica':(koica or {}).get('last_complete',''), 'koica_schedule': [(now.date()+dt.timedelta(days=i)).isoformat()+'T09:07:00+09:00' for i in range(-2,9)], 'next':min(future).isoformat() if future else '', 'schedule': [x.isoformat() for x in times]}

THEME_CSS = '''
:root { --bg:#f7f9fb; --card:#fff; --text:#20252b; --text-sub:#3e4955; --muted:#66717e; --border:#dce3ea; --border-light:#e8edf1; --primary:#477cae; --primary-hover:#37678f; --indigo:#7488b2; --seg-bg:#edf2f6; --row-alt:#f0f5f9; --row-hover:#e6f0f7; --header-bg:#fff; --shadow:none; }
body.dark { --bg:#11161b; --card:#1c232b; --row-alt:#252f39; --row-hover:#303d49; --header-bg:#1c232b; }
header { backdrop-filter:none; padding:12px 22px; }
.sidebar { width:min(320px,90vw); overflow-y:auto; padding:16px; box-shadow:4px 0 20px #0002; }
.sidebar .brand {font-size:20px;}
.nav-btn,.nav-btn.active {font-size:18px; font-weight:600; border-radius:5px; padding:11px 12px; margin:2px 0; box-shadow:none; transform:none;}
.nav-btn.active {background:var(--seg-bg);color:var(--primary);}
.nav-group {font-size:13px;font-weight:700;color:var(--muted);padding:12px 12px 3px;}
.sidebar-footer {flex-shrink:0;}
.home-summary,.home-widget,.market-counts,.kw-banner,.table-wrap,.info-card,.admin-card {border:1px solid var(--border);border-radius:7px;box-shadow:none;}
.home-summary {padding:10px 0;}
.dashboard-home h2 {font-size:19px;}
.widget-head h3 {font-size:16px;}
.home-title-link {font-size:14px;}
.home-item-sub,.home-item-foot,.bar-label {font-size:12.5px;}
.tab-btn,.tab-btn.active {font-size:14.5px;border-radius:5px;transform:none;box-shadow:none;}
.tab-btn.active {background:#e3edf5;color:#305778;}
body.dark .tab-btn.active {background:var(--row-hover);color:var(--text);}
.tabs-scroll,.menu-toggle,.theme-btn,.sheet-btn,input[type=search],select {border-radius:6px;box-shadow:none;}
.table-wrap table thead th {background:var(--seg-bg);color:var(--text-sub);}
tbody tr:nth-child(even),table.card-table tbody tr:nth-child(even) {background:var(--row-alt);}
#view-g2b tbody tr {background:var(--card);}
#view-g2b tbody tr.visible-even {background:var(--row-alt);}
#view-g2b tbody tr:hover {background:var(--row-hover);}
.market-heading {display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:18px 0 8px;}
.market-heading h2 {margin:0;}
.market-periods {display:flex;gap:3px;border:1px solid var(--border);background:var(--card);padding:3px;border-radius:6px;}
.market-periods button {font:inherit;font-size:13px;padding:7px 12px;border:0;border-radius:4px;background:none;color:var(--text-sub);cursor:pointer;}
.market-periods button.active {background:var(--seg-bg);color:var(--primary);font-weight:700;}
.market-coverage {font-size:12.5px;color:var(--muted);line-height:1.6;margin:0 0 12px;}
.market-counts > div {flex:1;text-align:center;padding:12px;border-right:1px solid var(--border-light);font-size:14px;}
.market-counts > div:last-child {border:0;}
.market-counts b {display:block;font-size:20px;margin-top:3px;}
.bar-label span:last-child {text-align:right; overflow-wrap:anywhere;}
.market-sub {font-size:12px;color:var(--muted);margin:-3px 0 12px;line-height:1.5;}
.refresh-details {position:relative;text-align:right;font-size:12px;color:var(--muted);}
.refresh-details summary {cursor:pointer;list-style:none;}
.refresh-details summary::-webkit-details-marker {display:none;}
.refresh-details summary span {color:var(--text-sub);font-weight:600;}
.refresh-pop {position:absolute;right:0;top:calc(100% + 8px);background:var(--card);border:1px solid var(--border);padding:12px;min-width:260px;max-width:90vw;z-index:60;text-align:left;line-height:1.7;border-radius:6px;box-shadow:0 4px 14px #0002;}
.refresh-dot {display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--muted);margin-right:5px;}
.refresh-dot.ok {background:#258552;}.refresh-dot.warn {background:#d89128;}
.admin-refresh {position:relative; flex-shrink:0;}
.admin-refresh summary {display:flex; align-items:center; justify-content:center; width:36px; height:36px; border:1px solid var(--border); border-radius:6px; color:var(--text-sub); cursor:pointer; background:var(--card); list-style:none;}
.admin-refresh summary::-webkit-details-marker {display:none;}
.admin-refresh .refresh-pop {right:0;left:auto; width:260px; max-width:calc(100vw - 32px);min-width:0;}
.admin-refresh a {display:block; padding:8px 0; border-bottom:1px solid var(--border-light); text-decoration:none; color:var(--text); font-weight:600;}
.admin-refresh a:hover {color:var(--primary);}
.admin-refresh small {display:block; color:var(--muted); line-height:1.5; margin-top:8px;}
@media(max-width:640px){.header-right {align-items:center;justify-content:space-between;}.admin-refresh .refresh-pop {right:0;left:auto;}}

@media(max-width:640px) { .market-periods {width:100%;}.market-periods button {flex:1;padding:8px 4px;}.refresh-details {text-align:left;}.refresh-pop {left:0;right:auto;}.market-counts > div {padding:10px 4px;font-size:12px;}.metric-label {font-size:12px;} .metric-note {display:none;} }
'''

MARKET_JS = '''
function renderMarket(period) {
 const d=MARKET_DATA[String(period)]; if(!d)return;
 document.querySelectorAll('.market-periods button').forEach(b=>{const active=b.dataset.period===String(period);b.classList.toggle('active',active);b.setAttribute('aria-pressed',String(active));});
 const el=document.getElementById('marketCoverage');
 el.textContent=`${d.start} ~ ${d.end} · 수집 공고 기준 · ${d.covered}/${d.period}일 기록`+(d.covered<d.period?(d.covered?` (${d.first} ~ ${d.last} 중 기록 있는 날만, 미확보 제외)`:' (집계 기록 없음)'):'')+' · 당일 잠정 집계';
 const counts=document.querySelectorAll('#marketCounts b');counts.forEach((b,i)=>b.textContent=d.covered?d.counts[i].toLocaleString('ko-KR')+'건':'—');
 const cats=document.getElementById('marketCategories'), amounts=document.getElementById('marketBudgets');
 cats.replaceChildren();amounts.replaceChildren();
 function text(tag,val,cls){const e=document.createElement(tag);e.textContent=val;if(cls)e.className=cls;return e;}
 function row(parent,label,right,parts){const wrap=text('div','','bar-row'), head=text('div','','bar-label');head.append(text('span',label),text('span',right));const bar=text('div','','bar-track stacked');parts.forEach(([v,cls])=>{const s=text('div','',`bar-seg ${cls}`);s.style.width=v+'%';bar.append(s);});wrap.append(head,bar);parent.append(wrap);}
 if(!d.covered){cats.append(text('p','아직 집계 기록이 없습니다.','muted'));amounts.append(text('p','아직 집계 기록이 없습니다.','muted'));return;}
 const total=d.counts.reduce((a,b)=>a+b,0), maxCat=Math.max(1,...Object.values(d.categories).map(v=>v.reduce((a,b)=>a+b,0)));
 const catEntries=Object.entries(d.categories).sort((a,b)=>b[1].reduce((x,y)=>x+y,0)-a[1].reduce((x,y)=>x+y,0));
 catEntries.forEach(([c,v])=>{const n=v.reduce((a,b)=>a+b,0);row(cats,c,`${n.toLocaleString()}건 (${total?(n/total*100).toFixed(1):0}%) · 발주 ${v[0]} / 사전 ${v[1]} / 본 ${v[2]}`,v.map((x,i)=>[x/maxCat*100,['lg-plan','lg-pre','lg-bid'][i]]));});
 if(!catEntries.length)cats.append(text('p','집계된 공고 없음','muted'));
 const bt=d.budgets.reduce((a,b)=>a+b,0);
 MARKET_BUCKETS.forEach((k,i)=>{const n=d.budgets[i],p=bt?n/bt*100:0;row(amounts,k,`${n.toLocaleString()}건 (${p.toFixed(1)}%)`,[[p,'lg-bid']]);});
}
function refreshStatus(){
 const s=REFRESH_DATA, now=Date.now(), dot=document.getElementById('refreshDot'), label=document.getElementById('refreshLabel');
 const last=Date.parse(s.last), klast=Date.parse(s.koica);
 const scheduled=s.schedule.map(Date.parse).filter(x=>x<=now-45*60000).pop();
 const gWarn=s.complete===false || (Number.isFinite(last)&&scheduled&&last<scheduled);
 const kt=(s.koica_schedule||[]).map(Date.parse);
 const kDue=kt.filter(x=>x<=now-75*60000).pop(); // 10:22 KST, includes backup and grace.
 const kWarn=!!(kDue&&(!Number.isFinite(klast)||klast<kDue-7*60000-9*3600000));
 const kToday=kt.filter(x=>x-7*60000-9*3600000<=now).pop();
 const kDone=Number.isFinite(klast)&&kToday&&klast>=kToday-7*60000-9*3600000;
 const kWaiting=!!(kToday&&!kDone&&now>=kToday&&now<kToday+75*60000);
 const unknown=!Number.isFinite(last)||!Number.isFinite(klast);
 dot.className='refresh-dot'+(gWarn||kWarn?' warn':unknown?'':' ok');
 label.textContent=gWarn||kWarn?'갱신 확인 필요':kWaiting?'KOICA 수집 대기':unknown?'갱신 기록 확인':'최근 수집 완료';
 const kLabel=document.getElementById('koicaRefreshStatus');
 if(kLabel)kLabel.textContent=kWarn?'갱신 지연 · 실행 기록 확인':kWaiting?'오늘 수집 대기':!Number.isFinite(klast)?'수집 기록 없음':'최근 수집 완료';
 function fmt(t){return new Date(t).toLocaleString('ko-KR',{timeZone:'Asia/Seoul',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',hour12:false});}
 const upcoming=s.schedule.find(x=>Date.parse(x)>now); document.getElementById('nextRefresh').textContent=upcoming?fmt(upcoming):'다음 페이지 갱신 후 확인';
 const backup=kToday&&!kDone&&now>=kToday&&now<kToday+30*60000?kToday+30*60000:null;
 const nextK=backup||kt.find(x=>x>now), kNext=document.getElementById('nextKoicaRefresh'); if(kNext)kNext.textContent=nextK?fmt(nextK)+(backup?' (예비)':''):'다음 페이지 갱신 후 확인';
}
window.addEventListener('DOMContentLoaded',()=>{
 const boxes=[...document.querySelectorAll('.refresh-details,.admin-refresh')];
 boxes.forEach(b=>b.addEventListener('toggle',()=>{if(b.open)boxes.filter(x=>x!==b).forEach(x=>x.open=false);}));
 document.addEventListener('click',e=>boxes.forEach(b=>{if(b.open&&!b.contains(e.target))b.open=false;}));
 document.addEventListener('keydown',e=>{if(e.key==='Escape')boxes.forEach(b=>b.open=false);});
});
function refreshNewBadges(){
 const now=Date.now();document.querySelectorAll('.new-badge[data-new-until]').forEach(b=>b.hidden=Number(b.dataset.newUntil)<=now);
 const nums=[0,1,2].map(i=>document.querySelectorAll(`#panel-${i} .new-badge:not([hidden])`).length);const v=document.getElementById('newMetricValue'),n=document.getElementById('newMetricNote');if(v)v.innerHTML=nums.reduce((a,b)=>a+b,0)+'<span>건</span>';if(n)n.textContent=`발주 ${nums[0]} · 사전 ${nums[1]} · 본 ${nums[2]}`;
}
window.addEventListener('DOMContentLoaded',()=>{renderMarket(7);refreshStatus();refreshNewBadges();});
setInterval(()=>{refreshStatus();refreshNewBadges();},60000);
'''
