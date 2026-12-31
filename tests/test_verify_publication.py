import json
import unittest
from verify_publication import html_marker, check_site, timestamps

MARKER={"attempt":"2026-12-31T09:25:30+09:00","last":"2026-12-31T09:25:30+09:00","koica":"2026-12-31T09:08:10+09:00"}
BASE="https://example.invalid/"
def html(data):
    return "<script>const REFRESH_DATA = "+json.dumps(data)+";</script>"

class PublicationTests(unittest.TestCase):
    def test_actual_html_and_marker(self):
        self.assertEqual(html_marker(html(MARKER)),MARKER)
        def read(url,limit):
            return json.dumps(MARKER) if "refresh.json" in url else html(MARKER)
        self.assertTrue(check_site(BASE,MARKER,read)[0])
    def test_marker_cannot_hide_stale_html(self):
        stale={**MARKER,"last":"2026-12-30T23:15:19+09:00"}
        def read(url,limit):
            return json.dumps(MARKER) if "refresh.json" in url else html(stale)
        self.assertEqual(check_site(BASE,MARKER,read),(False,"public HTML is stale"))
    def test_stale_marker_and_network_failure(self):
        stale={**MARKER,"attempt":"old"}
        self.assertFalse(check_site(BASE,MARKER,lambda *a:json.dumps(stale))[0])
        def fail(*args): raise TimeoutError("do not expose exception content")
        ok,reason=check_site(BASE,MARKER,fail)
        self.assertFalse(ok);self.assertEqual(reason,"verification failed (TimeoutError)")
    def test_invalid_marker(self):
        with self.assertRaises(ValueError):timestamps({"last":"today"})
        with self.assertRaises(ValueError):html_marker("<html></html>")
