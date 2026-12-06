"""응답·선택·캐시·오류·파일에서 URL의 키를 가린다."""

import csv
import io
import json
from urllib.parse import quote

import httpx
import pytest

from dataportal_search.mcp.call_projection import project_call
from dataportal_search.mcp.publicapi.selection import RowSelection
from dataportal_search.mcp.publicapi.response_cache import ResponseCache
from tests.dataportal_search.mcp.helpers import isolated_dataportal  # noqa: F401
from tests.dataportal_search.mcp.publicapi.helpers import (
    call, caller, file_call, file_document, request_field, run, simple_document, skip_dns,
)


def test_broken_http_compression_is_a_parse_failure_and_records_experience(tmp_path):
    from dataportal_search.mcp.experience import ExperienceStore

    class BrokenBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"not a gzip stream"

    api = caller(lambda _: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=BrokenBody()))
    api._experience = ExperienceStore(tmp_path / "experience")
    result = call(api)
    assert not result.ok and result.summary["failure_cause"] == "parse"
    saved = api._experience.read(result.service_id, result.operation_id)
    assert saved["last_outcome"] == "parse"


@pytest.mark.parametrize("error,cause", [(httpx.RemoteProtocolError, "provider"), (httpx.ReadError, "provider"),
                                        (httpx.ReadTimeout, "timeout")])
@pytest.mark.parametrize("file", [False, True])
def test_interrupted_response_body_is_a_failure_and_discards_partial_data(tmp_path, error, cause, file):
    from dataportal_search.mcp.experience import ExperienceStore
    closed = []
    class BrokenBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"private-partial-body"
            raise error("private-error serviceKey=private-key")
        async def aclose(self): closed.append(True)
    api = caller(lambda _: httpx.Response(200, headers={"content-length": "1127"}, stream=BrokenBody()),
                 **({"document": file_document()} if file else {}))
    api._experience = ExperienceStore(tmp_path / "experience")
    result = file_call(api) if file else call(api)
    assert not result.ok and result.summary["failure_cause"] == cause and not result.rows
    assert closed and "private-" not in json.dumps(result.__dict__, ensure_ascii=False)
    assert api._experience.read(result.service_id, result.operation_id)["last_outcome"] == cause


