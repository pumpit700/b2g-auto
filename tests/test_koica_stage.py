from koica_stage import *
import unittest
class TestStage(unittest.TestCase):
 def setUp(self):
  self.p={'수원국':'필리핀','입찰구분':'물품','발주명':'필리핀 경찰청 범죄수사정보 통합관리 시스템 구축 기자재 공급','입찰범위':'장비'}
  self.c=lambda stage,num,title=None,**kw:candidate(stage,num,title or self.p['발주명'],'한국국제협력단','물품',**kw)
 def test_priority(self):
  a=self.c(0,'R26DD1');b=self.c(1,'R26BD1');c=self.c(2,'R26BK1-000',url='https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=R26BK1&bidPbancOrd=000')
  for arr,stage in [([a],0),([a,b],1),([a,b,c],2)]:self.assertEqual(merge_matches([self.p],arr)[plan_id(self.p)]['stage'],stage)
 def test_cache(self):
  a=self.c(0,'R26DD1');b=self.c(1,'R26BD1');state=merge_matches([self.p],[a,b]);self.assertEqual(merge_matches([self.p],[],state),state)
 def test_ambiguous(self):
  p={**self.p,'입찰범위':'다른 계약'};self.assertEqual(merge_matches([self.p,p],[self.c(0,'R26DD1')]),{})
  self.assertEqual(merge_matches([self.p],[self.c(0,'R26DD1'),self.c(0,'R26DD2')]),{})
 def test_contract_type(self):
  p={**self.p,'발주명':self.p['발주명']+' PC1'};c=self.c(2,'R26BK1-000',self.p['발주명']+' PC2');self.assertEqual(merge_matches([p],[c]),{})
 def test_url(self):
  self.assertEqual(direct_url('https://bad.example/link/?bidPbancNo=R26BK1','R26BK1-000'),'')
  self.assertEqual(direct_url('https://www.g2b.go.kr/link/PNPE027_01/single/?bidPbancNo=OTHER&bidPbancOrd=000','R26BK1-000'),'')
 def test_wrong_agency(self):
  self.assertIsNone(candidate(0,'R26DD1',self.p['발주명'],'다른기관'))
 def test_id_matches_existing(self):
  p={'수원국':'스리랑카','입찰구분':'용역','발주명':' a\n  b ','입찰범위':'  x   y'}
  identity=json.dumps(['2027','스리랑카','용역','a b','x y'],ensure_ascii=False)
  self.assertEqual(plan_id(p),'K:'+hashlib.sha256(identity.encode()).hexdigest())
if __name__=='__main__':unittest.main()
