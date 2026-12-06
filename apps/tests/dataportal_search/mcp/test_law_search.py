"""법령 검색의 범위·페이지·인증과 전송 경계. 실제 기관/키 파일을 사용하지 않는다."""
import asyncio
import logging
import hashlib
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from dataportal_search.mcp import law_search as module
from dataportal_search.mcp.publicapi.models import PublicApiError


RESULT = '<LawSearch><totalCnt>2</totalCnt><law><법령일련번호>123</법령일련번호><법령명한글>예시법 시행령</법령명한글><시행일자>20260101</시행일자></law></LawSearch>'


def test_body_search_preserves_effective_date_and_does_not_claim_body(monkeypatch):
    reader = module.LawSearch()
    seen = []
    async def fetch(params):
        seen.append(params)
        return RESULT
    monkeypatch.setattr(reader, 'fetch', fetch)
    result = asyncio.run(reader.search('철회', 'body', 'current', 1, 1))
    assert seen[0]['search'] == '2' and seen[0]['nw'] == '3'
    assert result['rows'][0]['시행일자'] == '20260101'
    assert result['next_page'] == 2 and result['body_fetched'] is False
    assert 'lsiSeq=123' in result['rows'][0]['source_url']


@pytest.mark.parametrize('raw', ['<html>점검</html>', '<error>인증 오류</error>',
    '<LawSearch><totalCnt>2</totalCnt></LawSearch>', '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///secret">]><a>&x;</a>'])
def test_non_search_response_is_not_zero_results(monkeypatch, raw):
    reader = module.LawSearch()
    async def fetch(params):
        return raw
    monkeypatch.setattr(reader, 'fetch', fetch)
    with pytest.raises(PublicApiError):
        asyncio.run(reader.search('법'))


def test_missing_key_never_sends(monkeypatch):
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: '')
    with pytest.raises(PublicApiError, match='법제처 OC'):
        asyncio.run(module.LawSearch().search('법'))


@pytest.mark.parametrize('status', [200, 302, 403, 500])
def test_key_confined_to_fixed_https_endpoint_and_errors_redacted(monkeypatch, status):
    seen = []
    key = 'fake-secret-only-for-test'
    monkeypatch.setattr(module, 'resolve_agency_key', lambda host, param: key)
    async def public(self, url):
        assert url == module.LAW_SEARCH_URL
    monkeypatch.setattr(module._HttpReader, '_require_public_host', public)
    def respond(request):
        seen.append(request)
        return httpx.Response(status, text=RESULT.replace('예시법', key), headers={'location': 'https://elsewhere.invalid/'})
    client = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    registered = {}
    class Mcp:
        def tool(self):
            def save(fn):
                registered[fn.__name__] = fn
                return fn
            return save
    module.register_law_search_tool(Mcp(), SimpleNamespace())
    result = asyncio.run(registered['search_laws']('법'))
    assert key not in str(result)
    assert len(seen) == 1 and seen[0].url.host == 'www.law.go.kr'
    assert seen[0].url.scheme == 'https' and seen[0].url.params['OC'] == key
    assert 'serviceKey' not in seen[0].url.params and 'cookie' not in seen[0].headers
    assert result['ok'] is (status == 200)


def test_empty_results_and_invalid_input(monkeypatch):
    reader = module.LawSearch()
    async def fetch(params):
        return '<LawSearch><totalCnt>0</totalCnt></LawSearch>'
    monkeypatch.setattr(reader, 'fetch', fetch)
    assert asyncio.run(reader.search('법'))['total'] == 0
    for kwargs in ({'query': ''}, {'query': '법', 'scope': 'url'}, {'query': '법', 'page_size': 101}):
        with pytest.raises(PublicApiError):
            asyncio.run(reader.search(**kwargs))


def test_http_log_masks_law_oc():
    record = logging.LogRecord('httpx', logging.INFO, '', 0,
        'HTTP Request: GET https://www.law.go.kr/DRF/lawSearch.do?query=x&OC=secret "HTTP/1.1 200 OK"', (), None)
    module._RedactLawOC().filter(record)
    assert 'secret' not in record.getMessage() and 'OC=[redacted]' in record.getMessage()


FIXTURES = Path(__file__).parent / 'fixtures' / 'law'
_HTTP_CLIENT = httpx.AsyncClient


def _tools():
    registered = {}
    class Mcp:
        def tool(self):
            def save(fn):
                registered[fn.__name__] = fn
                return fn
            return save
    module.register_law_search_tool(Mcp(), SimpleNamespace())
    return registered


def _wire(monkeypatch, filename='body_blood.xml', status=200, raw=None):
    seen = []
    key = 'fake-secret-only-for-test'
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: key)
    async def public(self, url):
        assert url in (module.LAW_SEARCH_URL, module.LAW_SERVICE_URL)
    monkeypatch.setattr(module._HttpReader, '_require_public_host', public)
    def respond(request):
        seen.append(request)
        data = raw if raw is not None else (FIXTURES / filename).read_bytes()
        return httpx.Response(status, content=data, headers={'location': 'https://elsewhere.invalid/?OC=' + key})
    client = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs))
    return seen