@pytest.mark.parametrize("case,expected", [
    ("unpacked", "unpacked_limit"), ("entries", "entries_limit"), ("depth", "depth_limit"),
    ("xml_depth", "depth_limit"), ("utf16_entity", "xml_declaration"), ("encrypted", "encrypted"),
    ("odt_encrypted", "encrypted"), ("size", "size_limit"), ("text", "text_limit"),
    ("damaged", "invalid_document"),
    ("zip_unpacked", "unpacked_limit"),
    ("xlsx_entity", "xml_declaration"), ("xlsx_shared_entity", "xml_declaration"),
    ("xlsx_external", "invalid_document"), ("xlsx_gap", "text_limit"),
    ("xlsx_shared_repeat", "text_limit"), ("xlsx_bad_reference", "invalid_document"),
    ("pptx_note_entity", "xml_declaration"), ("pptx_note_text", "text_limit"), ("pptx_pages", "pages_limit"),
])
def test_document_parsing_limits_reject_without_body_or_secret(case, expected, monkeypatch):
    from dataclasses import asdict, replace
    import zipfile
    from dataportal_search.mcp.publicapi import CallLimits
    from dataportal_search.mcp.publicapi.document_parser import parse

    limits = CallLimits()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        xml = b"<doc><p><t>private-body-secret</t></p></doc>"
        if case in {"unpacked", "zip_unpacked"}:
            xml = b"<doc>" + b"x" * 4000 + b"</doc>"
            limits = replace(limits, max_document_unpacked_bytes=100)
        elif case == "entries":
            limits = replace(limits, max_document_entries=1)
        elif case == "xml_depth":
            limits = replace(limits, max_document_depth=2)
        elif case == "text":
            limits = replace(limits, max_document_chars=5)
        elif case == "size":
            limits = replace(limits, max_document_bytes=10)
        elif case == "utf16_entity":
            xml = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE doc [<!ENTITY a "private-body-secret">]><doc>&a;</doc>'.encode("utf-16")
        name = "table.csv" if case == "zip_unpacked" else "a/b/c/d/hidden.xml" if case == "depth" else "word/document.xml"
        if case == "depth":
            limits = replace(limits, max_document_depth=2)
        archive.writestr(name, xml)
        archive.writestr("ignored.bin", "never execute")
        if case == "odt_encrypted":
            archive.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            archive.writestr("content.xml", "<doc>unreadable</doc>")
            # ODT로 판별되도록 DOCX 주 본문을 이름에서 제외한다.
        if case.startswith("xlsx_"):
            archive.writestr("xl/workbook.xml", '<workbook xmlns:r="urn:rels"><sheets><sheet name="안내" r:id="r1"/></sheets></workbook>')
            external = ' TargetMode="External"' if case == "xlsx_external" else ""
            archive.writestr("xl/_rels/workbook.xml.rels", f'<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"{external}/></Relationships>')
            declaration = '<!DOCTYPE doc [<!ENTITY a "private-body-secret">]><doc>&a;</doc>'
            sheet = '<worksheet><sheetData><row><c t="s"><v>0</v></c><c t="s"><v>0</v></c></row></sheetData></worksheet>'
            if case == "xlsx_entity":
                sheet = declaration
            elif case == "xlsx_gap":
                sheet = '<worksheet><sheetData><row r="1048576"/></sheetData></worksheet>'
            elif case == "xlsx_bad_reference":
                sheet = '<worksheet><sheetData><row><c r="ZZZ1"><v>1</v></c></row></sheetData></worksheet>'
            if case in {"xlsx_gap", "xlsx_shared_repeat"}:
                limits = replace(limits, max_document_chars=40)
            archive.writestr("xl/worksheets/sheet1.xml", sheet)
            archive.writestr("xl/sharedStrings.xml", declaration if case == "xlsx_shared_entity" else '<sst><si><t>' + 'x' * 30 + '</t></si></sst>')
    raw = bytearray(data.getvalue())
    if case == "encrypted":
        central = raw.index(b"PK\x01\x02")
        raw[central + 8] |= 1
        raw[6] |= 1
    elif case == "odt_encrypted":
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            archive.writestr("content.xml", "<doc>private-body-secret</doc>")
            archive.writestr("META-INF/manifest.xml", '<manifest><encryption-data/></manifest>')
        raw = data.getvalue()
    elif case == "damaged":
        raw = raw[:40]
    elif case.startswith("pptx_"):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("ppt/slides/slide1.xml", '<sld><p><t>slide</t></p></sld>')
            archive.writestr("ppt/slides/_rels/slide1.xml.rels", '<Relationships><Relationship Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/></Relationships>')
            note = '<notes><p><t>' + 'private-body-secret' * 10 + '</t></p></notes>'
            if case == "pptx_note_entity":
                note = '<!DOCTYPE notes [<!ENTITY a "private-body-secret">]><notes><p><t>&a;</t></p></notes>'
            elif case == "pptx_note_text":
                limits = replace(limits, max_document_chars=100)
            elif case == "pptx_pages":
                archive.writestr("ppt/slides/slide2.xml", "<sld/>")
                limits = replace(limits, max_document_pages=1)
            archive.writestr("ppt/notesSlides/notesSlide1.xml", note)
        raw = data.getvalue()
    result = parse(bytes(raw), asdict(limits))
    assert result["error"] == expected
    assert "private-body-secret" not in json.dumps(result)
    if case == "zip_unpacked":
        from dataportal_search.mcp import server
        from dataportal_search.mcp.publicapi import transport
        async def extract(data, limits, **kwargs):
            return parse(data, asdict(limits))
        monkeypatch.setattr(transport, "extract_document", extract)
        seen = []
        doc = file_document()
        doc["file_info"] = {"extension": "CSV"}
        api = skip_dns(caller(lambda _: httpx.Response(200, content=bytes(raw)), document=doc, limits=limits, recorded=seen))
        monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
        _, rejected = run(server.create_server().call_tool("call_public_api", {
            "service_id": doc["service_id"], "operation_id": "download"}))
        assert not rejected["ok"] and len(seen) == 1 and not rejected.get("rows")
        assert rejected["summary"]["document"]["status"] == expected
        assert rejected["diagnosis"]["cause"] == "too_large"
        assert "query_file_data" not in str(rejected) and "private-body-secret" not in str(rejected)


