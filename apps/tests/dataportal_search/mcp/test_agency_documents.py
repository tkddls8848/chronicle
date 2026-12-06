"""기관 페이지 결속·첨부 선택·리다이렉트 경계. 외부 네트워크는 쓰지 않는다."""
import asyncio
import io
import zipfile

import httpx
import pytest

from dataportal_search.mcp.agency_documents import AgencyDocuments, checked_url
from dataportal_search.mcp.publicapi.models import PublicApiError


@pytest.mark.parametrize('kind', ['hwpx', 'pptx'])
def test_discovered_attachment_is_bound_and_read_with_provenance(monkeypatch, kind):
    reader = AgencyDocuments()
    seen = []
    async def fetch(url, host, **kwargs):
        seen.append(url)
        if url.endswith('/page'):
            return url, f'''<a href="javascript:boardDownload('/file;jsessionid=secret','/count')">report.{kind}</a><a href="http://127.0.0.1/a">bad</a><a href="javascript:x()">js</a>'''.encode(), 'text/html'
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('ppt/slides/slide1.xml' if kind == 'pptx' else 'Contents/section0.xml',
                             '<p><t>station</t><tc><t>12</t></tc></p>')
        return url, stream.getvalue(), 'application/octet-stream'
    monkeypatch.setattr(reader, 'fetch', fetch)
    async def scenario():
        page = await reader.read('fileData_csv:1', 'https://agency.go.kr/page')
        assert len(page['links']) == 1
        token = page['links'][0]['link_id']
        with pytest.raises(PublicApiError):
            await reader.read('fileData_csv:2', 'https://agency.go.kr/page', token)
        result = await reader.read('fileData_csv:1', 'https://agency.go.kr/page', token)
        assert result['ok'] and 'station' in result['content'] and '12' in result['content']
        assert result['source']['format'] == kind and result['source']['sha256']
        if kind == 'pptx':
            assert result['content'].startswith('[쪽 1]\n')
        assert result['source']['url'] == 'https://agency.go.kr/file'
        await reader.read('fileData_csv:1', 'https://agency.go.kr/page', token)
        assert len(seen) == 2
    asyncio.run(scenario())


@pytest.mark.parametrize('url', ['file:///a', 'https://user:pass@agency.go.kr/a',
    'https://agency.go.kr:444/a', 'https://evil.go.kr/a', 'https://agency.go.kr/a?serviceKey=secret',
    'https://agency.go.kr/a?%4f%43=secret'])
def test_rejects_unbound_or_credential_urls(url):
    with pytest.raises((PublicApiError, ValueError)):
        checked_url(url, 'agency.go.kr')


def test_redirect_checked_before_next_request_and_no_cookie(monkeypatch):
    from dataportal_search.mcp import agency_documents as module
    seen = []
    def respond(request):
        seen.append(request)
        return httpx.Response(302, headers={'location': 'http://127.0.0.1/private', 'set-cookie': 'secret=x'})
    factory = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kwargs: factory(transport=httpx.MockTransport(respond), **kwargs))
    async def dns(self, url):
        pass
    monkeypatch.setattr(module._HttpReader, '_require_public_host', dns)
    async def scenario():
        with pytest.raises(PublicApiError):
            await AgencyDocuments().fetch('https://agency.go.kr/page', 'agency.go.kr')
    asyncio.run(scenario())
    assert len(seen) == 1 and 'cookie' not in seen[0].headers and 'authorization' not in seen[0].headers