def test_read_law_toc_and_shared_registration(monkeypatch):
    seen = _wire(monkeypatch)
    tools = _tools()
    result = asyncio.run(tools['read_law']('123', effective_date='20260701'))
    assert result['ok'] and result['body_fetched'] is True and result['mode'] == 'toc'
    assert result['law'] == {'name': '혈액관리법 시행규칙', 'kind': '보건복지부령',
                             'ministry': '보건복지부', 'promulgation_date': '20260701', 'effective_date': '20260701'}
    assert [r['number'] for r in result['articles']] == ['2', '2의2', '6']
    assert {(r['kind'], r['number']) for r in result['annexes']} == {('별표', '1'), ('별표', '1의2'), ('서식', '1의2')}
    assert result['source']['provider'] == '법제처 국가법령정보센터'
    assert 'lsiSeq=123' in result['source']['url'] and result['source']['retrieved_at']
    assert '자동 판정하지 않습니다' in result['note']
    assert len(seen) == 1 and seen[0].url.path == '/DRF/lawService.do'
    assert dict(seen[0].url.params) == {'target': 'eflaw', 'type': 'XML', 'MST': '123', 'efYd': '20260701', 'OC': 'fake-secret-only-for-test'}


@pytest.mark.parametrize('fixture,word,kind,number,answer', [
    ('body_resident.xml', '철회', 'article', '42', '분실신고를 철회할 수 있다'),
    ('body_blood.xml', '전혈', '별표', '1의2', '8주'),
])
def test_read_law_find_then_read_civic_answers(monkeypatch, fixture, word, kind, number, answer):
    seen = _wire(monkeypatch, fixture)
    read = _tools()['read_law']
    found = asyncio.run(read('123', match=word))
    hit = next(r for r in found['matches'] if r['kind'] == kind and r['number'] == number)
    kwargs = {'article': number} if kind == 'article' else {'annex': number}
    result = asyncio.run(read('123', **kwargs, text_offset=hit['text_offset']))
    assert answer in result['content'] and result['sha256'] == hit['sha256']
    assert result['effective_date'] and result['law']['effective_date']
    assert result['source'] == found['source'] and len(seen) == 1
    if kind == 'article':
        full = asyncio.run(read('123', article=number))
        assert full['content'].index('①') < full['content'].index('②')


def test_read_law_long_annex_windows_and_toc_windows(monkeypatch):
    seen = _wire(monkeypatch)
    read = _tools()['read_law']
    parts, offset, digest = [], 0, None
    while True:
        result = asyncio.run(read('123', annex='1의2', text_offset=offset))
        assert result['ok'] and len(result['content']) <= 4000
        assert result['text_offset'] == offset
        assert digest in (None, result['sha256'])
        digest = result['sha256']
        parts.append(result['content'])
        if result['next_offset'] is None:
            break
        assert result['next_offset'] > offset
        offset = result['next_offset']
    assert len(parts) > 1 and len(''.join(parts)) == result['total_chars']
    assert hashlib.sha256(''.join(parts).encode()).hexdigest() == digest and len(seen) == 1
    form = asyncio.run(read('123', annex='1의2', annex_kind='서식'))
    assert form['kind'] == '서식' and form['sha256'] != digest
    monkeypatch.setattr(module, 'LAW_TEXT_WINDOW', 30)
    first = asyncio.run(read('123'))
    second = asyncio.run(read('123', text_offset=first['next_offset']))
    assert first['truncated'] and first['sha256'] == second['sha256']
    assert second['text_offset'] == first['next_offset'] and first['continuation']['tool'] == 'read_law'


def test_read_law_all_occurrences_bounded_and_nested_order(monkeypatch):
    _wire(monkeypatch)
    read = _tools()['read_law']
    result = asyncio.run(read('123', article='6'))
    text = result['content']
    assert text.index('제6조') < text.index('\n①') < text.index('\n②') < text.index('\n1.') < text.index('\n6.') < text.index('\n가.')
    found = asyncio.run(read('123', match='채혈'))
    # 표본 본문의 일치: 2의2조 1곳, 6조 5곳, 별표1 3곳, 별표1의2 27곳.
    assert found['total_matches'] == len(found['matches']) == 36
    assert sum(r['kind'] == '별표' and r['number'] == '1의2' for r in found['matches']) == 27
    assert len({(r['kind'], r['number'], r['match_offset']) for r in found['matches']}) == len(found['matches'])
    monkeypatch.setattr(module, 'LAW_MATCH_LIMIT', 2)
    limited = asyncio.run(read('123', match='채혈'))
    assert limited['total_matches'] == found['total_matches'] and len(limited['matches']) == 2
    assert limited['truncated'] and limited['omitted_matches'] == found['total_matches'] - 2
    assert asyncio.run(read('123', match='없는낱말'))['total_matches'] == 0