@pytest.mark.parametrize("known_size", [True, False])
def test_document_download_has_its_own_cap_and_does_not_parse_a_prefix(known_size):
    from dataportal_search.mcp.publicapi import CallLimits
    data = b"%PDF-1.7\n" + b"x" * 300
    api = caller(lambda _: httpx.Response(200, content=data) if known_size else httpx.Response(200, stream=httpx.ByteStream(data)), document=file_document(),
                 limits=CallLimits(max_response_bytes=32, max_document_bytes=100))
    result = file_call(api)
    assert not result.ok and result.summary["document"]["status"] == "size_limit"
    diagnosis = project_call(result)["diagnosis"]
    assert diagnosis["cause"] == "too_large"
    assert "100" in diagnosis["message"] and str(len(data) if known_size else 101) in diagnosis["message"]
    assert result.summary["document"]["size_is_lower_bound"] is not known_size
    assert "문서 화면" in diagnosis["next"] and diagnosis["page_url"].startswith("https://www.data.go.kr/")


@pytest.mark.parametrize("case,error", [("inflate", "unpacked_limit"), ("pages", "pages_limit"), ("characters", "text_limit")])
def test_pdf_decompression_page_and_text_limits(case, error):
    from dataclasses import asdict, replace
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, DecodedStreamObject
    from dataportal_search.mcp.publicapi import CallLimits
    from dataportal_search.mcp.publicapi.document_parser import parse

    writer = PdfWriter()
    page = writer.add_blank_page(width=100, height=100)
    limits = CallLimits()
    if case == "pages":
        writer.add_blank_page(width=100, height=100)
        limits = replace(limits, max_document_pages=1)
    elif case == "characters":
        # 표지가 만드는 쪽 경계 자체도 글자 상한을 넘으면 실패한다.
        limits = replace(limits, max_document_chars=1)
    else:
        stream = DecodedStreamObject()
        stream.set_data(b" " * 20_000)
        page[NameObject("/Contents")] = writer._add_object(stream.flate_encode())
        limits = replace(limits, max_document_unpacked_bytes=256)
    data = io.BytesIO()
    writer.write(data)
    result = parse(data.getvalue(), asdict(limits))
    assert result["error"] == error


@pytest.mark.parametrize("ranged", [False, True])
def test_document_parser_timeout_kills_the_process(monkeypatch, ranged):
    import asyncio
    from dataportal_search.mcp import server
    from dataportal_search.mcp.publicapi import CallLimits
    from dataportal_search.mcp.publicapi.document_text import extract_document

    class StuckProcess:
        returncode = None
        killed = False

        async def communicate(self, data=None):
            if self.returncode is None:
                await asyncio.Event().wait()
            return b"", b""

        def kill(self):
            self.killed = True
            self.returncode = -1

    processes, options = [], []

    async def spawn(*args, **kwargs):
        assert args[1] == "-I" and kwargs["stderr"] == asyncio.subprocess.DEVNULL
        import json
        options.append(json.loads(args[3]))
        process = StuckProcess()
        processes.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    limits = CallLimits(document_timeout_seconds=0.01)
    result = run(extract_document(b"%PDF-", limits, timeout=0.01,
                                 **({"page_start": 2, "page_end": 2} if ranged else {})))
    assert result["error"] == "timeout" and processes[0].killed
    assert (options[0].get("page_start") == 2) is ranged
    doc, seen = file_document(), []
    api = skip_dns(caller(lambda _: httpx.Response(200, content=b"%PDF-private-body-secret"),
                          document=doc, limits=limits, recorded=seen))
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    tools = server.create_server()
    args = {"service_id": doc["service_id"], "operation_id": "download", "fields": ["content"],
            **({"page_start": 2, "page_count": 1} if ranged else {})}
    async def go():
        _, first = await tools.call_tool("call_public_api", args)
        assert not first["ok"] and first["summary"]["provider_requests"] == 1
        _, again = await tools.call_tool("call_public_api", args)
        assert not again["ok"] and again["summary"]["provider_requests"] == 0
        assert len(processes) == 2 and all(p.killed for p in processes) and len(seen) == 1
        assert "private-body-secret" not in str(first) + str(again)
        assert "test-key" not in str(first) + str(again)
        if ranged:
            progress = first["summary"]["document"]["progress"]
            assert progress["failed_pages"] == [{"page": 2, "cause": "timeout"}]
            assert progress["completed_pages"] == [] and not progress["document_complete"]
    run(go())


