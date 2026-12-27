import datetime as dt
import unittest
from dashboard_support import KST, primary_scan_slots, scheduled_scan_due

class ScheduleTests(unittest.TestCase):
    def stamp(self, day, hour, minute):
        return dt.datetime(2026,12,day,hour,minute,tzinfo=KST)

    def test_slots(self):
        self.assertEqual(len(primary_scan_slots(dt.date(2026,12,28))),32)
        self.assertEqual([s.strftime('%H:%M') for s in primary_scan_slots(dt.date(2026,12,27))],['09:05','17:05'])
        self.assertEqual([s.strftime('%H:%M') for s in primary_scan_slots(dt.date(2026,12,25))],['09:13','09:43','17:13','17:43'])

    def test_weekend_retry(self):
        self.assertTrue(scheduled_scan_due(self.stamp(27,9,5),{}))
        self.assertTrue(scheduled_scan_due(self.stamp(27,9,17),{}))
        state={'last_complete':self.stamp(27,9,6).isoformat(),'complete':True}
        self.assertFalse(scheduled_scan_due(self.stamp(27,9,17),state))
        self.assertFalse(scheduled_scan_due(self.stamp(27,12,5),state))
        self.assertTrue(scheduled_scan_due(self.stamp(27,17,17),state))
        self.assertTrue(scheduled_scan_due(self.stamp(27,9,17),dict(state,complete=False)))

    def test_weekday_and_holiday(self):
        self.assertFalse(scheduled_scan_due(self.stamp(28,8,12),{}))
        self.assertTrue(scheduled_scan_due(self.stamp(28,8,25),{}))
        state={'last_complete':self.stamp(28,8,14).isoformat(),'complete':True}
        self.assertFalse(scheduled_scan_due(self.stamp(28,8,25),state))
        self.assertTrue(scheduled_scan_due(self.stamp(28,8,43),state))
        self.assertFalse(scheduled_scan_due(self.stamp(25,11,25),{}))
        self.assertTrue(scheduled_scan_due(self.stamp(25,17,25),{}))
        self.assertFalse(scheduled_scan_due(self.stamp(28,23,59),{'last_complete':self.stamp(28,23,44).isoformat(),'complete':True}))
