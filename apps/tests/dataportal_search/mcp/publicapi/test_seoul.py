"""서울 경로 키·고정 전송·표본 오류·예산·출처 계약. 실제 전송은 금지한다."""
import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest

from dataportal_search import config
from dataportal_search.mcp.publicapi import PublicApiCaller, PublicApiError
from tests.dataportal_search.mcp.publicapi.helpers import FakeNara
from tests.dataportal_search.mcp.helpers import isolated_dataportal, use_search  # noqa: F401

FIXTURES = Path(__file__).with_name("fixtures") / "seoul"
SID = "fileData_csv:15000001"
SECRET = "PRIVATE-Seoul+Key="


@pytest.mark.parametrize("switch,expected", [("0", "agency"), ("1", "agency_api")])
def test_seoul_search_card_switch(local, monkeypatch, switch, expected):
    from dataportal_search.mcp.document_projection import project_search
    monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_OPENAPI", switch)
    row = {**document(), "file_info": {**document()["file_info"], "extension": "XLSX"}, "facets":{"callable":[]}}
    card = project_search({"results": [row]}, 1)["results"][0]
    assert card["delivery"] == expected
    assert "agency_url" not in card and "file_info" not in card
    assert ("call_status" in card) is (switch == "0")
    if switch == "0":
        row["file_info"].pop("agency_url")
        assert card == project_search({"results": [row]}, 1)["results"][0]


@pytest.mark.parametrize("case,expected,units", [("rows", "agency_api", 2), ("required", "needs_input", 1),
    ("missing", "table", 2), ("key", "agency_key", 2), ("no_key", "agency_key", 0), ("limit", "limit", 1)])
def test_seoul_file_probe_contract(local, case, expected, units):
    from dataportal_search.mcp.file_probe import probe_file
    from dataportal_search.mcp.probe import ProbeBudget
    from dataportal_search.mcp.experience import ExperienceStore
    doc = document()
    doc["file_info"]["extension"] = "CSV" if case == "missing" else "SHP"
    doc["endpoints"] = [{"operation_id":"download", "method":"GET",
        "url":"https://www.data.go.kr/cmm/cmm/fileDownload.do?atchFileId=FILE_1&fileSn=1"}]
    def reply(request):
        if "SearchOpenAPIIOValueService" in request.url.path:
            if case == "missing": return httpx.Response(200, content=(FIXTURES/"spec_missing.json").read_bytes())
            raw = spec_response(optional=case == "required")
            if case == "required": raw["SearchOpenAPIIOValueService"]["row"][-1]["REQ_VALTYPE"] = "STRING(필수)"
            return httpx.Response(200, json=raw)
        if case == "key": return httpx.Response(200, content=(FIXTURES/"bad_key.txt").read_bytes())
        return httpx.Response(200, content=(FIXTURES/"data_1_5.json").read_bytes())
    api = make_caller(reply, doc=doc, key="" if case == "no_key" else SECRET)
    if case == "limit": api._seoul._reserve = lambda: (_ for _ in ()).throw(PublicApiError("limit", cause="limit"))
    store = ExperienceStore(local/"experience")
    async def no_sleep(delay): pass
    budget = ProbeBudget(store, 10, sleep=no_sleep)
    def factory(*args, **kwargs):
        api._before_request = kwargs["before_request"]
        return api
    class Files:
        async def request(self, method, path, **kwargs):
            assert case == "missing"
            if path.endswith("/query"): return {"columns":["count"], "rows":[[7]]}
            return {"tables": []} if method == "GET" else {"tables":[{"table":"whole", "rows":7}]}
    result = asyncio.run(probe_file(SID, doc, search=api._nara, files=Files(), budget=budget, caller_factory=factory))
    assert result["last_outcome"] == expected and result["request_units"] == units
    if case == "missing": assert result["cause"] == "no_data"
    store.record_file(SID, result)
    report = store.file_report()
    assert report["readable_ratio"] == int(expected in {"agency_api", "table"})
    assert report["strata"][0]["outcomes"] == {expected:1}
    if case not in {"limit", "no_key"}:
        assert json.loads((local/"project/api_storage/dataportal/seoul_openapi/daily.json").read_bytes())["used"] == (1 if case == "missing" else units)


@pytest.mark.parametrize("maximum,daily", [(0, 10), (1, 10), (10, 1)])
def test_seoul_file_probe_obeys_both_budgets(local, maximum, daily):
    from dataportal_search.mcp.file_probe import probe_file
    from dataportal_search.mcp.probe import ProbeBudget, ProbeStop
    from dataportal_search.mcp.experience import ExperienceStore
    seen = []
    api = make_caller(lambda r: (seen.append(r), httpx.Response(200, json=spec_response()))[1])
    async def no_sleep(delay): pass
    budget = ProbeBudget(ExperienceStore(local/"experience"), maximum, daily=daily, sleep=no_sleep)
    def factory(*args, **kwargs):
        api._before_request = kwargs["before_request"]
        return api
    with pytest.raises(ProbeStop):
        asyncio.run(probe_file(SID, document(), search=api._nara, files=None, budget=budget, caller_factory=factory))
    assert len(seen) == min(maximum, daily) == budget.requests


