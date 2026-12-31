"""Small, independent dashboard helpers. No network calls or raw archive."""
import datetime as dt
import html
import json
import math
import re
from pathlib import Path
from functools import lru_cache
from g2b_refresh_state import public_refresh_details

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

def parse_kst_datetime(value):
    if value is None:
        return None
    text = str(value).strip()
    # Sheets may return an hour without a leading zero. Parse components, not concatenated digits.
    m = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?", text)
    try:
        if m:
            return dt.datetime(*[int(x or 0) for x in m.groups()], tzinfo=KST)
        if re.fullmatch(r"\d{8}|\d{12}|\d{14}", text):
            return dt.datetime.strptime(text, {8:"%Y%m%d",12:"%Y%m%d%H%M",14:"%Y%m%d%H%M%S"}[len(text)]).replace(tzinfo=KST)
        if "T" in text:
            value = dt.datetime.fromisoformat(text)
            return value.astimezone(KST) if value.tzinfo else value.replace(tzinfo=KST)
    except (ValueError, OverflowError):
        pass
    return None


def date_sort_key(value):
    return parse_kst_datetime(value) or dt.datetime.min.replace(tzinfo=KST)


def project_identity(row):
    def pick(*keys):
        return next((str(row.get(k)).strip() for k in keys if row.get(k) is not None and str(row.get(k)).strip().lower() not in ("", "nan", "none", "<na>")), "")
    title = pick("공고명", "품명/사업명", "사업명")
    # Strip only known procurement prefixes; keep meaningful parenthetical contents.
    title = re.sub(r"^(?:\s*[\[(](?:긴급|재공고|정정공고|정정|변경공고)[\])]\s*)+", "", title)
    org = pick("발주/수요기관", "수요기관", "발주기관")
    category = pick("업무구분")
    norm = lambda x: re.sub(r"[^\w]", "", x).casefold()
    t, o = norm(title), norm(org)
    return (t, o, norm(category)) if t and o else None


def stage_successors(rows, key_fn):
    # Match only unambiguous, same-name/same-organization/same-work-type groups.
    # No fuzzy matches, no links to stages outside the collected dataset.
    names = ("1. 발주계획", "2. 사전규격", "3. 본규격")
    groups = {}
    for name, row in rows:
        identity, key = project_identity(row), key_fn(row)
        if name in names and identity and key and key.startswith("NO:"):
            groups.setdefault(identity, {}).setdefault(name, {})[key] = row
    result = {}
    fields = dict(zip(names, FIELDS))
    for by_stage in groups.values():
        if any(len(v) != 1 for v in by_stage.values()):
            continue
        for i, name in enumerate(names[:-1]):
            if name not in by_stage:
                continue
            key, row = next(iter(by_stage[name].items()))
            stamp = parse_kst_datetime(row.get(fields[name]))
            if stamp is None:
                continue
            for target in reversed(names[i+1:]):
                if target not in by_stage:
                    continue
                target_key, target_row = next(iter(by_stage[target].items()))
                target_stamp = parse_kst_datetime(target_row.get(fields[target]))
                if target_stamp is not None and target_stamp >= stamp:
                    result[(name, key)] = (target, target_key)
                    break
    return result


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
        out[str(n)] = dict(total, start=start.isoformat(), end=end.isoformat(), covered=len(selected), backfilled=sum(bool(v.get('backfill')) for _,v in selected), first=selected[0][0] if selected else '', last=selected[-1][0] if selected else '', period=n)
    return out

def iso_label(value):
    try:
        return dt.datetime.fromisoformat(value).astimezone(KST).strftime('%m.%d %H:%M')
    except (ValueError, TypeError):
        return '기록 없음'

def primary_scan_slots(day):
    """Regular collection slots in Korea local time."""
    if business_day(day):
        slots = [(h,m) for h in range(8,24) for m in (13,43)]
    elif day.weekday() >= 5:
        slots = [(9,5),(17,5)]
    else:
        slots = [(h,m) for h in (9,17) for m in (13,43)]
    return [dt.datetime.combine(day,dt.time(h,m),KST) for h,m in slots]

