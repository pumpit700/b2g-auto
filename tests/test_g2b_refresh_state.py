import datetime as dt
import unittest
from g2b_refresh_state import scan_skip_reason, outage_retry_after, public_refresh_details, run_metadata, run_failure, transport_failure

KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime(2026, 12, 29, 20, 44, 17, tzinfo=KST)


def failure():
    return {'complete': False, 'last_attempt': NOW.isoformat(),
            'last_complete': '2026-12-29T18:45:09+09:00',
            'api_health': {'primary_complete': {'plan': False, 'pre': False, 'bid': False},
                           'errors': {'non_json_response:http=200:code=-': 16}},
            'trigger': 'scheduled', 'run_id': '1000', 'run_number': '213'}


class RefreshStateTests(unittest.TestCase):
    def test_outage_cooldown(self):
        state = failure()
        self.assertEqual(outage_retry_after(state), NOW + dt.timedelta(minutes=15))
        self.assertTrue(scan_skip_reason(NOW + dt.timedelta(minutes=10), state, 'recovery', True))
        self.assertTrue(scan_skip_reason(NOW + dt.timedelta(minutes=7), state, 'unclassified', True))
        self.assertFalse(scan_skip_reason(NOW + dt.timedelta(minutes=15), state, 'scheduled', True))
        self.assertFalse(scan_skip_reason(NOW + dt.timedelta(minutes=29), state, 'scheduled', True))
        self.assertFalse(scan_skip_reason(NOW - dt.timedelta(seconds=1), state, 'manual', True))

    def test_delayed_morning_connection_failure_does_not_block_next_slot(self):
        state = failure()
        state['last_attempt'] = '2026-12-31T08:39:40+09:00'
        state['api_health']['errors'] = {'request_failed:http=0:code=-': 16}
        self.assertTrue(transport_failure(state))
        for minute, skip in ((40, True), (43, False)):
            now = dt.datetime(2026, 12, 31, 8, minute, tzinfo=KST)
            self.assertEqual(bool(scan_skip_reason(now, state, 'unclassified', True)), skip)
        state['api_health']['primary_complete']['plan'] = True
        self.assertTrue(transport_failure(state))
        state['api_health']['errors']['daily_quota:http=200:code=22'] = 1
        self.assertFalse(transport_failure(state))
        self.assertFalse(transport_failure(failure()))

    def test_partial_no_cooldown(self):
        state = failure()
        state['api_health']['primary_complete']['plan'] = True
        self.assertFalse(scan_skip_reason(NOW, state, 'recovery', True))
        self.assertIsNone(outage_retry_after(state))

    def test_normal_schedule_preserved(self):
        for source in ('scheduled', 'recovery', 'external_schedule'):
            self.assertTrue(scan_skip_reason(NOW, {}, source, False))
            self.assertFalse(scan_skip_reason(NOW, {}, source, True))
        self.assertFalse(scan_skip_reason(NOW, {}, 'manual', False))
        self.assertFalse(scan_skip_reason(NOW, {}, 'dashboard', False))
        self.assertFalse(scan_skip_reason(NOW, {}, 'unclassified', False))

    def test_safe_public_status(self):
        state = failure()
        details = public_refresh_details(state)
        self.assertEqual(details['source'], '자동 예약')
        self.assertEqual(details['run_number'], '213')
        self.assertIn('정확한 원인 미확인', details['reason'])
        self.assertEqual(details['stages'], dict.fromkeys(('plan', 'pre', 'bid'), 'failed'))
        state['api_health']['errors'] = {'daily_quota:http=200:code=22': 1, 'secret=https://example.invalid': 9}
        self.assertEqual(public_refresh_details(state)['reason'], 'API 일일 호출 한도 초과')
        state['run_id'] = '<script>'
        self.assertEqual(public_refresh_details(state)['run_id'], '')

    def test_empty_preserved_not_api_failure(self):
        state = failure()
        state['api_health']['primary_complete'] = dict.fromkeys(('plan', 'pre', 'bid'), True)
        state['api_health']['empty_preserved'] = ['pre']
        self.assertIsNone(outage_retry_after(state))
        self.assertEqual(public_refresh_details(state)['stages']['pre'], 'preserved')
        self.assertIn('0건 안전장치', public_refresh_details(state)['reason'])

    def test_verify_exact_run(self):
        state = failure()
        self.assertIn('응답 형식 오류', run_failure(state, '1000'))
        self.assertIn('저장되지', run_failure(state, '1001'))
        state['complete'] = True
        self.assertEqual(run_failure(state, '1000'), '')
        self.assertTrue(run_failure(state, ''))

    def test_unknown_source_and_metadata(self):
        self.assertEqual(run_metadata({'G2B_TRIGGER': 'dashboard', 'GITHUB_RUN_ID': '123', 'GITHUB_RUN_NUMBER': '5'}),
                         {'trigger': 'dashboard', 'run_id': '123', 'run_number': '5'})
        self.assertEqual(run_metadata({'G2B_TRIGGER': 'secret', 'GITHUB_RUN_ID': '<html>'})['trigger'], 'unclassified')
        self.assertEqual(public_refresh_details({})['stages']['pre'], 'unknown')


if __name__ == '__main__':
    unittest.main()