@pytest.mark.parametrize('root,target,allowed', [
    ('https://www.agency.go.kr/page?q=1', 'https://agency.go.kr/page?q=1', True),
    ('https://agency.go.kr/page?q=1', 'https://www.agency.go.kr:443/page?q=1', True),
    ('https://www.agency.go.kr/page?q=1', 'https://sub.agency.go.kr/page?q=1', False),
    ('https://www.agency.go.kr/page?q=1', 'http://agency.go.kr/page?q=1', False),
    ('https://www.agency.go.kr/page?q=1', 'https://agency.go.kr/other?q=1', False),
    ('https://www.agency.go.kr/page?q=1', 'https://agency.go.kr/page?q=2', False),
    ('https://www.agency.go.kr/page?q=1', 'https://user@agency.go.kr/page?q=1', False),
    ('https://www.agency.go.kr/page?q=1', 'https://agency.go.kr:444/page?q=1', False),
    ('http://www.agency.go.kr/page?q=1', 'https://agency.go.kr/page?q=1', False),
])
@pytest.mark.parametrize('expected_document', [False, True], ids=['agency-root', 'response-link'])
def test_root_www_redirect_and_links_bound_to_final_host(monkeypatch, root, target, allowed, expected_document):
    from urllib.parse import urlsplit
    from dataportal_search.mcp import agency_documents as module
    reader = AgencyDocuments()
    if expected_document:
        monkeypatch.setattr(module, 'document_signature', lambda data: True)
        async def extract(*args, **kwargs):
            return {'pages': ['attachment'], 'format': 'hwpx'}
        monkeypatch.setattr(module, 'extract_document', extract)
    seen, checked = [], []
    final_host = urlsplit(target).hostname
    def respond(request):
        url = str(request.url)
        seen.append(url)
        assert 'cookie' not in request.headers and 'authorization' not in request.headers
        if len(seen) == 1:
            return httpx.Response(302 if expected_document else 308, headers={'location': target, 'set-cookie': 'secret=x'})
        if request.url.path == '/back':
            return httpx.Response(308, headers={'location': root})
        if request.url.path == '/next':
            return httpx.Response(200, text='attachment', headers={'content-type': 'text/plain'})
        return httpx.Response(200, text=f'<a href="/next">next</a><a href="/back">back</a>'
            f'<a href="https://{urlsplit(root).hostname}/old">old</a>', headers={'content-type': 'text/html'})
    factory = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kw: factory(transport=httpx.MockTransport(respond), **kw))
    async def dns(self, url):
        checked.append(url)
    monkeypatch.setattr(module._HttpReader, '_require_public_host', dns)
    async def scenario():
        if not allowed:
            with pytest.raises(PublicApiError):
                await reader.read('openapi_link:1', root, expected_document=expected_document)
            assert len(seen) == 1
            return
        page = await reader.read('openapi_link:1', root, expected_document=expected_document)
        assert page['source']['original_url'] == root
        assert page['source']['url'] == target
        if expected_document:
            assert page['ok'] and 'attachment' in page['content']
            assert len(seen) == 2
            return
        assert len(page['links']) == 2
        assert all(urlsplit(row['url']).hostname == final_host for row in page['links'])
        token = page['links'][0]['link_id']
        for sid, start in [('openapi_link:2', root), ('openapi_link:1', target)]:
            with pytest.raises(PublicApiError):
                await reader.read(sid, start, token)
        result = await reader.read('openapi_link:1', root, token)
        assert result['content'] == 'attachment'
        assert urlsplit(result['source']['url']).hostname == final_host
        with pytest.raises(PublicApiError):
            await reader.read('openapi_link:1', root, page['links'][1]['link_id'])
        assert len(seen) == 4
    asyncio.run(scenario())
    assert [str(httpx.URL(url)) for url in checked] == seen


@pytest.mark.parametrize('expected_document', [False, True])
def test_root_www_redirect_is_rejected_after_first_get(monkeypatch, expected_document):
    from dataportal_search.mcp import agency_documents as module
    seen = []
    def respond(request):
        seen.append(str(request.url))
        target = '/next' if len(seen) == 1 else 'https://www.agency.go.kr/next'
        return httpx.Response(308, headers={'location': target})
    factory = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kw: factory(transport=httpx.MockTransport(respond), **kw))
    async def dns(self, url):
        pass
    monkeypatch.setattr(module._HttpReader, '_require_public_host', dns)
    async def scenario():
        with pytest.raises(PublicApiError):
            await AgencyDocuments().read('fileData_csv:1', 'https://agency.go.kr/page', expected_document=expected_document)
    asyncio.run(scenario())
    assert seen == ['https://agency.go.kr/page', 'https://agency.go.kr/next']