def document(url="https://data.seoul.go.kr/dataList/OA-18006/S/1/datasetView.do"):
    return {"service_id": SID, "file_info": {"delivery": "agency", "agency_url": url}, "endpoints": []}


@pytest.mark.parametrize("name,cause", [("bad_key.txt", "agency_key"), ("over_range.json", "request"),
    ("spec_6_10.json", "request"), ("no_service.json", "provider"), ("spec_missing.json", "no_data")])
def test_seoul_fixture_error_contract(name, cause):
    from dataportal_search.mcp.publicapi.seoul import decode_response
    with pytest.raises(PublicApiError) as exc:
        decode_response((FIXTURES / name).read_bytes(), "SearchOpenAPIIOValueService")
    assert exc.value.cause == cause


@pytest.mark.parametrize("url,expected", [
    ("https://data.seoul.go.kr/dataList/OA-18006/S/1/datasetView.do", "OA-18006"),
    ("http://data.seoul.go.kr/dataList/datasetView.do?infId=OA-12745&srvType=S&serviceKind=1", "OA-12745"),
    ("https://data.seoul.go.kr.evil.example/dataList/OA-1", None),
    ("https://evil.example@data.seoul.go.kr/dataList/OA-1", None),
    ("https://data.seoul.go.kr:8088/dataList/OA-1", None),
    ("https://data.seoul.go.kr./dataList/OA-1", None),
    ("https://ｄata.seoul.go.kr/dataList/OA-1", None),
    ("ftp://data.seoul.go.kr/dataList/OA-1", None),
    ("https://data.seoul.go.kr/dataList/OA-12345678", None),
])
def test_seoul_dataset_is_obtained_only_from_exact_agency_url(url, expected):
    from dataportal_search.mcp.publicapi.seoul import dataset_id
    assert dataset_id(SID, document(url)) == expected
    assert dataset_id("fileData_api:15000001", document(url)) is None


@pytest.fixture
def local(monkeypatch, tmp_path):
    monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_OPENAPI", "1")
    monkeypatch.setattr(config, "config_dir", lambda:tmp_path / "config")
    monkeypatch.setattr(config, "STORAGE_DIR", tmp_path / "project/api_storage/dataportal")
    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path / "project")
    return tmp_path


def spec_response(*, service="LOCALDATA_072102_GJ", optional=False):
    raw = json.loads((FIXTURES / "spec_1_5.json").read_bytes())
    block = raw["SearchOpenAPIIOValueService"]
    for row in block["row"]: row["API_SERVICE_NM"] = service
    block["row"].append({"INF_ID":"OA-18006", "API_SERVICE_NM":service, "PTYPE_NM":"출력값(가정)",
                         "COL_ENG_NM":"BPLCNM", "COL_KOR_NM":"사업장명"})
    if optional:
        block["row"].append({"INF_ID":"OA-18006", "API_SERVICE_NM":service, "PTYPE_NM":"요청인자",
            "COL_ENG_NM":"BPLCNM", "COL_KOR_NM":"이름", "REQ_VALTYPE":"STRING(선택)", "V_ORDER":6.0})
    block["list_total_count"] = len(block["row"])
    return raw


def make_caller(handler, *, key=SECRET, doc=None, experience=None):
    async def reply(request): return await handler(request) if asyncio.iscoroutinefunction(handler) else handler(request)
    api = PublicApiCaller(FakeNara(doc or document()), "PRIVATE-PORTAL-KEY",
        agency_key_resolver=lambda host,param:key if (host,param)==("openapi.seoul.go.kr","KEY") else "",
        http=httpx.AsyncClient(transport=httpx.MockTransport(reply)), experience=experience)
    async def public(url):
        assert url == "http://openapi.seoul.go.kr:8088"
    api._require_public_host = public
    return api