def test_read_law_size_limit_and_jo_fallback_share_window(monkeypatch):
    seen = _wire(monkeypatch)
    monkeypatch.setattr(module, 'LAW_BODY_MAX_BYTES', 3000)
    read = _tools()['read_law']
    result = asyncio.run(read('123'))
    assert result['diagnosis']['cause'] == 'too_large' and 'article' in result['diagnosis']['message']
    def respond(request):
        seen.append(request)
        assert request.url.params['JO'] == '000200'
        return httpx.Response(200, content=(FIXTURES / 'body_blood_jo2.xml').read_bytes())
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(respond), **kwargs))
    result = asyncio.run(read('123', article='2'))
    assert result['ok'] and '부적격혈액' in result['content'] and result['body_scope'] == 'article'
    assert len(seen) == 2
    assert asyncio.run(read('123', article='2'))['sha256'] == result['sha256'] and len(seen) == 2


def test_read_law_jo_branch_and_rate_limit(monkeypatch):
    seen = _wire(monkeypatch)
    reader = module.LawSearch()
    reader.window = [module.time.monotonic()] * 29
    monkeypatch.setattr(module, 'LAW_BODY_MAX_BYTES', 100)
    with pytest.raises(PublicApiError) as error:
        asyncio.run(reader.read('123', article='2의2'))
    assert error.value.cause == 'limit' and len(seen) == 1
    with pytest.raises(PublicApiError) as error:
        asyncio.run(reader.search('법'))
    assert error.value.cause == 'limit'


@pytest.mark.parametrize('status,cause', [(302, 'provider'), (401, 'agency_key'), (403, 'agency_key'), (500, 'provider')])
def test_read_law_transport_failures_do_not_leak_or_redirect(monkeypatch, status, cause, caplog):
    seen = _wire(monkeypatch, status=status)
    with caplog.at_level(logging.INFO, logger='httpx'):
        result = asyncio.run(_tools()['read_law']('123'))
    assert result['diagnosis']['cause'] == cause and len(seen) == 1
    assert 'fake-secret-only-for-test' not in str(result) + caplog.text
    assert seen[0].url.scheme == 'https' and seen[0].url.host == 'www.law.go.kr'
    assert 'serviceKey' not in seen[0].url.params and 'cookie' not in seen[0].headers


def test_read_law_no_key_never_sends(monkeypatch):
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: pytest.fail('must not send'))
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: '')
    assert asyncio.run(_tools()['read_law']('123'))['diagnosis']['cause'] == 'agency_key'


def test_read_law_response_links_and_entity_encoded_oc_redacted(monkeypatch):
    raw = (FIXTURES / 'body_blood.xml').read_text(encoding='utf-8').replace(
        '제2조(부적격혈액 및 판정기준)',
        '제2조 https://www.law.go.kr/DRF/lawService.do?MST=123&amp;OC=other-secret '
        'fake-secret-only-for-test https%3A%2F%2Fwww.law.go.kr%2FDRF%2FlawService.do%3FOC%3Dencoded-secret '
        'https://www.law.go.kr/?&#79;C=entity-secret')
    _wire(monkeypatch, raw=raw.encode())
    result = asyncio.run(_tools()['read_law']('123', article='2'))
    assert result['ok'] and '[redacted]' in result['content']
    for secret in ('other-secret', 'encoded-secret', 'entity-secret', 'fake-secret-only-for-test'):
        assert secret not in str(result)


@pytest.mark.parametrize('kwargs', [
    {'law_serial': ''}, {'law_serial': '123&OC=x'}, {'law_serial': '１２３'}, {'law_serial': 123},
    {'effective_date': '20260230'}, {'effective_date': '2026-01-01'},
    {'article': '第42'}, {'article': '00'}, {'article': '2의100'}, {'annex': '1&OC=x'},
    {'annex_kind': '\n'}, {'article': '2', 'annex': '1'}, {'article': '2', 'match': '채혈'},
    {'match': '\n'}, {'match': 'x' * 201}, {'text_offset': -1}, {'text_offset': True},
    {'match': '채혈', 'text_offset': 1},
])
def test_read_law_invalid_inputs_never_read_key_or_send(monkeypatch, kwargs):
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: pytest.fail('invalid input read key'))
    result = asyncio.run(_tools()['read_law'](**({'law_serial': '123'} | kwargs)))
    assert result['diagnosis']['cause'] == 'request'


