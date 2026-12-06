"""응답 행·수치·페이지를 잘못 해석했던 부류마다 한 사례를 남긴다."""

import httpx
import pytest
import io
import json
import struct
import zipfile

from dataportal_search.mcp import server
from dataportal_search.mcp.call_diagnostics import diagnose
from dataportal_search.mcp.call_projection import project_call
from dataportal_search.mcp.publicapi import CallLimits, PublicApiResult, operations_from_detail
from dataportal_search.mcp.publicapi.response_cache import ResponseCache
from dataportal_search.mcp.publicapi.selection import RowSelection
from tests.dataportal_search.mcp.helpers import isolated_dataportal  # noqa: F401
from tests.dataportal_search.mcp.publicapi.helpers import caller, detail_document, endpoint, request_field, run, simple_document, file_document, skip_dns


def platform_document(resource='differentResource'):
    row = endpoint(url=f'https://8.8.8.8/{resource}', path=f'/{resource}', operation_id=resource)
    row['call_policy'] = {'keyless_preview_rows': 5, 'page_size_max': 1000,
        'request_defaults': {'Type': 'json', 'pIndex': '1', 'pSize': '100'},
        'result_codes': {'ERROR-290': 'agency_key', 'ERROR-300': 'request', 'ERROR-310': 'retired',
                         'ERROR-336': 'page_size', 'ERROR-337': 'limit', 'INFO-200': 'no_data'}}
    fields = [request_field(row['endpoint_id'], 'KEY')]
    for name, kind, role in [('Type', 'format', None), ('pIndex', 'paging', 'page'), ('pSize', 'paging', 'size')]:
        item = request_field(row['endpoint_id'], name)
        item['semantic'] = {'kind': kind, **({'role': role} if role else {})}
        fields.append(item)
    doc = detail_document([row], fields)
    doc['service_id'] = 'openapi_link:123'
    doc['response_fields'] = [{'endpoint_id': row['endpoint_id'], 'name': 'value', 'path': resource + '.row.value'}]
    return doc


def head_row_body(resource='differentResource', *, code='INFO-000', rows=None, total=2345):
    return {resource: [{'head': [{'list_total_count': total}, {'RESULT': {'CODE': code, 'MESSAGE': 'synthetic'}},
                                {'api_version': '1.0'}]},
                       {'row': rows if rows is not None else [{'value': i} for i in range(5)]}]}


@pytest.mark.parametrize('key_present', [True, False])
def test_link_head_row_call_keys_pages_totals_and_sample(key_present):
    from dataportal_search.mcp.document_projection import project_operation
    from dataportal_search.mcp.call_diagnostics import diagnose
    doc, seen = platform_document(), []
    def handler(request):
        seen.append(request)
        page = int(request.url.params['pIndex'])
        return httpx.Response(200, headers={'content-type': 'text/html;charset=UTF-8'},
            json=head_row_body(rows=[{'value': page * 1000 + i} for i in range(5)]))
    api = caller(handler, document=doc)
    api._agency_key_resolver = lambda host, name: 'SYNTHETIC-SECRET' if key_present else None
    op = run(api.operations(doc['service_id']))[0]
    projected = project_operation(op)
    assert projected['needs_agency_key'] and projected['agency_key_parameter'] == 'KEY'
    assert projected['keyless_preview'] == {'max_rows': 5, 'pagination': False, 'total_count': False}
    assert projected['page_size_max'] == 1000
    result = run(api.call(doc['service_id'], 'differentResource', {'pIndex': '2', 'pSize': '1000'}, max_pages=2,
                          aggregates={'value': ['mean']}))
    assert result.ok and result.rows
    assert seen[0].url.params['Type'] == 'json'
    assert 'serviceKey' not in seen[0].url.params
    if key_present:
        assert seen[0].url.params['KEY'] == 'SYNTHETIC-SECRET'
        assert result.summary['total_count'] == '2345'
        assert len(seen) == 2 and seen[-1].url.params['pIndex'] == '3'
        assert not result.summary.get('sample_preview')
    else:
        assert 'KEY' not in seen[0].url.params and len(seen) == 1
        assert seen[0].url.params['pIndex'] == '1'
        assert result.summary['sample_preview'] is True
        assert result.summary['pagination_supported'] is False
        assert 'total_count' not in result.summary and 'unscanned_rows' not in result.summary
        assert result.summary['requested_statistics']['complete'] is False
        assert diagnose(result, operation=op)['cause'] == 'sample_preview'
        assert project_call(result)['summary']['sample_preview']
    assert 'SYNTHETIC-SECRET' not in repr(result)


@pytest.mark.parametrize('wrapped', [True, False])
@pytest.mark.parametrize('code,cause', [('ERROR-290', 'agency_key'), ('ERROR-300', 'request'),
    ('ERROR-310', 'retired'), ('ERROR-336', 'page_size'), ('ERROR-337', 'limit'), ('INFO-200', 'no_data')])
def test_head_row_result_codes_use_shape_and_declared_platform_data(code, cause, wrapped):
    from dataportal_search.mcp.call_diagnostics import diagnose
    doc = platform_document('anotherIndependentResource')
    payload = head_row_body('anotherIndependentResource', code=code, rows=[], total=0) if wrapped else {
        'RESULT': {'CODE': code, 'MESSAGE': 'synthetic'}}
    api = caller(lambda _: httpx.Response(200, json=payload), document=doc)
    api._agency_key_resolver = lambda *_: 'SYNTHETIC-KEY'
    result = run(api.call(doc['service_id'], 'anotherIndependentResource', {}))
    assert result.ok is (cause == 'no_data') and not result.rows
    assert result.summary['provider_result']['CODE'] == code
    assert diagnose(result)['cause'] == cause


def test_platform_codes_in_business_rows_are_preserved_as_data():
    doc = platform_document()
    body = head_row_body(rows=[{'CODE': 'ERROR-290', 'MESSAGE': 'business data', 'value': 1}], total=1)
    api = caller(lambda _: httpx.Response(200, json=body), document=doc)
    api._agency_key_resolver = lambda *_: 'SYNTHETIC-KEY'
    result = run(api.call(doc['service_id'], 'differentResource', {}))
    assert result.ok and result.rows[0]['CODE'] == 'ERROR-290'


@pytest.mark.parametrize('params', [{'pSize': '1001'}, {'pSize': '0'}, {'pIndex': '-1'}, {'pIndex': 'x'}])
def test_platform_paging_bounds_refuse_before_get(params):
    from dataportal_search.mcp.publicapi import PublicApiError
    seen = []
    api = caller(lambda req: seen.append(req), document=platform_document())
    api._agency_key_resolver = lambda *_: 'SYNTHETIC-KEY'
    with pytest.raises(PublicApiError):
        run(api.call('openapi_link:123', 'differentResource', params))
    assert not seen


def test_sample_cache_and_no_match_remain_sample_after_key_change():
    from dataportal_search.mcp.publicapi.selection import RowSelection
    from dataportal_search.mcp.call_diagnostics import diagnose
    seen, saved_key = [], [None]
    api = caller(lambda req: httpx.Response(200, json=head_row_body()), document=platform_document(), recorded=seen)
    api._response_cache = ResponseCache()
    api._agency_key_resolver = lambda *_: saved_key[0]
    async def scenario():
        first = await api.call('openapi_link:123', 'differentResource', {}, RowSelection.build({'value': '999'}, None), max_pages=3)
        assert first.summary['sample_preview'] and not first.rows
        assert diagnose(first)['cause'] == 'sample_preview'
        again = await api.call('openapi_link:123', 'differentResource', {})
        assert again.summary['sample_preview'] and again.summary['cache']['hit']
        saved_key[0] = 'NOW-A-KEY'
        full = await api.call('openapi_link:123', 'differentResource', {})
        assert not full.summary.get('sample_preview') and full.summary['total_count'] == '2345'
        assert len(seen) == 2
        await api.aclose()
    run(scenario())


def test_sample_preview_cannot_sweep_periods():
    from dataportal_search.mcp.publicapi import PublicApiError
    doc, seen = platform_document(), []
    doc['request_fields'].append(request_field(doc['endpoints'][0]['endpoint_id'], 'year'))
    api = caller(lambda req: seen.append(req), document=doc)
    with pytest.raises(PublicApiError, match='sample'):
        run(api.sweep(doc['service_id'], 'differentResource', {}, 'year', '2024', '2025'))
    assert not seen


def test_link_platform_mcp_listing_and_call_preserve_sample_contract(monkeypatch):
    doc = platform_document()
    api = caller(lambda _: httpx.Response(200, json=head_row_body()), document=doc)
    monkeypatch.setattr(server, '_caller_for', lambda ctx: api)
    async def canonical(sid): return sid
    async def detail(sid): return doc
    monkeypatch.setattr(server, 'canonical_service_id', canonical)
    monkeypatch.setattr(server, 'service_detail', detail)
    async def scenario():
        tools = server.create_server()
        _, listed = await tools.call_tool('list_operations', {'service_id': doc['service_id']})
        op = listed['operations'][0]
        assert op['operation_id'] == 'differentResource' and op['needs_agency_key']
        assert op['agency_key_parameter'] == 'KEY' and op['keyless_preview']['max_rows'] == 5
        _, result = await tools.call_tool('call_public_api', {'service_id': doc['service_id'],
                                                            'operation_id': op['operation_id']})
        assert result['ok'] and result['summary']['sample_preview']
        assert result['diagnosis']['cause'] == 'sample_preview'
        await api.aclose()
    run(scenario())


@pytest.fixture
def fake_document_process(monkeypatch):
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi import transport
    from dataportal_search.mcp.publicapi.document_parser import parse

    async def extract(data, limits, **kwargs):
        return parse(data, asdict(limits))

    monkeypatch.setattr(transport, "extract_document", extract)


@pytest.mark.parametrize('shape', ['path', 'query-name', 'sibling-name', 'ordinary', 'capped', 'credential'])
def test_response_document_links_are_receipt_request_bound(monkeypatch, shape):
    from dataportal_search.mcp import agency_documents
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi.document_parser import parse
    url = {'path': 'https://8.8.8.8/guide.pdf',
           'query-name': 'https://8.8.8.8/download?x=guide.hwpx',
           'sibling-name': 'https://8.8.8.8/download?x=123',
           'capped': 'https://8.8.8.8/guide.pdf',
           'credential': 'https://8.8.8.8/guide.pdf?OC=secret',
           'ordinary': 'https://8.8.8.8/page'}[shape]
    row = {'arbitrary': url, 'different': 'guide.hwpx' if shape == 'sibling-name' else 'notice'}
    nested = [{'value': f'https://8.8.8.8/{index}.pdf'} for index in range(25)] if shape == 'capped' else [row]
    doc = detail_document([endpoint()])
    api = caller(lambda _: httpx.Response(200, json={'items': [{'nested': nested}]}), document=doc)
    monkeypatch.setattr(server, '_caller_for', lambda ctx: api)
    async def canonical(sid): return sid
    async def detail(sid): return {}
    monkeypatch.setattr(server, 'canonical_service_id', canonical)
    monkeypatch.setattr(server, 'service_detail', detail)
    data = _document_package('hwpx', '<p><t>본문 근거</t></p>')
    seen = []
    factory = httpx.AsyncClient
    def attachment(request):
        seen.append(request)
        return httpx.Response(200, content=data)
    monkeypatch.setattr(agency_documents.httpx, 'AsyncClient', lambda **kw: factory(transport=httpx.MockTransport(attachment), **kw))
    async def extract(data, limits, **kwargs): return parse(data, asdict(limits))
    monkeypatch.setattr(agency_documents, 'extract_document', extract)
    tools = server.create_server()
    args = {'service_id': doc['service_id'], 'operation_id': 'getList', 'max_pages': 1, 'request_id': 'one'}
    async def scenario():
        _, result = await tools.call_tool('call_public_api', args)
        links = result['summary'].get('document_links', [])
        if shape in ('ordinary', 'credential'):
            assert not links
            return
        if shape == 'capped':
            assert len(links) == 20 and len({row['link_id'] for row in links}) == 20
            return
        assert len(links) == 1 and links[0]['name'].endswith(('.pdf', '.hwpx'))
        token = links[0]['link_id']
        read = {'service_id': doc['service_id'], 'link_id': token, 'request_id': 'one'}
        for changed in ({'request_id': 'two'}, {'service_id': 'openapi_new:19999999'}, {'link_id': url}):
            _, refused = await tools.call_tool('read_agency_document', {**read, **changed})
            assert not refused['ok'] and not seen
        _, body = await tools.call_tool('read_agency_document', read)
        assert body['ok'] and '본문 근거' in body['content'] and body['start_origin'] == 'response'
        assert len(seen) == 1 and str(seen[0].url) == url
        assert 'authorization' not in seen[0].headers and 'cookie' not in seen[0].headers
        assert 'serviceKey' not in seen[0].url.params
        _, other = await tools.call_tool('call_public_api', args)
        assert other['summary']['document_links'][0]['link_id'] != token
        from dataportal_search.mcp import response_documents
        monkeypatch.setattr(response_documents.time, 'time', lambda: 10**12)
        _, expired = await tools.call_tool('read_agency_document', read)
        assert not expired['ok'] and len(seen) == 1
    run(scenario())


def test_pdf_match_without_range_searches_all_pages_with_cache(monkeypatch):
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi import transport
    from dataportal_search.mcp.publicapi.document_parser import parse
    data = _document_pdf(['ordinary'] * 11 + ['late target evidence', 'target last page'])
    doc, seen, extracted = file_document(), [], []
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc, recorded=seen))
    async def extract(data, limits, **kwargs):
        extracted.append(kwargs.get('page_start'))
        return parse(data, {**asdict(limits), **{key: kwargs[key] for key in ('page_start', 'page_end') if key in kwargs}})
    monkeypatch.setattr(transport, 'extract_document', extract)
    async def scenario():
        result = await api.call(doc['service_id'], 'download', {}, RowSelection.build({'content': '*target*'}, ['content']))
        while result.summary['document']['status'] == 'processing':
            await api._portal_pdf.pdf.entries[next(iter(api._portal_pdf.pdf.entries))]['task']
            result = await api.call(doc['service_id'], 'download', {}, RowSelection.build({'content': '*target*'}, ['content']))
        assert result.summary['document']['matched_pages'] == [12, 13]
        assert result.summary['document']['search_complete']
        assert 'target' in project_call(result)['rows'][0]['content']
        before = list(extracted)
        await api.call(doc['service_id'], 'download', {}, RowSelection.build({'content': '*target*'}, ['content']))
        whole = await api.call(doc['service_id'], 'download', {}, RowSelection.build(None, ['content']))
        assert 'late target evidence' in whole.rows[0]['content']
        assert before == extracted and len(seen) == 1
        await api.aclose()
    run(scenario())


