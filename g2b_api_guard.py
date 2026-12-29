"""Bounded G2B collection and secret-safe diagnostics. No network on import."""
import datetime as dt
import re
import threading
import time
import xml.etree.ElementTree as ET


class ResponseError(Exception):
    def __init__(self, reason, status=0, code='', retry=True, stop_service=False):
        super().__init__(reason)
        self.reason, self.status, self.code = reason, status, code
        self.retry, self.stop_service = retry, stop_service


# Use only fixed labels; never log a response body, URL, header or exception message.
CODES = {
    '20': 'access_denied', '21': 'key_disabled', '22': 'daily_quota',
    '23': 'rate_limit', '29': 'ip_blocked', '30': 'key_unregistered',
    '31': 'key_expired', '32': 'ip_unregistered', '33': 'unsigned_call',
    '10': 'invalid_parameter', '11': 'missing_parameter', '12': 'service_missing',
}
SERVICE_STOP = {'20', '21', '22', '23', '29', '30', '31', '32', '33', '12'}
ERROR_NAMES = {
    'LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS': '22',
    'LIMITED_NUMBER_OF_SERVICE_REQUESTS_PER_SECOND_EXCEEDS': '23',
    'SERVICE_KEY_IS_NOT_REGISTERED': '30', 'DEADLINE_HAS_EXPIRED': '31',
    'SERVICE_ACCESS_DENIED': '20', 'PERMISSION_DENIED': '20',
    'SERVICE_KEY_IS_NULL': '20', 'TEMPORARILY_DISABLE_THE_SERVICEKEY': '21',
    'BLACKLIST_IP_ACCESS': '29', 'UNREGISTERED_IP': '32', 'UNSIGNED_CALL': '33',
    'NO_OPENAPI_SERVICE': '12',
}


def safe_code(value):
    s = str(value or '').strip()
    return s.zfill(2) if re.fullmatch(r'[0-9]{1,2}', s) else ''


def named_code(value):
    s = str(value or '').upper()
    return next((code for name, code in ERROR_NAMES.items() if name in s), '')


def response_error(status, code='', default='unexpected_response'):
    if code in CODES:
        return ResponseError(CODES[code], status, code, False, code in SERVICE_STOP)
    if status == 429:
        return ResponseError('http_rate_limit', status, code, False, True)
    if status in (401, 403):
        return ResponseError('http_access_denied', status, code, False, True)
    if 400 <= status < 500 and status != 408:
        return ResponseError('http_client_error', status, code, False, False)
    if status >= 500:
        return ResponseError('http_server_error', status, code)
    return ResponseError(default, status, code)


def decode_page(response):
    status = int(response.status_code)
    try:
        doc = response.json()
    except ValueError:
        # Gateway errors can be XML even when type=json was requested.
        code = ''
        try:
            raw = response.content[:65536]
            if b'<!DOCTYPE' not in raw.upper() and b'<!ENTITY' not in raw.upper():
                root = ET.fromstring(raw)
                tags = {node.tag.rsplit('}', 1)[-1]: node.text for node in root.iter()}
                code = safe_code(tags.get('returnReasonCode') or tags.get('resultCode'))
                code = code or named_code(tags.get('returnAuthMsg') or tags.get('errMsg'))
        except (ET.ParseError, ValueError, TypeError):
            pass
        raise response_error(status, code, 'non_json_response') from None
    if not isinstance(doc, dict):
        raise response_error(status, default='invalid_json_shape')
    envelope = doc.get('response')
    if not isinstance(envelope, dict):
        gateway = doc.get('OpenAPI_ServiceResponse', {})
        header = gateway.get('cmmMsgHeader', {}) if isinstance(gateway, dict) else {}
        if not isinstance(header, dict):
            header = {}
        code = safe_code(header.get('returnReasonCode')) or named_code(header.get('returnAuthMsg') or header.get('errMsg'))
        raise response_error(status, code, 'invalid_json_shape')
    header = envelope.get('header')
    if not isinstance(header, dict):
        raise response_error(status, default='missing_header')
    code = safe_code(header.get('resultCode')) or named_code(header.get('resultMsg'))
    if status != 200 or code != '00':
        if status == 200 and code == '03':
            return [], 0
        raise response_error(status, code, 'api_error')
    body = envelope.get('body')
    try:
        total = int(body['totalCount'])
        items = body.get('items') or []
        if isinstance(items, dict):
            items = [items]
        if total < 0 or not isinstance(items, list) or any(not isinstance(x, dict) for x in items):
            raise ValueError()
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ResponseError('invalid_body', status, code) from None
    return items, total


