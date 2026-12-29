"""Conservative KOICA-to-G2B stage matching. Reuses existing collection, never guesses a URL."""
import hashlib
import json
import re
import unicodedata
from urllib.parse import urlsplit, parse_qs

STAGES = ('발주계획', '사전규격', '본규격')
FIELDS = (('발주계획번호','사업명','수요기관','진행일자','예산금액'), ('사전규격등록번호','품명/사업명','발주기관','규격공개일시','배정예산액'), ('공고번호','공고명','발주/수요기관','공고일시','추정가격'))
STOP = set('사업 구축 구매 물품 용역 공사 조달 공급 설치 기자재 계약 위한 대한 통한 지원 강화 개선 입찰 공고 발주 한국국제협력단 KOICA 코이카'.upper().split())


def val(value):
    s = ' '.join(str(value if value is not None else '').split())
    return '' if s.lower() in ('nan','none','<na>','nat') else s


def plan_id(row):
    plan = ['2027', val(row.get('수원국')), val(row.get('입찰구분')), val(row.get('발주명')) or val(row.get('사업명'))]
    return 'K:'+hashlib.sha256(json.dumps([*plan,val(row.get('입찰범위'))], ensure_ascii=False).encode()).hexdigest() if plan[-1] else ''


def compact(s):
    s = unicodedata.normalize('NFKC', val(s)).upper()
    s = re.sub(r'^(?:\s*[\[(](?:긴급|재공고|정정공고|변경공고|정정)[\])])+', '', s)
    return re.sub(r'[^\w]', '', s)


def tokens(s):
    return {x for x in re.findall(r'[A-Z0-9가-힣]+', unicodedata.normalize('NFKC', val(s)).upper()) if len(x)>1 and x not in STOP and not x.isdigit()}


def contract(s):
    return set(re.findall(r'(?<![A-Z0-9])(?:PMC|PC\s*\d+|PC)(?![A-Z0-9])', unicodedata.normalize('NFKC', val(s)).upper().replace('PC ', 'PC')))


def is_koica(org):
    return any(k in compact(org) for k in ('한국국제협력단','KOICA','코이카'))


def direct_url(url, number=''):
    try:
        p = urlsplit(val(url))
        if p.scheme != 'https' or p.netloc not in ('www.g2b.go.kr','g2b.go.kr') or not p.path.startswith('/link/'):
            return ''
        if number:
            no, sep, rev = number.rpartition('-')
            if not sep: no, rev = number, ''
            q = parse_qs(p.query)
            if q.get('bidPbancNo') != [no] or rev and q.get('bidPbancOrd') != [rev]:
                return ''
        return p.geturl()
    except (ValueError, TypeError):
        return ''


def candidate(stage, number, title, org, category='', stamp='', budget='', url='', files=()):
    number,title,org,category,stamp,budget = map(val,(number,title,org,category,stamp,budget))
    if not number or not title or not is_koica(org) or not re.fullmatch(r'[A-Za-z0-9-]{1,120}',number): return None
    return dict(stage=stage,number=number,title=title,org=org,category=category,stamp=stamp,budget=budget,url=direct_url(url,number) if stage==2 else '',files=[val(u) for u in files if val(u).startswith('https://')][:3])


