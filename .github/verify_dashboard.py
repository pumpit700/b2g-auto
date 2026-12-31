"""Confirm Pages serves the collected snapshot, allowing for CDN propagation."""
import json
import os
import re
import time
from pathlib import Path
from urllib.request import Request, urlopen


def matches(marker, html, expected):
    match = re.search(r'const REFRESH_DATA = (.+?);\s*$', html, re.M)
    if not match or marker != expected:
        return False
    shown = json.loads(match.group(1))
    return all(shown.get(key) == expected[key] for key in ('attempt', 'last'))


def public_page(url, timeout):
    request = Request(url, headers={'User-Agent': 'Bidradar365/1.0'})
    return urlopen(request, timeout=timeout)


def verify(url, read=public_page, sleep=time.sleep):
    expected = json.loads(Path('share/refresh.json').read_text(encoding='utf-8'))
    for delay in (0, 5, 10, 20, 30):
        sleep(delay)
        try:
            query = '?check=' + str(time.time_ns())
            with read(url + 'share/refresh.json' + query, timeout=12) as response:
                marker = json.load(response)
            if marker == expected:
                with read(url + query, timeout=20) as response:
                    if matches(marker, response.read().decode(), expected):
                        print(url, '갱신 확인', expected['attempt'], '정상 수집', expected['last'])
                        return
        except (OSError, ValueError) as exc:
            print('Pages 확인 지연', type(exc).__name__, getattr(exc, 'code', ''))
    raise SystemExit(url + ' 공개 홈페이지의 갱신 시각이 배포본과 일치하지 않습니다.')


if __name__ == '__main__':
    verify('https://bidradar365.pages.dev/')
    verify(os.environ['PAGE_URL'].rstrip('/') + '/')