@pytest.mark.parametrize("source", ["api", "file"])
@pytest.mark.parametrize("literals,expected", [
    (["9007199254740992", "9007199254740993", "1000000000000000959901", "-9007199254740992", "-9007199254740993"],
     ["9007199254740992", "9007199254740993", "1000000000000000959901", "-9007199254740992", "-9007199254740993"]),
    (["9007199254740991", "-9007199254740991", "42", "1.25", "1e21"],
     [9007199254740991, -9007199254740991, 42, 1.25, 1e21]),
], ids=["unsafe-integer-literals", "safe-integers-and-floats"])
def test_json_number_precision_through_rows_and_mcp(source, literals, expected, monkeypatch):
    doc = file_document() if source == "file" else detail_document([endpoint()])
    doc["response_fields"] = [{"endpoint_id": doc["endpoints"][0]["endpoint_id"], "name": "value",
                               "semantic": {"kind": "numeric", "measure_role": "quantity",
                                            "role_evidence": "description", "additive": True}}]
    assert operations_from_detail(doc)[0].measures == frozenset({"value"})
    text = '{"items":[' + ','.join(
        '{"label":"row' + str(index) + '","value":' + literal + ',"nested":{"value":' + literal + '}}'
        for index, literal in enumerate(literals)) + ']}'
    api = skip_dns(caller(lambda _: httpx.Response(200, text=text, headers={"content-type": "application/json"}),
                          document=doc))
    api._response_cache = ResponseCache()
    operation = doc["endpoints"][0]["operation_id"]
    result = run(api.call(doc["service_id"], operation, {}))
    assert result.ok, result.error
    assert [row["value"] for row in result.rows] == expected
    assert [row["nested"]["value"] for row in result.data["items"]] == expected
    assert [row["value"] for row in json.loads(result.preview)["items"]] == expected
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    metrics = ["sum", "mean", "median", "min", "max"]
    args = {"service_id": doc["service_id"], "operation_id": operation, "aggregates": {"value": metrics}}
    tools = server.create_server()
    content, structured = run(tools.call_tool("call_public_api", args))
    assert structured["ok"]
    for output in (structured, json.loads(content[0].text)):
        assert [row["value"] for row in output["rows"]] == expected
        assert [row["nested.value"] for row in output["rows"]] == expected
        assert all(type(row["value"]) is type(value) for row, value in zip(output["rows"], expected))
    if isinstance(expected[0], str):
        # JSON 정수를 double로 읽는 클라이언트에서도 자릿수가 유지되어야 한다.
        decoded = json.loads(json.dumps(structured), parse_int=float)
        assert [row["value"] for row in decoded["rows"]] == expected
        assert "value" not in result.summary.get("numeric_fields", {})
        stats = structured["summary"]["requested_statistics"]["fields"]["value"]
        assert stats["count"] == 0 and stats["excluded_rows"] == len(expected)
        assert not set(metrics) & stats.keys()
        _, matched = run(tools.call_tool("call_public_api", {**args, "match": {"value": expected[1]}}))
        assert [row["value"] for row in matched["rows"]] == [expected[1]]


@pytest.mark.parametrize("wanted,actual,declared,replacement,case", [
    ("UNIT_NM", ["ITM_NM"], True, False, "diagnosis"),
    ("UP_ITM_ID", ["ITM_ID"], False, False, "diagnosis"),
    (" unit_nm ", ["UNIT_NM"], False, True, "diagnosis"),
    ("unit_nm", ["UNIT_NM", " UNIT_NM "], False, False, "diagnosis"),
    pytest.param("missing", ["node_id", "node_name"], False, False, "projection_empty", id="all-display-fields-absent"),
    pytest.param("missing", ["node_id", "node_name"], False, False, "projection_partial", id="one-display-field-absent"),
    pytest.param("missing", ["node_id", "node_name"], False, False, "provider_empty", id="provider-empty-with-fields"),
    pytest.param("missing", ["node_id", "node_name"], False, False, "no_match", id="valid-match-zero-with-fields"),
    pytest.param("*", ["node_id", "node_name"], False, False, "unknown_match", id="missing-match-wildcard"),
    pytest.param("*", ["node_id", "node_name"], False, False, "mixed_unknown", id="missing-match-and-display"),
    pytest.param("missing", ["node_id", "node_name"], False, False, "window_end", id="display-window-past-end"),
])
def test_unknown_field_diagnosis_only_suggests_the_same_normalized_name(wanted, actual, declared, replacement, case):
    doc = detail_document([endpoint()])
    if case != "diagnosis":
        records = [{actual[0]: "a", actual[1]: "첫 노드"}, {actual[0]: "b", actual[1]: "둘째 노드"}]
        seen = []
        api = caller(lambda _: httpx.Response(200, json={"items": [] if case == "provider_empty" else records}),
                     document=doc, recorded=seen)
        api._response_cache = ResponseCache()
        match = {wanted: "*"} if case in {"unknown_match", "mixed_unknown"} else {actual[0]: "absent"} if case == "no_match" else None
        fields = None if case in {"unknown_match", "window_end"} else [actual[0], wanted] if case == "projection_partial" else [wanted]
        result = run(api.call(doc["service_id"], "getList", {}, selection=RowSelection.build(match, fields)))
        projected = project_call(result, row_offset=len(records) if case == "window_end" else 0)
        assert projected["ok"]
        assert projected["summary"]["scanned_rows"] == (0 if case == "provider_empty" else len(records))
        if case in {"provider_empty", "no_match"}:
            assert projected["data_status"] == "no_data" and projected["rows"] == []
            assert projected["diagnosis"]["cause"] == ("empty" if case == "provider_empty" else "no_match")
        else:
            assert projected["data_status"] == "available"
            assert projected["summary"]["rows"] == len(records)
            if case == "window_end":
                assert projected["rows"] == [] and projected["summary"]["window_past_end"]
            else:
                hint = projected["diagnosis"]["next"]
                assert all(name in hint for name in actual)
                if case in {"unknown_match", "mixed_unknown"}:
                    assert "거르기 조건은 확인되지 않았습니다" in hint
                    assert "match" in hint
                    if case == "unknown_match":
                        assert projected["rows"] == records and "rows에서 뺐습니다" not in hint
                if case in {"projection_empty", "mixed_unknown"}:
                    assert projected["rows"] == [] and projected["summary"]["returned_rows"] == 0
                    assert projected["summary"]["selection_status"] == "no_display_fields"
                    assert "fields" in hint and "다시 읽으세요" in hint and "2행" in hint
                if case == "projection_partial":
                    assert projected["rows"] == [{actual[0]: "a"}, {actual[0]: "b"}]
                    assert "rows에서 뺐습니다" in hint
        reread = project_call(run(api.call(doc["service_id"], "getList", {}, selection=RowSelection.build(None, actual))))
        assert reread["rows"] == ([] if case == "provider_empty" else records)
        assert reread["summary"]["provider_requests"] == 0 and len(seen) == 1
        return
    if declared:
        doc["response_fields"] = [{"endpoint_id": "GET /getList", "name": wanted}]
    result = PublicApiResult(doc["service_id"], "getList", True, 200, "application/json", {}, "", False, "",
                             {"rows": 0, "unknown_fields": [wanted], "response_fields": actual,
                              "selection": {"match": {wanted: "x"}}})
    hint = diagnose(result, operation=operations_from_detail(doc)[0])["next"]
    assert ("→" in hint) is replacement
    assert "비슷한 실제 이름" not in hint
    assert ("명세에는 있지만 이번 응답에는 없는 필드" in hint) is declared
    assert all(name in hint for name in actual)
    if replacement:
        assert "실제 이름" in hint
    else:
        assert "다시 주세요" not in hint


def _axis_operation(optional_from=2, last=8):
    doc = detail_document([endpoint()], [request_field("GET /getList", "orgId", required=True),
                                          request_field("GET /getList", "objL1", required=True),
                                          *[request_field("GET /getList", f"objL{n}") for n in range(optional_from, last + 1)]])
    return operations_from_detail(doc)[0]


_REFUSALS = {"NO_MAN": "필수 요청 인자가 빠졌습니다(NO_MANDATORY_REQUEST_PARAMETERS_ERROR).",
             "INVALI": "잘못된 요청 인자입니다(INVALID_REQUEST_PARAMETER_ERROR)."}


def _provider_refusal(code, message, error):
    return PublicApiResult("openapi_new:1", "getList", False, 200, "application/json", {}, "", False, error,
                           {"provider_result": {"resultCode": code, "resultMsg": message}})


@pytest.mark.parametrize("sent,message,cause,added,hint", [
    # 번호 인자 묶음의 첫째만 보내고 필수 누락을 받으면 다음 번호를 더한 틀을 준다
    ({"orgId": "1", "objL1": "ALL"}, "NO_MANDATORY_REQUEST_PARAMETER_ERROR", "axis_param_missing", {"objL2": "ALL"}, "objL2"),
    ({"orgId": "1", "objL1": "ALL", "objL2": "ALL"}, "NO_MANDATORY_REQUEST_PARAMETER_ERROR", "axis_param_missing", {"objL3": "ALL"}, "objL3"),
    # 반대 사례: 번호 인자를 하나도 안 보냈거나 건너뛰어 보냈으면 이 안내가 아니다
    ({"orgId": "1"}, "NO_MANDATORY_REQUEST_PARAMETER_ERROR", "request", None, None),
    ({"orgId": "1", "objL1": "ALL", "objL3": "ALL"}, "NO_MANDATORY_REQUEST_PARAMETER_ERROR", "request", None, None),
    # 인자 거절은 번호 인자를 둘 이상 보냈을 때만 축 수 초과를 덧붙인다
    ({"orgId": "1", "objL1": "ALL", "objL2": "ALL"}, "INVALID_REQUEST_PARAMETER_ERROR", "request", None, "objL2부터 빼세요"),
    ({"orgId": "1", "objL1": "ALL"}, "INVALID_REQUEST_PARAMETER_ERROR", "request", None, "!objL1부터"),
])
def test_axis_param_gap_gets_a_structured_diagnosis_and_next_frame(sent, message, cause, added, hint):
    result = _provider_refusal("11" if "MANDATORY" in message else "10", message, _REFUSALS[message[:6]])
    found = diagnose(result, sent, operation=_axis_operation())
    assert found["cause"] == cause and found.get("add_params") == added
    if hint:
        assert (hint[1:] not in found["next"]) if hint.startswith("!") else (hint in found["next"])


def _no_data_result(failed):
    if failed:
        return _provider_refusal("03", "NODATA_ERROR", "자료가 없습니다(NODATA_ERROR).")
    return PublicApiResult("openapi_new:1", "getList", True, 200, "application/json", {}, "", False, "",
                           {"rows": 0, "provider_result": {"resultCode": "03", "resultMsg": "NODATA_ERROR"}})


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("sent,narrowed", [
    # 번호 묶음에 코드를 직접 지정하고 값 없음이면 그 축을 ALL로 바꾼 틀을 준다
    ({"orgId": "1", "objL1": "13102", "objL2": "ALL"}, {"objL1": "ALL"}),
    ({"orgId": "1", "objL1": "ALL", "objL2": "A01", "objL3": "ALL"}, {"objL2": "ALL"}),
    ({"orgId": "1", "objL1": "a1", "objL2": "b2"}, {"objL1": "ALL", "objL2": "ALL"}),
    # 반대 사례: 번호 인자가 모두 ALL이면 코드 추측이 원인이 아니라 틀을 붙이지 않는다
    ({"orgId": "1", "objL1": "ALL", "objL2": "all"}, None),
    ({"orgId": "1", "objL1": "ALL"}, None),
])
def test_no_data_with_coded_axes_gets_an_all_params_frame_and_is_not_terminal(sent, narrowed, failed):
    found = diagnose(_no_data_result(failed), sent, operation=_axis_operation())
    assert found["cause"] == "no_data" and found.get("set_params") == narrowed
    if narrowed:
        assert all(name in found["next"] for name in narrowed) and "ALL" in found["next"]
        from dataportal_search.mcp import outcome
        verdict = outcome.for_call({"ok": True, "rows": [], "summary": {"rows": 0, "provider_result": {"resultCode": "03"}},
                                    "diagnosis": found})
        assert verdict["verdict"] == "unknown" and verdict["terminal"] is False
        assert verdict["next"][0]["basis"] == "diagnosis.set_params"


def test_no_data_on_an_operation_without_an_axis_family_is_unchanged():
    doc = detail_document([endpoint()], [request_field("GET /getList", "orgId", required=True),
                                          request_field("GET /getList", "objL1", required=True)])
    found = diagnose(_no_data_result(False), {"orgId": "1", "objL1": "13102"}, operation=operations_from_detail(doc)[0])
    assert found["cause"] == "no_data" and "set_params" not in found


def test_numbered_params_that_are_required_or_too_few_are_not_an_axis_family():
    sent = {"orgId": "1", "objL1": "ALL"}
    result = _provider_refusal("11", "NO_MANDATORY_REQUEST_PARAMETER_ERROR", _REFUSALS["NO_MAN"])
    assert diagnose(result, sent, operation=_axis_operation(last=2))["cause"] == "request"     # 둘뿐
    doc = detail_document([endpoint()], [request_field("GET /getList", f"objL{n}", required=True) for n in range(1, 5)])
    assert diagnose(result, sent, operation=operations_from_detail(doc)[0])["cause"] == "request"  # 모두 필수


@pytest.mark.parametrize("role,params,expected", [
    ("page", {}, "1"),
    ("page", {"cursor": "3"}, "3"),
    ("offset", {}, None),
])
def test_single_page_initializes_only_declared_page_number(role, params, expected):
    ep = endpoint()
    field = request_field(ep["endpoint_id"], "cursor")
    field["semantic"] = {"kind": "paging", "role": role}
    doc = detail_document([ep], [field])
    seen = []

    def respond(request):
        seen.append(request.url.params.get("cursor"))
        if role == "page" and "cursor" not in request.url.params:
            return httpx.Response(200, json={"resultCode": "04", "resultMsg": "HTTP_ERROR"})
        return httpx.Response(200, json={"items": [{"value": 7}], "totalCount": 1})

    api = caller(respond, document=doc)
    result = run(api.call(doc["service_id"], "getList", params, max_pages=1))
    assert result.ok and result.rows == [{"value": 7}]
    assert seen == [expected]