@pytest.mark.parametrize('raw', [b'<html>maintenance</html>', b'<error>auth</error>',
    b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///secret">]><a>&x;</a>'])
def test_read_law_invalid_xml_is_provider_error(monkeypatch, raw):
    _wire(monkeypatch, raw=raw)
    assert asyncio.run(_tools()['read_law']('123'))['diagnosis']['cause'] == 'provider'


def test_read_law_cache_ttl_count_bytes_and_date_isolation(monkeypatch):
    seen = _wire(monkeypatch)
    clock = [100.0]
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    monkeypatch.setattr(module, 'LAW_BODY_CACHE_ENTRIES', 2)
    reader = module.LawSearch()
    for serial, date in [('1', ''), ('1', '20260701'), ('2', ''), ('1', '')]:
        asyncio.run(reader.read(serial, effective_date=date))
    assert len(seen) == 4
    clock[0] += module.LAW_BODY_CACHE_TTL_SECONDS + 1
    asyncio.run(reader.read('1'))
    assert len(seen) == 5
    monkeypatch.setattr(module, 'LAW_BODY_CACHE_MAX_BYTES', 1)
    asyncio.run(reader.read('3'))
    asyncio.run(reader.read('3'))
    assert len(seen) == 7


@pytest.mark.parametrize('article,jo', [('2', '000200'), ('2의2', '000202')])
def test_read_law_direct_article_fallback_and_jo_remains_bounded(monkeypatch, article, jo):
    seen = []
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: 'fake-test-oc')
    monkeypatch.setattr(module, 'LAW_BODY_MAX_BYTES', 3000)
    async def public(self, url):
        assert url == module.LAW_SERVICE_URL
    monkeypatch.setattr(module._HttpReader, '_require_public_host', public)
    raw = (FIXTURES / 'body_blood_jo2.xml').read_bytes()
    if article == '2의2':
        raw = raw.replace('<조문번호>2</조문번호>'.encode(), '<조문번호>2</조문번호><조문가지번호>2</조문가지번호>'.encode())
    def respond(request):
        seen.append(dict(request.url.params))
        return httpx.Response(200, content=raw if 'JO' in request.url.params else b'x' * 3001)
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(respond), **kwargs))
    read = _tools()['read_law']
    result = asyncio.run(read('123', effective_date='20260701', article=article))
    assert result['ok'] and result['body_scope'] == 'article' and result['number'] == article
    assert 'JO' not in seen[0] and seen[1]['JO'] == jo
    assert all(row['MST'] == '123' and row['efYd'] == '20260701' for row in seen)
    monkeypatch.setattr(module, 'LAW_BODY_MAX_BYTES', 100)
    result = asyncio.run(_tools()['read_law']('123', article=article))
    assert result['diagnosis']['cause'] == 'too_large' and len(seen) == 4


def test_read_law_larger_than_search_limit_and_separate_article_date(monkeypatch):
    raw = (FIXTURES / 'body_resident.xml').read_text(encoding='utf-8').replace(
        '<조문시행일자>20261029', '<조문시행일자>20200101')
    raw = raw.replace('</조문내용>', 'x' * (module.LAW_SEARCH_MAX_BYTES + 1) + '</조문내용>', 1)
    _wire(monkeypatch, raw=raw.encode())
    result = asyncio.run(_tools()['read_law']('123', article='42'))
    assert result['ok'] and result['law']['effective_date'] == '20261029'
    assert result['effective_date'] == '20200101' and result['body_scope'] == 'full'


@pytest.mark.parametrize('case', ['normal', 'empty', 'annex_kind', 'unnumbered_annex',
                                  'broken_article', 'prologue', 'chapter'])
