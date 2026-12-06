"""기관키는 사람이 지정한 호스트·인자에만 사용한다."""
import asyncio
import logging
from urllib.parse import quote, unquote

import httpx
import pytest

from dataportal_search import config
from dataportal_search.mcp import key
from dataportal_search.mcp.publicapi import PublicApiCaller, PublicApiError
from tests.dataportal_search.mcp.publicapi.helpers import FakeNara, endpoint, detail_document, request_field
from tests.dataportal_search.mcp.publicapi.helpers import caller, skip_dns, run


@pytest.fixture
def env_agency_key():
    secret = 'ENV-PRIVATE%2BKEY'
    config.AGENCY_ENV_PATH.write_text(
        '# 임시 인증값\nGG_OPENAPI_KEY="' + secret + '"\nUNKNOWN_KEY=UNLISTED-PRIVATE\n', encoding='utf8')
    return secret


def agency_document(url='https://openapi.gg.go.kr/list', parameter='KEY'):
    row = endpoint(url=url)
    return detail_document([row], [request_field(row['endpoint_id'], parameter, required=True)])


def env_caller(doc, handler, cache=None):
    from dataportal_search.mcp.publicapi.service_key import resolve_agency_key
    return skip_dns(PublicApiCaller(FakeNara(doc), None, agency_key_resolver=resolve_agency_key,
        response_cache=cache, http=httpx.AsyncClient(transport=httpx.MockTransport(handler))))


def test_env_agency_key_is_bound_to_exact_host_and_parameter(env_agency_key):
    assert config.read_agency_key('openapi.gg.go.kr', 'KEY') == env_agency_key
    for host, parameter in [('gg.go.kr', 'KEY'), ('sub.openapi.gg.go.kr', 'KEY'),
                            ('other.example', 'KEY'), ('openapi.gg.go.kr', 'apiKey'),
                            ('openapi.gg.go.kr', 'UNKNOWN_KEY'), ('openapi.gg.go.kr', 'key')]:
        assert config.read_agency_key(host, parameter) == ''
    seen = []
    def reply(request):
        seen.append(request)
        return httpx.Response(200, json={'data': [{'value': 1}]})
    api = env_caller(agency_document(), reply)
    assert run(api.call('openapi_new:15000001', 'getList', {})).ok
    assert seen[0].url.params['KEY'] == env_agency_key
    assert seen[0].url.host == 'openapi.gg.go.kr'


def test_protected_key_precedes_environment_and_dotenv(monkeypatch, env_agency_key):
    monkeypatch.setenv('GG_OPENAPI_KEY', 'PROCESS-PRIVATE')
    assert config.read_agency_key('openapi.gg.go.kr', 'KEY') == 'PROCESS-PRIVATE'
    config.store_agency_key('openapi.gg.go.kr', 'KEY', 'PROTECTED-PRIVATE')
    assert config.read_agency_key('openapi.gg.go.kr', 'KEY') == 'PROTECTED-PRIVATE'


def test_unlisted_environment_names_are_not_read(monkeypatch):
    monkeypatch.setenv('UNKNOWN_KEY', 'UNLISTED-PRIVATE')
    config.AGENCY_ENV_PATH.write_text('UNKNOWN_KEY=UNLISTED-PRIVATE\n', encoding='utf8')
    assert config.read_agency_key('openapi.gg.go.kr', 'KEY') == ''
    assert config.read_agency_key('other.example', 'UNKNOWN_KEY') == ''


@pytest.mark.parametrize('outcome', ['success', 'provider_error', 'transport_error'])
def test_env_key_is_masked_in_response_error_log_and_cache(env_agency_key, caplog, outcome):
    from dataportal_search.mcp.publicapi.response_cache import ResponseCache
    cache = ResponseCache()
    variants = (env_agency_key, quote(env_agency_key, safe=''), unquote(env_agency_key))
    def reply(request):
        if outcome == 'transport_error':
            raise httpx.ConnectError('failed ' + ' '.join(variants), request=request)
        return httpx.Response(200 if outcome == 'success' else 500,
                              json={'data': [{'echo': ' '.join(variants)}]})
    api = env_caller(agency_document(), reply, cache)
    with caplog.at_level(logging.INFO, logger='httpx'):
        result = run(api.call('openapi_new:15000001', 'getList', {}))
    assert result.ok is (outcome == 'success')
    if outcome == 'success':
        assert cache._entries
    for variant in variants:
        assert variant not in repr(result)
        assert variant not in caplog.text
        assert variant not in repr(cache._entries)


