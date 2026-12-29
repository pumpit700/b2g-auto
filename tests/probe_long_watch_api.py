import os, json
from urllib.parse import urlencode, unquote
from urllib.request import urlopen
from urllib.error import HTTPError
from xml.etree import ElementTree
key = unquote(os.environ.get("DATA_GO_KR_KEY", ""))
if not key:
    raise SystemExit("Existing API credential unavailable to this test branch.")
base = "https://apis.data.go.kr/1230000/ao/CntrctProcssIntgOpenService/getCntrctProcssIntgOpen"
cases = [
    ("Thng", "R26DD20986836"),
    ("Thng", "R26DD20986835"),
    ("Cnstwk", "R26DD20986347"),
]
for category, number in cases:
    params = dict(serviceKey=key, pageNo=1, numOfRows=10, inqryDiv=3, orderPlanNo=number, type="json")
    try:
        with urlopen(base + category + "?" + urlencode(params), timeout=25) as response:
            payload = response.read()
        try:
            data = json.loads(payload)
        except ValueError:
            try:
                root = ElementTree.fromstring(payload)
                code = root.findtext(".//returnReasonCode") or root.findtext(".//resultCode") or "unknown"
                print(number, "XML response code", code)
            except Exception:
                print(number, "Unrecognized response format")
            continue
        result = data.get("response", {})
        head = result.get("header") or {}
        body = result.get("body") or {}
        items = body.get("items") or []
        if isinstance(items, dict):
            items = items.get("item") or []
        if isinstance(items, dict):
            items = [items]
        print(number, "resultCode", head.get("resultCode"), "total", body.get("totalCount"), "records", len(items))
        for item in items:
            if isinstance(item, dict):
                fields = ("orderPlanNo", "orderPlanUntyNo", "orderBizNm", "orderYm", "bfSpecRgstNo", "bidNtceNo", "bidNtceOrd", "bidNtceDt")
                print(json.dumps({k: item.get(k) for k in fields}, ensure_ascii=False))
    except HTTPError as error:
        print(number, "HTTP status", error.code)
    except Exception as error:
        print(number, "request failed", type(error).__name__)