def test_document_text_and_cached_pages_use_existing_key_url_and_markup_redaction(monkeypatch):
    from dataclasses import asdict
    import zipfile
    from dataportal_search.mcp.publicapi import transport
    from dataportal_search.mcp.publicapi.document_parser import parse

    async def extract(data, limits, **kwargs):
        return parse(data, asdict(limits))

    monkeypatch.setattr(transport, "extract_document", extract)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("word/document.xml", '<doc><p><t>test</t><t>-key</t></p><p><t>&lt;p&gt;본문&lt;/p&gt; https://example.test/view?slot=alpha&amp;amp;&amp;#115;erviceKey=url-secret</t></p></doc>')
        archive.writestr("word/_rels/document.xml.rels", '<link target="http://127.0.0.1/private?serviceKey=embedded-secret"/>')
    seen = []
    doc = file_document()
    api = skip_dns(caller(lambda _: httpx.Response(200, content=data.getvalue()), document=doc, recorded=seen))
    api._response_cache = ResponseCache()

    async def go():
        first = await api.call(doc["service_id"], "download", {}, RowSelection.build(None, ["content"]))
        second = await api.call(doc["service_id"], "download", {}, RowSelection.build({"content": "*본문*"}, ["content"]))
        assert first.ok and second.ok
        for result in (first, second):
            shown = project_call(result, text_offset=0)
            payload = json.dumps(shown, ensure_ascii=False)
            assert "본문" in payload and "<p>" not in payload
            assert all(secret not in payload for secret in ("test-key", "url-secret", "embedded-secret"))
        assert second.summary["provider_requests"] == 0
        miss = await api.call(doc["service_id"], "download", {},
                              RowSelection.build({"content": "*https://example.test/?serviceKey=match-secret*"}, ["content"]))
        assert "match-secret" not in json.dumps(project_call(miss), ensure_ascii=False)
    run(go())
    cached = repr(api._response_cache._entries)
    assert "url-secret" not in cached and "test-key" not in cached and "embedded-secret" not in cached
    assert len(seen) == 1


def test_sweep_keeps_redaction_count_and_safe_values():
    document = simple_document()
    document["request_fields"].append(request_field("GET /getList", "stamp", description="조회 연월 YYYYMM"))
    api = caller(lambda request: httpx.Response(200, json={"items": [{
        "link": "https://assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC"}]}), document=document)
    result = run(api.sweep("openapi_new:15000001", "getList", {"pageNo": "1"}, "stamp", "202601", "202602"))
    assert len(result.rows) == 2 and result.summary["redacted_url_values"] == 2
    assert "dummy-provider" not in repr(result) and "dummy-provider" not in json.dumps(project_call(result))


def test_match_diagnostics_do_not_reintroduce_provider_url_secrets():
    url = "https://assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC"
    api = caller(lambda request: httpx.Response(200, json={"items": [{"link": url}]}))
    result = run(api.call("openapi_new:15000001", "getList", {"pageNo": "1"}, RowSelection.build({"link": url}, None)))
    assert "dummy-provider" not in repr(result)
    assert result.summary["redacted_url_values"] == 1


def test_malformed_provider_url_still_masks_the_key_without_parsing_the_host():
    value = "https://[invalid/p?apiKey=dummy-provider&imageId=PUBLIC"
    result = call(caller(lambda request: httpx.Response(200, json={"items": [{"link": value}]})))
    assert result.ok and "dummy-provider" not in repr(result)
    assert "imageId=PUBLIC" in result.rows[0]["link"]


@pytest.mark.parametrize("value", [
    "https://assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC#part?key=PUBLIC-FRAGMENT",
    "/p?topic=PUBLIC&imageId=PUBLIC", "key=business-value OC=PUBLIC", "https://apis.data.go.kr/p?topic=PUBLIC",
])
def test_noncredential_query_values_and_fragments_are_preserved_exactly(value):
    result = call(caller(lambda request: httpx.Response(200, json={"items": [{"link": value}]})))
    assert result.rows == [{"link": value.replace("dummy-provider", "[redacted]")}]
    assert result.summary.get("redacted_url_values", 0) == int("dummy-provider" in value)