def test_seoul_fixed_destination_data_cache_spec_and_masking(local, caplog):
    from urllib.parse import quote
    from dataportal_search.mcp.document_projection import project_operation
    from dataportal_search.mcp.call_projection import project_call
    from dataportal_search.mcp.experience import ExperienceStore
    from dataportal_search.mcp.publicapi.selection import RowSelection
    seen = []
    caplog.set_level(logging.DEBUG)
    def reply(request):
        seen.append(request)
        assert request.url.scheme=="http" and request.url.host=="openapi.seoul.go.kr" and request.url.port==8088
        assert "PRIVATE-PORTAL-KEY" not in str(request.url) and request.url.query==b""
        assert "PRIVATE-PORTAL-KEY" not in repr(dict(request.headers))+repr(request.content)
        if "SearchOpenAPIIOValueService" in request.url.path: return httpx.Response(200,json=spec_response())
        data=json.loads((FIXTURES / "data_1_5.json").read_bytes())
        data["LOCALDATA_072102_GJ"]["row"][0]["ECHO"] = SECRET + " " + quote(SECRET,safe="")
        return httpx.Response(200,json=data)
    store=ExperienceStore(local/"experience")
    api=make_caller(reply,experience=store)
    async def work():
        ops,_=await api.operation_listing(SID)
        assert project_operation(ops[0])["outputs"]==[{"name":"BPLCNM","description":"사업장명"}]
        first=await api.call(SID,ops[0].operation_id,{"END_INDEX":"5"},RowSelection.build(None,["BPLCNM","ECHO"]))
        again=await api.call(SID,ops[0].operation_id,{"END_INDEX":"5"},RowSelection.build(None,["BPLCNM","ECHO"]))
        return first,again
    first,again=asyncio.run(work())
    assert first.ok and len(first.rows)==5 and first.summary["total_count"]=="286" and first.summary["transport"]=="http"
    assert first.summary["unscanned_rows"]==281 and again.summary["provider_requests"]==0 and len(seen)==2
    surfaces=repr(first)+json.dumps(project_call(first,{}),ensure_ascii=False)+caplog.text+repr(api._seoul.cache._entries)+repr(api._seoul.specs)+"".join(p.read_text(encoding="utf-8") for p in local.rglob("*.json"))
    assert SECRET not in surfaces and quote(SECRET,safe="") not in surfaces and "PRIVATE-PORTAL-KEY" not in surfaces
    assert json.loads((local/"project/api_storage/dataportal/seoul_openapi/daily.json").read_bytes())["used"]==2


@pytest.mark.parametrize("status",[301,302,307])
@pytest.mark.parametrize("host",["openapi.seoul.go.kr:8088","evil.example"])
def test_seoul_all_redirects_are_rejected(local,status,host):
    seen=[]
    def reply(request):
        seen.append(request)
        if "SearchOpenAPIIOValueService" in request.url.path:return httpx.Response(200,json=spec_response())
        return httpx.Response(status,headers={"location":f"http://{host}/{SECRET}/json/Other/1/5"})
    api=make_caller(reply)
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
    assert not result.ok and result.summary["failure_cause"]=="provider" and len(seen)==2
    assert SECRET not in repr(result)


@pytest.mark.parametrize("value",["/","\\","..","?","#","@evil.example","%2f","%252f","Ａ","／","", "a\x00b"])
def test_seoul_path_argument_attacks_are_rejected_before_data_send(local,value):
    seen=[]
    def reply(request):
        seen.append(request)
        return httpx.Response(200,json=spec_response(optional=True))
    api=make_caller(reply)
    with pytest.raises(PublicApiError):asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{"BPLCNM":value}))
    assert len(seen)==1


@pytest.mark.parametrize("value",["../bad","@evil.example","%2f","Ａ","a/b","a\\b","", "x"*65])
def test_seoul_service_name_attacks_never_become_operations(local,value):
    seen=[]
    api=make_caller(lambda r:(seen.append(r),httpx.Response(200,json=spec_response(service=value)))[1])
    ops,diagnosis=asyncio.run(api.operation_listing(SID))
    assert not ops and diagnosis["cause"]=="spec_parse" and len(seen)==1


@pytest.mark.parametrize("key,switch",[(SECRET,"0"),("","1")])
def test_seoul_switch_and_missing_key_never_send(local,monkeypatch,key,switch):
    monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_OPENAPI",switch)
    seen=[]
    api=make_caller(lambda r:(seen.append(r),httpx.Response(200,json={}))[1],key=key)
    if switch=="0":
        api._agency_key_resolver=lambda *a:pytest.fail("꺼짐에서 기관키를 읽음")
    ops,_=asyncio.run(api.operation_listing(SID))
    if key=="":
        assert len(ops)==1 and ops[0].agency_key_param=="KEY"
        with pytest.raises(PublicApiError) as exc:asyncio.run(api.call(SID,ops[0].operation_id,{}))
        assert exc.value.cause=="agency_key" and exc.value.key_host=="openapi.seoul.go.kr"
    else: assert not ops
    assert not seen


@pytest.mark.parametrize("quota",[0,1])
def test_seoul_daily_limit_fails_closed_before_send(local,monkeypatch,quota):
    monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS",str(quota))
    seen=[]
    api=make_caller(lambda r:(seen.append(r),httpx.Response(200,json=spec_response()))[1])
    if quota:
        result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
        assert not result.ok and result.summary["failure_cause"]=="limit"
    else:
        with pytest.raises(PublicApiError) as exc:asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
        assert exc.value.cause=="limit"
    assert len(seen)==quota