class ApiGuard:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0
        self.errors = {}
        self.streak = {}
        self.failed_operations = {}
        self.services = {}
        self.operations = {}

    def blocked(self, service, operation=''):
        with self.lock:
            return self.services.get(service) or self.operations.get((service, operation))

    def begin(self, service, operation):
        with self.lock:
            if service in self.services or (service, operation) in self.operations:
                return False
            self.calls += 1
            return True

    def success(self, service):
        with self.lock:
            self.streak[service] = 0
            self.failed_operations.pop(service, None)

    def fail(self, service, operation, error):
        with self.lock:
            key = f'{error.reason}:http={error.status}:code={error.code or "-"}'
            self.errors[key] = self.errors.get(key, 0) + 1
            if error.stop_service:
                self.services[service] = error.reason
            elif not error.retry:
                self.operations[(service, operation)] = error.reason
            else:
                self.streak[service] = self.streak.get(service, 0) + 1
                operations = self.failed_operations.setdefault(service, set())
                operations.add(operation)
                if self.streak[service] >= 3 and len(operations) >= 2:
                    self.services[service] = error.reason

    def exhaust(self, service, operation, reason):
        with self.lock:
            self.operations[(service, operation)] = reason

    def summary(self):
        with self.lock:
            return {'requests': self.calls, 'errors': dict(self.errors),
                    'blocked_services': {k.rsplit('/', 1)[-1]: v for k, v in self.services.items()}}


def collect_pages(session, service, operation, category, params, max_pages, guard,
                  sleep=time.sleep, log=print):
    result = []
    for page in range(1, max_pages + 1):
        request_params = dict(params, pageNo=str(page))
        error = None
        for attempt in range(1, 4):
            if not guard.begin(service, operation):
                return result, False, 'blocked'
            try:
                response = session.get(f'{service}/{operation}', params=request_params, timeout=(10, 45))
                items, total = decode_page(response)
                if (not items and len(result) < total) or len(result) > total:
                    raise ResponseError('incomplete_page', int(response.status_code))
                guard.success(service)
                error = None
                break
            except ResponseError as exc:
                error = exc
            except Exception:
                error = ResponseError('request_failed')
            guard.fail(service, operation, error)
            log(f'   [{category}:{operation}] {page}p {attempt}/3: {error.reason}, HTTP={error.status}, API={error.code or "-"}')
            if attempt == 3:
                guard.exhaust(service, operation, error.reason)
            if not error.retry or guard.blocked(service, operation) or attempt == 3:
                return result, False, error.reason
            sleep(4 * attempt)
        result.extend(dict(item, **{'업무구분': category}) for item in items)
        if len(result) >= total:
            return result, True, ''
        if len(items) < int(params.get('numOfRows', 999)):
            return result, False, 'short_page'
    return result, False, 'page_limit'


def collect_award_windows(fetch, current, cutoff, full_scan, blocked=lambda: False):
    """One recent seven-day window; subdivide only pagination limits, never API failures."""
    rows = []
    complete = True
    def collect(first, last):
        nonlocal complete
        if blocked():
            complete = False
            return
        data, ok, reason = fetch(first, last)
        if not ok and reason in ('page_limit', 'short_page') and first < last and not blocked():
            mid = first + dt.timedelta(days=(last-first).days//2)
            collect(first, mid)
            collect(mid + dt.timedelta(days=1), last)
            return
        rows.extend(data)
        if not ok:
            complete = False
    collect(current - dt.timedelta(days=6), current)
    last = current - dt.timedelta(days=7)
    while full_scan and last >= cutoff and not blocked():
        first = max(cutoff, last - dt.timedelta(days=6))
        collect(first, last)
        last = first - dt.timedelta(days=1)
    if full_scan and last >= cutoff:
        complete = False
    return rows, complete


def preserve_partial_rows(previous, incoming, key, rank=None):
    """Keep old notices on incomplete scans; only update or append observed rows."""
    merged = [dict(row) for row in previous]
    positions = {key(row): i for i, row in enumerate(merged) if key(row)}
    for row in incoming:
        ident = key(row)
        if ident and ident in positions:
            i = positions[ident]
            if rank is None or rank(row) >= rank(merged[i]):
                merged[i].update({k: v for k, v in row.items() if v is not None and v != ''})
        elif row not in merged:
            if ident:
                positions[ident] = len(merged)
            merged.append(dict(row))
    return merged