@pytest.mark.parametrize("values", [
    {"link": "https://assets.example.test/p?OC=dummy-provider&imageId=PUBLIC"},
    {"link": "https://assets.example.test/p?serviceKey=dummy-provider&serviceKey=dummy-other&imageId=PUBLIC"},
    {"link": "https://assets.example.test/p?serviceKey=test-key&imageId=PUBLIC"},
])
def test_url_redaction_also_covers_agency_names_duplicates_and_caller_key(values):
    result = call(caller(lambda request: httpx.Response(200, json={"items": [values]})))
    assert "dummy-provider" not in repr(result) and "dummy-other" not in repr(result)
    assert result.summary["redacted_url_values"] == (2 if "dummy-other" in values["link"] else 1)
    assert "imageId=PUBLIC" in result.rows[0]["link"]


def test_parallel_pages_keep_the_redaction_count_in_the_final_summary():
    def reply(request):
        page = int(request.url.params["pageNo"])
        return httpx.Response(200, json={"totalCount": 2, "items": [{"facet": str(page),
            "link": "https://assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC"}]})
    result = run(caller(reply).call("openapi_new:15000001", "getList", {"pageNo": "1", "numOfRows": "1"}, max_pages=2))
    assert len(result.rows) == 2 and result.summary["redacted_url_values"] == 2


@pytest.mark.parametrize("value", [
    'https:\\/\\/assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC',
    'https://assets.example.test/p\\u003fserviceKey\\u003ddummy-provider\\u0026imageId=PUBLIC',
])
def test_malformed_json_does_not_expose_escaped_url_credentials(value):
    result = call(caller(lambda request: httpx.Response(200, text='{broken: "' + value,
                                                     headers={"content-type": "application/json"})))
    assert not result.ok and "dummy-provider" not in repr(result)
    assert result.summary["redacted_url_values"] == 1


@pytest.mark.parametrize("name,encoding", [
    ("serviceKey", "json"), ("API_KEY", "xml"), ("oddAccessKey", "markup"),
    ("crtfcKey", "encoded_url"), ("%73erviceKey", "json"),
    ("serviceKey", "relative_nested"), ("OC", "protocol_relative"),
    ("OC", "relative_nested"),
    ("serviceKey", "encoded_relative"), ("serviceKey", "relative_markup"),
    ("OC", "relative_agency"),
    ("serviceKey", "relative_query"),
])
def test_provider_url_key_names_are_masked_before_selection_and_on_cache_hit(name, encoding):
    url = f"https://assets.example.test/picture?imageId=PUBLIC&{name}=dummy-provider&search=keep#anchor"
    if encoding in {"relative_nested", "encoded_relative", "relative_markup", "relative_agency"}:
        url = url.replace("https://assets.example.test", "..")
    elif encoding == "protocol_relative":
        url = url.replace("https:", "")
    elif encoding == "relative_query":
        url = "?" + url.partition("?")[2]
    value = quote(url, safe="") if encoding in {"encoded_url", "encoded_relative"} else url
    if encoding == "relative_nested":
        value = "x" * 4100 + json.dumps({"nested": {"link": url}})
    if encoding == "xml":
        response = httpx.Response(200, text=f'<response><items><item link="{value.replace("&", "&amp;")}"/>'
                                  '</items></response>', headers={"content-type": "application/xml"})
    else:
        if encoding in {"markup", "relative_markup"}:
            value = f'<a href="{url.replace("&", "&amp;")}">picture</a>'
        response = httpx.Response(200, json={"items": [{"link": value, "key": "business-value", "OC": "business-value"}]})
    doc = simple_document()
    if encoding == "relative_agency":
        doc["endpoints"][0]["url"] = "https://8.8.8.8/read"
        doc["request_fields"] = doc["request_fields"][1:]
    seen = []
    api = caller(lambda request: response, document=doc, recorded=seen)
    api._response_cache = ResponseCache()
    async def go():
        first = await api.call("openapi_new:15000001", "getList", {"pageNo": "1"})
        assert "dummy-provider" not in repr(first)
        assert first.summary["redacted_url_values"] == 1
        assert first.summary["provider_requests"] == 1
        safe = first.rows[0]["link"]
        assert "PUBLIC" in safe and "keep" in safe
        if encoding != "relative_query":
            assert (".." if encoding in {"relative_nested", "encoded_relative", "relative_markup", "relative_agency"} else "assets.example.test") in safe
        second = await api.call("openapi_new:15000001", "getList", {"pageNo": "1"},
                                RowSelection.build({"key": "business-value"} if encoding == "relative_nested" else {"link": safe}, ["link"]))
        assert second.rows == [{"link": safe}] and second.summary["provider_requests"] == 0
        assert second.summary["redacted_url_values"] == 1
        text = project_call(second, text_offset=0)
        assert text["ok"] and "dummy-provider" not in json.dumps(text)
        if encoding == "relative_nested":
            tail = project_call(second, text_offset=text["summary"]["text"]["next_offset"])
            assert tail["summary"]["text"]["sha256"] == text["summary"]["text"]["sha256"]
            assert "[redacted]" in tail["rows"][0]["link"] and "dummy-provider" not in json.dumps(tail)
        if encoding != "xml":
            assert first.rows[0]["key"] == "business-value"
            assert first.rows[0]["OC"] == "business-value"
        assert "dummy-provider" not in json.dumps(project_call(first))
        assert len(seen) == 1 and seen[0].url.path == ("/read" if encoding == "relative_agency" else "/B000/Service/getList")
    run(go())