@pytest.mark.parametrize("error",[httpx.ReadTimeout,httpx.ConnectError,httpx.RemoteProtocolError,RuntimeError])
def test_seoul_errors_and_overlapping_logs_never_reveal_path_key(local,caplog,error):
    from urllib.parse import quote
    caplog.set_level(logging.DEBUG)
    seen=[]
    async def reply(request):
        seen.append(request)
        if "SearchOpenAPIIOValueService" in request.url.path:return httpx.Response(200,json=spec_response())
        await asyncio.sleep(0)
        for name in ["httpx","httpcore.http11","httpcore.connection"]:
            log=logging.getLogger(name)
            try:raise error(str(request.url)+quote(SECRET,safe=""))
            except error:
                log.debug("url %s",request.url,exc_info=True,stack_info=True)
        raise error(str(request.url))
    api=make_caller(reply)
    async def work():
        await api.operation_listing(SID)
        return await asyncio.gather(api.call(SID,"LOCALDATA_072102_GJ",{"END_INDEX":"5"}),
                                    api.call(SID,"LOCALDATA_072102_GJ",{"START_INDEX":"6","END_INDEX":"10"}))
    results=asyncio.run(work())
    assert all(not r.ok for r in results) and len(seen)==3
    assert SECRET not in caplog.text+repr(results) and quote(SECRET,safe="") not in caplog.text


@pytest.mark.parametrize("consent",["n","y"])
@pytest.mark.parametrize("host",["openapi.seoul.go.kr","OPENAPI.SEOUL.GO.KR"," openapi.seoul.go.kr "])
def test_seoul_key_cli_requires_explicit_plaintext_consent(local,monkeypatch,capsys,consent,host):
    from dataportal_search.mcp import key
    monkeypatch.setattr(key,"_interactive",lambda:True)
    monkeypatch.setattr("builtins.input",lambda _:consent)
    monkeypatch.setattr(key.getpass,"getpass",lambda _:SECRET)
    result=key.main(["set","--host",host,"--parameter","KEY"])
    assert result==(0 if consent=="y" else 1)
    assert bool(config.read_agency_key("openapi.seoul.go.kr","KEY")) is (consent=="y")
    output=capsys.readouterr().out
    assert "암호화되지 않은 HTTP" in output and SECRET not in output


def test_seoul_range_paging_match_fields_and_summary(local):
    from dataportal_search.mcp.publicapi.selection import RowSelection
    ranges=[]
    def reply(request):
        if "SearchOpenAPIIOValueService" in request.url.path:return httpx.Response(200,json=spec_response())
        tail=request.url.path.split("/")
        start,end=map(int,tail[4:6]);ranges.append((start,end))
        return httpx.Response(200,json={"LOCALDATA_072102_GJ":{"list_total_count":12,"RESULT":{"CODE":"INFO-000"},
            "row":[{"BPLCNM":str(i),"OTHER":"hidden"} for i in range(start,min(end,12)+1)]}})
    api=make_caller(reply)
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{"START_INDEX":"3","END_INDEX":"7"},
                                  RowSelection.build({"BPLCNM":">=6"},["BPLCNM"]),max_pages=2))
    assert ranges==[(3,7),(8,12)] and result.ok
    assert [r["BPLCNM"] for r in result.rows]==list(map(str,range(6,13)))
    assert result.summary["scanned_rows"]==10 and result.summary["skipped_rows"]==2 and not result.summary.get("unscanned_rows")
    assert result.summary["pages"]==2 and result.summary["provider_requests"]==2


@pytest.mark.parametrize("name,code",[("bad_key.txt","agency_key"),("over_range.json","request"),
    ("no_service.json","provider"),("spec_missing.json","no_data")])
def test_seoul_tool_error_diagnosis_uses_codes_not_untrusted_messages(local,name,code):
    from dataportal_search.mcp.call_projection import project_call
    api=make_caller(lambda request:httpx.Response(200,json=spec_response()) if "SearchOpenAPIIOValueService" in request.url.path else
                    httpx.Response(200,content=(FIXTURES/name).read_bytes()))
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
    assert not result.ok and project_call(result,{})["diagnosis"]["cause"]==code


