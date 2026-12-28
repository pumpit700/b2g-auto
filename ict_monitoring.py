"""Supplementary ICT matching; no network I/O on import."""
import re
import unicodedata
from collections import defaultdict

SHEET = '모니터링 품목코드'
HEAD = ['세부품명번호', '세부품명']
DEFAULT_PRODUCTS = dict([
    ("4321150102","컴퓨터서버"),
    ("4321159201","AI서버"),
    ("4320180201","디스크어레이"),
    ("4322261201","네트워크스위치"),
    ("4322250101","방화벽장치"),
    ("4322260901","라우터"),
    ("4322264001","무선랜액세스포인트"),
    ("4322261501","컴퓨터망전환장치"),
    ("4322330801","네트워크시스템장비용랙"),
    ("3912101101","무정전전원장치"),
    ("4322189601","광송수신모듈"),
    ("3912100402","전원공급장치"),
    ("4320180301","하드디스크드라이브"),
    ("4320140201","기억유닛"),
    ("4323300101","시스템관리소프트웨어"),
    ("4323349901","유틸리티소프트웨어"),
    ("4323320501","보안소프트웨어"),
    ("4323300401","운영체제"),
    ("8111179901","정보인프라구축서비스"),
    ("8111189901","정보시스템유지관리서비스"),
    ("8111159901","정보시스템개발서비스"),
    ("8111229901","소프트웨어유지및지원서비스"),
    ("8111181101","운영위탁서비스"),
    ("8111219901","인터넷지원개발서비스"),
    ("8111200202","빅데이터분석서비스"),
    ("8111159801","패키지소프트웨어개발및도입서비스"),
])
TITLE_RULES = {
    '노후 전산자원 교체': '서버', '연구환경 성능 개선': '서버',
    '전산실 저장용량 증설': '서버', '학내 통신환경 개선': '네트워크',
    '재해복구 환경 고도화': '통합시스템', '업무환경 개선 사업': '통합시스템',
}
MAINTENANCE_ONLY = {'8111189901','8111229901'}
CODE_FIELDS = {'dtilprdctclsfcno','dtlsprnmno','dtilprdctclsfcno1',
               'prdctclsfcno','purchsobjprdctclsfcno','dtilprdctclsfcno2'}


def compact(text):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(text or ''))).casefold()


def maintenance(title):
    t=compact(title)
    return any(x in t for x in ('유지보수','유지관리','통합유지','maintenance'))


def blocked(title, exclusions):
    t=compact(title)
    return maintenance(title) or any(compact(x) in t for x in exclusions if compact(x))


def load_products(book, not_found):
    try:
        sheet=book.worksheet(SHEET)
    except not_found:
        return dict(DEFAULT_PRODUCTS)
    rows=sheet.get_all_values()
    if not rows or rows[0][:2] != HEAD:
        raise ValueError('모니터링 품목코드 헤더 확인 필요')
    result={}
    for row in rows[1:]:
        if not row or not str(row[0]).strip(): continue
        code=str(row[0]).strip(); name=str(row[1]).strip() if len(row)>1 else ''
        if not re.fullmatch(r'[0-9]{10}',code) or not name or code in result:
            raise ValueError('모니터링 품목코드 중복 또는 형식 오류')
        result[code]=name
    return result


def codes_from(row):
    found=set()
    def visit(obj):
        if isinstance(obj, dict):
            for key,value in obj.items():
                if key.casefold() in CODE_FIELDS or key == '_ict_codes':
                    for v in value if isinstance(value,(list,tuple,set)) else [value]:
                        found.update(re.findall(r'(?<![0-9])[0-9]{10}(?![0-9])',str(v or '')))
                elif isinstance(value,(dict,list,tuple)): visit(value)
        elif isinstance(obj,(list,tuple)):
            for value in obj: visit(value)
    visit(row)
    return found


def notice_key(row, stage):
    category=str(row.get('업무구분') or '')
    if stage=='pre':
        no=str(row.get('bfSpecRgstNo') or '').strip(); return (category,no) if no else None
    no=str(row.get('bidNtceNo') or '').strip(); ord_=str(row.get('bidNtceOrd') or '').strip()
    return (category,no,ord_.zfill(3)) if no and ord_.isdigit() else None


def enrich(raw, details, stage):
    index=defaultdict(set)
    for detail in details:
        key=notice_key(detail,stage)
        if key: index[key].update(codes_from(detail))
    for row in raw:
        key=notice_key(row,stage)
        if key in index: row['_ict_codes']=sorted(codes_from(row)|index[key])


def collect_extra(raw_prespec, raw_bids, products, fetch, complete, prespec_base,
                  bid_base, start_dt, end_dt):
    """Bulk detail joins. Five requests before pagination, no per-code fanout."""
    active=set(products)-MAINTENANCE_ONLY
    if not active: return True
    ok=True
    for suffix,category in [('Thng','물품'),('Servc','용역')]:
        path='getThngDetailMetaInfo'+suffix
        details=fetch(prespec_base,path,category,extra_params={
            'inqryBgnDt':start_dt,'inqryEndDt':end_dt},max_pages=10)
        if details and not any(codes_from(row) for row in details):
            print('ICT pre-spec response has no usable 10-digit item fields:', path)
            ok=False
        ok=bool(complete.get((path,category),False)) and ok
        enrich(raw_prespec,details,'pre')
    for suffix,category in [('Thng','물품'),('Servc','용역'),('Frgcpt','외자')]:
        path='getBidPblancListInfo'+suffix+'PurchsObjPrdct02'
        details=fetch(bid_base,path,category,max_pages=15)
        if details and not any(codes_from(row) for row in details):
            print('ICT bid response has no usable 10-digit item fields:', path)
            ok=False
        ok=bool(complete.get((path,category),False)) and ok
        enrich(raw_bids,details,'bid')
    return ok


def supplementary(row,title,exclusions,products):
    if blocked(title,exclusions): return None
    matched=sorted((codes_from(row)&set(products))-MAINTENANCE_ONLY)
    aliases=[name for name in TITLE_RULES if compact(name) in compact(title)]
    if not matched and not aliases: return None
    if matched:
        server={'4321150102','4321159201','4320180201','4320180301','4320140201'}
        network={'4322261201','4322250101','4322260901','4322264001','4322189601','4322261501'}
        sub='서버' if server.intersection(matched) else ('네트워크' if network.intersection(matched) else '통합시스템')
        tags=' '.join('#'+products[c].replace(' ','') for c in matched)
    else:
        sub=TITLE_RULES[aliases[0]]; tags='#ICT #연관사업'
    return {'사업분야':'ICT·인프라','세부분류':sub,'핵심키워드':tags}


def include(row,title,org,exclusions,products,legacy_match,search_title=None):
    if maintenance(title): return False
    text=search_title if search_title is not None else title
    # Preserve all legacy matches and exclusion semantics; only the new route
    # needs a normalized exclusion check before being admitted.
    if legacy_match(text,org,exclusions,row.get('업무구분','')):
        return True
    if blocked(text,exclusions) or blocked(title,exclusions): return False
    return bool(supplementary(row,title,exclusions,products))


def classify_extra(row,title,org,exclusions,products,legacy_info,legacy_matched,search_title=None):
    if blocked(title,exclusions) or (search_title is not None and blocked(search_title,exclusions)):
        return legacy_info
    if any(compact(x) in compact(org) for x in exclusions if compact(x)):
        return legacy_info
    if not legacy_matched or legacy_info.get('사업분야') in ('제외','확인필요'):
        return supplementary(row,title,exclusions,products) or legacy_info
    return legacy_info