def test_read_law_missing_units_and_offsets_and_cache_key_removal(monkeypatch, case):
    raw = None
    if case == 'empty':
        raw = '<법령><기본정보><법령명_한글>합성 법률</법령명_한글></기본정보></법령>'.encode()
    elif case != 'normal':
        article = ('<조문단위><조문번호>1</조문번호><조문여부>조문</조문여부>'
                   '<조문내용>첫 조문 본문</조문내용></조문단위>')
        prologue = ('<조문단위><조문번호>0</조문번호><조문여부>전문</조문여부>'
                    '<조문내용>본문 한 문장.</조문내용></조문단위>')
        annex = ''
        if case in ('annex_kind', 'unnumbered_annex'):
            kind, number = ('별도', '1') if case == 'annex_kind' else ('별표', '0000')
            annex = (f'<별표><별표단위><별표구분>{kind}</별표구분><별표번호>{number}</별표번호>'
                     '<별표가지번호>0</별표가지번호><별표제목>첨부 표</별표제목>'
                     '<별표내용>첨부 본문</별표내용></별표단위></별표>')
        if case == 'broken_article':
            article += article.replace('<조문번호>1</조문번호>', '<조문번호>손상의의번호</조문번호>')
        elif case == 'prologue':
            article = prologue
        elif case == 'chapter':
            article = prologue.replace('본문 한 문장.', '제1장 총칙') + article
        raw = ('<법령><기본정보><법령명_한글>합성 법률</법령명_한글></기본정보>'
               f'<조문>{article}</조문>{annex}</법령>').encode()
    seen = _wire(monkeypatch, raw=raw)
    read = _tools()['read_law']
    if case == 'empty':
        toc = asyncio.run(read('123'))
        assert not toc['ok'] and toc['metadata_fetched'] and toc['body_fetched']
        assert toc['text_status'] == 'unavailable' and toc['diagnosis']['cause'] == 'no_text'
        assert toc['total_units'] == toc['text_units'] == toc['total_articles'] == 0
        assert toc['content'] == '' and toc['sha256'] == hashlib.sha256(b'').hexdigest()
        assert toc['law']['name'] and 'lsiSeq=123' in toc['source']['url']
        found = asyncio.run(read('123', match='없는낱말'))
        assert not found['ok'] and found['total_matches'] is None and not found['matches']
        assert found['search_scope'] == 'available_text' and not found['search_complete']
        assert '원문' in found['guidance'] and '일치 위치' not in found['guidance']
        assert found['source'] == toc['source']
        assert asyncio.run(read('123', article='999'))['diagnosis']['cause'] == 'no_text'
    elif case == 'normal':
        assert asyncio.run(read('123', article='999'))['diagnosis']['cause'] == 'not_found'
        assert asyncio.run(read('123', annex='999'))['diagnosis']['cause'] == 'not_found'
        assert asyncio.run(read('123', article='2', text_offset=10**9))['diagnosis']['cause'] == 'request'
        found = asyncio.run(read('123', match='없는낱말'))
        assert found['ok'] and found['total_matches'] == 0 and found['search_complete']
    else:
        toc = asyncio.run(read('123'))
        assert toc['ok'] and toc['total_articles'] == (2 if case == 'broken_article' else 1)
        if case in ('annex_kind', 'unnumbered_annex'):
            assert asyncio.run(read('123', article='1'))['content'] == '첫 조문 본문'
            item = toc['annexes'][0]
            assert (item['kind'], item['number']) == (kind, '0' if number == '0000' else number)
            selected = asyncio.run(read('123', annex=item['number'], annex_kind=item['kind']))
            assert selected['ok'] and selected['content'] == '첨부 본문'
            assert ('별표 (번호 없음)' if case == 'unnumbered_annex' else '별도 1') in toc['content']
            monkeypatch.setattr(module, 'LAW_TEXT_WINDOW', 3)
            first = asyncio.run(read('123', annex=item['number'], annex_kind=item['kind']))
            second = asyncio.run(read(**{key: value for key, value in first['continuation'].items() if key != 'tool'}))
            assert first['continuation']['annex'] == item['number']
            assert first['continuation']['annex_kind'] == kind
            assert first['content'] + second['content'] == selected['content']
            assert first['sha256'] == second['sha256'] == selected['sha256']
        elif case == 'broken_article':
            assert toc['text_status'] == 'partial' and toc['text_units'] == 1
            assert [(u['kind'], u['number'], u['text_available']) for u in toc['unavailable_units']] == [
                ('article', '손상의의번호', False)]
            assert asyncio.run(read('123', article='1'))['content'] == '첫 조문 본문'
            found = asyncio.run(read('123', match='본문'))
            assert found['total_matches'] == 1 and not found['search_complete']
        elif case == 'prologue':
            found = asyncio.run(read('123', match='본문'))
            hit = found['matches'][0]
            selected = asyncio.run(read('123', article=hit['number'], text_offset=hit['text_offset']))
            assert selected['content'] == '본문 한 문장.' and '전문' in toc['content']
            assert selected['sha256'] == hit['sha256'] == hashlib.sha256(selected['content'].encode()).hexdigest()
        else:
            assert [u['number'] for u in toc['articles']] == ['1']
            assert asyncio.run(read('123', match='총칙'))['total_matches'] == 0
        assert toc['source'] == asyncio.run(read('123'))['source']
    assert len(seen) == 1
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: '')
    assert asyncio.run(read('123', article='2'))['diagnosis']['cause'] == 'agency_key'
    assert len(seen) == 1


def test_read_law_real_mcp_schema(monkeypatch):
    from mcp.server.fastmcp import FastMCP
    _wire(monkeypatch)
    mcp = FastMCP('law-contract')
    module.register_law_search_tool(mcp, SimpleNamespace())
    tools = asyncio.run(mcp.list_tools())
    schema = next(t.inputSchema for t in tools if t.name == 'read_law')
    assert set(schema['properties']) == {'law_serial', 'effective_date', 'article', 'annex', 'annex_kind', 'match', 'text_offset'}
    result = asyncio.run(mcp.call_tool('read_law', {'law_serial': '123', 'article': '2'}))[1]
    assert result['ok'] and result['body_fetched']


def _regulations(monkeypatch, transform=lambda raw: raw):
    from dataportal_search.mcp.regulation_search import RegulationSearch
    seen = []
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: 'fake-test-oc')
    async def public(self, url):
        assert url in (module.LAW_SEARCH_URL, module.LAW_SERVICE_URL)
    monkeypatch.setattr(module._HttpReader, '_require_public_host', public)
    def respond(request):
        seen.append(request)
        target = request.url.params['target']
        stem = {'admrul': 'admrul', 'ordin': 'ordin', 'eflaw': 'body_blood'}[target]
        filename = (stem + ('_body' if request.url.path.endswith('lawService.do') else '_list') + '.xml') if target != 'eflaw' else 'body_blood.xml'
        raw = transform((FIXTURES / filename).read_text(encoding='utf-8'))
        return httpx.Response(200, text=raw)
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: _HTTP_CLIENT(transport=httpx.MockTransport(respond), **kwargs))
    shared = module.LawSearch()
    return RegulationSearch(shared), shared, seen