def test_seoul_mcp_key_hint_detail_agency_guidance_and_source_ledger(local,monkeypatch):
    from dataportal_search.mcp import server
    doc={**document(),"name":"서울 자료","provider_agency_name":"서울시","license":{"raw":"원문 이용허락"}}
    use_search(monkeypatch,lambda request:httpx.Response(404,json={}) if "/data/files/" in request.url.path else httpx.Response(200,json=doc))
    api=make_caller(lambda request:httpx.Response(200,json=spec_response()) if "SearchOpenAPIIOValueService" in request.url.path else
                    httpx.Response(200,content=(FIXTURES/"data_1_5.json").read_bytes()),key="")
    monkeypatch.setattr(server,"_caller_for",lambda ctx:api)
    mcp=server.create_server()
    async def run():
        detail=(await mcp.call_tool("get_api_detail",{"service_id":SID}))[1]
        assert detail["endpoints"]==[] and "list_operations" in detail["file_info"]["note"]
        listing=(await mcp.call_tool("list_operations",{"service_id":SID}))[1]
        assert listing["operations"][0]["needs_agency_key"]
        rejected=(await mcp.call_tool("call_public_api",{"service_id":SID,"operation_id":"seoul_openapi"}))[1]
        assert "key set --host openapi.seoul.go.kr --parameter KEY" in rejected["diagnosis"]["next"]
        assert listing["diagnosis"]["next"]==rejected["diagnosis"]["next"]
        api._agency_key_resolver=lambda host,param:SECRET
        (await mcp.call_tool("list_operations",{"service_id":SID}))
        result=(await mcp.call_tool("call_public_api",{"service_id":SID,"operation_id":"LOCALDATA_072102_GJ","request_id":"seoul-data"}))[1]
        assert result["ok"] and result["summary"]["transport"]=="http"
        report=(await mcp.call_tool("get_license_report",{"request_id":"seoul-data"}))[1]
        assert "서울특별시 공공데이터" in report["markdown"] and "원문 이용허락" in report["markdown"]
        other=(await mcp.call_tool("get_license_report",{"request_id":"other"}))[1]
        assert "서울특별시 공공데이터" not in other["markdown"]
    asyncio.run(run())


def test_seoul_partial_spec_is_not_cached_or_guessed(local):
    api=make_caller(lambda _:httpx.Response(200,content=(FIXTURES/"spec_1_5.json").read_bytes()))
    operations,diagnosis=asyncio.run(api.operation_listing(SID))
    assert not operations and diagnosis["cause"]=="spec_parse" and not api._seoul.specs


def test_seoul_logging_is_permanent_idempotent_and_masks_rotation(local,caplog):
    from urllib.parse import quote
    from dataportal_search.mcp.publicapi.seoul import _LOG_MASK
    caplog.set_level(logging.DEBUG)
    logger=logging.getLogger("httpcore.rotation")
    api=make_caller(lambda _:httpx.Response(200,json=spec_response()))
    asyncio.run(api.operation_listing(SID))
    count=len(_LOG_MASK.values)
    for _ in range(5):api._seoul._key()
    assert len(_LOG_MASK.values)==count
    old=SECRET;new="ROTATED-Seoul+Key="
    api._agency_key_resolver=lambda *args:new
    asyncio.run(api.operation_listing(SID))
    asyncio.run(api.aclose())
    # 요청이 모두 닫힌 뒤의 기록도 지우지 않고 가린다.
    lower=quote(old,safe="").replace("%2B","%2b").replace("%3D","%3d")
    logger.debug("late %s %s %s",httpx.URL("http://openapi.seoul.go.kr:8088/"+quote(old,safe="")),new,lower)
    assert "late" in caplog.text and "(인증키)" in caplog.text
    assert all(value not in caplog.text for value in (old,new,quote(old,safe=""),quote(new,safe=""),lower))
    assert logger.filters.count(_LOG_MASK)==1


def test_seoul_corrupt_daily_ledger_stops_without_resetting(local):
    seen=[]
    api=make_caller(lambda request:(seen.append(request),httpx.Response(200,json=spec_response()))[1])
    asyncio.run(api.operation_listing(SID))
    path=local/"project/api_storage/dataportal/seoul_openapi/daily.json"
    path.write_text("broken",encoding="utf-8")
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
    assert not result.ok and result.summary["failure_cause"]=="limit" and len(seen)==1
    assert path.read_text(encoding="utf-8")=="broken"


def test_seoul_disabled_keeps_existing_operations_byte_identical(local,monkeypatch):
    from dataclasses import asdict
    from dataportal_search.mcp.publicapi.spec import operations_from_detail,operations_diagnosis
    from tests.dataportal_search.mcp.publicapi.helpers import file_document
    monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_OPENAPI","0")
    doc={**file_document(service_id=SID),"file_info":document()["file_info"]}
    api=make_caller(lambda _:pytest.fail("서울 전송 금지"),doc=doc)
    api._agency_key_resolver=lambda *a:pytest.fail("꺼진 기능이 기관키를 읽음")
    operations,diagnosis=asyncio.run(api.operation_listing(SID))
    assert [asdict(o) for o in operations]==[asdict(o) for o in operations_from_detail(doc)]
    assert diagnosis==operations_diagnosis(doc)


def test_seoul_spec_error_preserves_key_diagnosis_at_call_boundary(local):
    api=make_caller(lambda _:httpx.Response(200,content=(FIXTURES/"bad_key.txt").read_bytes()))
    with pytest.raises(PublicApiError) as exc:asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
    assert exc.value.cause=="agency_key" and exc.value.key_host=="openapi.seoul.go.kr"


def test_seoul_key_cli_rejects_noninteractive_storage(local,monkeypatch):
    from dataportal_search.mcp import key
    monkeypatch.setattr(key,"_interactive",lambda:False)
    monkeypatch.setattr(key.getpass,"getpass",lambda _:pytest.fail("비대화형 키 입력"))
    assert key.main(["set","--host","openapi.seoul.go.kr","--parameter","KEY"])==2
    assert not config.agency_key_path("openapi.seoul.go.kr").exists()


