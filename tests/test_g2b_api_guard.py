import datetime as dt
import unittest
from g2b_api_guard import ApiGuard, collect_pages, collect_award_windows, decode_page, ResponseError, preserve_partial_rows

class Response:
    def __init__(self, data=None, status=200, content=b''):
        self.data, self.status_code, self.content = data, status, content
    def json(self):
        if self.data is None: raise ValueError('private-secret')
        return self.data

def good(items, total):
    return Response({'response': {'header': {'resultCode':'00'}, 'body': {'items':items, 'totalCount':total}}})

class Session:
    def __init__(self, *responses): self.responses=list(responses); self.n=0
    def get(self, *args, **kwargs): self.n+=1; return self.responses.pop(0)

def fetch(s,g,service='svc',op='op',pages=3,logs=None):
    return collect_pages(s,service,op,'물품',{'numOfRows':'2','serviceKey':'PRIVATE-SECRET'},pages,g,sleep=lambda _:None,log=(logs.append if logs is not None else lambda _:None))

class Tests(unittest.TestCase):
    def test_xml_quota(self):
        logs=[]; g=ApiGuard(); s=Session(Response(content=b'<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>22</returnReasonCode><returnAuthMsg>PRIVATE-SECRET</returnAuthMsg></cmmMsgHeader></OpenAPI_ServiceResponse>'))
        self.assertEqual(fetch(s,g,logs=logs),([],False,'daily_quota'))
        self.assertEqual(fetch(s,g,op='another'),([],False,'blocked'))
        self.assertEqual(s.n,1); self.assertNotIn('PRIVATE-SECRET',''.join(logs)); self.assertIn('API=22',''.join(logs))
        self.assertTrue(fetch(Session(good([],0)),g,service='other')[1])
    def test_http_limit(self):
        g=ApiGuard(); s=Session(Response(status=429,content=b'<html>secret</html>'))
        self.assertEqual(fetch(s,g)[2],'http_rate_limit'); self.assertEqual(s.n,1)
    def test_transient_recovery(self):
        g=ApiGuard(); s=Session(Response(status=502),good([{'id':1},{'id':2}],3),good([{'id':3}],3))
        rows,ok,why=fetch(s,g); self.assertTrue(ok); self.assertEqual(len(rows),3); self.assertEqual(s.n,3)
    def test_outage_circuit(self):
        g=ApiGuard(); s=Session(*[Response(content=b'not json') for _ in range(3)])
        self.assertFalse(fetch(s,g)[1]); self.assertEqual(fetch(s,g)[2],'blocked'); self.assertEqual(s.n,3)
        self.assertTrue(fetch(Session(good([],0)),g,op='other')[1])
    def test_widespread_outage(self):
        g=ApiGuard(); s=Session(*[Response(content=b'not json') for _ in range(4)])
        self.assertFalse(fetch(s,g)[1]); self.assertFalse(fetch(s,g,op='another')[1]); self.assertEqual(fetch(s,g,op='third')[2],'blocked'); self.assertEqual(s.n,4)
    def test_auth_code(self):
        r=Response({'response':{'header':{'resultCode':'30'}}})
        self.assertEqual(fetch(Session(r),ApiGuard())[2],'key_unregistered')
    def test_page_limit_and_short(self):
        self.assertEqual(fetch(Session(good([{},{}],5)),ApiGuard(),pages=1)[1:],(False,'page_limit'))
        self.assertEqual(fetch(Session(good([{}],5)),ApiGuard())[1:],(False,'short_page'))
    def test_no_data(self):
        self.assertTrue(fetch(Session(good([],0)),ApiGuard())[1]); self.assertTrue(fetch(Session(Response({'response':{'header':{'resultCode':'03'}}})),ApiGuard())[1])
    def test_invalid_body(self):
        g=ApiGuard(); r=Response({'response':{'header':{'resultCode':'00'},'body':{'totalCount':1,'items':[]}}}); s=Session(r,r,r)
        self.assertFalse(fetch(s,g)[1]); self.assertEqual(s.n,3)
    def test_awards_batch(self):
        d=dt.date(2026,12,29); calls=[]
        def f(a,b): calls.append((a,b)); return [1],True,''
        self.assertEqual(collect_award_windows(f,d,d-dt.timedelta(days=365),False),([1],True)); self.assertEqual(calls,[(d-dt.timedelta(days=6),d)])
    def test_award_split_only_pagination(self):
        d=dt.date(2026,12,29); calls=[]
        def f(a,b):
            calls.append((a,b)); return ([0],False,'page_limit') if (b-a).days>3 else ([1],True,'')
        self.assertEqual(collect_award_windows(f,d,d,False),([1,1],True)); self.assertEqual(len(calls),3)
        calls.clear()
        def fail(a,b): calls.append((a,b)); return [],False,'daily_quota'
        self.assertEqual(collect_award_windows(fail,d,d,False),([],False)); self.assertEqual(len(calls),1)
    def test_full_abort(self):
        d=dt.date(2026,12,29); calls=[]
        def f(a,b): calls.append((a,b)); return [],False,'daily_quota'
        self.assertEqual(collect_award_windows(f,d,d-dt.timedelta(days=365),True,lambda:bool(calls)),([],False)); self.assertEqual(len(calls),1)

    def test_partial_preserves_old_and_adds_new(self):
        old=[{'id':'a','link':'old','price':1},{'id':'b','price':2}]
        new=[{'id':'a','link':'','price':3},{'id':'c','price':4}]
        result=preserve_partial_rows(old,new,lambda r:r['id'])
        self.assertEqual(result,[{'id':'a','link':'old','price':3},{'id':'b','price':2},{'id':'c','price':4}])
        self.assertEqual(old[0]['price'],1)
    def test_partial_tracking_no_stage_regression(self):
        old=[{'title':'a','stage':3}]; new=[{'title':'a','stage':1},{'title':'b','stage':2}]
        self.assertEqual(preserve_partial_rows(old,new,lambda r:r['title'],lambda r:r['stage']),[{'title':'a','stage':3},{'title':'b','stage':2}])

if __name__=='__main__': unittest.main()