@pytest.mark.parametrize('corpus,query,serial,param', [
    ('administrative_rule', '통신판매업', '2100000210381', 'ID'),
    ('ordinance', '검정고시', '2107791', 'MST'),
])
def test_regulation_list_reference_body_windows_and_match(monkeypatch, corpus, query, serial, param):
    reader, shared, seen = _regulations(monkeypatch)
    found = asyncio.run(reader.search(query, corpus, scope='body', page_size=1))
    row = found['rows'][0]
    assert row['serial'] == serial and row['regulation_ref'] == corpus + ':' + serial
    assert 'OC' not in str(found) and 'http://' not in row['source_url']
    assert found['body_fetched'] is False and found['more'] and found['next_page'] == 2
    assert seen[0].url.params['search'] == '2' and seen[0].url.params['nw'] == '1'
    monkeypatch.setattr(module, 'LAW_TEXT_WINDOW', 120)
    parts, offset, hashes = [], 0, set()
    while offset is not None:
        result = asyncio.run(reader.read(row['regulation_ref'], text_offset=offset))
        parts.append(result['content'])
        hashes.add(result['sha256'])
        if result['next_offset'] is not None:
            assert result['continuation']['tool'] == 'read_regulation'
        offset = result['next_offset']
    assert len(parts) > 1 and len(hashes) == 1
    assert hashes == {hashlib.sha256(''.join(parts).encode()).hexdigest()}
    assert len(seen) == 2 and seen[1].url.params[param] == serial
    assert all(request.url.params['OC'] == 'fake-test-oc' and 'serviceKey' not in request.url.params for request in seen)
    assert len(shared.bodies) == 1 and result['source']['retrieved_at']
    assert '담당자명' not in str(result) and '비투영개인명' not in str(result)
    assert '판정하지 않는다' in result['note']
    matches = asyncio.run(reader.read(row['regulation_ref'], match=query))
    hit = matches['matches'][0]
    window = asyncio.run(reader.read(row['regulation_ref'], text_offset=hit['text_offset']))
    assert window['sha256'] == hit['sha256'] and matches['total_matches'] > 0
    if corpus == 'administrative_rule':
        assert not result['articles']
        with pytest.raises(PublicApiError, match='match'):
            asyncio.run(reader.read(row['regulation_ref'], article='제3조'))
    else:
        article = asyncio.run(reader.read(row['regulation_ref'], article='제3조'))
        assert '제3조' in article['content']


@pytest.mark.parametrize('kwargs', [
    {'corpus': 'admrul'}, {'corpus': 'administrative_rule', 'jurisdiction': '경기'},
    {'corpus': 'ordinance', 'jurisdiction': '수원시'}, {'corpus': 'ordinance', 'jurisdiction': '외국'},
    {'corpus': 'ordinance', 'status': 'history'}, {'corpus': 'ordinance', 'scope': 'bad'},
    {'corpus': 'ordinance', 'page': 0}, {'corpus': 'ordinance', 'page': 1001},
    {'corpus': 'ordinance', 'page_size': 101}, {'corpus': 'ordinance', 'page': True},
])
def test_regulation_invalid_search_is_rejected_before_key_or_transport(monkeypatch, kwargs):
    reader, _, seen = _regulations(monkeypatch)
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: pytest.fail('invalid input read key'))
    with pytest.raises(PublicApiError):
        asyncio.run(reader.search('규정', **kwargs))
    assert not seen


@pytest.mark.parametrize('ref,kwargs', [
    ('https://law.go.kr/a', {}), ('eflaw:1', {}), ('ordinance:1?OC=x', {}),
    ('ordinance:1', {'article': '제3조', 'match': '값'}), ('ordinance:1', {'text_offset': -1}),
    ('ordinance:1', {'match': '값', 'text_offset': 1}), ('ordinance:1', {'article': 'bad'}),
])
def test_regulation_invalid_read_is_rejected_before_key_or_transport(monkeypatch, ref, kwargs):
    reader, _, seen = _regulations(monkeypatch)
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: pytest.fail('invalid input read key'))
    with pytest.raises(PublicApiError):
        asyncio.run(reader.read(ref, **kwargs))
    assert not seen


@pytest.mark.parametrize('case', ['broken_article', 'empty'])
def test_regulation_unreadable_units_keep_other_text(monkeypatch, case):
    def transform(raw):
        return ('<LawService><자치법규기본정보><자치법규명>합성 규정</자치법규명>'
                '</자치법규기본정보>' + ('' if case == 'empty' else
                '<조문><조><조문여부>Y</조문여부><조문번호>000100</조문번호>'
                '<조내용>정상 본문</조내용></조><조><조문여부>Y</조문여부>'
                '<조문번호>손상</조문번호><조내용>읽지 못할 단위</조내용></조></조문>') + '</LawService>')
    reader, _, seen = _regulations(monkeypatch, transform)
    result = asyncio.run(reader.read('ordinance:1'))
    assert result['metadata_fetched'] and result['body_fetched']
    if case == 'empty':
        assert not result['ok'] and result['text_status'] == 'unavailable' and result['total_units'] == 0
    else:
        assert result['ok'] and result['text_status'] == 'partial' and result['text_units'] == 1
        assert result['content'] == '정상 본문\n\n'
        assert [(u['number'], u['text_available']) for u in result['unavailable_units']] == [('손상', False)]
        assert asyncio.run(reader.read('ordinance:1', article='1'))['content'] == '정상 본문'
    assert len(seen) == 1