def test_seoul_optional_argument_fixture_and_order(local):
    seen=[]
    def reply(request):
        seen.append(request)
        if "SearchOpenAPIIOValueService" in request.url.path:return httpx.Response(200,json=spec_response(optional=True))
        assert request.url.path.endswith("/1/5/학교")
        return httpx.Response(200,content=(FIXTURES/"data_optional_arg.json").read_bytes())
    result=asyncio.run(make_caller(reply).call(SID,"LOCALDATA_072102_GJ",{"END_INDEX":"5","BPLCNM":"학교"}))
    assert result.ok and len(seen)==2


def test_seoul_live_ordered_args(local):
    def reply(request):
        assert "SearchOpenAPIIOValueService" in request.url.path
        return httpx.Response(200,content=(FIXTURES/"live_spec_ordered_args.json").read_bytes())
    api=make_caller(reply,doc=document("https://data.seoul.go.kr/dataList/OA-12251/S/1/datasetView.do"))
    operations,diagnosis=asyncio.run(api.operation_listing(SID))
    assert operations, diagnosis
    assert [p["name"] for p in operations[0].params[2:]]==["USE_MM","SBWY_ROUT_LN_NM","STTN"]
    _,values=api._seoul.prepare(operations[0],{"USE_MM":"202610","SBWY_ROUT_LN_NM":"1호선","STTN":"서울역"})
    assert api._seoul.safe_url(operations[0],values).endswith("/1/100/202610/1%ED%98%B8%EC%84%A0/%EC%84%9C%EC%9A%B8%EC%97%AD")


@pytest.mark.parametrize("xml",[False,True])
def test_seoul_live_other_envelope(xml):
    from xml.etree import ElementTree
    from dataportal_search.mcp.publicapi.seoul import decode_response
    body=(FIXTURES/"live_data_other_envelope.json").read_bytes()
    expected=json.loads(body)["stationInfo"]
    if xml:
        root=ElementTree.Element("response");block=ElementTree.SubElement(root,"stationInfo")
        ElementTree.SubElement(block,"list_total_count").text=expected["list_total_count"]
        result=ElementTree.SubElement(block,"RESULT");ElementTree.SubElement(result,"CODE").text="INFO-000"
        for row in expected["row"]:
            element=ElementTree.SubElement(block,"row")
            for name,value in row.items():ElementTree.SubElement(element,name).text=str(value)
        body=ElementTree.tostring(root)
    found=decode_response(body,"tbCycleStationInfo")["tbCycleStationInfo"]
    assert found["list_total_count"]==3250 and len(found["row"])==3
    assert found["row"][0]["RNUM"]=="1"


@pytest.mark.parametrize("order",[5,101.5,"invalid",True,"Infinity",102])
def test_seoul_live_invalid_or_duplicate_order(local,order):
    raw=json.loads((FIXTURES/"live_spec_ordered_args.json").read_bytes())
    for row in raw["SearchOpenAPIIOValueService"]["row"]:
        if row["COL_ENG_NM"]=="USE_MM" and row["PTYPE_NM"]=="요청인자":row["V_ORDER"]=order
    api=make_caller(lambda _:httpx.Response(200,json=raw),doc=document("https://data.seoul.go.kr/dataList/OA-12251/S/1/datasetView.do"))
    operations,diagnosis=asyncio.run(api.operation_listing(SID))
    assert not operations and diagnosis["cause"]=="spec_parse" and not api._seoul.specs


@pytest.mark.parametrize("xml",[False,True])
def test_seoul_ambiguous_envelope_is_rejected(xml):
    from dataportal_search.mcp.publicapi.seoul import decode_response
    block={"RESULT":{"CODE":"INFO-000"},"list_total_count":0,"row":[]}
    body=(b'<response><one><RESULT><CODE>INFO-000</CODE></RESULT><list_total_count>0</list_total_count></one>'
          b'<two><RESULT><CODE>INFO-000</CODE></RESULT><list_total_count>0</list_total_count></two></response>'
          if xml else json.dumps({"one":block,"two":block}).encode())
    with pytest.raises(PublicApiError):decode_response(body,"missing")


@pytest.mark.parametrize("total",[True,3.0,"３"," 3","+3","3.0",-1])
def test_seoul_total_count_rejects_non_ascii_or_non_integer(total):
    from dataportal_search.mcp.publicapi.seoul import decode_response
    raw=json.loads((FIXTURES/"live_data_other_envelope.json").read_bytes())
    raw["stationInfo"]["list_total_count"]=total
    with pytest.raises(PublicApiError):decode_response(json.dumps(raw).encode(),"stationInfo")