@pytest.mark.parametrize("transport_format", ["json", "xml"])
def test_nested_xml_text_windows_match_and_cache_use_the_same_cleaned_value(transport_format, monkeypatch):
    import hashlib
    from xml.etree import ElementTree

    body = "가" * 4001 + "정확한 조건" + "나" * 35
    embedded = f"<document><section><plain>{body}</plain><styled><![CDATA[<b>{body}</b>]]></styled><original><![CDATA[<p>{body}</p>]]></original></section></document>"
    if transport_format == "json":
        response = lambda _: httpx.Response(200, json={"items": [{"content": embedded}]})
    else:
        root = ElementTree.Element("response")
        item = ElementTree.SubElement(root, "item")
        ElementTree.SubElement(item, "content").text = embedded
        xml = ElementTree.tostring(root, encoding="utf-8")
        response = lambda _: httpx.Response(200, content=xml, headers={"content-type": "application/xml"})
    seen = []
    api = caller(response, document=detail_document([endpoint()]), recorded=seen)
    api._response_cache = ResponseCache()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    tools = server.create_server()
    call = {"service_id": "openapi_new:15000001", "operation_id": "getList", "fields": ["content"]}
    first = run(tools.call_tool("call_public_api", {**call, "text_offset": 0}))[1]
    second = run(tools.call_tool("call_public_api", {**call, "text_offset": first["summary"]["text"]["next_offset"]}))[1]
    assert first["rows"][0]["content"] + second["rows"][0]["content"] == body
    assert first["summary"]["text"]["sha256"] == second["summary"]["text"]["sha256"] == hashlib.sha256(body.encode()).hexdigest()
    assert first["summary"]["text"]["total_chars"] == len(body)
    assert second["summary"]["text"]["next_offset"] is None
    matched = run(tools.call_tool("call_public_api", {**call, "match": {"content": "*정확한 조건*"}, "text_offset": 0}))[1]
    assert matched["ok"] and matched["rows"] == first["rows"]
    assert matched["summary"]["text"]["sha256"] == second["summary"]["text"]["sha256"]
    assert len(seen) == 1 and second["summary"]["provider_requests"] == matched["summary"]["provider_requests"] == 0


def _document_package(kind, content, *, styles=None, date1904=False):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as package:
        if kind == "docx":
            package.writestr("[Content_Types].xml", "<Types/>")
            package.writestr("word/document.xml", content)
        elif kind == "hwpx":
            package.writestr("mimetype", "application/hwp+zip")
            package.writestr("Contents/section0.xml", content)
        elif kind == "pptx":
            package.writestr("[Content_Types].xml", "<Types/>")
            package.writestr("ppt/slides/slide10.xml", '<p:sld xmlns:p="urn:presentation" xmlns:a="urn:drawing"><a:p><a:r><a:t>마지막 슬라이드</a:t></a:r></a:p></p:sld>')
            package.writestr("ppt/slides/slide2.xml", content)
            package.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="urn:presentation" xmlns:a="urn:drawing"><a:p><a:r><a:t>첫 슬라이드</a:t></a:r></a:p></p:sld>')
            package.writestr("ppt/slides/_rels/slide2.xml.rels", '<Relationships><Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide7.xml"/><Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="https://private.example.test/notes.xml" TargetMode="External"/></Relationships>')
            package.writestr("ppt/notesSlides/notesSlide7.xml", '<p:notes xmlns:p="urn:presentation" xmlns:a="urn:drawing"><a:p><a:r><a:t>발표자 안내</a:t></a:r></a:p></p:notes>')
            package.writestr("ppt/notesSlides/notesSlide2.xml", '<notes><p><t>연결되지 않은 노트</t></p></notes>')
        elif kind == "xlsx":
            package.writestr("xl/workbook.xml", f'<workbook xmlns:r="urn:rels"><workbookPr date1904="{int(date1904)}"/><sheets><sheet name="안내" r:id="r1"/><sheet name="빈 시트" r:id="r2"/></sheets></workbook>')
            package.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/><Relationship Id="r2" Target="/xl/worksheets/sheet2.xml"/></Relationships>')
            package.writestr("xl/worksheets/sheet1.xml", content)
            package.writestr("xl/worksheets/sheet2.xml", '<worksheet><sheetData/></worksheet>')
            package.writestr("xl/sharedStrings.xml", '<sst><si><r><t>신청 </t></r><r><t>기준</t></r></si></sst>')
            if styles is not None:
                package.writestr("xl/styles.xml", styles)
        elif kind == "zip":
            package.writestr("table.csv", "a,b\n1,2\n")
        else:
            package.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            package.writestr("content.xml", content)
        package.writestr("ignored/external.rels", '<link href="http://127.0.0.1/private"/>')
        package.writestr("ignored/macros.bin", b"not executable")
    return data.getvalue()


@pytest.mark.parametrize("delivery,body,cause,files", [("agency", b"", "agency_download", 1), ("portal", b"", "empty_file", 1),
                                              ("agency", b"a,b\n1,2\n", None, 1), ("agency", b"", "agency_download", 2)])
def test_empty_portal_file_uses_declared_delivery_without_fetching_agency(delivery, body, cause, files, monkeypatch):
    doc, seen = file_document(), []
    doc["file_info"] = {"extension": "CSV", "delivery": delivery, "agency_url": "http://agency.example.test/files?id=7"}
    if files == 2:
        other = {**doc["endpoints"][0], "operation_id": "downloadOther", "endpoint_id": "GET other"}
        doc["endpoints"].append(other)
    api = skip_dns(caller(lambda _: httpx.Response(200, content=body, headers={"content-type": "text/html"}), document=doc, recorded=seen))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, result = run(server.create_server().call_tool("call_public_api", {"service_id": doc["service_id"], "operation_id": "download"}))
    assert len(seen) == 1 and "agency.example" not in str(seen)
    if cause:
        assert not result["ok"] and result["diagnosis"]["cause"] == cause
        if delivery == "agency": assert doc["file_info"]["agency_url"] in result["diagnosis"]["next"]
    else:
        assert result["ok"] and result["rows"]


def _document_pdf(pages, *, encrypted=False):
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, DictionaryObject, DecodedStreamObject

    writer = PdfWriter()
    font = writer._add_object(DictionaryObject({NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")}))
    for text in pages:
        page = writer.add_blank_page(width=595, height=842)
        if text:
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
            stream = DecodedStreamObject()
            stream.set_data(b"BT /F1 12 Tf 20 800 Td (" + text.encode("ascii") + b") Tj ET")
            page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("secret-password")
    data = io.BytesIO()
    writer.write(data)
    return data.getvalue()


def _document_hwp(*, encrypted=False):
    # 최소 CFB: FAT·디렉터리·mini FAT·mini stream만 둔 HWP 5 미리보기.
    free, end = 0xFFFFFFFF, 0xFFFFFFFE
    header = bytearray(512)
    header[:8] = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    struct.pack_into("<HHHHH", header, 24, 0x3E, 3, 0xFFFE, 9, 6)
    for offset, value in ((44, 1), (48, 1), (56, 4096), (60, 2), (64, 1), (68, end), (72, 0)):
        struct.pack_into("<I", header, offset, value)
    struct.pack_into("<109I", header, 76, 0, *([free] * 108))
    fat = struct.pack("<128I", 0xFFFFFFFD, end, end, end, *([free] * 124))
    directory = bytearray(512)

    def entry(index, name, kind, child=free, right=free, start=end, size=0):
        offset = index * 128
        encoded = (name + "\x00").encode("utf-16-le")
        directory[offset:offset + len(encoded)] = encoded
        struct.pack_into("<H", directory, offset + 64, len(encoded))
        directory[offset + 66] = kind
        struct.pack_into("<III", directory, offset + 68, free, right, child)
        struct.pack_into("<IQ", directory, offset + 116, start, size)

    preview = "미리보기 일부입니다".encode("utf-16-le")
    entry(0, "Root Entry", 5, child=1, start=3, size=128)
    entry(1, "FileHeader", 2, right=2, start=0, size=40)
    entry(2, "PrvText", 2, start=1, size=len(preview))
    mini_fat = struct.pack("<128I", end, end, *([free] * 126))
    mini_stream = bytearray(512)
    mini_stream[:18] = b"HWP Document File\x00"
    struct.pack_into("<I", mini_stream, 32, 0x05000000)
    struct.pack_into("<I", mini_stream, 36, 2 if encrypted else 0)
    mini_stream[64:64 + len(preview)] = preview
    return bytes(header) + fat + bytes(directory) + mini_fat + bytes(mini_stream)


@pytest.mark.parametrize("kind,xml", [
    ("zip", ""),
    ("jpg", ""),
    ("docx", '<w:document xmlns:w="urn:word"><w:body><w:p><w:r><w:t>신청 기준</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>항목</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>기한 30일</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'),
    ("hwpx", '<s:sec xmlns:s="urn:section" xmlns:h="urn:paragraph"><h:p><h:run><h:t>신청 기준</h:t></h:run></h:p><h:tbl><h:tr><h:tc><h:p><h:run><h:t>항목</h:t></h:run></h:p></h:tc><h:tc><h:p><h:run><h:t>기한 30일</h:t></h:run></h:p></h:tc></h:tr></h:tbl></s:sec>'),
    ("odt", '<o:document-content xmlns:o="urn:office" xmlns:t="urn:text" xmlns:tab="urn:table"><o:body><o:text><t:p>신청 기준</t:p><tab:table><tab:table-row><tab:table-cell><t:p>항목</t:p></tab:table-cell><tab:table-cell><t:p>기한 30일</t:p></tab:table-cell></tab:table-row></tab:table></o:text></o:body></o:document-content>'),
    ("pptx", '<p:sld xmlns:p="urn:presentation" xmlns:a="urn:drawing"><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>신청 </a:t></a:r><a:r><a:t>기준</a:t></a:r></a:p></p:txBody></p:sp><a:tbl><a:tr><a:tc><a:p><a:r><a:t>항목</a:t></a:r></a:p></a:tc><a:tc><a:p><a:r><a:t>기한 30일</a:t></a:r></a:p></a:tc></a:tr></a:tbl></p:spTree></p:cSld></p:sld>'),
    ("xlsx", '<worksheet><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>기한 30일</t></is></c></row><row r="3"><c r="B3"><f>1+1</f><v>2</v></c><c r="C3" t="d"><v>2026-11-11</v></c><c r="D3" s="1"><v>46337</v></c><c r="E3"><f>NO_CACHE()</f></c><c r="F3"/></row></sheetData><mergeCells><mergeCell ref="A1:B1"/></mergeCells></worksheet>'),
])
def test_document_xml_body_and_table_use_existing_text_reading(kind, xml, monkeypatch, fake_document_process):
    data = _document_package(kind, xml)
    doc = file_document()
    doc["file_info"] = {"extension": "CSV" if kind == "zip" else kind.upper()}
    seen = []
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data, headers={"content-type": "text/csv"}),
                          document=doc, recorded=seen, limits=CallLimits(max_response_bytes=32)))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    tools = server.create_server()
    description = next(tool.description for tool in run(tools.list_tools()) if tool.name == "call_public_api")
    assert 'match={"content":"*낱말*"}' in description and "PDF 조각" in description
    _, result = run(tools.call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "download", "fields": ["content"], "text_offset": 0}))
    if kind == "jpg":
        assert not result["ok"] and not seen
        assert result["diagnosis"]["cause"] == "file_format"
        return
    if kind == "zip":
        assert not result["ok"] and result["summary"]["document"]["status"] == "unsupported_zip"
        assert result["summary"]["failure_cause"] == "parse"
        assert result["diagnosis"]["cause"] == "unsupported_zip"
        assert "일반 ZIP" in result["diagnosis"]["next"] and "query_file_data" in result["diagnosis"]["next"]
        assert "예 값" not in result["diagnosis"]["next"] and len(seen) == 1
        doc["service_id"] = doc["service_id"].replace("fileData_csv:", "fileData_api:")
        # fileData_api도 같은 파일 서버 경로로 표를 만들 수 있으므로 같은 안내를 받는다.
        _, other = run(tools.call_tool("call_public_api", {
            "service_id": doc["service_id"], "operation_id": "download"}))
        assert other["diagnosis"]["cause"] == "unsupported_zip"
        assert "query_file_data" in other["diagnosis"]["next"] and len(seen) == 2
        return
    assert result["ok"], result
    assert result["summary"]["document"]["format"] == kind
    expected = "[시트: 안내]\n신청 기준\t\t기한 30일\n\n\t2\t2026-11-11\t46337\n\n[시트: 빈 시트]\n\n\n" if kind == "xlsx" else "신청 기준\n항목\t기한 30일\n\n"
    if kind == "pptx":
        expected = "[쪽 1]\n첫 슬라이드\n\n[쪽 2]\n신청 기준\n항목\t기한 30일\n[노트]\n발표자 안내\n\n[쪽 3]\n마지막 슬라이드\n\n"
    assert result["rows"] == [{"content": expected}]
    if kind == "xlsx":
        assert "query_file_data" in result["summary"]["document"]["note"]
        assert "read_failed" in description
    assert result["summary"]["text"]["next_offset"] is None
    assert len(seen) == 1 and not result["summary"].get("partial_file")


@pytest.mark.parametrize("numfmt,code,value,date1904,expected", [
    (14, "", "45231", False, "2023-11-01"),
    (0, "", "45231", False, "45231"),
    (22, "", "1.5", True, "1904-01-02 12:00:00"),
    (20, "", "0.5", False, "12:00:00"),
    (164, 'yyyy-mm-dd hh:mm:ss', "45231.5", False, "2023-11-01 12:00:00"),
    (164, 'mm:ss', "0.5", False, "12:00:00"),
    (164, '0.00 &quot;days&quot; [Red]', "45231", False, "45231"),
    (14, "", "bad", False, "bad"),
    (14, "", "1e99", False, "1e99"),
    ("broken_xml", "", "45231", False, "45231"),
    ("broken_structure", "", "45231", False, "45231"),
])
def test_xlsx_date_styles_convert_only_formatted_numeric_cells(numfmt, code, value, date1904, expected, fake_document_process):
    styles = f'<styleSheet><numFmts><numFmt numFmtId="164" formatCode="{code}"/></numFmts><cellXfs><xf numFmtId="{numfmt}"/><xf numFmtId="0"/></cellXfs></styleSheet>'
    if numfmt == "broken_xml":
        styles = '<styleSheet><cellXfs>'
    elif numfmt == "broken_structure":
        styles = '<styleSheet><cellXfs><xf/></cellXfs></styleSheet>'
    xml = f'<worksheet><sheetData><row><c s="0"><v>{value}</v></c><c t="n" s="1"><v>45231</v></c><c t="str" s="0"><v>45231</v></c></row></sheetData></worksheet>'
    data = _document_package("xlsx", xml, styles=styles, date1904=date1904)
    doc = file_document()
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc))
    result = run(api.call(doc["service_id"], "download", {}))
    assert result.ok, result
    assert f"\n{expected}\t45231\t45231\n" in result.rows[0]["content"]