def test_regulation_jurisdiction_mismatch_and_page_local_filter(monkeypatch):
    reader, _, seen = _regulations(monkeypatch)
    result = asyncio.run(reader.search('검정고시', 'ordinance', jurisdiction='경기'))
    assert seen[0].url.params['org'] == '6410000'
    assert result['jurisdiction_check'] == 'mismatch' and result['excluded_mismatches'] == 1
    assert [row['agency'] for row in result['rows']] == ['경기도'] and result['total'] == 2
    result = asyncio.run(reader.search('검정고시', 'ordinance', jurisdiction='서울특별시교육청'))
    assert seen[1].url.params['org'] == '7010000' and 'sborg' not in seen[1].url.params
    assert [row['agency'] for row in result['rows']] == ['서울특별시교육청']
    assert 'org 실조회 확인' in result['jurisdiction_note']
    result = asyncio.run(reader.search('검정고시', 'ordinance', jurisdiction='경기도 수원시'))
    assert not result['rows'] and result['received_rows'] == 2 and result['total'] == 2
    async def org_page(params):
        assert params['org'] == '6410000' and 'sborg' not in params
        return (FIXTURES / 'ordin_list_org.xml').read_text(encoding='utf-8')
    monkeypatch.setattr(reader.shared, 'fetch', org_page)
    result = asyncio.run(reader.search('수수료', 'ordinance', jurisdiction='경기 가평군', page_size=5))
    assert result['jurisdiction_check'] == 'matched' and result['total'] == 66
    assert [row['agency'] for row in result['rows']] == ['경기도 가평군'] and result['next_page'] == 2


@pytest.mark.parametrize('jurisdiction,agency,code', [
    ('경기교육청', '경기도교육청', '7530000'),
    ('강원특별자치도교육청', '강원특별자치도교육청', ''),
    ('전북교육청', '전북특별자치도교육청', ''),
    ('광주', '(구)광주광역시', '6290000'),
    ('전남교육청', '(구)전라남도교육청', '8490000'),
])
def test_regulation_jurisdiction_education_codes_and_former_agencies(monkeypatch, jurisdiction, agency, code):
    reader, _, seen = _regulations(monkeypatch, lambda raw: raw.replace('경기도', agency))
    result = asyncio.run(reader.search('학교', 'ordinance', jurisdiction=jurisdiction))
    assert seen[0].url.params.get('org', '') == code
    assert 'sborg' not in seen[0].url.params
    assert [row['agency'] for row in result['rows']] == [agency]
    assert result['excluded_mismatches'] == 1 and result['total'] == 2
    if not code:
        assert 'org' not in seen[0].url.params
        assert '코드 미확인, 받은 쪽 안에서만 거름' in result['jurisdiction_note']
    else:
        assert 'org 실조회 확인' in result['jurisdiction_note']
    if agency.startswith('(구)'):
        assert '기관명이 (구) 표기: 통합·명칭 변경 전 기관일 수 있음, 현행 기관의 규정은 확인 필요' in result['jurisdiction_note']


@pytest.mark.parametrize('code,ok', [('00', True), ('99', False)])
def test_regulation_provider_error_is_not_zero_results(monkeypatch, code, ok):
    reader, _, _ = _regulations(monkeypatch)
    async def fetch(params):
        return f'<OrdinSearch><resultCode>{code}</resultCode><totalCnt>0</totalCnt></OrdinSearch>'
    monkeypatch.setattr(reader.shared, 'fetch', fetch)
    if ok:
        result = asyncio.run(reader.search('규정', 'ordinance'))
        assert result['ok'] and result['total'] == 0
    else:
        with pytest.raises(PublicApiError) as exc:
            asyncio.run(reader.search('규정', 'ordinance'))
        assert exc.value.cause == 'provider'


def test_regulation_corpus_cache_collision_total_budget_ttl_and_rate(monkeypatch):
    reader, shared, seen = _regulations(monkeypatch)
    first = asyncio.run(reader.read('administrative_rule:123'))
    second = asyncio.run(reader.read('ordinance:123'))
    assert first['regulation']['name'] != second['regulation']['name']
    assert asyncio.run(reader.read('administrative_rule:123'))['source'] == first['source']
    assert len(seen) == len(shared.bodies) == 2
    monkeypatch.setattr(module, 'LAW_BODY_CACHE_ENTRIES', 2)
    asyncio.run(shared.read('123'))
    assert len(shared.bodies) == 2 and len(seen) == 3
    asyncio.run(reader.read('ordinance:123'))
    assert len(seen) == 4  # eflaw도 같은 최근 2건 예산을 소비한다.
    shared.bodies[('regulation', 'ordinance', '123')]['stored_at'] -= module.LAW_BODY_CACHE_TTL_SECONDS + 1
    asyncio.run(reader.read('ordinance:123'))
    assert len(seen) == 5
    monkeypatch.setattr(module, 'LAW_BODY_CACHE_MAX_BYTES', 1)
    asyncio.run(reader.read('ordinance:123'))
    asyncio.run(reader.read('ordinance:123'))
    assert not shared.bodies
    shared.window = [module.time.monotonic()] * 30
    with pytest.raises(PublicApiError) as exc:
        asyncio.run(reader.search('규정', 'ordinance'))
    assert exc.value.cause == 'limit'


