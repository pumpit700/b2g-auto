import io
import runpy
import unittest
from pathlib import Path

verify = runpy.run_path('.github/verify_dashboard.py')['verify']


class PublishedDashboardTests(unittest.TestCase):
    def test_wait_for_both_marker_and_html(self):
        marker = Path('share/refresh.json').read_bytes()
        page = b'const REFRESH_DATA = ' + marker + b';'
        replies = iter([b'{}', marker, b'const REFRESH_DATA = {};', marker, page])
        waits = []
        verify('https://example.org/', lambda *a, **kw: io.BytesIO(next(replies)), waits.append)
        self.assertEqual(waits, [0, 5, 10])

    def test_stale_page_fails(self):
        with self.assertRaises(SystemExit):
            verify('https://example.org/', lambda *a, **kw: io.BytesIO(b'{}'), lambda _: None)