@pytest.mark.parametrize("kind", ["hwpx", "xlsx", "pptx"])
@pytest.mark.parametrize("passages", [1, 4], ids=["late-match", "passage-continuation"])
def test_document_match_selects_nearby_passages_and_reuses_full_document_cache(monkeypatch, fake_document_process, kind, passages):
    xml = '<d><p><t>' + ("앞부분 안내\n" * 1500) + '</t></p><p><t>특별지원 기한 30일</t></p><p><t>' + ("뒷부분 안내\n" * 1500) + '</t></p></d>'
    if kind == "xlsx":
        xml = '<worksheet><sheetData><row><c t="inlineStr"><is><t>' + ("앞부분 안내\n" * 1500) + '특별지원 기한 30일\n' + ("뒷부분 안내\n" * 1500) + '</t></is></c></row></sheetData></worksheet>'
    xml = xml.replace("특별지원 기한 30일", ("특별지원 기한 30일\n" + "구간 사이 안내\n" * 1500) * passages)
    data = _document_package(kind, xml)
    doc = file_document()
    seen = []
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc, recorded=seen))
    api._response_cache = ResponseCache()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)

    async def go():
        full = await api.call(doc["service_id"], "download", {})
        first = server.project_call(full, text_offset=0)
        second = server.project_call(full, text_offset=first["summary"]["text"]["next_offset"])
        assert first["summary"]["text"]["sha256"] == second["summary"]["text"]["sha256"]
        assert first["rows"][0]["content"] + second["rows"][0]["content"] == full.rows[0]["content"][:8000]
        match = await api.call(doc["service_id"], "download", {}, RowSelection.build({"content": "*특별지원*"}, ["content"]))
        # text_offset을 생략한 실제 match 응답도 낱말 주변을 잘라 버리지 않는다.
        shown = server.project_call(match)
        assert "특별지원 기한 30일" in shown["rows"][0]["content"]
        assert shown["summary"]["text"]["offset"] == 0
        assert "cut_fields" not in shown["summary"]
        collected, window = "", shown
        while True:
            info = window["summary"]["text"]
            assert info["offset"] == len(collected)
            assert info["sha256"] == shown["summary"]["text"]["sha256"]
            assert len(json.dumps(window, ensure_ascii=False).encode("utf-8")) <= 24 * 1024
            collected += window["rows"][0]["content"]
            if info["next_offset"] is None:
                break
            assert info["next_offset"] in match.summary["document"]["passage_ends"]
            window = server.project_call(match, text_offset=info["next_offset"])
        assert collected == match.rows[0]["content"]
        assert collected.count("특별지원 기한 30일") == passages
        assert match.summary["document"]["passages_only"]
        assert match.summary["provider_requests"] == 0
        missing = await api.call(doc["service_id"], "download", {}, RowSelection.build({"content": "*존재하지않는말*"}, ["content"]))
        assert missing.ok and missing.rows == []
        assert missing.summary["document"]["matched_blocks"] == 0
        assert server.project_call(missing)["rows"] == []
        ordinary = PublicApiResult(doc["service_id"], "getList", True, 200, "application/json", {}, "", False,
                                   rows=[{"content": "가" * 200}], summary={})
        ordinary_shown = server.project_call(ordinary)
        assert len(ordinary_shown["rows"][0]["content"]) <= 81
        assert ordinary_shown["summary"]["cut_fields"] == ["content"]
    run(go())
    assert len(seen) == 1


def test_pdf_text_chunks_include_exact_page_range_and_stable_hash(monkeypatch, fake_document_process):
    data = _document_pdf(["First " + "word " * 1000, "Second page notice"])
    doc = file_document()
    seen = []
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc, recorded=seen))
    api._response_cache = ResponseCache()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    params = {"service_id": doc["service_id"], "operation_id": "download", "fields": ["content"], "text_offset": 0}
    tools = server.create_server()
    _, first = run(tools.call_tool("call_public_api", params))
    assert first["ok"], first
    assert first["summary"]["document"]["page_range"] == [1, 1]
    assert first["summary"]["text"]["next_offset"] == 4000
    _, second = run(tools.call_tool("call_public_api", {**params, "text_offset": 4000}))
    assert second["summary"]["document"]["page_range"] == [1, 2]
    assert "Second page notice" in second["rows"][0]["content"]
    assert first["summary"]["text"]["sha256"] == second["summary"]["text"]["sha256"]
    assert len(seen) == 1

    # 전체 파싱 실패 뒤 원본·완료 쪽을 재사용하고 범위 읽기로 이어 간다.
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi import transport
    from dataportal_search.mcp.publicapi.document_parser import parse
    extracted, downloads = [], []
    async def extract(data, limits, **kwargs):
        first, last = kwargs.get("page_start"), kwargs.get("page_end")
        extracted.append((first, last))
        if first is None:
            return {"error": "timeout"}
        return parse(data, {**asdict(limits), "page_start": first, "page_end": last})
    monkeypatch.setattr(transport, "extract_document", extract)
    api = skip_dns(caller(lambda _: httpx.Response(200, content=_document_pdf(["First " + "word " * 1000, "Second", "Third"])),
                          document=doc, recorded=downloads))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    async def resume():
        _, failed = await tools.call_tool("call_public_api", params)
        assert not failed["ok"] and failed["summary"]["provider_requests"] == 1
        info = failed["summary"]["document"]
        assert info["status"] == "timeout" and info["progress"]["completed_pages"] == []
        assert info["progress"]["unread_pages"] == [1, 2, 3, 4, 5]
        assert info["resume"] == {"page_start": 1, "page_count": 5}
        _, repeat = await tools.call_tool("call_public_api", params)
        assert repeat["summary"]["provider_requests"] == 0 and len(extracted) == 1
        args = {**params, "page_start": 1, "page_count": 2}
        _, part = await tools.call_tool("call_public_api", args)
        info = part["summary"]["document"]
        assert part["ok"] and info["partial"] and info["page_range"] == [1, 1]
        assert info["progress"]["completed_pages"] == [1, 2]
        assert info["progress"]["remaining_ranges"] == [[3, 3]]
        assert not info["progress"]["document_complete"]
        assert info["resume"] == {"page_start": 3, "page_count": 1}
        _, chunk = await tools.call_tool("call_public_api", {**args, "text_offset": 4000})
        assert chunk["summary"]["text"]["sha256"] == part["summary"]["text"]["sha256"]
        assert chunk["summary"]["document"]["page_range"] == [1, 2]
        _, last = await tools.call_tool("call_public_api", {**params, **info["resume"]})
        final = last["summary"]["document"]
        assert final["page_range"] == [3, 3] and final["progress"]["cached_pages"] == [1, 2, 3]
        assert final["progress"]["document_complete"] and final["progress"]["remaining_ranges"] == []
        assert final["partial"]  # 이번 응답은 3쪽만 담는다.
        assert final["source"]["sha256"] == info["source"]["sha256"]
        assert extracted == [(None, None), (1, 1), (2, 2), (3, 3)] and len(downloads) == 1
        assert last["summary"]["provider_requests"] == 0
    run(resume())

    # 처음부터 범위를 고르고 느린 쪽을 기다리는 동안에도 완료 쪽·동일 작업을 보존한다.
    import asyncio
    from dataportal_search.mcp import agency_pdf
    monkeypatch.setattr(agency_pdf, "AGENCY_PDF_WAIT_SECONDS", 0.05)  # 막힌 쪽 대기 상한을 줄인다
    async def processing():
        release = asyncio.Event()
        parsed, fetched = [], []
        async def slow(data, limits, **kwargs):
            page = kwargs["page_start"]
            parsed.append(page)
            if page == 2:
                await release.wait()
            return {"format": "pdf", "pages": [f"page{page}"], "total_pages": 3}
        monkeypatch.setattr(transport, "extract_document", slow)
        async def download(_):
            await asyncio.sleep(0.01)
            return httpx.Response(200, content=b"%PDF-fake")
        api = skip_dns(caller(download, document=doc, recorded=fetched))
        monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
        args = {**params, "page_start": 1, "page_count": 2}
        (_, pending), (_, simultaneous) = await asyncio.gather(tools.call_tool("call_public_api", args),
                                                              tools.call_tool("call_public_api", args))
        assert simultaneous["summary"]["provider_requests"] == 0
        assert pending["summary"]["document"]["status"] == "processing"
        assert pending["summary"]["document"]["progress"]["completed_pages"] == [1]
        assert pending["summary"]["document"]["progress"]["unread_pages"] == [2]
        _, poll = await tools.call_tool("call_public_api", args)
        assert poll["summary"]["document"]["job_id"] == pending["summary"]["document"]["job_id"]
        assert parsed == [1, 2] and len(fetched) == 1
        release.set()
        _, finished = await tools.call_tool("call_public_api", args)
        info = finished["summary"]["document"]
        assert info["progress"]["completed_pages"] == [1, 2] and info["partial"]
        assert finished["summary"]["provider_requests"] == 0 and parsed == [1, 2]
        assert finished["summary"]["text"]["sha256"] != pending["summary"]["text"]["sha256"]
        await api.aclose()
    run(processing())


@pytest.mark.parametrize("case,error", [("scan", "no_text"), ("empty_hwpx", "no_text"), ("empty_pptx", "no_text"), ("encrypted", "encrypted"), ("hwp_encrypted", "encrypted")])
def test_document_empty_text_and_encryption_are_distinct(case, error, fake_document_process, monkeypatch):
    data = (_document_hwp(encrypted=True) if case == "hwp_encrypted" else
            _document_package("hwpx", "<section><p><t/></p></section>") if case == "empty_hwpx" else
            _document_pdf([""], encrypted=case == "encrypted"))
    if case == "empty_pptx":
        package = io.BytesIO()
        with zipfile.ZipFile(package, "w") as archive:
            archive.writestr("ppt/slides/slide1.xml", '<p:sld xmlns:p="urn:presentation"><p:cSld><p:spTree><p:pic/></p:spTree></p:cSld></p:sld>')
        data = package.getvalue()
    doc = file_document()
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc))
    result = run(api.call(doc["service_id"], "download", {}))
    assert not result.ok and result.summary["document"]["status"] == error
    assert result.rows == []
    message = json.dumps(project_call(result), ensure_ascii=False)
    if case == "empty_hwpx":
        assert result.summary["document"]["format"] == "hwpx"
        assert "PDF" not in message and "OCR" not in message and "글 층" not in message
        from dataclasses import asdict
        from dataportal_search.mcp import agency_documents
        from dataportal_search.mcp.publicapi.document_parser import parse
        reader = agency_documents.AgencyDocuments()
        async def fetch(url, host, **kwargs):
            return url, data, "application/hwp+zip"
        async def extract(data, limits, **kwargs):
            return parse(data, asdict(limits))
        monkeypatch.setattr(reader, "fetch", fetch)
        monkeypatch.setattr(agency_documents, "extract_document", extract)
        agency = run(reader.read(doc["service_id"], "https://agency.example.test/document"))
        assert not agency["ok"] and agency["diagnosis"]["cause"] == "no_text"
        assert "PDF" not in agency["diagnosis"]["message"] and "OCR" not in agency["diagnosis"]["message"]
    elif case == "empty_pptx":
        assert result.summary["document"]["format"] == "pptx"
        assert "글 층" in message and "이미지" in message
    elif case == "scan":
        assert result.summary["document"]["format"] == "pdf"
        assert "PDF" in message and "OCR" in message
    else:
        assert "암호" in message and "OCR" not in message


def test_legacy_hwp_preview_is_explicitly_partial(fake_document_process):
    doc = file_document()
    data = _document_hwp()
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data), document=doc))
    result = run(api.call(doc["service_id"], "download", {}))
    assert result.ok, result.error
    assert result.rows == [{"content": "미리보기 일부입니다\n\n"}]
    assert result.summary["document"]["partial"] and result.summary["document"]["source"] == "PrvText"
    assert "전체 본문" in result.summary["document"]["note"]


def test_hwpx_formula_metadata_is_not_a_second_numeric_value():
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi.document_parser import parse
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w') as archive:
        archive.writestr('Contents/section0.xml', '<p><ctrl><fieldBegin><parameters><integerParam>8</integerParam><stringParam>=SUM(BELOW)</stringParam><stringParam>289</stringParam></parameters></fieldBegin></ctrl><t>289</t></p>')
    result = parse(stream.getvalue(), asdict(CallLimits()))
    assert result['pages'] == ['289']


def test_pdf_range_extracts_only_requested_physical_pages(monkeypatch):
    from dataclasses import asdict
    from pypdf._page import PageObject
    from dataportal_search.mcp.publicapi.document_parser import parse
    data = _document_pdf(['first', 'second', 'third'])
    original = PageObject.extract_text
    calls = []
    def extract(page, *args, **kwargs):
        text = original(page, *args, **kwargs)
        calls.append(text)
        return text
    monkeypatch.setattr(PageObject, 'extract_text', extract)
    result = parse(data, {**asdict(CallLimits()), 'page_start': 2, 'page_end': 2})
    assert calls == ['second'] and result['pages'] == ['second']
    assert result['total_pages'] == 3 and result['page_start'] == result['page_end'] == 2
    outside = parse(data, {**asdict(CallLimits()), 'page_start': 4, 'page_end': 4})
    assert outside['error'] == 'page_range' and outside['total_pages'] == 3


def test_xls_binary_workbook_reads_stored_cell_without_executing_formulas():
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi.document_parser import parse
    def record(tag, body):
        return struct.pack('<HH', tag, len(body)) + body
    workbook = (record(0x0009, struct.pack('<HH', 2, 0x10))
                + record(0x0003, struct.pack('<HH3sd', 0, 0, b'\0\0\0', 12.0))
                + record(0x000A, b''))
    data = bytearray(_document_hwp())
    entry = 1024 + 128
    name = 'Workbook\0'.encode('utf-16-le')
    data[entry:entry + 64] = name.ljust(64, b'\0')
    struct.pack_into('<H', data, entry + 64, len(name))
    struct.pack_into('<I', data, entry + 72, 0xFFFFFFFF)
    struct.pack_into('<Q', data, entry + 120, len(workbook))
    data[2048:2048 + 64] = workbook.ljust(64, b'\0')
    result = parse(bytes(data), asdict(CallLimits()))
    assert result.get('format') == 'xls', result
    assert result['pages'][0].endswith('12\n')