@pytest.mark.parametrize('file_info,agency_source,origin', [
    ({}, {'url': 'https://agency.go.kr/page', 'origin': 'portal_info_url',
          'purpose': 'external_document', 'validation': 'agency-source-v1'}, 'agency_source'),
    ({'delivery': 'agency', 'agency_url': 'https://agency.go.kr/file'},
     {'url': 'https://other.go.kr/page', 'origin': 'portal_info_url', 'purpose': 'external_document'}, 'file_info'),
    ({}, {}, ''),
])
def test_search_detail_start_address_and_file_priority(monkeypatch, file_info, agency_source, origin):
    from types import SimpleNamespace
    from mcp.server.fastmcp import FastMCP
    from dataportal_search.mcp.agency_documents import register_agency_tool
    seen, ledger = [], []
    async def canonical(sid):
        return sid
    async def detail(sid):
        return {'file_info': file_info, 'agency_source': agency_source, 'ignored': {'url': 'https://wrong.go.kr/'}}
    async def fetch(self, url, host, **kwargs):
        seen.append((url, host, kwargs.get('root_request')))
        return url, b'<html>body<a href="https://other.go.kr/no">bad</a><a href="/yes">good</a></html>', 'text/html'
    monkeypatch.setattr(AgencyDocuments, 'fetch', fetch)
    api = SimpleNamespace(canonical_service_id=canonical, service_detail=detail,
        _ledger=SimpleNamespace(record=lambda *args, **kw: ledger.append(args)), ledger_book=lambda *args: 'book')
    mcp = FastMCP('test')
    register_agency_tool(mcp, api)
    _, result = asyncio.run(mcp.call_tool('read_agency_document', {'service_id': 'openapi_link:1'}))
    if origin:
        assert result['ok'] and result['start_origin'] == origin
        expected = file_info['agency_url'] if origin == 'file_info' else agency_source['url']
        assert seen == [(expected, 'agency.go.kr', True)] and len(ledger) == 1
        assert [row['url'] for row in result['links']] == ['https://agency.go.kr/yes']
    else:
        assert result['diagnosis']['cause'] == 'no_agency_url' and not seen and not ledger


def test_pdf_timeout_preserves_pages_and_download_for_resume(monkeypatch):
    from dataportal_search.mcp import agency_pdf
    reader = AgencyDocuments()
    downloads, extracts = [], []
    async def fetch(url, host, **kwargs):
        downloads.append(url)
        return url, b'%PDF-fake', 'application/pdf'
    async def extract(data, limits, **kwargs):
        page = kwargs['page_start']
        extracts.append(page)
        if page == 2 and extracts.count(2) == 1:
            return {'error': 'timeout'}
        return {'pages': [f'body{page}'], 'total_pages': 3}
    monkeypatch.setattr(reader, 'fetch', fetch)
    monkeypatch.setattr(agency_pdf, 'extract_document', extract)
    async def scenario():
        result = await reader.read('s', 'https://agency.go.kr/file', page_count=3)
        assert result['status'] == 'partial'
        assert result['progress']['completed_pages'] == [1, 3]
        assert result['progress']['failed_pages'] == [{'page': 2, 'cause': 'timeout'}]
        assert not result['progress']['document_complete']
        again = await reader.read('s', 'https://agency.go.kr/file', page_count=3)
        assert again['download_cache_hit'] and extracts == [1, 2, 3]
        fixed = await reader.read('s', 'https://agency.go.kr/file', page_count=3, retry_failed=True)
        assert fixed['progress']['document_complete'] and extracts == [1, 2, 3, 2]
        assert len(downloads) == 1
        assert '[쪽 2]' in fixed['content']
    asyncio.run(scenario())


@pytest.mark.parametrize('first', [None, 1], ids=['whole-document', 'page-range'])
def test_pdf_processing_returns_without_waiting_and_does_not_duplicate_job(monkeypatch, first):
    from dataportal_search.mcp import agency_pdf
    reader = agency_pdf.PdfReads(AgencyDocuments().limits, wait_seconds=0.05)
    async def scenario():
        release = asyncio.Event()
        calls = []
        async def extract(*args, **kwargs):
            calls.append(kwargs['page_start'])
            await release.wait()
            return {'pages': [''], 'total_pages': 1, 'error': 'no_text'}
        monkeypatch.setattr(agency_pdf, 'extract_document', extract)
        reader.put('k', {'sha256': 'hash'}, b'%PDF')
        initial = await reader.read('k', first, 1, 0, '')
        second = await reader.read('k', first, 1, 0, '')
        assert initial['status'] == second['status'] == 'processing'
        assert initial['job_id'] == second['job_id'] and calls == [1]
        release.set()
        await reader.entries['k']['task']
        final = await reader.read('k', 1, 1, 0, 'missing')
        assert final['progress']['completed_pages'] == [1] and final['match_found'] is False
    asyncio.run(scenario())


