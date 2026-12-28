import unittest
from ict_monitoring import *

class Rules(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(len(DEFAULT_PRODUCTS),26);self.assertEqual(len(TITLE_RULES),6)
    def test_aliases(self):
        for title in TITLE_RULES:self.assertTrue(supplementary({},title,[],DEFAULT_PRODUCTS))
    def test_maintenance(self):
        for title in ['서버 유지보수','서버 유지 관리','정보시스템 통합유지 사업','Server maintenance']:
            self.assertFalse(include({'dtilPrdctClsfcNo':'4321150102'},title,'',[],DEFAULT_PRODUCTS,lambda *_:True))
        self.assertIsNone(supplementary({'dtilPrdctClsfcNo':'8111189901'},'기타 용역',[],DEFAULT_PRODUCTS))
    def test_exclusion(self):
        self.assertFalse(include({'dtilPrdctClsfcNo':'4321150102'},'서버 감리','',['감리'],DEFAULT_PRODUCTS,lambda *_:False))
    def test_legacy(self):
        self.assertTrue(include({},'기존 공고','',[],{},lambda *_:True))
    def test_exact_code(self):
        for invalid in ['43211501','94321150102','43211501020']:
            self.assertIsNone(supplementary({'dtilPrdctClsfcNo':invalid},'기타',[],DEFAULT_PRODUCTS))
        self.assertTrue(supplementary({'dtilPrdctClsfcNo':'4321150102'},'기타',[],DEFAULT_PRODUCTS))
        self.assertIsNone(supplementary({'budget':'4321150102'},'기타',[],DEFAULT_PRODUCTS))
        self.assertIsNone(supplementary({'dtilPrdctClsfcNo':'4321150102'},'기타',[],{}))
    def test_join_revision(self):
        a=[{'업무구분':'물품','bidNtceNo':'N1','bidNtceOrd':'0'},{'업무구분':'물품','bidNtceNo':'N1','bidNtceOrd':'1'},{'업무구분':'용역','bidNtceNo':'N1','bidNtceOrd':'0'}]
        enrich(a,[{'업무구분':'물품','bidNtceNo':'N1','bidNtceOrd':'000','dtilPrdctClsfcNo':'4321150102'}],'bid')
        self.assertEqual(codes_from(a[0]),{'4321150102'});self.assertFalse(codes_from(a[1]));self.assertFalse(codes_from(a[2]))
    def test_bulk_requests(self):
        pre=[{'업무구분':'물품','bfSpecRgstNo':'P1'}]
        bid=[{'업무구분':'물품','bidNtceNo':'B1','bidNtceOrd':'001'}]
        complete={};calls=[]
        def fetch(base,path,cat,**kwargs):
            calls.append(path);complete[path,cat]=True
            if path=='getThngDetailMetaInfoThng':
                return [{'업무구분':cat,'bfSpecRgstNo':'P1','dtilPrdctClsfcNo':'4321150102'}]
            if path=='getBidPblancListInfoThngPurchsObjPrdct02':
                return [{'업무구분':cat,'bidNtceNo':'B1','bidNtceOrd':'1','dtilPrdctClsfcNo':'4320180201'}]
            return []
        self.assertTrue(collect_extra(pre,bid,DEFAULT_PRODUCTS,fetch,complete,'pre','bid','202612230000','202612282359'))
        self.assertEqual(len(calls),5)
        self.assertEqual(codes_from(pre[0]),{'4321150102'})
        self.assertEqual(codes_from(bid[0]),{'4320180201'})
    def test_partial(self):
        complete={}
        def fetch(base,path,cat,**kwargs):
            complete[path,cat]=path!='getThngDetailMetaInfoThng'
            return []
        self.assertFalse(collect_extra([],[],DEFAULT_PRODUCTS,fetch,complete,'pre','bid','202612230000','202612282359'))
    def test_empty(self):
        self.assertTrue(collect_extra([],[],{},lambda *_:self.fail('network call'),{},'','','',''))
    def test_classification(self):
        old={'사업분야':'기존','세부분류':'기존','핵심키워드':'#기존'}
        self.assertEqual(classify_extra({'dtilPrdctClsfcNo':'4321150102'},'기타','',[],DEFAULT_PRODUCTS,old,True),old)
        self.assertEqual(classify_extra({'dtilPrdctClsfcNo':'4321150102'},'기타','',[],DEFAULT_PRODUCTS,old,False)['사업분야'],'ICT·인프라')