@pytest.mark.parametrize("case,body,meanings,expected", [
    ("single_month_unknown_history", {"items": [{"amount": 12, "stamp": "1984", "observed": "202601"}, {"amount": 24, "stamp": "2019", "observed": "202601"}]}, {"amount": {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description", "additive": True}, "stamp": {"kind": "date", "granularity": "Y"}, "observed": {"kind": "date", "role": "observation_period", "granularity": "YM"}}, [{"amount": 12}, {"amount": 24}]),
    ("multiple_observation_months", {"items": [{"amount": 12, "stamp": "1984", "observed": "202601"}, {"amount": 24, "stamp": "2019", "observed": "202602"}]}, {"amount": {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description", "additive": True}, "stamp": {"kind": "date", "granularity": "Y"}, "observed": {"kind": "date", "role": "observation_period", "granularity": "YM"}}, [{"amount": 12}, {"amount": 24}]),
    ("occurrence_clock_description", {"items": [{"temperature": 32, "peakMoment": 7, "day": "20260701", "otherMoment": "0001", "otherDay": "20260601"}, {"temperature": 38, "peakMoment": 2055, "day": "20260702", "otherMoment": "2347", "otherDay": "20260602"}]}, {"temperature": {"kind": "numeric", "measure_role": "measure", "role_evidence": "description", "additive": False}, "peakMoment": {"kind": "date", "granularity": "HM"}, "day": {"kind": "date", "granularity": "YMD", "role": "observation_time"}, "otherMoment": {"kind": "date", "granularity": "HM", "role": "observation_time"}, "otherDay": {"kind": "date", "granularity": "YMD", "role": "observation_time"}}, [{"temperature": 32, "peakMoment": 7, "day": "20260701"}, {"temperature": 38, "peakMoment": 2055, "day": "20260702"}]),
    ("reference_currency_without_role", {"items": [{"시간급": 8590}, {"시간급": 10320}]}, {}, [{"시간급": 8590}, {"시간급": 10320}]),
    ("clock_hhmm_three_digits", {"items": [{"clock": 7}, {"clock": 1456}]}, {"clock": {"kind": "numeric", "additive": False}}, [{"clock": 7}, {"clock": 1456}]),
    ("currency_unit_only", {"items": [{"amount": 12}, {"amount": 24}]}, {"amount": {"kind": "numeric", "unit": "원", "additive": True, "role_evidence": "unit"}}, [{"amount": 12}, {"amount": 24}]),
    ("generic_value_mixed_levels", {"items": [{"facet": "가온도", "amount": 36}, {"facet": "가온시", "amount": 24}, {"facet": "나래구", "amount": 12}]}, {"amount": {"kind": "numeric", "additive": None}}, [{"facet": "가온도", "amount": 36}, {"facet": "가온시", "amount": 24}, {"facet": "나래구", "amount": 12}]),
    ("confirmed_peer_quantity_92", {"items": [{"facility": f"site-{i}", "세대수": i + 1} for i in range(92)]}, {"세대수": {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description", "additive": True, "unit": "세대"}}, [{"facility": f"site-{i}", "세대수": i + 1} for i in range(92)]),
    ("facility_constant_20", {"items": [{"facility": f"site-{i}", "capacity": 20} for i in range(6)]}, {}, [{"facility": f"site-{i}", "capacity": 20} for i in range(6)]),
    ("unknown_label_confirmed_quantity", {"items": [{"facet": "alpha", "발급건수": 12}, {"facet": "beta", "발급건수": 24}]}, {"발급건수": {"kind": "numeric", "measure_role": "quantity", "role_evidence": "description", "additive": True}}, [{"facet": "alpha", "발급건수": 12}, {"facet": "beta", "발급건수": 24}]),
    ("confirmed_nonadditive_measure", {"items": [{"온도": 12}, {"온도": 24}]}, {"온도": {"kind": "numeric", "measure_role": "measure", "role_evidence": "description", "additive": False, "unit": "℃"}}, [{"온도": 12}, {"온도": 24}]),
    ("extreme_time_binding", {"items": [{"온도": 12, "created": "20250101", "observed": "20260101"}, {"온도": 24, "created": "20250102", "observed": "20260102"}]}, {"온도": {"kind": "numeric", "measure_role": "measure", "role_evidence": "description", "additive": False}, "created": {"kind": "date", "role": "event"}, "observed": {"kind": "date", "role": "observation_time"}}, [{"온도": 12, "created": "20250101", "observed": "20260101"}, {"온도": 24, "created": "20250102", "observed": "20260102"}]),
    ("invalid-ratio", {"items": [{"amount": 50, "alpha": 12, "beta": 24}, {"amount": 0, "alpha": 12, "beta": 0}]}, {"amount": {"kind": "numeric", "additive": False, "ratio": {"numerator": "alpha", "denominator": "beta", "subset": True, "scope": "same_row", "evidence": "가짜 명세의 부분집합 비율"}}, "alpha": {"kind": "numeric", "additive": True}, "beta": {"kind": "numeric", "additive": True}}, [{"amount": 50, "alpha": 12, "beta": 24}, {"amount": 0, "alpha": 12, "beta": 0}]),
    ("valid-zero-ratio", {"items": [{"amount": 0, "alpha": 0, "beta": 24}, {"amount": 50, "alpha": 12, "beta": 24}]}, {"amount": {"kind": "numeric", "additive": False, "ratio": {"numerator": "alpha", "denominator": "beta", "subset": True, "scope": "same_row", "evidence": "가짜 명세의 부분집합 비율"}}, "alpha": {"kind": "numeric", "additive": True}, "beta": {"kind": "numeric", "additive": True}}, [{"amount": 0, "alpha": 0, "beta": 24}, {"amount": 50, "alpha": 12, "beta": 24}]),
    ("envelope", {"result": {"resultCode": "0000", "totalCount": 1, "data": [{"amount": 12}]}}, {}, [{"amount": 12}]),
    ("detail", {"wantedDtl": {"content": "신청 조건", "attachments": [{"name": "신청서"}]}}, {}, [{"content": "신청 조건", "attachments": [{"name": "신청서"}]}]),
    ("business-zero", {"data": {"content": "실제 수량", "amount": 0, "attachments": []}}, {}, [{"content": "실제 수량", "amount": 0, "attachments": []}]),
    ("column-labels", {"alpha": [{"a": "명칭", "b": "크기", "c": "금액"}], "omega": [{"a": f"entry-{i}", "b": i + 10, "c": i + 50} for i in range(9)]}, {}, [{"a": f"entry-{i}", "b": i + 10, "c": i + 50} for i in range(9)]),
    ("single-measure-labels", {"labels": [{"token": "식별값", "facet": "대상명", "amount": "보유 수량", "extra": ""}], "entries": [{"token": "001", "facet": "alpha", "amount": 12, "extra": ""}, {"token": "002", "facet": "beta", "amount": 24, "extra": ""}]}, {"token": {"kind": "identifier"}, "facet": {"kind": "category"}, "amount": {"kind": "numeric", "additive": True}}, [{"token": "001", "facet": "alpha", "amount": 12, "extra": ""}, {"token": "002", "facet": "beta", "amount": 24, "extra": ""}]),
    ("parallel-codes", {"alpha": [{"token": "001", "facet": "a", "amount": "보통"}], "omega": [{"token": "002", "facet": "b", "amount": 12}, {"token": "003", "facet": "c", "amount": 24}]}, {}, [{"token": "001", "facet": "a", "amount": "보통", "_list": "alpha"}, {"token": "002", "facet": "b", "amount": 12, "_list": "omega"}, {"token": "003", "facet": "c", "amount": 24, "_list": "omega"}]),
    ("ambiguous-pairs", {"result": {"resultCode": "0000", "totalCount": 1, "data": [{"item": [{"key": "facet", "value": "a"}, {"key": "facet", "value": "b"}]}]}}, {}, []),
    ("additive", {"items": [{"amount": 12}, {"amount": 24}]}, {"amount": {"kind": "numeric", "additive": True, "unit": "개"}}, [{"amount": 12}, {"amount": 24}]),
    ("unknown-additivity", {"items": [{"amount": 12}, {"amount": 24}]}, {"amount": {"kind": "numeric", "additive": None}}, [{"amount": 12}, {"amount": 24}]),
    ("non-additive", {"items": [{"amount": 12}, {"amount": 24}]}, {"amount": {"kind": "numeric", "additive": False}}, [{"amount": 12}, {"amount": 24}]),
    ("scientific-notation", {"items": [{"amount": "6.00E+12"}, {"amount": "24"}]}, {"amount": {"kind": "numeric", "additive": False}}, [{"amount": "6.00E+12"}, {"amount": "24"}]),
    ("plain-large-number", {"items": [{"amount": "6000000000000"}, {"amount": "24"}]}, {"amount": {"kind": "numeric", "additive": False}}, [{"amount": "6000000000000"}, {"amount": "24"}]),
    ("mixed-units", {"items": [{"amount": 12, "scale": "kg"}, {"amount": 18, "scale": "kg"}, {"amount": 120, "scale": "g"}]}, {"amount": {"kind": "numeric", "additive": True, "unit_field": "scale"}}, [{"amount": 12, "scale": "kg"}, {"amount": 18, "scale": "kg"}, {"amount": 120, "scale": "g"}]),
    ("stock-units", {"items": [{"amount": 12, "scale": "kg", "stamp": "20260101"}, {"amount": 18, "scale": "kg", "stamp": "20260102"}, {"amount": 120, "scale": "g", "stamp": "20260101"}, {"amount": 180, "scale": "g", "stamp": "20260102"}]}, {"amount": {"kind": "numeric", "additive": True, "temporal_kind": "stock", "unit_field": "scale"}, "stamp": {"kind": "date", "role": "observation_time"}}, [{"amount": 12, "scale": "kg", "stamp": "20260101"}, {"amount": 18, "scale": "kg", "stamp": "20260102"}, {"amount": 120, "scale": "g", "stamp": "20260101"}, {"amount": 180, "scale": "g", "stamp": "20260102"}]),
    ("verified-subtotal", {"items": [{"facet": "계", "amount": 36}, {"facet": "alpha", "amount": 12}, {"facet": "beta", "amount": 24}]}, {"amount": {"kind": "numeric", "additive": True}, "facet": {"kind": "region", "code_system": "name"}}, [{"facet": "계", "amount": 36}, {"facet": "alpha", "amount": 12}, {"facet": "beta", "amount": 24}]),
    ("row-total", {"items": [{"amount": 12, "allRows": 8}, {"amount": 24, "allRows": 8}]}, {"allRows": {"kind": "total_count"}}, [{"amount": 12, "allRows": 8}, {"amount": 24, "allRows": 8}]),
    ("constant-quantity", {"items": [{"amount": 12, "capacity": 8}, {"amount": 24, "capacity": 8}]}, {"capacity": {"kind": "numeric", "additive": True}}, [{"amount": 12, "capacity": 8}, {"amount": 24, "capacity": 8}]),
    ("markup-cdata-body", {"items": [{"content": "<p>1</p><![CDATA[<b>본문</b> 규정]]>"}]}, {}, [{"content": "1\n본문 규정"}]),
    ("markup-body", {"items": [{"content": "<p>1</p><p>본문 규정</p>"}]}, {}, [{"content": "1\n\n본문 규정"}]),
    ("nested-xml-sibling-text", {"items": [{"content": '<ov><paragraph><textstr>신청 기한은 30일입니다.</textstr><htmlstr><![CDATA[<b>신청 기한은 30일입니다.</b>]]></htmlstr><orginalHtmlstr><![CDATA[<p>신청 기한은 30일입니다.</p>]]></orginalHtmlstr><empty> </empty></paragraph></ov>'}]}, {}, [{"content": "신청 기한은 30일입니다."}]),
    ("nested-xml-different-parents", {"items": [{"content": '<ov><paragraph><first>신청 기한은 30일입니다.</first><second><![CDATA[<b>신청 기한은 30일입니다.</b>]]></second></paragraph><paragraph><first>신청 기한은 30일입니다.</first></paragraph></ov>'}]}, {}, [{"content": "신청 기한은 30일입니다.\n신청 기한은 30일입니다."}]),
    ("nested-xml-different-siblings", {"items": [{"content": '<ov><paragraph><uid>12.34</uid><level>1</level><align>justify</align><icon>icon.gif</icon><first>신청 기한은 30일입니다.</first><second><![CDATA[<b>납부 기한은 40일입니다.</b>]]></second></paragraph></ov>'}]}, {}, [{"content": "12.34\n1\njustify\nicon.gif\n신청 기한은 30일입니다.\n납부 기한은 40일입니다."}]),
    ("markup-repeated-paragraphs", {"items": [{"content": "<div><p>신청 기한은 30일입니다.</p><p>신청 기한은 30일입니다.</p></div>"}]}, {}, [{"content": "신청 기한은 30일입니다.\n\n신청 기한은 30일입니다."}]),
    ("nested-xml-html-table", {"items": [{"content": "<ov><table><tr><th>가</th><th>나</th></tr><tr><td>1</td><td>1</td></tr></table></ov>"}]}, {}, [{"content": "가 | 나\n1 | 1"}]),
    ("empty-page", {"header": {"resultCode": "0000"}, "totalCount": 8, "items": {"item": []}}, {}, []),
    ("missing-path", {"header": {"resultCode": "0000"}, "totalCount": 8}, {}, []),
], ids=lambda value: value if isinstance(value, str) else None)
def test_response_preserves_business_rows_and_measure_meaning(case, body, meanings, expected, monkeypatch):
    operation = endpoint()
    doc = simple_document() if case in {"empty-page", "missing-path"} else detail_document([operation])
    if case in {"invalid-ratio", "valid-zero-ratio"}:
        doc["service_id"] = "openapi_new:19990099"
    doc["response_fields"] = [
        {"endpoint_id": operation["endpoint_id"], "name": name, "semantic": meaning}
        for name, meaning in meanings.items()
    ]
    selected = None
    period_cases = {"single_month_unknown_history", "multiple_observation_months"}
    if case in period_cases:
        period = request_field(operation["endpoint_id"], "window", required=True)
        period["semantic"] = {"kind": "period", "side": "single", "granularity": "YM"}
        doc["request_fields"] = [period]
        selected = ["amount"]
    if case == "occurrence_clock_description":
        doc["response_fields"][1]["description"] = "최대 기온 시각"
        doc["response_fields"][3]["description"] = "1시간 최다 일사량 시각"
        selected = ["temperature", "peakMoment", "day", "otherMoment"]
        for source, visible in zip(body["items"], expected):
            visible["otherMoment"] = source["otherMoment"]
    api = caller(lambda _: httpx.Response(200, json=body), document=doc)
    params = {"pageNo": "2", "numOfRows": "2"} if case in {"empty-page", "missing-path"} else {}
    if case in period_cases:
        params = {"window": "202601"}
    result = run(api.call(doc["service_id"], "getList", params, RowSelection.build(None, selected)))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, exposed = run(server.create_server().call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "getList", "params": params, **({"fields": selected} if selected else {})}))
    assert exposed["rows"] == project_call(result)["rows"]

    assert result.rows == expected
    if case in period_cases:
        assert result.summary["numeric_fields"]["amount"]["sum"] == 36
        assert result.summary["date_roles"]["stamp"] == "unknown"
        assert result.summary["date_fields"]["stamp"]["distinct"] == 2
        if case == "single_month_unknown_history":
            assert "period_note" not in result.summary
            assert "period_note" not in exposed["summary"]
        else:
            assert "observed" in result.summary["period_note"]
            assert "202601~202602" in exposed["summary"]["period_note"]
            # 관측 역할 없는 원 열과 별개로 요청 기간을 결속한 sweep도 경고를 유지한다.
            doc["response_fields"] = [row for row in doc["response_fields"] if row["name"] != "observed"]
            swept = run(api.sweep(doc["service_id"], "getList", {}, "window", "202601", "202602",
                                 selection=RowSelection.build(None, selected), max_pages=1))
            assert swept.ok and swept.summary["date_roles"]["window"] == "request_period"
            assert "window" in swept.summary["period_note"]
    if case == "occurrence_clock_description":
        assert set(exposed["summary"]["date_fields"]) == {"day"}
        assert set(exposed["summary"]["date_roles"]) == {"day"}
        assert "peakMoment" not in exposed["summary"].get("numeric_fields", {})
        assert "otherDay" in result.summary_rows[0]
        assert "otherDay" in result.summary["date_fields"]
        assert result.summary["numeric_fields"]["temperature"]["mean"] == 35
    if case in {"reference_currency_without_role", "clock_hhmm_three_digits", "currency_unit_only", "generic_value_mixed_levels"}:
        stats = next(iter(result.summary["numeric_fields"].values()))
        assert set(stats) == {"count", "note"}
    if case == "confirmed_peer_quantity_92":
        assert result.summary["numeric_fields"]["세대수"]["sum"] == 4278
        assert result.summary["units"]["세대수"] == "세대" and len(result.rows) == 92
        assert "min_rows" not in result.summary["numeric_fields"]["세대수"]
    if case == "facility_constant_20":
        assert result.summary["constant_fields"]["capacity"] == 20
    if case == "unknown_label_confirmed_quantity":
        assert result.summary["numeric_fields"]["발급건수"]["sum"] == 36
        assert result.summary["numeric_fields"]["발급건수"]["max_at"] == ["beta"]
    if case in {"confirmed_nonadditive_measure", "extreme_time_binding"}:
        stats = result.summary["numeric_fields"]["온도"]
        assert stats["mean"] == stats["median"] == 18 and "sum" not in stats
        if case == "extreme_time_binding":
            assert stats["label_field"] == "observed" and stats["max_at"] == ["20260102"]
    if case in {"invalid-ratio", "valid-zero-ratio"}:
        monkeypatch.setattr("dataportal_search.mcp.call_projection.FILE_ROWS_LIMIT", 1)
        api._response_cache = ResponseCache()
        first = run(api.call(doc["service_id"], "getList", {}, RowSelection.build(None, ["amount"])))
        second = run(api.call(doc["service_id"], "getList", {}, RowSelection.build(None, ["amount"])))
        assert second.summary["provider_requests"] == 0 and first.page_mark == second.page_mark
        assert second.rows == [{"amount": row["amount"]} for row in expected]
        validity = second.summary["observation_validity"]["amount"]
        assert validity["rows"] == 2 and validity["suspect_rows"] == (1 if case == "invalid-ratio" else 0)
        assert validity == first.summary["observation_validity"]["amount"] == exposed["summary"]["observation_validity"]["amount"]
        stats = second.summary["numeric_fields"]["amount"]
        assert project_call(second)["rows"] == [{"amount": expected[0]["amount"]}]
        if case == "invalid-ratio":
            assert not {"sum", "mean", "median", "min", "max"} & stats.keys()
            assert not {"sum", "mean", "median", "min", "max"} & result.summary["numeric_fields"]["beta"].keys()
        else:
            assert stats["count"] == 2 and "min" not in stats
    if case in {"scientific-notation", "plain-large-number"}:
        assert bool(result.summary.get("numeric_notation_values")) == (case == "scientific-notation")
        assert exposed["summary"].get("numeric_notation_values") == result.summary.get("numeric_notation_values")
    if case == "ambiguous-pairs":
        assert result.summary["row_structure"] is True
        assert result.data == body
    else:
        assert result.ok and result.summary["scanned_rows"] == len(expected)
    if case == "column-labels":
        metadata = next(row for row in result.summary["response_collections"] if row["role"] == "column_labels")
        assert metadata["path"] == "alpha" and metadata["data_paths"] == ["omega"]
    if case == "single-measure-labels":
        metadata = next(row for row in result.summary["response_collections"] if row["role"] == "column_labels")
        assert metadata["path"] == "labels" and metadata["data_paths"] == ["entries"]
        assert metadata["rows"] == body["labels"] and not result.summary.get("status_values")
    if case == "parallel-codes":
        assert result.summary["status_values"]["amount"]["evidence"] == "unverified"
        assert "측정값 없음" not in result.summary["status_values"]["note"]
    if case in {"additive", "verified-subtotal"}:
        assert set(result.summary["numeric_fields"]["amount"]) == {"count", "note"}
    if case == "additive":
        assert result.summary["units"]["amount"] == "개"
    if case in {"unknown-additivity", "non-additive"}:
        stats = result.summary["numeric_fields"]["amount"]
        assert "sum" not in stats
        assert set(stats) == {"count", "note"}
    if case == "mixed-units":
        stats = result.summary["numeric_fields"]["amount"]
        assert not {"sum", "mean", "median", "min", "max", "min_at", "max_at"} & stats.keys()
        assert stats["by_unit"]["kg"]["count"] == 2 and "sum" not in stats["by_unit"]["kg"]
    if case == "stock-units":
        stats = result.summary["numeric_fields"]["amount"]
        assert not {"sum", "min", "max", "min_at", "max_at"} & stats.keys()
        for unit, maximum in (("kg", 18), ("g", 180)):
            entry = stats["by_unit"][unit]
            assert "sum" not in entry
            assert entry["count"] == 2 and "max" not in entry
        assert exposed["summary"]["numeric_fields"]["amount"] == stats
    if case == "verified-subtotal":
        assert result.summary["excluded_rows"]["subtotal_rows"] == 1
    if case == "row-total":
        assert result.summary["total_count"] == "8" and "allRows" not in result.summary.get("numeric_fields", {})
    if case == "constant-quantity":
        assert set(result.summary["numeric_fields"]["capacity"]) == {"count", "note"}
    if case in {"empty-page", "missing-path"}:
        assert bool(result.summary.get("row_structure")) is (case == "missing-path")
        if case == "empty-page":
            assert result.summary["row_collection"]["empty"] and result.summary["empty_page"]
            assert exposed["diagnosis"]["cause"] == "empty_page"
        else:
            assert exposed["diagnosis"]["cause"] == "provider"


@pytest.mark.parametrize("case", ["failed-page", "row-total", "conflicting-row-total", "empty-page", "missing-path"])
def test_failed_page_keeps_received_rows_and_the_resume_page(case, monkeypatch):
    def reply(request):
        if case in {"row-total", "conflicting-row-total"}:
            page = int(request.url.params["pageNo"])
            return httpx.Response(200, json={"items": [{"facet": str(page) + suffix, "amount": amount,
                "allRows": total} for suffix, amount, total in [("a", 12, 8), ("b", 24, 9 if case == "conflicting-row-total" else 8)]]})
        if request.url.params["pageNo"] == "2":
            if case in {"empty-page", "missing-path"}:
                return httpx.Response(200, json={"totalCount": 8, **({"items": {"item": []}} if case == "empty-page" else {})})
            return httpx.Response(200, json={"header": {"resultCode": "E1", "resultMsg": "Unavailable"}})
        return httpx.Response(200, json={"items": [{"amount": 12}, {"amount": 24}], "totalCount": 8})

    doc = simple_document()
    if case in {"row-total", "conflicting-row-total"}:
        doc["response_fields"] = [{"endpoint_id": "GET /getList", "name": "allRows", "semantic": {"kind": "total_count"}}]
    api = caller(reply, document=doc)
    params = {"pageNo": "1", "numOfRows": "2"}
    result = run(api.call("openapi_new:15000001", "getList", params,
        RowSelection.build({"amount": ">20"}, ["amount"]) if case in {"row-total", "conflicting-row-total"} else None, max_pages=3))
    if case in {"empty-page", "missing-path"}:
        assert result.summary["provider_requests"] == result.summary["attempted_pages"] == 2 and len(result.rows) == 2
        assert result.summary["pages"] == (2 if case == "empty-page" else 1)
        assert result.summary["total_count"] == "8"
        assert result.summary["scan_diagnosis"]["cause"] == ("empty_page" if case == "empty-page" else "provider")
        monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
        _, exposed = run(server.create_server().call_tool("call_public_api", {
            "service_id": doc["service_id"], "operation_id": "getList", "params": params, "max_pages": 3}))
        assert exposed["diagnosis"]["cause"] == ("empty_page" if case == "empty-page" else "partial_failure")
        return
    if case in {"row-total", "conflicting-row-total"}:
        assert result.summary["pages"] == result.summary["provider_requests"] == 3 and len(result.rows) == 3
        assert "allRows" not in result.summary.get("numeric_fields", {})
        if case == "row-total":
            assert result.summary["total_count"] == "8" and result.summary["unscanned_rows"] == 2
            assert "pageNo를 4부터" in result.summary["note"]
        else:
            assert "total_count" not in result.summary and result.summary["row_total_count"]["status"] == "conflict"
        return
    assert result.ok and len(result.rows) == 2
    assert result.summary["pages"] == 1 and result.summary["attempted_pages"] == 2
    assert result.summary["provider_requests"] == 2
    assert "pageNo를 2부터" in result.summary["stopped"]


def test_cache_reselects_raw_rows_without_another_provider_request():
    seen = []
    rows = [{"place": "alpha", "amount": 12}, {"place": "beta", "amount": 24}]
    api = caller(lambda _: httpx.Response(200, json={"items": rows}), recorded=seen)
    api._response_cache = ResponseCache()
    first = run(api.call("openapi_new:15000001", "getList", {"pageNo": "1"}, RowSelection.build({"place": "alpha"}, ["amount"])))
    second = run(api.call("openapi_new:15000001", "getList", {"pageNo": "1"}, RowSelection.build({"place": "beta"}, ["amount"])))
    assert first.rows == [{"amount": 12}] and second.rows == [{"amount": 24}]
    assert len(seen) == 1 and second.summary["provider_requests"] == 0
    assert first.page_mark == second.page_mark


@pytest.mark.parametrize("source_period", [True, False], ids=["source-period", "synthetic-period"])
def test_sweep_preserves_the_source_period_column(source_period):
    operation = endpoint()
    field = request_field(operation["endpoint_id"], "stamp")
    field["semantic"] = {"kind": "period", "granularity": "YM", "format": "YYYYMM"}
    doc = detail_document([operation], [field])
    doc["service_id"] = "openapi_new:19990098"
    doc["response_fields"] = [{"endpoint_id": operation["endpoint_id"], "name": "stamp", "semantic": {"kind": "date"}},
                              {"endpoint_id": operation["endpoint_id"], "name": "amount", "semantic": {"kind": "numeric", "additive": True, "temporal_kind": "stock"}}]
    api = caller(lambda request: httpx.Response(200, json={
        "items": [{**({"STAMP": "20250117"} if source_period else {}),
                   "amount": 12 if request.url.params["stamp"] == "202601" else 24}], "totalCount": 1,
    }), document=doc)
    result = run(api.sweep(doc["service_id"], "getList", {}, "stamp", "202601", "202602",
        RowSelection.build(None, ["stamp", "amount"])))
    assert result.rows == [{"stamp": "20250117" if source_period else "202601", "amount": 12},
                           {"stamp": "20250117" if source_period else "202602", "amount": 24}]
    assert result.summary["provider_requests"] == 2
    stats = result.summary["numeric_fields"]["amount"]
    assert "sum" not in stats
    assert stats["count"] == 2 and "max_at" not in stats


@pytest.mark.parametrize("case", ["requested_aggregate_unverified", "requested_aggregate_partial_scope", "fields_hidden_dimension",
                                   "requested_aggregate_nonmeasure", "requested_aggregate_mixed_units", "requested_aggregate_sweep",
                                   "wide-display-budget", "display-budget-cache-and-empty",
                                   "export-local", "export-small", "export-formula", "export-partial",
                                   "export-budget", "export-failure"])
def test_requested_statistics_preserve_rows_scope_and_transport(case, monkeypatch, request):
    if case.startswith("export-"):
        import csv
        import hashlib
        from pathlib import Path
        from dataportal_search import config

        # 기존 선택 표에서 표시 전 문자열 표와 CSV의 결속을 검사한다.
        directory = request.getfixturevalue("tmp_path")
        monkeypatch.setattr(config, "LOCAL_DATA_DIR", directory)
        monkeypatch.setattr(config, "RESULT_EXPORT_TTL_SECONDS", 7200)
        count = 50 if case == "export-small" else 18 if case == "export-budget" else 61
        rows = [{"label": f"{i:04d}", "body": ' long, "quoted"\n' + "가" * 150} for i in range(count)]
        rows[-1]["body"] = "https://example.test/file?serviceKey=hidden-url-key&item=1"
        if case == "export-budget":
            rows = [{**row, "extra": "다" * 200} for row in rows]
        if case == "export-formula":
            for row, value in zip(rows[3:7], [" \t=1+2", "+2", "-4", "@SUM(A1)"]):
                row["body"] = value
        doc, seen = detail_document([endpoint()]), []
        doc["request_fields"] = [
            {**request_field(doc["endpoints"][0]["endpoint_id"], name), "semantic": {"kind": "paging", "role": role}}
            for name, role in (("pageNo", "page"), ("numOfRows", "size"))
        ]
        total = 150 if case == "export-partial" else count
        api = caller(lambda _: httpx.Response(200, json={"items": rows, "totalCount": total}), document=doc, recorded=seen)
        api._response_cache = ResponseCache()
        monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
        args = {"service_id": doc["service_id"], "operation_id": "getList", "fields": list(rows[0]),
                "match": {"label": "*"}, "max_pages": 1, "request_id": "selection-contract"}
        tools = server.create_server()
        description = next(tool.description for tool in run(tools.list_tools()) if tool.name == "call_public_api")
        assert f"최대 {config.RESULT_EXPORT_TTL_SECONDS}초 보관" in description
        assert "최대 300초 보관" not in description
        if case == "export-budget":
            from dataportal_search.mcp import call_projection
            monkeypatch.setattr(call_projection, "MAX_CALL_BYTES", 7000)
        if case == "export-failure":
            from dataportal_search.mcp import result_delivery
            def denied(*args, **kwargs):
                raise PermissionError("synthetic write failure")
            monkeypatch.setattr(result_delivery.ResultExports, "_directory", denied)
        _, first = run(tools.call_tool("call_public_api", args))
        if case == "export-failure":
            assert first["ok"] and "export" not in first["summary"]
            assert first["summary"]["export_error"]["cause"] == "result_export"
            assert len(seen) == 1 and not (directory / "exports").exists()
            return
        if case == "export-small":
            assert "export" not in first["summary"]
            assert not (directory / "exports").exists()
            return
        exported = first["summary"].get("export")
        assert exported is not None
        path = Path(exported["path"])
        assert path.is_absolute() and path.read_bytes().startswith(b"\xef\xbb\xbf")
        with path.open(encoding="utf-8-sig", newline="") as stream:
            delivered = list(csv.DictReader(stream))
        from dataportal_search.mcp.publicapi.service_key import redact_response_urls
        safe_rows, _ = redact_response_urls(rows)
        expected = [dict(row) for row in safe_rows]
        if case == "export-formula":
            for row in expected[3:7]:
                row["body"] = "'" + row["body"]
        assert delivered == expected
        digest = hashlib.sha256(json.dumps(safe_rows, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()
        assert exported["rows"] == count and exported["columns"] == list(rows[0])
        assert exported["result_sha256"] == first["summary"]["result_sha256"] == digest
        assert exported["partial_source"] is (case == "export-partial")
        from datetime import datetime
        assert exported["ttl_seconds"] == config.RESULT_EXPORT_TTL_SECONDS
        expires = datetime.fromisoformat(exported["expires_at"]).timestamp()
        created = datetime.fromisoformat(exported["created_at"]).timestamp()
        assert 0 < expires - created <= config.RESULT_EXPORT_TTL_SECONDS
        assert exported["source_scope"]["scanned_rows"] == count
        if case == "export-partial":
            assert exported["unscanned_rows"] == total - count and "받은 범위 전체" in exported["note"]
        manifest = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
        assert expires == min(datetime.fromisoformat(receipt["received_at"]).timestamp() for receipt in manifest["source_receipts"]) + config.RESULT_EXPORT_TTL_SECONDS
        assert manifest["csv_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
        assert manifest["result_sha256"] == digest and manifest["source_receipts"]
        assert manifest["conditions_sha256"] and manifest["source_receipts"][0]["sha256"]
        # 서버가 쓴 CSV의 실제 속성이 반환 summary.export에 사실로 있다(원기관 원파일의 속성이 아니다). 재사용 응답도 같다.
        raw_bytes = path.read_bytes()
        assert (exported["format"], exported["encoding"], exported["bom"], exported["delimiter"], exported["line_ending"]) == (
            "csv", "utf-8-sig", True, ",", "\r\n")
        assert exported["bom"] is raw_bytes.startswith(b"\xef\xbb\xbf") and raw_bytes.decode("utf-8-sig").split("\r\n")[0] == ",".join(rows[0])
        assert exported["bytes"] == len(raw_bytes) and exported["csv_sha256"] == hashlib.sha256(raw_bytes).hexdigest()
        assert exported["csv_sha256"] == manifest["csv_sha256"] != exported["result_sha256"]
        assert exported["column_count"] == len(rows[0]) and exported["formula_escaped_cells"] == (4 if case == "export-formula" else 0)
        assert manifest["encoding"] == exported["encoding"] and manifest["format"] == exported["format"]
        judged = first["summary"]["outcome"]
        assert judged["verdict"] == ("partial" if case == "export-partial" else "available")
        assert any(step["kind"] == "deliver_export" and step["basis"] == "summary.export" for step in judged["next"])
        assert "hidden-url-key" not in path.read_text(encoding="utf-8-sig") + path.with_suffix(".json").read_text(encoding="utf-8")
        assert len(json.dumps(first, ensure_ascii=False, indent=2).encode()) <= (7000 if case == "export-budget" else 24 * 1024)
        _, second = run(tools.call_tool("call_public_api", {**args, "row_offset": first["summary"]["next_row_offset"]}))
        assert second["summary"]["export"] == exported
        assert len(seen) == 1 and second["summary"]["provider_requests"] == 0
        if case == "export-partial":
            _, resumed = run(tools.call_tool("call_public_api", {**args, "params": {"pageNo": 2, "numOfRows": count}}))
            segment = resumed["summary"]["export"]
            assert segment["path"] != exported["path"] and segment["partial_source"]
            assert segment["rows"] == count
            assert segment["source_scope"]["skipped_rows"] == count
            assert segment["source_scope"]["scanned_rows"] == count
            assert segment["source_scope"]["unscanned_rows"] == total - 2 * count
            assert len(seen) == 2
        if case == "export-local":
            # 요청·조건이 달라지면 값이 같아도 산출물 결속을 공유하지 않는다.
            _, other = run(tools.call_tool("call_public_api", {**args, "request_id": "another-question"}))
            assert other["summary"]["export"]["path"] != exported["path"]
            _, changed = run(tools.call_tool("call_public_api", {**args, "match": {"label": "*|*"}}))
            other_manifest = json.loads(Path(changed["summary"]["export"]["path"]).with_suffix(".json").read_text(encoding="utf-8"))
            assert other_manifest["result_sha256"] == digest
            assert other_manifest["conditions_sha256"] != manifest["conditions_sha256"]
            # 변조된 파일을 성공으로 재사용하지 않는다.
            path.write_bytes(b"changed")
            _, tampered = run(tools.call_tool("call_public_api", args))
            assert "export" not in tampered["summary"] and "지문" in tampered["summary"]["export_error"]["message"]
            monkeypatch.setattr(config, "RESULT_EXPORT_MAX_FILES", 1)
            _, limited = run(tools.call_tool("call_public_api", {**args, "request_id": "quota"}))
            assert limited["summary"]["export"]["rows"] == count
            assert len(list((directory / "exports").rglob("*.csv"))) == 1
            from dataportal_search.mcp import result_delivery
            future = result_delivery.time.time() + config.RESULT_EXPORT_TTL_SECONDS + 1
            with monkeypatch.context() as expired_clock:
                expired_clock.setattr(result_delivery.time, "time", lambda: future)
                _, expired = run(tools.call_tool("call_public_api", args))
            assert "export" not in expired["summary"] and "만료" in expired["summary"]["export_error"]["message"]
            assert not list((directory / "exports").rglob("*.csv"))
            monkeypatch.setattr(config, "RESULT_EXPORT_MAX_BYTES", 1)
            _, oversized = run(tools.call_tool("call_public_api", {**args, "request_id": "too-large"}))
            assert "export" not in oversized["summary"] and "용량" in oversized["summary"]["export_error"]["message"]
            assert not list((directory / "exports").rglob("*.csv"))
            run(api.aclose())
            assert not path.exists() and not Path(other["summary"]["export"]["path"]).exists()
            assert len(seen) == 1
        return
    if case in {"wide-display-budget", "display-budget-cache-and-empty"}:
        from dataportal_search.mcp import call_projection
        import hashlib

        budget = 16000
        monkeypatch.setattr(call_projection, "MAX_CALL_BYTES", budget)
        rows = [{"facet": f"site-{i}", "amount": i, **{f"column-{j}": "가" * 60 for j in range(12)}} for i in range(18)]
        doc = detail_document([endpoint()])
        doc["response_fields"] = [{"endpoint_id": doc["endpoints"][0]["endpoint_id"], "name": "amount",
                                   "semantic": {"kind": "numeric", "unit": "kg", "additive": True}}]
        seen = []
        api = caller(lambda _: httpx.Response(200, json={"items": rows, "totalCount": len(rows)}), document=doc, recorded=seen)
        api._response_cache = ResponseCache()
        monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
        args = {"service_id": doc["service_id"], "operation_id": "getList", "max_pages": 1,
                "aggregates": {"amount": ["sum"]}, "group_by": ["facet"]}
        tools = server.create_server()
        content, first = run(tools.call_tool("call_public_api", args))
        assert len(content[0].text.encode("utf-8")) <= budget
        assert len(json.dumps(first, ensure_ascii=False, default=str).encode("utf-8")) <= budget
        assert first["ok"] and 0 < len(first["rows"]) < len(rows)
        collected, window = [], first
        digest = hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        stats = first["summary"]["requested_statistics"]
        while True:
            info = window["summary"]
            assert window["ok"] and info["returned_rows"] == len(window["rows"])
            assert info["row_offset"] == len(collected) and info["result_sha256"] == digest
            assert info["scanned_rows"] == len(rows) and info["requested_statistics"] == stats
            assert stats["rows"] == len(rows) and stats["groups"][0]["fields"]["amount"]["unit"] == "kg"
            assert len(json.dumps(window, ensure_ascii=False, default=str).encode("utf-8")) <= budget
            collected.extend(window["rows"])
            if info["next_row_offset"] is None:
                break
            assert info["next_row_offset"] == len(collected)
            _, window = run(tools.call_tool("call_public_api", {**args, "row_offset": info["next_row_offset"]}))
        assert collected == rows and len(seen) == 1
        if case == "display-budget-cache-and-empty":
            _, narrow = run(tools.call_tool("call_public_api", {**args, "fields": ["facet", "amount"]}))
            assert len(narrow["rows"]) == len(rows) and narrow["summary"]["provider_requests"] == 0
            _, empty = run(tools.call_tool("call_public_api", {**args, "match": {"facet": "absent"}}))
            assert empty["ok"] and empty["data_status"] == "no_data" and empty["rows"] == []
            assert len(seen) == 1
        else:
            oversized = PublicApiResult(doc["service_id"], "getList", True, 200, "application/json", {}, "", False,
                                        rows=rows, summary={"rows": len(rows), "partial_file": True,
                                                            "units": {"amount": "kg"}, "note": "가" * budget})
            failed = project_call(oversized)
            assert len(json.dumps(failed, ensure_ascii=False, default=str).encode("utf-8")) <= budget
            assert not failed["ok"] and failed["diagnosis"]["cause"] == "display_budget"
            assert failed["summary"]["partial_file"] and failed["summary"]["units"] == {"amount": "kg"}
            assert failed["summary"]["note"]["display_omitted"]
        return
    operation = endpoint()
    partial = case == "requested_aggregate_partial_scope"
    sweep = case == "requested_aggregate_sweep"
    doc = detail_document([operation], [request_field(operation["endpoint_id"], "stamp")])
    doc["request_fields"][0]["semantic"] = {"kind": "period", "granularity": "YM", "format": "YYYYMM"}
    if case == "requested_aggregate_nonmeasure":
        doc["response_fields"] = [{"endpoint_id": operation["endpoint_id"], "name": "amount", "semantic": {"kind": "date"}}]
    if case in {"requested_aggregate_mixed_units", "fields_hidden_dimension"}:
        doc["response_fields"] = [{"endpoint_id": operation["endpoint_id"], "name": "amount", "semantic": {"kind": "numeric", "unit_field": "scale"}}]
    rows = [{"facet": f"site-{i}", "amount": i, "scale": "kg" if i < 30 else "g"} for i in range(60)]
    if case == "fields_hidden_dimension":
        rows = [{**row, "scale": "kg"} for row in rows]
    seen = []
    api = caller(lambda _: httpx.Response(200, json={"items": rows, "totalCount": 120 if partial else 60}), document=doc, recorded=seen)
    api._response_cache = ResponseCache()
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    arguments = {"service_id": doc["service_id"], "operation_id": "getList", "match": {"amount": ">=10"},
                 "max_pages": 1, "row_offset": 20, "fields": ["facet"] if case == "fields_hidden_dimension" else ["facet", "amount"],
                 "aggregates": {"amount": ["sum", "mean", "median", "min", "max"]}}
    if sweep:
        arguments["sweep"] = {"param": "stamp", "from": "202601", "to": "202602"}
    _, result = run(server.create_server().call_tool("call_public_api", arguments))
    assert result["ok"]
    stats = result["summary"]["requested_statistics"]
    assert stats["basis"] == "client_specified" and stats["semantic_validation"] == "unverified"
    assert stats["rows"] == (100 if sweep else 50) and stats["partial"] is partial
    assert len(seen) == (2 if sweep else 1)
    assert result["rows"][0]["facet"] == "site-30"
    if case == "fields_hidden_dimension":
        assert all(set(row) == {"facet"} for row in result["rows"])
        assert "amount" not in result["summary"].get("numeric_fields", {})
    field = stats["fields"]["amount"]
    if case == "requested_aggregate_mixed_units":
        assert field["reason"] and "sum" not in field
    else:
        assert field["sum"] == (3450 if sweep else 1725)
        assert field["mean"] == field["median"] == 34.5
        assert field["min"] == 10 and field["max"] == 59
    # 같은 원응답의 다른 표시 창도 같은 집계이며 추가 기관 요청이 없다.
    arguments["row_offset"] = 0
    _, first_window = run(server.create_server().call_tool("call_public_api", arguments))
    assert first_window["summary"]["requested_statistics"] == stats
    assert len(seen) == (2 if sweep else 1)


@pytest.mark.parametrize("aggregates", [{"amount": ["sql"]}, {str(i): ["sum"] for i in range(6)}, {"amount": []}, {"sum": ["amount"]}])
def test_requested_statistics_reject_invalid_shapes_before_transport(aggregates, monkeypatch):
    seen = []
    api = caller(lambda _: httpx.Response(200, json={"items": []}), recorded=seen)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": "openapi_new:15000001", "operation_id": "getList", "aggregates": aggregates}))
    assert not result["ok"] and not seen
    assert '{"열이름": ["sum"]}' in result["error"]


@pytest.mark.parametrize("case", ["two_columns", "missing_group", "group_limit", "partial_groups", "semantic_category"])
def test_requested_group_statistics_are_explicit_and_bounded(case, monkeypatch):
    ep = endpoint()
    doc = detail_document([ep])
    doc["response_fields"] = [{"endpoint_id": ep["endpoint_id"], "name": "amount", "semantic": {"kind": "category"}}]
    rows = [{"area": "alpha", "class": "a", "amount": 12}, {"area": "alpha", "class": "a", "amount": 24},
            {"area": "alpha", "class": "b", "amount": 10}, {"area": "beta", "class": "a", "amount": 0}]
    group_by = ["area", "class"] if case == "two_columns" else ["area"]
    if case == "missing_group":
        rows = [{"area": None, "amount": 12}, {"amount": 24}, {"area": "", "amount": 0}]
    if case == "group_limit":
        rows = [{"area": str(i), "amount": i} for i in range(55)]
    seen = []
    total = len(rows) + 10 if case == "partial_groups" else len(rows)
    api = caller(lambda _: httpx.Response(200, json={"items": rows, "totalCount": total}), document=doc, recorded=seen)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "getList", "fields": ["amount"],
        "aggregates": {"amount": ["sum", "mean"]}, "group_by": group_by, "max_pages": 1}))
    assert result["ok"], result
    stats = result["summary"]["requested_statistics"]
    assert stats["basis"] == "client_specified" and stats["semantic_validation"] == "unverified"
    assert stats["partial"] is (case == "partial_groups")
    assert stats["complete"] is (case != "partial_groups")
    assert stats["group_by"] == group_by and len(seen) == 1
    assert all(set(row) == {"amount"} for row in result["rows"])
    if case == "group_limit":
        assert stats["groups_total"] == 55 and len(stats["groups"]) == 50
        assert stats["truncated"] and stats["omitted_groups"] == 5
    elif case == "missing_group":
        assert stats["missing_group_rows"] == 3 and len(stats["groups"]) == 1
        assert stats["groups"][0]["conditions"] == {"area": None}
        assert stats["groups"][0]["fields"]["amount"]["sum"] == 36
    else:
        assert stats["groups"][0]["fields"]["amount"]["sum"] == (36 if case == "two_columns" else 46)


@pytest.mark.parametrize("group_by,aggregates", [([], {"amount": ["sum"]}), (["a", "b", "c"], {"amount": ["sum"]}),
                                               (["a", "a"], {"amount": ["sum"]}), ([" "], {"amount": ["sum"]}), (["a"], None)])
def test_requested_groups_validate_before_transport(group_by, aggregates, monkeypatch):
    seen = []
    api = caller(lambda _: httpx.Response(200, json={"items": []}), recorded=seen)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": "openapi_new:15000001", "operation_id": "getList", "aggregates": aggregates, "group_by": group_by}))
    assert not result["ok"] and not seen and "group_by" in result["error"]


@pytest.mark.parametrize("case", ["unknown_total", "skipped_page", "sweep", "units", "empty"])
def test_requested_group_scope_and_units_are_explicit(case):
    ep = endpoint()
    param = request_field(ep["endpoint_id"], "stamp")
    param["semantic"] = {"kind": "period", "granularity": "YM", "format": "YYYYMM"}
    page = request_field(ep["endpoint_id"], "pageNo")
    page["semantic"] = {"kind": "paging", "role": "page"}
    size = request_field(ep["endpoint_id"], "numOfRows")
    size["semantic"] = {"kind": "paging", "role": "size"}
    doc = detail_document([ep], [param, page, size])
    doc["response_fields"] = [{"endpoint_id": ep["endpoint_id"], "name": "amount", "semantic": {"kind": "numeric", "unit_field": "scale"}}]
    rows = [{"area": "a", "amount": 12, "scale": "kg"}, {"area": "a", "amount": 24, "scale": "g"}]
    body = {"items": [] if case == "empty" else rows}
    if case != "unknown_total":
        body["totalCount"] = 0 if case == "empty" else 4 if case == "skipped_page" else 2
    api = caller(lambda _: httpx.Response(200, json=body), document=doc)
    kwargs = {"aggregates": {"amount": ["sum"]}, "group_by": ["scale"], "max_pages": 1}
    if case == "sweep":
        result = run(api.sweep(doc["service_id"], "getList", {}, "stamp", "202601", "202602", **kwargs))
    else:
        result = run(api.call(doc["service_id"], "getList", {"pageNo": "2", "numOfRows": "2"} if case == "skipped_page" else {}, **kwargs))
    stats = result.summary["requested_statistics"]
    assert stats["complete"] is (None if case == "unknown_total" else case != "skipped_page")
    assert stats["partial"] is (case == "skipped_page")
    assert stats["missing_group_policy"] == "null_bucket"
    if case == "empty":
        assert stats["groups"] == [] and stats["groups_total"] == 0
    else:
        assert stats["groups"][0]["fields"]["amount"]["sum"] == (24 if case == "sweep" else 12)
        assert stats["groups"][0]["fields"]["amount"]["unit"] == "kg"


@pytest.mark.parametrize("values, warning", [(["A", "A"], False), (["A"], False), (["A", "B"], True), (["Y", "A"], True)])
def test_unfiltered_parameter_needs_multiple_observed_values(values, warning):
    ep = endpoint()
    param = request_field(ep["endpoint_id"], "periodChoice")
    param["semantic"] = {"kind": "enum"}
    doc = detail_document([ep], [param])
    rows = [{"PERIOD_CHOICE": value} for value in values]
    api = caller(lambda _: httpx.Response(200, json={"items": rows}), document=doc)
    result = run(api.call(doc["service_id"], "getList", {"periodChoice": "Y"}))
    assert bool(result.summary.get("unfiltered_params")) is warning


@pytest.mark.parametrize("case", ["match_one_page", "fields_only", "two_pages", "not_watched", "column_missing"])
def test_watched_column_order_is_read_before_row_selection(case):
    """거르기·열 줄이기와 상관없이 지켜볼 열의 첫 출현 순서를 거르기 전 전체 응답에서 센다(반대: 지켜보지 않으면 안 싣는다)."""
    from dataclasses import replace
    kinds = ["ITEM", "A", "A", "B", "ITEM", "C"]
    rows = [{"OBJ_ID": kind, "ITM_ID": f"c{n}"} for n, kind in enumerate(kinds)]
    if case == "column_missing":
        rows[3] = {"ITM_ID": "x"}

    def reply(request):
        page = int(request.url.params["pageNo"])
        window = rows[(page - 1) * 3:page * 3] if case == "two_pages" else rows
        return httpx.Response(200, json={"items": window, "totalCount": len(rows)})

    api = caller(reply, document=simple_document())
    selection = {"match_one_page": RowSelection.build({"ITM_ID": "c1"}, None),
                 "fields_only": RowSelection.build(None, ["ITM_ID"]),
                 "two_pages": RowSelection.build({"ITM_ID": "c1"}, ["ITM_ID"]),
                 "not_watched": RowSelection.build({"ITM_ID": "c1"}, None),
                 "column_missing": RowSelection.build({"ITM_ID": "c1"}, None)}[case]
    if case != "not_watched":
        selection = replace(selection, watch="OBJ_ID")
    result = run(api.call("openapi_new:15000001", "getList", {"pageNo": "1", "numOfRows": "3"}, selection,
                          max_pages=2 if case == "two_pages" else None))
    if case == "not_watched":
        assert "watched_values" not in result.summary
    elif case == "column_missing":
        assert "watched_values" not in result.summary
    else:
        assert result.summary["watched_values"] == ["ITEM", "A", "B", "C"]
        assert len(result.rows) == (6 if case == "fields_only" else 1)


@pytest.mark.parametrize("count,members", [(34, 1), (48, 1), (8, 2)])
def test_automatic_comparison_groups_skip_singletons_and_share_axes(count, members):
    from dataportal_search.mcp.publicapi.summaries import _summarize_for
    from dataportal_search.mcp.publicapi.spec import OperationInfo
    rows = [{"X1": str(i // members), "X1_NM": f"group-{i // members}", "X1_OBJ_NM": "dimension", "amount": i + 1}
            for i in range(count)]
    op = OperationInfo(operation_id="offline", method="GET", url="https://offline.invalid", summary="", params=(), key_param=None,
                       classification_axes=frozenset({"X1"}), measures=frozenset({"amount"}),
                       semantics={"response_structure_hints": ["numbered_code_axes"]})
    summary = _summarize_for(rows, op, records=rows)
    assert summary["comparison_groups_total"] == count // members
    assert bool(summary.get("comparison_groups")) is (members > 1)
    assert summary["response_axes"]
    assert all("response_axes" not in group for group in summary.get("comparison_groups", []))


@pytest.mark.parametrize("surface", ["match", "fields", "aggregates"])
def test_ambiguous_whitespace_columns_require_exact_names(surface, monkeypatch):
    ep = endpoint()
    doc = detail_document([ep])
    rows = [{"기 관": 12, "기  관": 24}]
    api = caller(lambda _: httpx.Response(200, json={"items": rows}), document=doc)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    argument = {"match": {"기관": ">0"}} if surface == "match" else {"fields": ["기관"]} if surface == "fields" else {"aggregates": {"기관": ["sum"]}}
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "getList", **argument}))
    assert not result["ok"] and "정확" in result["error"]


@pytest.mark.parametrize("exact", [False, True])
def test_whitespace_column_aliases_preserve_explicit_choice(exact, monkeypatch):
    ep = endpoint()
    doc = detail_document([ep])
    rows = [{"기  관": "alpha", " 수 량 ": 12}, {"기  관": "beta", " 수 량 ": 24}]
    if exact:
        rows = [{"기  관": "alpha", " 수 량 ": 12, "수 량": 24}]
    query = "수 량" if exact else "수   량"
    api = caller(lambda _: httpx.Response(200, json={"items": rows}), document=doc)
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "getList", "match": {"기 관": "alpha"},
        "fields": [query], "aggregates": {query: ["sum"]}}))
    assert result["ok"], result
    assert result["summary"]["requested_statistics"]["fields"][query]["sum"] == (24 if exact else 12)


@pytest.mark.parametrize("surface", ["match", "fields", "aggregates"])
def test_exact_whitespace_column_never_falls_back_to_another_sparse_column(surface, monkeypatch):
    rows = [{" 값 ": 12}, {"값": 24}]
    api = caller(lambda _: httpx.Response(200, json={"items": rows}), document=detail_document([endpoint()]))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    arguments = {"match": {" 값 ": ">0"}} if surface == "match" else {"fields": [" 값 "]} if surface == "fields" else {"aggregates": {" 값 ": ["sum"]}}
    _, result = run(server.create_server().call_tool("call_public_api", {
        "service_id": "openapi_new:15000001", "operation_id": "getList", **arguments}))
    assert result["ok"], result
    if surface == "match":
        assert result["rows"] == [rows[0]]
    elif surface == "fields":
        assert result["rows"] == [{" 값 ": 12}, {" 값 ": ""}]
    else:
        stats = result["summary"]["requested_statistics"]["fields"][" 값 "]
        assert stats["sum"] == 12 and stats["count"] == 1 and stats["excluded_rows"] == 1


@pytest.mark.parametrize("size,file,partial", [
    (2 * 1024 * 1024, True, False),
    (4 * 1024 * 1024, True, False),
    (4 * 1024 * 1024 + 1, True, True),
    (2 * 1024 * 1024, False, False),
])
def test_file_receive_limit_is_separate_from_api_response_limit(size, file, partial):
    doc = file_document() if file else detail_document([endpoint()])
    line = b"alpha," + b"x " * 500 + b"\n"
    body = (b"name,value\n" + line * (size // len(line) + 1))[:size]
    assert len(body) == size
    api = skip_dns(caller(lambda _: httpx.Response(200, content=body), document=doc))
    cache = api._response_cache = ResponseCache()
    args = (doc["service_id"], "download" if file else "getList", {})
    result = run(api.call(*args))
    if not file:
        assert not result.ok and result.summary["failure_cause"] == "too_large"
        assert result.summary["max_response_bytes"] == 1024 * 1024
        return
    assert result.ok and bool(result.summary.get("partial_file")) is partial
    if partial:
        assert "앞 4MB만" in result.summary["note"]
        assert "나머지 행은 보지 못했습니다" in result.summary["note"]
    else:
        assert int(result.summary["total_count"]) == (size - 11 + len(line) - 1) // len(line)
    # 캐시 예산보다 큰 인코딩·부가정보는 저장하지 않는다.
    assert cache._bytes <= cache.max_bytes == 4 * 1024 * 1024
    again = run(api.call(*args))
    assert bool(again.summary.get("cache", {}).get("hit")) is (file and size < cache.max_bytes and not partial)


@pytest.mark.parametrize("screen_total,conflict", [(2, True), (800, False)])
@pytest.mark.parametrize("kind", ["fileData_api", "fileData_csv"])
def test_partial_file_distinguishes_screen_count_from_received_rows(screen_total, conflict, kind, monkeypatch):
    doc = file_document(service_id=f"{kind}:19990012")
    doc["file_info"] = {"total_rows": screen_total}
    api = skip_dns(caller(lambda _: httpx.Response(200, text="facet,amount\n" + "alpha,12\n" * 100),
                          document=doc, limits=CallLimits(max_file_bytes=200)))
    result = run(api.call(doc["service_id"], "download", {}, RowSelection.build({"facet": "missing"}, None)))
    assert result.summary["partial_file"] and result.summary["scanned_rows"] > 2 and result.rows == []
    assert result.summary["file_screen_total_rows"] == screen_total and "total_count" not in result.summary
    assert bool(result.summary.get("file_total_mismatch")) is conflict
    assert ("file_total_rows" not in result.summary) is conflict
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    _, exposed = run(server.create_server().call_tool("call_public_api", {
        "service_id": doc["service_id"], "operation_id": "download", "match": {"facet": "missing"}}))
    assert exposed["diagnosis"]["cause"] == "partial_file"
    note, next_step = exposed["summary"]["note"], exposed["diagnosis"]["next"]
    assert "query_file_data" not in note
    assert "query_file_data" in next_step and "기존 표" in next_step
    assert "허용" in next_step
    if conflict:
        assert "전체 2행 중" not in repr(exposed)
        assert "전체 행 수는 미확인" in exposed["summary"]["note"] and "전체 행 수는 미확인" in exposed["diagnosis"]["next"]
    else:
        assert "화면 기준 전체 800행 중" in exposed["summary"]["note"]