def test_page_range_request_runs_ahead_of_whole_document_match():
    """쪽 수가 큰 문서에서 전체 match 작업이 느려도 명시한 쪽 범위는 그 쪽부터 읽고, 완료 쪽은 재추출하지 않는다."""
    from dataportal_search.mcp.agency_pdf import PdfReads
    calls = []
    gate = asyncio.Event()

    async def extract(data, limits, **kwargs):
        page = kwargs['page_start']
        calls.append(page)
        if page < 100:
            await gate.wait()  # 앞쪽이 느린 문서: 전체 작업은 여기서 막혀 있다
        return {'pages': ['target' if page in (441, 500) else 'ordinary'], 'total_pages': 600}

    async def scenario():
        reader = PdfReads(AgencyDocuments().limits, extract=extract, wait_seconds=1.0)
        reader.put('k', {'sha256': 'hash'}, b'%PDF')
        whole = await reader.read('k', None, 5, 0, 'target')
        assert whole['status'] == 'processing' and whole['progress']['retry_after_seconds'] > 0
        ranged = await reader.read('k', 440, 3, 0, '')
        # 전체 작업이 아직 1쪽에 막혀 있어도 요청한 쪽이 바로 온다
        assert ranged['progress']['completed_pages'] == [440, 441, 442]
        assert ranged['status'] == 'available' and '[쪽 441]' in ranged['content']
        assert ranged['progress']['ready_ranges'] == [[440, 442]]
        again = await reader.read('k', 440, 3, 0, '')
        assert again['progress']['completed_pages'] == [440, 441, 442] and calls.count(441) == 1
        # 끝난 우선 작업은 치워지고 같은 범위를 반복해도 쪽을 다시 읽지 않는다
        assert [j['task'] for j in reader.entries['k']['jobs']] == [reader.entries['k']['task']]
        gate.set()
        await reader.entries['k']['task']
        # 전체 작업은 이미 읽은 쪽을 건너뛰고 결과는 쪽 범위 요청이 없을 때와 같다
        assert calls.count(441) == 1 and sorted(set(calls)) == list(range(1, 601))
        final = await reader.read('k', None, 5, 0, 'target')
        assert final['search_complete'] and final['matched_pages'] == [441, 500]
    asyncio.run(scenario())


def test_whole_document_match_alone_keeps_page_order_and_single_job():
    from dataportal_search.mcp.agency_pdf import PdfReads
    calls = []

    async def extract(data, limits, **kwargs):
        calls.append(kwargs['page_start'])
        await asyncio.sleep(0.01)
        return {'pages': ['ordinary'], 'total_pages': 30}

    async def scenario():
        reader = PdfReads(AgencyDocuments().limits, extract=extract, wait_seconds=0.05)
        reader.put('k', {'sha256': 'hash'}, b'%PDF')
        first = await reader.read('k', None, 5, 0, 'x')
        second = await reader.read('k', None, 5, 0, 'x')
        assert first['status'] == second['status'] == 'processing' and first['job_id'] == second['job_id']
        assert len(reader.entries['k']['jobs']) == 1
        await reader.entries['k']['task']
        assert calls == list(range(1, 31))
    asyncio.run(scenario())


@pytest.mark.parametrize('body', [b'{"dmMessage":{"code":"EFWSV00001"}}', b'<html>download unavailable</html>'])
def test_response_attachment_non_document_is_provider_error(monkeypatch, body):
    reader = AgencyDocuments()
    async def fetch(url, host, **kwargs): return url, body, 'application/octet-stream'
    monkeypatch.setattr(reader, 'fetch', fetch)
    result = asyncio.run(reader.read('s', 'https://8.8.8.8/file.pdf', expected_document=True))
    assert not result['ok'] and result['diagnosis']['cause'] == 'provider'
    assert body.decode()[:30] in result['diagnosis']['response_head']