def test_seoul_normal_xml_and_escaped_response_key_are_safe(local):
    from xml.etree import ElementTree
    from dataportal_search.mcp.publicapi.seoul import decode_response
    data=json.loads((FIXTURES/"data_1_5.json").read_bytes())["LOCALDATA_072102_GJ"]
    xml=ElementTree.Element("LOCALDATA_072102_GJ")
    ElementTree.SubElement(xml,"list_total_count").text=str(data["list_total_count"])
    result=ElementTree.SubElement(xml,"RESULT");ElementTree.SubElement(result,"CODE").text="INFO-000"
    for row in data["row"]:
        element=ElementTree.SubElement(xml,"row")
        for name,value in row.items():ElementTree.SubElement(element,name).text=value
    assert len(decode_response(ElementTree.tostring(xml),"LOCALDATA_072102_GJ")["LOCALDATA_072102_GJ"]["row"])==5
    secret='ESCAPED"서울Key'
    def reply(request):
        if "SearchOpenAPIIOValueService" in request.url.path:return httpx.Response(200,json=spec_response())
        return httpx.Response(200,content=json.dumps({"LOCALDATA_072102_GJ":{"RESULT":{"CODE":"INFO-000"},
            "list_total_count":1,"row":[{"ECHO":secret}]}},ensure_ascii=True).encode())
    api=make_caller(reply,key=secret)
    found=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{}))
    assert found.ok and secret not in repr(found)+repr(api._seoul.cache._entries)


@pytest.mark.parametrize("url",["https://other.example:8088/query","http://other.example/query"])
def test_seoul_exception_never_relaxes_other_agency_https_rules(local,url):
    from tests.dataportal_search.mcp.publicapi.helpers import detail_document,endpoint,request_field
    ep=endpoint(url=url)
    doc=detail_document([ep],[request_field(ep["endpoint_id"],"OC",required=True)])
    api=make_caller(lambda _:pytest.fail("다른 기관의 비허용 키 전송"),doc=doc)
    with pytest.raises(PublicApiError) as exc:asyncio.run(api.call("openapi_new:15000001","getList",{}))
    assert exc.value.cause=="agency_key"


def series_reply(request):
    if "SearchOpenAPIIOValueService" in request.url.path:
        raw=spec_response()
        block=raw["SearchOpenAPIIOValueService"]
        block["row"] += [{"INF_ID":"OA-18006","API_SERVICE_NM":"LOCALDATA_072102_GJ","PTYPE_NM":"출력값",
                          "COL_ENG_NM":name,"COL_KOR_NM":label} for name,label in (("GU","자치구"),("AMOUNT","금액(원)"))]
        block["list_total_count"]=len(block["row"])
        return httpx.Response(200,json=raw)
    start,end=map(int,request.url.path.split("/")[4:6])
    return httpx.Response(200,json={"LOCALDATA_072102_GJ":{"list_total_count":250,"RESULT":{"CODE":"INFO-000"},
        "row":[{"GU":"A" if i%2 else "B","AMOUNT":i} for i in range(start,min(end,250)+1)]}})


@pytest.mark.parametrize("value,count",[("A",125),("Z",0)])
def test_seoul_merged_selection_retains_scan_truth_observed_values_and_sum(local,value,count):
    from dataportal_search.mcp.publicapi.selection import RowSelection
    from dataportal_search.mcp.call_projection import project_call
    api=make_caller(series_reply)
    selected=RowSelection.build({"GU":value},["GU","AMOUNT"])
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{},selected,max_pages=3,aggregates={"AMOUNT":["sum"]}))
    assert result.ok and len(result.rows)==count and result.summary["scanned_rows"]==250
    assert not result.summary.get("unscanned_rows") and not result.summary.get("more_possible")
    assert not result.summary.get("note"), result.summary
    assert result.summary["selection"]==selected.describe()
    if count:
        assert result.summary["requested_statistics"]["fields"]["AMOUNT"]["sum"]==15625
    else:
        assert result.summary["observed_values"]=={"GU":["A","B"]}
        assert project_call(result,{})["diagnosis"]["cause"]=="no_match"


@pytest.mark.parametrize("name,cause,phrase",[("bad_key.txt","agency_key","재발급"),
    ("spec_1_5.json","spec_parse","해석하지 못"),
    ("spec_missing.json","no_data","OpenAPI가 없"),("no_service.json","provider","잠시 뒤"),
    ("timeout","timeout","잠시 뒤"),("limit","limit","UTC")])
def test_seoul_listing_and_call_share_actionable_next(local,monkeypatch,name,cause,phrase):
    if name=="limit":monkeypatch.setenv("NARA_DATAPORTAL_SEOUL_DAILY_REQUESTS","0")
    def reply(request):
        if name=="timeout":raise httpx.ReadTimeout("timeout")
        return httpx.Response(200,content=(FIXTURES/name).read_bytes())
    api=make_caller(reply)
    _,diagnosis=asyncio.run(api.operation_listing(SID))
    assert diagnosis["cause"]==cause and phrase in diagnosis["next"]
    from dataportal_search.mcp import server
    use_search(monkeypatch,lambda _:httpx.Response(200,json=document()))
    monkeypatch.setattr(server,"_caller_for",lambda ctx:api)
    out=asyncio.run(server.create_server().call_tool("call_public_api",{"service_id":SID,"operation_id":"LOCALDATA_072102_GJ"}))[1]
    assert out["diagnosis"]["next"]==diagnosis["next"]


