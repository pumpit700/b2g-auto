"""Safe public collection status and bounded outage retry policy."""
import datetime as dt
import re

STAGES = ('plan', 'pre', 'bid')
SOURCES = {'scheduled': '자동 예약', 'recovery': '자동 복구',
           'manual': '직접 수동', 'dashboard': '홈페이지 수동',
           'external_schedule': '외부 자동', 'unclassified': '직접/API 요청 · 출처 미확인'}
ERROR_LABELS = {
    'daily_quota': 'API 일일 호출 한도 초과',
    'rate_limit': 'API 초당 호출 제한',
    'http_rate_limit': 'API 요청 제한 (HTTP 429)',
    'key_unregistered': 'API 인증키 미등록',
    'key_expired': 'API 인증키 만료',
    'key_disabled': 'API 인증키 사용 중지',
    'access_denied': 'API 접근 거부',
    'http_access_denied': 'API 접근 거부',
    'ip_blocked': 'API IP 접근 차단',
    'ip_unregistered': 'API IP 미등록',
    'unsigned_call': 'API 인증 오류',
    'service_missing': 'API 서비스 없음',
    'invalid_parameter': 'API 요청 형식 오류',
    'missing_parameter': 'API 요청 항목 누락',
    'non_json_response': 'API 응답 형식 오류 (정확한 원인 미확인)',
    'http_server_error': 'API 서버 오류',
    'http_client_error': 'API 요청 오류',
    'request_failed': 'API 연결 또는 통신 오류',
    'invalid_json_shape': 'API 응답 구조 오류',
    'missing_header': 'API 응답 정보 누락',
    'invalid_body': 'API 데이터 형식 오류',
    'incomplete_page': 'API 데이터 일부 누락',
    'unexpected_response': 'API 비정상 응답',
    'api_error': 'API 오류 응답',
}


def _stamp(value):
    try:
        result = dt.datetime.fromisoformat(str(value))
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None


def _health(state):
    health = state.get('api_health')
    return health if isinstance(health, dict) else {}


def _primary(state):
    primary = _health(state).get('primary_complete')
    return primary if isinstance(primary, dict) else {}


def outage_retry_after(state):
    """Only a recent, documented failure of all three primary feeds is cooled down."""
    primary = _primary(state)
    if state.get('complete') is not False or not all(primary.get(k) is False for k in STAGES):
        return None
    if not _health(state).get('errors'):
        return None
    attempted = _stamp(state.get('last_attempt'))
    return attempted + dt.timedelta(minutes=15) if attempted else None


def scan_skip_reason(now, state, source, scheduled_due):
    if source in ('scheduled', 'recovery', 'external_schedule') and not scheduled_due:
        return '예약 회차가 아니거나 이미 수집 완료된 회차'
    after = outage_retry_after(state)
    attempted = _stamp(state.get('last_attempt'))
    if after and attempted and attempted <= now < after:
        return '핵심 API 전체 실패 후 15분 이내 · 중복 수집 생략'
    return ''


def run_metadata(env):
    source = env.get('G2B_TRIGGER', 'unclassified')
    return {'trigger': source if source in SOURCES else 'unclassified',
            'run_id': _digits(env.get('GITHUB_RUN_ID')),
            'run_number': _digits(env.get('GITHUB_RUN_NUMBER'))}


def _digits(value):
    value = str(value or '')
    return value if re.fullmatch(r'[0-9]{1,20}', value) else ''


def record_data_updates(state, finished, written, complete):
    """Track actual sheet writes separately from all-stage collection success."""
    stamp = finished.isoformat(timespec="seconds")
    times = state.get("stage_last_update")
    times = dict(times) if isinstance(times, dict) else {}
    # A successful legacy full scan is a safe baseline for older saved states.
    baseline = state.get("last_complete") if _stamp(state.get("last_complete")) else ""
    for stage in STAGES:
        if written.get(stage):
            times[stage] = stamp
        elif stage not in times and baseline:
            times[stage] = baseline
    state["stage_last_update"] = times
    if any(written.get(stage) for stage in STAGES):
        state["last_data_update"] = stamp
    elif not _stamp(state.get("last_data_update")) and baseline:
        state["last_data_update"] = baseline
    return state


def public_refresh_details(state):
    primary = _primary(state)
    empty = _health(state).get('empty_preserved', [])
    empty = empty if isinstance(empty, list) else []
    stages = {k: ('failed' if primary.get(k) is False else
                  'preserved' if k in empty else
                  'complete' if primary.get(k) is True else 'unknown') for k in STAGES}
    errors = _health(state).get('errors')
    reasons = set()
    if isinstance(errors, dict):
        reasons = {str(key).split(':', 1)[0] for key in errors}
    if state.get('complete') is False:
        if all(primary.get(k) is True for k in STAGES) and empty:
            reason = '수집 결과 0건 안전장치 · 기존 자료 유지'
        else:
            labels = [label for key, label in ERROR_LABELS.items() if key in reasons]
            reason = ' · '.join(dict.fromkeys(labels[:2])) or '수집 불완전 · 상세 실행 기록 확인'
    else:
        reason = ''
    after = outage_retry_after(state)
    saved = state.get('last_data_update') or state.get('last_complete') or ''
    times = state.get('stage_last_update')
    times = times if isinstance(times, dict) else {}
    return {'data_updated': saved if _stamp(saved) else '',
            'stage_updated': {k: times[k] for k in STAGES if _stamp(times.get(k))},
            'source': SOURCES.get(state.get('trigger'), SOURCES['unclassified']),
            'run_id': _digits(state.get('run_id')), 'run_number': _digits(state.get('run_number')),
            'reason': reason, 'stages': stages, 'retry_after': after.isoformat() if after else ''}


def run_failure(state, run_id):
    if not _digits(run_id) or _digits(state.get('run_id')) != _digits(run_id):
        return '이번 실행의 수집 결과가 저장되지 않았습니다.'
    if state.get('complete') is not True:
        return public_refresh_details(state)['reason'] or '나라장터 수집 불완전'
    return ''