@pytest.mark.parametrize("failure", ["provider", "malformed", "html"])
def test_url_key_masking_covers_error_outputs(failure):
    url = "https://assets.example.test/p?serviceKey=dummy-provider&imageId=PUBLIC"
    if failure == "provider":
        response = httpx.Response(200, json={"header": {"resultCode": "99", "resultMsg": url}})
    else:
        response = httpx.Response(200, text=("<html>" if failure == "html" else '{broken: "') + url,
                                  headers={"content-type": "application/json"})
    result = call(caller(lambda request: response))
    assert not result.ok and "dummy-provider" not in repr(result)
    assert result.summary["redacted_url_values"] == 1
    assert "imageId=PUBLIC" in result.error


def test_file_response_url_keys_are_masked_without_removing_business_values():
    response = httpx.Response(200, text='facet,link\nalpha,https://assets.example.test/p?authKey=dummy-provider&imageId=PUBLIC\n')
    result = file_call(caller(lambda request: response, document=file_document()))
    assert result.rows[0]["facet"] == "alpha" and "dummy-provider" not in repr(result)
    assert result.summary["redacted_url_values"] == 1


def test_decoded_file_keys_stay_masked_in_selection_text_and_cache():
    doc = file_document(service_id="fileData_csv:19990004")
    seen = []
    data = io.StringIO(newline="")
    writer = csv.DictWriter(data, ["facet&amp;tag", "token", "amount", "literal", "link"])
    writer.writeheader()
    for token, amount in [("00127", "&lt;1"), ("00128", "2"), ("00129", "4")]:
        writer.writerow({"facet&amp;tag": "가온&middot;길", "token": token, "amount": amount,
                         "literal": "&amp;lt;1", "link": "https://example.test/view?slot=alpha&amp;&#115;erviceKey=secret-value"})
    api = skip_dns(caller(lambda request: httpx.Response(200, text=data.getvalue()), document=doc, recorded=seen))
    api._response_cache = ResponseCache()

    async def go():
        first = await api.call(doc["service_id"], "download", {})
        shown = project_call(first)
        assert shown["rows"][0]["facet&amp;tag"] == "가온·길"
        assert shown["rows"][0]["token"] == "00127" and shown["rows"][0]["literal"] == "&lt;1"
        assert first.summary["detection_limit_values"]["amount"]["values"] == ["<1"]
        assert first.summary["numeric_fields"]["amount"]["count"] == 2
        assert "sum" not in first.summary["numeric_fields"]["amount"]
        selected = await api.call(doc["service_id"], "download", {},
                                  RowSelection.build({"facet&amp;tag": "가온·길"}, ["token", "amount"]))
        assert len(selected.rows) == 3 and selected.rows[0] == {"token": "00127", "amount": "<1"}
        text = await api.call(doc["service_id"], "download", {},
                             RowSelection.build({"token": "00127"}, ["literal"]))
        assert project_call(text, text_offset=0)["rows"] == [{"literal": "&lt;1"}]
        link = await api.call(doc["service_id"], "download", {},
                             RowSelection.build({"token": "00127"}, ["link"]))
        link_text = project_call(link, text_offset=0)["rows"][0]["link"]
        assert "slot=alpha" in link_text and "serviceKey=" in link_text
        for result in (first, selected, text, link):
            assert "secret-value" not in json.dumps(project_call(result), ensure_ascii=False)
        assert selected.summary["provider_requests"] == text.summary["provider_requests"] == link.summary["provider_requests"] == 0
        assert len(seen) == 1
    run(go())