def raw_candidates(plans, prespecs, bids):
    out=[]
    for stage, records in enumerate((plans,prespecs,bids)):
        for r in records:
            ordering=' / '.join(dict.fromkeys(filter(None,(val(r.get('orderInsttNm')),val(r.get('dminsttNm'))))))
            if stage==0:
                item=candidate(stage,r.get('orderPlanNo') or r.get('orderPlanUntyNo'),r.get('bizNm') or r.get('prdctClsfcNoNm'),ordering,r.get('업무구분'),r.get('nticeDt') or r.get('rgstDt'),r.get('sumOrderAmt') or r.get('asignBdgtAmt'))
            elif stage==1:
                item=candidate(stage,r.get('bfSpecRgstNo'),r.get('bizNm') or r.get('prdctClsfcNoNm'),ordering,r.get('업무구분'),r.get('rgstDt'),r.get('asignBdgtAmt'),files=[r.get('specDocFileUrl'+str(i)) for i in (1,2,3)])
            else:
                no,rev=val(r.get('bidNtceNo')),val(r.get('bidNtceOrd'))
                org=' / '.join(dict.fromkeys(filter(None,(val(r.get('ntceInsttNm')),val(r.get('dminsttNm'))))))
                item=candidate(stage,no+'-'+rev if no and rev else no,r.get('bidNtceNm'),org,r.get('업무구분'),r.get('bidNtceDt'),r.get('presmptPrce') or r.get('asignBdgtAmt'),r.get('bidNtceUrl'),[r.get('ntceSpecDocUrl'+str(i)) for i in (1,2,3)])
            if item: out.append(item)
    return out


def sheet_candidates(tabs):
    out=[]
    for i,fields in enumerate(FIELDS):
        frame=tabs.get(str(i+1)+'. '+STAGES[i])
        if frame is None: continue
        for r in frame.fillna('').to_dict('records'):
            item=candidate(i,*[r.get(k) for k in fields[:3]],r.get('업무구분'),r.get(fields[3]),r.get(fields[4]),r.get('공고링크'),[r.get('규격서링크'+str(n)) for n in (1,2,3)])
            if item: out.append(item)
    return out


def score(plan,c):
    title=val(plan.get('발주명')) or val(plan.get('사업명')); a,b=compact(title),compact(c['title'])
    if not a or not b: return 0
    ptype=val(plan.get('입찰구분'))
    if ptype in ('물품','용역','공사','외자') and c['category'] and ptype!=c['category']: return 0
    country=compact(plan.get('수원국'))
    if country and country not in ('국내','해당없음','다국가','미정') and country not in b: return 0
    if contract(title)!=contract(c['title']): return 0
    if a==b:return 1.0
    aa,bb=tokens(title),tokens(c['title']); common=len(aa&bb)
    if common<3:return 0
    precision=common/max(len(aa),len(bb)); recall=common/min(len(aa),len(bb))
    if precision>=.8 and recall>=.9 and min(len(a),len(b))>=15:return .8+.15*precision
    return 0


def merge_matches(plans,candidates,previous=None):
    plans=[(plan_id(p),p) for p in plans if plan_id(p)]; previous=previous or {}
    by_id={k:p for k,p in plans}; unique={}
    for c in candidates:
        key=(c['stage'],c['number']); old=unique.get(key)
        if old is None or (bool(c['url']),c['stamp'])>(bool(old['url']),old['stamp']):unique[key]=c
    # Include old confirmed records so a daily scrape does not lose an expired plan.
    for k,c in previous.items():
        if k in by_id and isinstance(c,dict) and c.get('stage') in range(3) and score(by_id[k],c):unique.setdefault((c['stage'],c['number']),c)
    ranked={}
    for c in unique.values():
        hits=sorted(((score(p,c),k) for k,p in plans),reverse=True)
        if not hits or hits[0][0]==0 or len(hits)>1 and hits[0][0]-hits[1][0]<.08:continue
        confidence,k=hits[0];ranked.setdefault(k,[]).append((c['stage'],confidence,c['stamp'],c))
    result={}
    for k,hits in ranked.items():
        hits.sort(key=lambda h:h[:3],reverse=True); best=hits[0]
        # Different contracts at the same stage with essentially equal confidence are ambiguous.
        rivals=[h for h in hits[1:] if h[0]==best[0] and best[1]-h[1]<.08]
        def base(c):return c['number'].rsplit('-',1)[0] if c['stage']==2 else c['number']
        if any(base(h[3])!=base(best[3]) for h in rivals):continue
        result[k]=best[3]
    return result