@pytest.mark.parametrize('missing_annex', [False, True])
def test_regulation_explicit_article_format_annex_and_bounded_matches(monkeypatch, missing_annex):
    # 구조·상한 반례용 합성 확장이다. 기관에서 조문형식 Y·별표를 관측했다는 뜻은 아니다.
    def extend(raw):
        raw = raw.replace('<조문형식여부>N</조문형식여부>', '<조문형식여부>Y</조문형식여부>')
        start, end = raw.index('<조문내용>'), raw.index('</조문내용>')
        raw = raw[:start] + '<조문내용>제3조(시험)\n' + '기준 ' * 60 + raw[end:]
        annexes = '<별표><별표번호>1</별표번호><별표제목>기준표</별표제목><별표내용>표의 글</별표내용></별표>'
        if missing_annex:
            annexes += ('<별표><별표번호>2</별표번호><별표제목>그림표</별표제목></별표>'
                        '<별표><별표번호>3</별표번호><별표제목>긴 표</별표제목><별표내용>' +
                        '긴글' * 2200 + '</별표내용></별표>')
        return raw.replace('</AdmRulService>', annexes + '</AdmRulService>')
    reader, _, seen = _regulations(monkeypatch, extend)
    result = asyncio.run(reader.read('administrative_rule:1', article='제3조'))
    assert result['articles'][0]['number'] == '3' and '시험' in result['content']
    whole = asyncio.run(reader.read('administrative_rule:1'))
    assert whole['annexes'][0]['title'] == '기준표' and '표의 글' in whole['content']
    found = asyncio.run(reader.read('administrative_rule:1', match='기준'))
    assert found['total_matches'] == 60 and len(found['matches']) == 40 and found['omitted_matches'] == 20
    assert len(seen) == 1
    absent = asyncio.run(reader.read('administrative_rule:1', match='없음'))
    assert absent['total_matches'] == 0 and absent['search_complete'] is (not missing_annex)
    with pytest.raises(PublicApiError):
        asyncio.run(reader.read('administrative_rule:1', text_offset=10**9))
    if missing_annex:
        assert whole['ok'] and whole['text_status'] == 'partial' and whole['metadata_fetched']
        assert whole['total_annexes'] == 3 and whole['text_units'] == whole['total_units'] - 1
        missing = whole['unavailable_units']
        assert [(u['kind'], u['number'], u['title'], u['text_available']) for u in missing] == [
            ('annex', '2', '그림표', False)]
        assert [u['number'] for u in whole['annexes']] == ['1', '2', '3']
        second = asyncio.run(reader.read('administrative_rule:1', text_offset=whole['next_offset']))
        # 제목 대체 문자열도 기존 offset/hash에 속하므로 바꾸지 않는다.
        text = whole['content'] + second['content']
        assert text.endswith('표의 글\n\n그림표\n\n' + '긴글' * 2200)
        assert whole['sha256'] == second['sha256'] == hashlib.sha256(text.encode()).hexdigest()
        assert found['search_scope'] == 'available_text' and not found['search_complete']
        assert found['matches'][0]['match_offset'] == text.index('기준')
        assert found['matches'][0]['sha256'] == whole['sha256']
        title = asyncio.run(reader.read('administrative_rule:1', match='그림표'))
        assert title['total_matches'] == 0 and not title['search_complete'] and '원문' in title['guidance']
        assert result['text_status'] == 'available' and not result['unavailable_units']


def test_regulation_missing_key_and_transport_size_redaction(monkeypatch):
    reader, _, seen = _regulations(monkeypatch, lambda raw: raw.replace('평생교육과', 'fake-test-oc'))
    result = asyncio.run(reader.read('ordinance:1'))
    assert 'fake-test-oc' not in str(result) and '[redacted]' in str(result)
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: '')
    with pytest.raises(PublicApiError) as exc:
        asyncio.run(reader.read('ordinance:1'))
    assert exc.value.cause == 'agency_key' and len(seen) == 1
    monkeypatch.setattr(module, 'resolve_agency_key', lambda *args: 'fake-test-oc')
    monkeypatch.setattr(module, 'LAW_BODY_MAX_BYTES', 10)
    with pytest.raises(PublicApiError) as exc:
        asyncio.run(reader.read('ordinance:2'))
    assert exc.value.cause == 'too_large'


@pytest.mark.parametrize('corpus,tag', [('administrative_rule', '조문내용'), ('ordinance', '조내용')])
def test_regulation_4000_character_full_text_window(monkeypatch, corpus, tag):
    reader, _, seen = _regulations(monkeypatch, lambda raw: raw.replace(f'<{tag}>', f'<{tag}>' + '긴글' * 2200, 1))
    first = asyncio.run(reader.read(corpus + ':1'))
    assert len(first['content']) == first['next_offset'] == 4000
    second = asyncio.run(reader.read(corpus + ':1', text_offset=first['next_offset']))
    assert first['sha256'] == second['sha256'] and second['next_offset'] is None and len(seen) == 1