def test_agency_pdf_match_searches_whole_document_and_continues_passages(monkeypatch):
    from dataportal_search.mcp import agency_pdf
    reader = AgencyDocuments()
    extracted = []
    async def fetch(url, host, **kwargs): return url, b'%PDF-fake', 'application/pdf'
    async def extract(data, limits, **kwargs):
        page = kwargs['page_start']
        extracted.append(page)
        return {'pages': [('target ' + 'context ' * 400) if page in (12, 14) else 'ordinary'], 'total_pages': 14}
    monkeypatch.setattr(reader, 'fetch', fetch)
    monkeypatch.setattr(agency_pdf, 'extract_document', extract)
    async def scenario():
        first = await reader.read('s', 'https://8.8.8.8/file', match='target')
        assert first['matched_pages'] == [12, 14] and first['search_complete']
        assert first['page_range'][0] <= 12 <= first['page_range'][1]
        assert first['next_offset'] is not None
        second = await reader.read('s', 'https://8.8.8.8/file', match='target', offset=first['next_offset'])
        assert 'target' in second['content'] and second['text_sha256'] == first['text_sha256']
        assert second['page_range'][0] <= 14 <= second['page_range'][1]
        assert extracted == list(range(1, 15))
        limited = await reader.read('s', 'https://8.8.8.8/file', match='target', page_start=1, page_count=5)
        assert limited['matched_pages'] == [] and not limited['search_complete']
    asyncio.run(scenario())


@pytest.mark.parametrize('url', ['http://127.0.0.1/file.pdf', 'http://10.0.0.1/file.pdf', 'http://[::1]/file.pdf'])
def test_attachment_public_ip_check_precedes_transport(monkeypatch, url):
    from dataportal_search.mcp import agency_documents as module
    seen = []
    factory = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, 'AsyncClient', lambda **kw: factory(
        transport=httpx.MockTransport(lambda request: seen.append(request)), **kw))
    async def scenario():
        with pytest.raises(PublicApiError):
            await AgencyDocuments().read('s', url)
    asyncio.run(scenario())
    assert not seen


@pytest.mark.parametrize('cause', ['pages_limit', 'encrypted', 'unpacked_limit', 'text_limit'])
def test_whole_document_resource_failure_stops_without_repeated_parsing(cause):
    from dataportal_search.mcp.agency_pdf import PdfReads
    calls = []
    async def extract(*args, **kwargs):
        calls.append(kwargs['page_start'])
        return {'error': cause}
    reader = PdfReads(AgencyDocuments().limits, extract=extract)
    reader.put('k', {'sha256': 'hash'}, b'%PDF')
    async def scenario():
        first = await reader.read('k', None, 5, 0, 'target')
        again = await reader.read('k', None, 5, 0, 'target')
        assert not first['search_complete'] and not again['search_complete']
        assert first['progress']['failed_pages'] == [{'page': 1, 'cause': cause}]
        assert calls == [1]
    asyncio.run(scenario())


# 정적 HTML만 읽혔을 때 본문이 스크립트로 그려질 수 있는지 알리는 구조 판정(사이트와 무관하게 글 길이·스크립트 수만 본다).
ARTICLE = '<p>' + '지원 대상과 신청 방법을 안내합니다. ' * 40 + '</p>'
RENDER_CASES = [
    ('script-shell', '<html><body><div id="app"></div><script src="/app.js"></script></body></html>', True),
    ('menu-only-with-scripts', '<html><body><ul><li>홈</li><li>소개</li></ul><script>render()</script><script src="/a.js"></script></body></html>', True),
    ('static-article-with-script', f'<html><body>{ARTICLE}<script>track()</script></body></html>', False),
    ('empty-without-script', '<html><body><div></div></body></html>', False),
]


@pytest.mark.parametrize('case,html,expected', RENDER_CASES, ids=[row[0] for row in RENDER_CASES])
def test_static_html_without_body_text_but_with_scripts_reports_js_rendering_possible(monkeypatch, case, html, expected):
    reader = AgencyDocuments()
    async def fetch(url, host, **kwargs):
        return url, html.encode(), 'text/html'
    monkeypatch.setattr(reader, 'fetch', fetch)
    result = asyncio.run(reader.read('openapi_link:1', 'https://agency.go.kr/page'))
    assert result['ok']
    notice = result['source'].get('render_notice')
    assert bool(notice) is expected
    if expected:
        assert notice['cause'] == 'js_rendering_possible' and notice['script_blocks'] >= 1 and notice['text_chars'] < 300