@pytest.mark.parametrize('url,allowed', [
    ('https://openapi.gg.go.kr/list', True), ('https://openapi.gg.go.kr:443/list', True),
    ('http://openapi.gg.go.kr/list', False), ('https://openapi.gg.go.kr:80/list', False),
    ('https://openapi.gg.go.kr:8443/list', False), ('https://user@openapi.gg.go.kr/list', False),
    ('https://other.example/list', False),
])
def test_env_key_only_uses_bound_secure_default_port(env_agency_key, url, allowed):
    seen = []
    def reply(request):
        seen.append(request)
        return httpx.Response(200, json={'data': [{'value': 1}]})
    api = env_caller(agency_document(url), reply)
    if allowed:
        assert run(api.call('openapi_new:15000001', 'getList', {})).ok
        assert seen[0].url.params['KEY'] == env_agency_key
    else:
        with pytest.raises(PublicApiError):
            run(api.call('openapi_new:15000001', 'getList', {}))
        assert not seen


@pytest.mark.parametrize('target,allowed', [
    ('/next', True), ('https://other.example/next', False),
    ('http://openapi.gg.go.kr/next', False), ('https://openapi.gg.go.kr:80/next', False),
    ('https://user@openapi.gg.go.kr/next', False),
])
def test_env_key_redirect_stays_on_bound_secure_host(env_agency_key, target, allowed):
    seen = []
    def reply(request):
        seen.append(request)
        if request.url.path == '/list':
            return httpx.Response(302, headers={'location': target})
        return httpx.Response(200, json={'data': [{'value': 1}]})
    api = env_caller(agency_document(), reply)
    result = run(api.call('openapi_new:15000001', 'getList', {}))
    assert result.ok is allowed and len(seen) == (2 if allowed else 1)
    assert env_agency_key not in repr(result)
    if allowed:
        assert seen[1].url.params['KEY'] == env_agency_key


@pytest.mark.parametrize('args', [[], ['--host', 'openapi.gg.go.kr'],
                                ['--host', 'openapi.gg.go.kr', '--parameter', 'KEY']])
def test_key_status_reports_env_presence_without_value(env_agency_key, capsys, args):
    assert key.main(['status', *args]) == 0
    output = capsys.readouterr()
    assert '설정됨(.env)' in output.out
    assert env_agency_key not in output.out + output.err


def document(host='www.law.go.kr', scheme='http'):
    row = endpoint(url=f'{scheme}://{host}/DRF/lawService.do')
    return detail_document([row], [request_field(row['endpoint_id'], 'OC', required=True)])


def test_interactive_cli_binds_key_to_host_and_parameter(monkeypatch, capsys):
    monkeypatch.setattr(key, '_interactive', lambda: True)
    monkeypatch.setattr(key.getpass, 'getpass', lambda _: 'PRIVATE-OC')
    assert key.main(['set', '--host', 'www.law.go.kr', '--parameter', 'OC']) == 0
    assert config.read_agency_key('www.law.go.kr', 'OC') == 'PRIVATE-OC'
    assert config.read_agency_key('law.go.kr', 'OC') == ''
    assert config.read_agency_key('www.law.go.kr', 'apiKey') == ''
    assert 'PRIVATE-OC' not in capsys.readouterr().out


@pytest.mark.parametrize('host', ['../law.go.kr', 'https://www.law.go.kr', 'law.go.kr:443', '127.0.0.1'])
def test_invalid_storage_hosts_are_rejected(host):
    with pytest.raises(ValueError):
        config.agency_key_path(host)