def test_seoul_missing_spec_is_remembered_until_key_changes(local):
    seen=[]
    api=make_caller(lambda r:(seen.append(r),httpx.Response(200,content=(FIXTURES/"spec_missing.json").read_bytes()))[1])
    async def run():
        for _ in range(3):assert not (await api.operation_listing(SID))[0]
        assert len(seen)==1
        api._agency_key_resolver=lambda *a:"ROTATED-Seoul-Key"
        await api.operation_listing(SID)
    asyncio.run(run())
    assert len(seen)==2


@pytest.mark.parametrize("tab,index",[("F","1"),("A","1"),("S","9")])
def test_seoul_dataset_screen_tabs_are_not_api_capabilities(local,tab,index):
    from dataportal_search.mcp.publicapi.seoul import dataset_id
    assert dataset_id(SID,document(f"https://data.seoul.go.kr/dataList/OA-18006/{tab}/{index}/datasetView.do"))=="OA-18006"


def test_seoul_source_label_is_on_its_document_line_only():
    from dataportal_search.mcp.license_ledger import render_markdown
    text=render_markdown([{"service_id":SID,"license":"허락 원문","page_url":"https://example.test/a","source_notice":"서울특별시 공공데이터"},
                          {"service_id":"openapi_new:2","license":"다른 허락","page_url":"https://example.test/b"}])
    lines=text.splitlines()
    assert lines[1].endswith("https://example.test/a · 출처 표시: 서울특별시 공공데이터")
    assert "서울특별시 공공데이터" not in lines[2] and len(lines)==3


@pytest.mark.parametrize("stage",["lock","write"])
def test_seoul_daily_storage_oserror_is_limit_without_sending(local,monkeypatch,stage):
    from dataportal_search.mcp.experience import ExperienceStore
    def fail(*args,**kwargs):raise OSError("storage failure")
    monkeypatch.setattr(ExperienceStore,"locked" if stage=="lock" else "write",fail)
    api=make_caller(lambda _:pytest.fail("장부 실패 뒤 전송"))
    operations,diagnosis=asyncio.run(api.operation_listing(SID))
    assert not operations and diagnosis["cause"]=="limit"


def test_seoul_logging_format_failure_is_fixed_text_not_request_failure(local):
    from dataportal_search.mcp.publicapi.seoul import _LogMask
    record=logging.LogRecord("httpx",logging.INFO,__file__,1,"bad %d",("private-key",),None)
    assert _LogMask().filter(record) is True
    assert record.getMessage()=="서울 HTTP 로그를 안전하게 조립하지 못했습니다."


@pytest.mark.parametrize("explicit,expected",[(None,100),(3,250)])
def test_seoul_fill_stop_keeps_page_reader_meaning(local,explicit,expected):
    from dataportal_search.mcp.publicapi.selection import RowSelection
    api=make_caller(series_reply)
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{},RowSelection.build({"GU":"A"},["GU"]),max_pages=explicit))
    assert result.summary["scanned_rows"]==expected and len(result.rows)==expected//2
    assert bool(result.summary.get("unscanned_rows")) is (explicit is None)


def test_seoul_unknown_match_does_not_scan_more(local):
    from dataportal_search.mcp.publicapi.selection import RowSelection
    api=make_caller(series_reply)
    result=asyncio.run(api.call(SID,"LOCALDATA_072102_GJ",{},RowSelection.build({"UNKNOWN":"A"},None),max_pages=3))
    assert result.summary["scanned_rows"]==100 and result.summary["pages"]==1
    assert "UNKNOWN" in result.summary["unknown_fields"]


def test_seoul_ledger_source_mapping_survives_other_documents(local,monkeypatch):
    from dataportal_search.mcp import server
    from dataportal_search.mcp.license_ledger import LicenseLedger
    use_search(monkeypatch,lambda _:httpx.Response(200,json={"license":{"raw":"원문 그대로"}}))
    ledger=LicenseLedger()
    ledger.record("request",SID,source="서울특별시 공공데이터")
    ledger.record("request","openapi_new:2")
    sources=ledger.take_sources("request")
    assert sources=={SID:"서울특별시 공공데이터"}
    report=asyncio.run(server.license_report(ledger.take("request"),sources=sources))
    lines=report["markdown"].splitlines()
    assert lines[1].endswith(" · 출처 표시: 서울특별시 공공데이터") and "원문 그대로" in lines[1]
    assert "서울특별시 공공데이터" not in lines[2]