def scheduled_scan_due(now, state):
    """Run the latest outstanding slot only; backup never duplicates a success."""
    now = now.astimezone(KST)
    due = [slot for slot in primary_scan_slots(now.date()) if slot <= now]
    if not due:
        return False
    slot = due[-1]
    window = 30 if business_day(now.date()) else 60
    if now >= slot + dt.timedelta(minutes=window):
        return False
    last = parse_kst_datetime(state.get('last_complete'))
    if last is not None and last >= slot and state.get('complete') is not False:
        return False
    return True

def status_payload(state, now, koica=None):
    # Only scheduled times, not guarantees of Actions execution.
    times=[]
    for i in range(-2,9):
        times.extend(primary_scan_slots(now.date()+dt.timedelta(days=i)))
    future=[x for x in times if x>now]
    return {'last':state.get('last_complete',''), 'attempt':state.get('last_attempt',''), 'complete':state.get('complete'), 'koica':(koica or {}).get('last_complete',''), 'koica_schedule': [(now.date()+dt.timedelta(days=i)).isoformat()+'T09:07:00+09:00' for i in range(-2,9)], 'next':min(future).isoformat() if future else '', 'schedule': [x.isoformat() for x in times], **public_refresh_details(state)}

THEME_CSS = '''
:root { --bg:#f7f9fb; --card:#fff; --text:#20252b; --text-sub:#3e4955; --muted:#66717e; --border:#dce3ea; --border-light:#e8edf1; --primary:#477cae; --primary-hover:#37678f; --indigo:#7488b2; --seg-bg:#edf2f6; --row-alt:#f0f5f9; --row-hover:#e6f0f7; --header-bg:#fff; --shadow:none; }
body.dark { --bg:#11161b; --card:#1c232b; --row-alt:#252f39; --row-hover:#303d49; --header-bg:#1c232b; }
header { backdrop-filter:none; padding:12px 22px; }
.sidebar { width:min(320px,90vw); overflow-y:auto; padding:16px; box-shadow:4px 0 20px #0002; }
.sidebar .brand {font-size:20px;}
.nav-btn,.nav-btn.active {font-size:18px; font-weight:600; border-radius:5px; padding:11px 12px; margin:2px 0; box-shadow:none; transform:none;}
.nav-btn.active {background:var(--seg-bg);color:var(--primary);}
.nav-icon {width:19px;height:19px;flex:none;opacity:.8;}
.nav-btn {display:flex;align-items:center;gap:10px;text-align:left;}
#homeDetail .spec-links {flex-wrap:wrap;}
.spec-copy,.spec-alternate {display:none;}
#specSave {margin:auto;padding:20px;border:1px solid var(--border);border-radius:14px;background:var(--card);color:var(--text);width:min(380px,92vw);}
#specSave::backdrop {background:rgba(0,0,0,.48);}
#specSave h3 {font-size:17px;line-height:28px;margin:0;}
#specStatus {margin:14px 0;line-height:1.55;color:var(--text-sub);font-size:14px;overflow-wrap:anywhere;}
#specActions {display:grid;gap:8px;}
#specActions button,#specActions a {display:flex;align-items:center;justify-content:center;min-height:44px;border:0;border-radius:8px;background:var(--seg-bg);color:var(--text);font:inherit;font-weight:600;text-decoration:none;cursor:pointer;}
#specActions :first-child {background:var(--primary);color:white;}

@media(max-width:1024px), (any-pointer:coarse) {
  .spec-links {flex-wrap:wrap;gap:7px;max-width:100%;}
  .spec-links .dl-btn, .spec-copy {display:inline-flex;align-items:center;justify-content:center;min-height:44px;font-size:13px;padding:6px 10px;touch-action:manipulation;}
  #homeDetail .spec-links {display:grid;grid-template-columns:minmax(0,1fr) auto;margin-top:10px;}
  .spec-copy {margin:0;border-radius:8px;}
  .spec-alternate {display:block;grid-column:1/-1;border:1px solid var(--border);background:var(--seg-bg);border-radius:8px;color:var(--text);min-height:44px;cursor:pointer;font:inherit;font-size:13px;font-weight:600;padding:6px 10px;}
  td[data-label="규격서첨부"] .spec-links {justify-content:flex-end;}

  .home-item-foot button[data-detail] {min-height:44px;padding:0 6px;}
}
#view-koica tr[hidden] {display:none!important;}
.koica-scope {white-space:pre-wrap;line-height:1.65;text-align:left;overflow-wrap:anywhere;word-break:keep-all;}
@media(min-width:1025px) {
  .koica-scope {min-width:clamp(290px,24vw,420px);}
  #view-koica td[data-label="발주명"] {min-width:176px;word-break:keep-all;overflow-wrap:anywhere;}
  #view-koica td, #view-koica th {padding-left:7px;padding-right:7px;}
}
.koica-filters {display:flex;gap:4px;border-radius:6px;padding:4px;background:var(--seg-bg);}
.koica-filters button {background:transparent;border:0;color:var(--text-sub);padding:8px 12px;font:inherit;font-size:14px;line-height:1.4;font-weight:600;cursor:pointer;border-radius:5px;}
.koica-filters button[aria-pressed="true"] {background:var(--card);color:var(--primary);}
.koica-filters button:disabled {cursor:default;color:var(--muted);}
#koicaNote:empty {display:none;}
@media(max-width:1024px) {
  #view-koica td[data-label="입찰범위"] {display:block;padding:9px 2px;border-top:1px solid var(--border-light);margin-top:6px;}
  #view-koica td[data-label="입찰범위"]::before {display:block;margin-bottom:4px;}
  .koica-filters button {flex:1;}
  [data-plan].home-star {min-width:40px;min-height:40px;}
}
@media(max-width:480px) {
  #view-g2b .tab-btn {flex:1;font-size:12px;padding:9px 2px;}
  #view-g2b .tab-btn .cnt {margin-left:0;padding:1px 3px;}
}
#view-g2b .tab-btn.active .cnt {color:inherit;}
.nav-separator {border-top:1px solid var(--border-light);margin:9px 4px;}
#home-latest {border-top:3px solid var(--primary);}
#home-latest h3 {font-size:18px;}
#latestCount {color:var(--primary);font-size:15px;white-space:nowrap;}
.home-work .widget-head {gap:6px;flex-wrap:wrap;}
.home-work .home-koica {grid-column:1/-1;}
@media(min-width:1025px) {
  .home-work .home-koica {order:1;}
}
@media(max-width:1024px), (pointer:coarse) and (max-width:1366px) {
  #home-latest,#home-keywords {grid-column:1/-1;}
  .home-work .home-koica {order:0;}
}
.stage-next {display:inline-block;margin-left:6px;padding:3px 6px;border:0;border-radius:4px;cursor:pointer;font:inherit;font-size:11px;font-weight:700;color:#94600f;background:#fff0d8;}
.stage-next.stage-2 {color:#245d91;background:#e3eef9;}
.stage-highlight td {background:#fff2c5!important;color:#242424!important;}
#latestEligibleList [hidden] {display:none!important;}
.metric-note {line-height:1.45;}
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
// Leave cross-origin file handling to the browser. Touch browsers don't need a popup.
const touchSpecs = matchMedia('(max-width:1024px), (any-pointer:coarse)');
function setSpecTargets(root) {
  for (const link of root.querySelectorAll('.spec-links a')) {
    if (!touchSpecs.matches) { link.target = '_blank'; continue; }
    link.removeAttribute('target');
    const group = link.parentNode;
    if (group.querySelector('.spec-alternate') || !window.HTMLDialogElement ||
        !/^https:[/][/]www[.]g2b[.]go[.]kr[/]pn[/]/i.test(link.href)) continue;
    const alt = document.createElement('button');
    alt.type = 'button';
    alt.className = 'spec-alternate';
    alt.textContent = '다른 방식으로 저장';
    group.append(alt);
  }
}
setSpecTargets(document);
touchSpecs.addEventListener?.('change', () => setSpecTargets(document));
function appendSpecs(body, files) {
  const group = document.createElement('div');
  group.className = 'spec-links';
  files.forEach((url, i) => {
    if (!/^https?:[/][/]/i.test(url)) return;
    const link = document.createElement('a');
    link.className = 'dl-btn';
    link.href = url;
    link.rel = 'noopener';
    link.textContent = '규격서 '+(i+1)+' 다운로드';
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'copy-btn spec-copy';
    copy.textContent = '주소 복사';
    copy.setAttribute('aria-label', '규격서 '+(i+1)+' 주소 복사');
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(link.href);
        copy.textContent = '복사됨';
        setTimeout(() => copy.textContent = '주소 복사', 1500);
      } catch {
        window.prompt('규격서 주소를 복사하세요.', link.href);
      }
    };
    group.append(link, copy);
  });
  if (group.childElementCount) {
    body.append(group);
    setSpecTargets(body);
  }
}

function renderMarket(period) {
 const d=MARKET_DATA[String(period)]; if(!d)return;
 document.querySelectorAll('.market-periods button').forEach(b=>{const active=b.dataset.period===String(period);b.classList.toggle('active',active);b.setAttribute('aria-pressed',String(active));});
 const el=document.getElementById('marketCoverage');
 el.textContent=`${d.start} ~ ${d.end} · 수집 공고 기준 · ${d.covered}/${d.period}일 기록`+(d.covered<d.period?(d.covered?` (${d.first} ~ ${d.last} 중 기록 있는 날만, 미확보 제외)`:' (집계 기록 없음)'):'')+' · 당일 잠정 집계'+(d.backfilled?' · 소급 '+d.backfilled+'일 (현재 분류 기준 적용)':'')+(d.covered<d.period?' · 미확보 기간은 합계에 포함되지 않습니다.':'');
 const counts=document.querySelectorAll('#marketCounts b');counts.forEach((b,i)=>b.textContent=d.covered?d.counts[i].toLocaleString('ko-KR')+'건':'—');
 const cats=document.getElementById('marketCategories'), amounts=document.getElementById('marketBudgets');
 cats.replaceChildren();amounts.replaceChildren();
 function text(tag,val,cls){const e=document.createElement(tag);e.textContent=val;if(cls)e.className=cls;return e;}
 function row(parent,label,right,parts){const wrap=text('div','','bar-row'), head=text('div','','bar-label');head.append(text('span',label),text('span',right));const bar=text('div','','bar-track stacked');parts.forEach(([v,cls])=>{const s=text('div','',`bar-seg ${cls}`);s.style.width=v+'%';bar.append(s);});wrap.append(head,bar);parent.append(wrap);}
 if(!d.covered){cats.append(text('p','아직 집계 기록이 없습니다.','muted'));amounts.append(text('p','아직 집계 기록이 없습니다.','muted'));return;}
 const total=d.counts.reduce((a,b)=>a+b,0), maxCat=Math.max(1,...Object.values(d.categories).map(v=>v.reduce((a,b)=>a+b,0)));
 const catEntries=Object.entries(d.categories).sort((a,b)=>b[1].reduce((x,y)=>x+y,0)-a[1].reduce((x,y)=>x+y,0));
 if(total){
   const wrap=text('div','','design-donut-wrap'), svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
   svg.setAttribute('viewBox','0 0 120 120');svg.setAttribute('role','img');svg.setAttribute('aria-label','사업분야별 비중');
   const colors=['#365f9c','#7296c5','#a1b5d1','#647d9f','#91a6bd','#bac8d9','#7d93ae','#4f729e'];
   let offset=0;const ring=2*Math.PI*43,legend=text('div','','design-donut-legend');
   catEntries.forEach(([c,v],i)=>{
     const count=v.reduce((x,y)=>x+y,0),part=count/total,color=colors[i%colors.length];
     const seg=document.createElementNS(svg.namespaceURI,'circle');
     for(const [k,val] of Object.entries({cx:60,cy:60,r:43,fill:'none',stroke:color,'stroke-width':19,'stroke-dasharray':(part*ring)+' '+ring,'stroke-dashoffset':-offset,transform:'rotate(-90 60 60)'}))seg.setAttribute(k,String(val));
     const tip=document.createElementNS(svg.namespaceURI,'title');tip.textContent=c+' '+count+'건';seg.append(tip);svg.append(seg);offset+=part*ring;
     const line=text('div','','design-donut-line'),swatch=text('i','');swatch.style.backgroundColor=color;
     line.append(swatch,text('span',c),text('span',count.toLocaleString('ko-KR')+'건 · '+(part*100).toFixed(1)+'%'));legend.append(line);
   });
   for(const [y,val,sz] of [[55,'총 공고',10],[72,total.toLocaleString('ko-KR')+'건',16]]){
     const node=document.createElementNS(svg.namespaceURI,'text');node.setAttribute('x','60');node.setAttribute('y',String(y));node.setAttribute('text-anchor','middle');node.setAttribute('fill','currentColor');node.setAttribute('font-size',String(sz));node.textContent=val;svg.append(node);
   }
   wrap.append(svg,legend);cats.append(wrap);
 }
 const breakdown=text('details','','design-breakdown'),sum=text('summary','단계별 세부 집계');breakdown.append(sum);cats.append(breakdown);
 catEntries.forEach(([c,v])=>{const n=v.reduce((a,b)=>a+b,0);row(breakdown,c,`${n.toLocaleString()}건 (${total?(n/total*100).toFixed(1):0}%) · 발주 ${v[0]} / 사전 ${v[1]} / 본 ${v[2]}`,v.map((x,i)=>[x/maxCat*100,['lg-plan','lg-pre','lg-bid'][i]]));});
 if(!catEntries.length)cats.append(text('p','집계된 공고 없음','muted'));
 const bt=d.budgets.reduce((a,b)=>a+b,0);
 MARKET_BUCKETS.forEach((k,i)=>{const n=d.budgets[i],p=bt?n/bt*100:0;row(amounts,k,`${n.toLocaleString()}건 (${p.toFixed(1)}%)`,[[p,'lg-bid']]);});
}
function refreshStatus(){
 const s=REFRESH_DATA, now=Date.now(), dot=document.getElementById('refreshDot'), label=document.getElementById('refreshLabel');
 const last=Date.parse(s.last), klast=Date.parse(s.koica);
 const scheduled=s.schedule.map(Date.parse).filter(x=>x<=now-45*60000).pop();
 const gFailed=s.complete===false;
 const gLate=!!(scheduled&&(!Number.isFinite(last)||last<scheduled));
 const gWarn=gFailed||gLate;
 const stages=s.stages||{};
 const fullFailure=['plan','pre','bid'].every(k=>stages[k]==='failed');
 const gLabel=document.getElementById('g2bRefreshStatus');
 if(gLabel)gLabel.textContent=gFailed?(fullFailure?'전체 수집 실패':'수집 불완전')+' · 기존 자료 보호':gLate?'예약 대비 수집 지연 · 실행 기록 확인':!Number.isFinite(last)?'수집 기록 없음':'최근 수집 완료';
 const detail=(id,value)=>{const el=document.getElementById(id);if(el){el.textContent=value||'';el.hidden=!value;}};
 const attempt=Date.parse(s.attempt);
 detail('g2bAttemptDetails',Number.isFinite(attempt)?'최근 시도 '+fmt(attempt)+' · '+(s.source||'출처 미확인'):'최근 시도 기록 없음');
 const stageNames={plan:'발주계획',pre:'사전규격',bid:'본규격'}, stageLabels={complete:'완료',failed:'실패',preserved:'기존 유지',unknown:'미확인'};
 detail('g2bStageDetails',Object.keys(stageNames).map(k=>stageNames[k]+' '+(stageLabels[stages[k]]||'미확인')).join(' · '));
 detail('g2bDataDetails',Date.parse(s.data_updated)?'최근 공고 반영 '+fmt(s.data_updated):'');
 detail('g2bCompleteDetails',Number.isFinite(last)?'마지막 전체 정상 수집 '+fmt(last):'전체 정상 수집 기록 없음');
 detail('g2bApiReason',gFailed?s.reason||'수집 불완전 · 상세 실행 기록 확인':'');
 detail('g2bRetryAfter',Date.parse(s.retry_after)>now?'중복 호출 제한 해제 예정 '+fmt(s.retry_after):'');
 const runLink=document.getElementById('g2bRunLink');
 if(runLink){const valid=/^[0-9]{1,20}$/.test(s.run_id||'');runLink.hidden=!valid;if(valid){runLink.href='https://github.com/pumpit700/b2g-auto/actions/runs/'+s.run_id;runLink.textContent=(s.run_number?'#'+s.run_number+' ':'')+'실행 기록';}else{runLink.removeAttribute('href');runLink.textContent='';}}
 const kt=(s.koica_schedule||[]).map(Date.parse);
 const kDue=kt.filter(x=>x<=now-75*60000).pop(); // 10:22 KST, includes backup and grace.
 const kWarn=!!(kDue&&(!Number.isFinite(klast)||klast<kDue-7*60000-9*3600000));
 const kToday=kt.filter(x=>x-7*60000-9*3600000<=now).pop();
 const kDone=Number.isFinite(klast)&&kToday&&klast>=kToday-7*60000-9*3600000;
 const kWaiting=!!(kToday&&!kDone&&now>=kToday&&now<kToday+75*60000);
 const unknown=!Number.isFinite(last)||!Number.isFinite(klast);
 dot.className='refresh-dot'+(gWarn||kWarn?' warn':unknown?'':' ok');
 label.textContent=gFailed?(fullFailure?'나라장터 수집 실패':'나라장터 수집 불완전'):gLate?'나라장터 수집 지연':kWarn?'KOICA 수집 지연':kWaiting?'KOICA 수집 대기':unknown?'갱신 기록 확인':'최근 수집 완료';
 const compact=document.getElementById('refreshLabelCompact');
 if(compact)compact.textContent=gFailed?(fullFailure?'수집 실패':'수집 불완전'):gLate?'나라장터 지연':kWarn?'KOICA 지연':kWaiting?'KOICA 대기':unknown?'갱신 확인':'수집 완료';
 const summary=label.closest('summary');
 if(summary){const full=summary.querySelector('.refresh-times:not(.refresh-times-short)');summary.setAttribute('aria-label',label.textContent+' · '+(full?.textContent||'')+' · 상세 정보');}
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
const HOME_PAGE_SIZE=5;
function renderHomePage(box,requested=Number(box.dataset.homePage||0)){
 const list=box.querySelector('.home-page-list');
 if(!list)return;
 const all=[...list.children].filter(el=>el.classList.contains('home-item'));
 const eligible=all.filter(el=>!el.hasAttribute('data-latest-until')||Number(el.dataset.latestUntil)>Date.now());
 const pages=Math.max(1,Math.ceil(eligible.length/HOME_PAGE_SIZE));
 list.style.setProperty('--home-slots',String(Math.min(HOME_PAGE_SIZE,eligible.length)));
 const page=Math.max(0,Math.min(pages-1,requested||0));
 box.dataset.homePage=String(page);
 const visible=new Set(eligible.slice(page*HOME_PAGE_SIZE,(page+1)*HOME_PAGE_SIZE));
 all.forEach(el=>{el.hidden=!visible.has(el);el.classList.remove('home-visible-even');});
 [...visible].forEach((el,i)=>el.classList.toggle('home-visible-even',i%2===1));
 const nav=box.querySelector('.home-pagination');
 if(nav){
   nav.hidden=pages<=1;
   nav.querySelector('.home-page-number').textContent=(page+1)+' / '+pages;
   nav.querySelector('[data-home-page="-1"]').disabled=page===0;
   nav.querySelector('[data-home-page="1"]').disabled=page>=pages-1;
 }
}
document.addEventListener('click',event=>{
 const button=event.target.closest('[data-home-page]');
 if(!button||button.disabled)return;
 const box=button.closest('.home-widget');
 if(box)renderHomePage(box,Number(box.dataset.homePage||0)+Number(button.dataset.homePage));
});
function refreshNewBadges(){
 const now=Date.now();document.querySelectorAll('.new-badge[data-new-until]').forEach(b=>b.hidden=Number(b.dataset.newUntil)<=now);
 const cv=document.getElementById('changeMetricValue'),cn=document.getElementById('changeMetricNote');
 if(cv&&cn&&!cv.textContent.includes('—')){
   const changes=[...document.querySelectorAll('.notice-event')].filter(row=>{const badge=row.querySelector('.new-badge[data-new-until]');return badge&&Number(badge.dataset.newUntil)>now;});
   cv.innerHTML=changes.length+'<span>건</span>';
   cn.innerHTML=['정정','취소','재공고'].map(kind=>kind+' '+changes.filter(row=>row.dataset.kind===kind).length).join(' · ')+'<br>현재 NEW · 동일 기준';
 }
 const list=document.getElementById('latestEligibleList');
 if(!list)return;
 const items=[...list.querySelectorAll('[data-latest-until]')];
 const visible=items.filter(el=>Number(el.dataset.latestUntil)>now), plan=visible.filter(el=>el.dataset.latestStage==='발주계획').length, pre=visible.length-plan;
 renderHomePage(list.closest('.home-widget'));
 document.getElementById('latestCount').textContent=visible.length+'건';
 if(typeof homeListMode!=='undefined'&&homeListMode==='new'&&document.getElementById('view-g2b').classList.contains('active'))applyFilter(false);
 const v=document.getElementById('newMetricValue'),n=document.getElementById('newMetricNote');
 if(v)v.innerHTML=visible.length+'<span>건</span>';if(n)n.innerHTML=`현재 NEW · 발주 ${plan} · 사전 ${pre}<br>동일 사업 최신 단계만`;
 let empty=list.querySelector('.latest-expired');if(!empty&&items.length){empty=document.createElement('div');empty.className='muted home-empty latest-expired';empty.textContent='현재 NEW 대상 발주계획·사전규격이 없습니다.';list.append(empty);}if(empty)empty.hidden=visible.length!==0;

}
window.addEventListener('DOMContentLoaded',()=>{document.querySelectorAll('.home-work .home-widget').forEach(box=>renderHomePage(box));renderMarket(7);refreshStatus();refreshNewBadges();});
setInterval(()=>{refreshStatus();refreshNewBadges();},60000);
// Check the small publication marker instead of downloading the full dashboard each minute.
(()=>{
 if(!/^https?:$/.test(location.protocol))return;
 const keys=['attempt','last','koica'];
 const stamp=(data,key)=>Date.parse(data[key])||0;
 let checking=false, navigating=false, lastInput=0;
 document.addEventListener('input',()=>{lastInput=Date.now();});
 function busy(){
   return document.hidden || Date.now()-lastInput<15000 ||
     document.querySelector('#view-quote.active, #view-admin.active, dialog[open], .modal-bg.open, .manual-refresh-button:disabled, [aria-busy="true"]:not(#quoteFrameStatus)') ||
     document.activeElement?.matches('input, textarea, select, [contenteditable="true"]');
 }
 async function check(){
   if(checking||navigating||busy())return;
   checking=true;
   try{
     const response=await fetch('share/refresh.json?t='+Date.now(),{cache:'no-store',signal:AbortSignal.timeout(12000)});
     if(!response.ok)return;
     const next=await response.json();
     if(busy()||!keys.some(k=>stamp(next,k)>stamp(REFRESH_DATA,k)))return;
     const page=new URL(location.href);
     const version=keys.map(k=>stamp(next,k)).join('-');
     if(page.searchParams.get('updated')===version)return;
     page.searchParams.set('updated',version);
     navigating=true;
     location.replace(page.href);
   }catch(_){ /* Keep the current data and retry on the next check. */ }
   finally{checking=false;}
 }
 window.addEventListener('pageshow',check);
 window.addEventListener('online',check);
 document.addEventListener('visibilitychange',check);
 setInterval(check,60000);
})();
'''