def test_saved_agency_key_is_sent_over_https_and_masked():
    seen = []
    def reply(request):
        seen.append(request)
        return httpx.Response(200, json={'text': 'PRIVATE-OC'})
    api = PublicApiCaller(FakeNara(document()), 'PORTAL-KEY',
        agency_key_resolver=lambda host, param: 'PRIVATE-OC' if (host,param)==('www.law.go.kr','OC') else None,
        http=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    async def check(url):
        pass
    api._require_public_host = check
    result = asyncio.run(api.call('openapi_new:15000001', 'getList', {}))
    assert seen[0].url.scheme == 'https'
    assert seen[0].url.params['OC'] == 'PRIVATE-OC'
    assert 'PORTAL-KEY' not in str(seen[0].url)
    assert 'PRIVATE-OC' not in repr(result)


def test_default_caller_does_not_read_local_agency_keys():
    api = PublicApiCaller(FakeNara(document()), 'PORTAL-KEY')
    with pytest.raises(PublicApiError, match='기관'):
        asyncio.run(api.call('openapi_new:15000001', 'getList', {}))


def test_agency_redirect_cannot_cross_hosts():
    seen = []
    def reply(request):
        seen.append(request)
        return httpx.Response(302, headers={'location': 'https://other.example/next?OC=PRIVATE-OC'})
    api = PublicApiCaller(FakeNara(document(scheme='https')), None, agency_key_resolver=lambda *args: 'PRIVATE-OC',
                          http=httpx.AsyncClient(transport=httpx.MockTransport(reply)))
    async def check(url):
        pass
    api._require_public_host = check
    result = asyncio.run(api.call('openapi_new:15000001', 'getList', {}))
    assert not result.ok and len(seen) == 1
    assert 'PRIVATE-OC' not in repr(result)


@pytest.mark.parametrize('url,allowed', [
    ('https://api.odcloud.kr/api/list', True), ('https://api.odcloud.kr:443/api/list', True),
    ('http://api.odcloud.kr/api/list', False), ('https://api.odcloud.kr:8443/api/list', False),
    ('https://user:pass@api.odcloud.kr/api/list', False),
    ('http://apis.data.go.kr/list', False), ('https://api.data.go.kr:80/list', False),
    ('https://user@apis.data.go.kr/list', False),
])
def test_portal_key_recipient_requires_secure_default_port(url, allowed):
    from dataportal_search.mcp.document_projection import project_operation
    row = endpoint(url=url)
    doc = detail_document([row], [request_field(row['endpoint_id'], 'serviceKey', required=True),
                                  request_field(row['endpoint_id'], 'page'), request_field(row['endpoint_id'], 'perPage')])
    seen = []
    api = skip_dns(caller(lambda _: httpx.Response(200, json={'data': [{'value': 1}]}), document=doc, recorded=seen))
    if not allowed:
        with pytest.raises(PublicApiError):
            run(api.call(doc['service_id'], 'getList', {}))
        assert seen == []
        return
    op = run(api.operations(doc['service_id']))[0]
    projected = project_operation(op)
    assert projected['needs_service_key'] and not projected['needs_agency_key']
    assert (op.paging.page, op.paging.size) == ('page', 'perPage')
    result = run(api.call(doc['service_id'], 'getList', {'page': '1', 'perPage': '2'}))
    assert result.ok and seen[0].url.params['serviceKey'] == 'test-key'
    assert 'pageNo' not in seen[0].url.params and 'numOfRows' not in seen[0].url.params
    with pytest.raises(PublicApiError, match='명세에 없는'):
        run(api.call(doc['service_id'], 'getList', {'_type': 'json'}))


@pytest.mark.parametrize('host,target,allowed', [
    ('api.odcloud.kr', 'https://other.example/next?serviceKey=test-key', False),
    ('api.odcloud.kr', 'http://api.odcloud.kr/next?serviceKey=test-key', False),
    ('api.odcloud.kr', 'https://api.odcloud.kr:8443/next', False),
    ('api.odcloud.kr', 'https://user@api.odcloud.kr/next', False),
    ('api.odcloud.kr', '/next', True),
    ('apis.data.go.kr', 'https://api.odcloud.kr/next?serviceKey=test-key', False),
    ('api.data.go.kr', 'https://other.example/next?serviceKey=test-key', False),
])
def test_portal_key_redirect_stays_on_original_secure_host(host, target, allowed):
    row = endpoint(url=f'https://{host}/list')
    doc = detail_document([row], [request_field(row['endpoint_id'], 'serviceKey', required=True)])
    seen = []
    def reply(request):
        if request.url.path == '/list':
            return httpx.Response(302, headers={'location': target})
        return httpx.Response(200, json={'data': [{'value': 1}]})
    api = skip_dns(caller(reply, document=doc, recorded=seen))
    result = run(api.call(doc['service_id'], 'getList', {}))
    assert result.ok is allowed and len(seen) == (2 if allowed else 1)
    assert 'test-key' not in repr(result)
    if allowed:
        assert seen[1].url.params['serviceKey'] == 'test-key'
