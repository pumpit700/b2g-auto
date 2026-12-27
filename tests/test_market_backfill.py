import datetime as dt
import unittest
from unittest.mock import patch
import market_backfill as m
import scan_g2b_sheet as d

class BackfillTests(unittest.TestCase):
    def test_windows_preserve_recent_and_skip_complete(self):
        day=dt.date(2026,12,27)
        existing={(day-dt.timedelta(days=i)).isoformat():{} for i in range(12)}
        ranges=list(m.windows(existing,day,30))
        self.assertEqual(ranges[0],(dt.date(2026,12,10),dt.date(2026,12,15)))
        self.assertEqual(ranges[-1][0],dt.date(2026,11,28))
    def test_complete_window_aggregates_no_raw_details(self):
        class Client:
            def fetch(self,stage,service,op,start,end):
                if stage!=2:return []
                return [{"bidNtceNm":"ICT 서버 구축","ntceInsttNm":"기관","bidNtceNo":"B1","bidNtceOrd":"00","bidNtceDt":end.isoformat(),"presmptPrce":"100000000"}]
        start=dt.date(2026,11,1)
        end=start+dt.timedelta(days=5)
        with patch.object(d,"ai_cache",{}):
            got=m.collect_window(Client(),start,end,[],lambda _:None)
        self.assertEqual(len(got),6)
        self.assertEqual(got[end.isoformat()]["counts"],[0,0,1])
        self.assertEqual(got[end.isoformat()]["budgets"],[0,1,0,0,0])
        self.assertNotIn("B1",str(got))
    def test_invalid_range_not_counted_as_zero(self):
        class Client:
            def fetch(self,*args):
                return [{"orderPlanNo":"1","nticeDt":"2020-01-01"}]
        with self.assertRaises(m.CollectionStop):
            m.collect_window(Client(),dt.date(2026,11,1),dt.date(2026,11,6),[],lambda _:None)
