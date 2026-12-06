"""W7 경험·검증기 계약 표. Search·기관 전송·저장은 가짜와 임시 폴더만 쓴다."""
import asyncio
import json
from datetime import timedelta

import httpx
import pytest

from dataportal_search.mcp import probe, server
from dataportal_search.mcp.experience import ExperienceStore, outcome, probe_params, utcnow
from dataportal_search.mcp.publicapi import PublicApiResult, PublicApiError, operations_from_detail
from dataportal_search.mcp.publicapi.response_cache import ResponseCache
from tests.dataportal_search.mcp.publicapi.helpers import caller, simple_document, detail_document, endpoint, request_field, file_document
from tests.dataportal_search.mcp.helpers import use_search

SID = "openapi_new:15000001"


def result(*, ok=True, error="", rows=1, cause=None):
    return PublicApiResult(SID, "getList", ok, 200, "application/json", {}, error, False, error,
                           {"provider_requests": 1, "rows": rows, **({"failure_cause": cause} if cause else {})},
                           [{"actual": "PRIVATE_RESPONSE"}] if rows else [])


def spec():
    document = simple_document()
    document["request_fields"][1]["semantic"] = {"kind": "paging", "role": "page"}
    document["request_fields"][2]["semantic"] = {"kind": "paging", "role": "size"}
    return document


def test_actual_calls_record_names_not_values_cache_hits_or_preflight_rejections(tmp_path):
    store = ExperienceStore(tmp_path)
    api = caller(lambda req: httpx.Response(200, json={"items": [{"actual": "PRIVATE_RESPONSE", "extra": 4}]}))
    api._experience, api._response_cache = store, ResponseCache()
    with pytest.raises(PublicApiError):
        asyncio.run(api.call(SID, "getList", {}))
    assert store.report()["operations"] == 0
    asyncio.run(api.call(SID, "getList", {"pageNo": "1"}))
    asyncio.run(api.call(SID, "getList", {"pageNo": "1"}))
    record = store.read(SID, "getList")
    assert record["success_count"] == 1 and record["failure_count"] == 0
    assert record["response_fields"] == ["actual", "extra"] and record["success_param_names"] == ["pageNo"]
    assert not record["verified_examples"]
    raw = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
    assert "PRIVATE_RESPONSE" not in raw and "test-key" not in raw and "https://" not in raw


@pytest.mark.parametrize("ok,error,rows,cause,expected", [
    (True, "", 1, None, "success"), (True, "", 0, None, "empty"),
    (False, "SERVICE_KEY_IS_NOT_REGISTERED_ERROR", 0, None, "registration_required"),
    (False, "INVALID_REQUEST_PARAMETER_ERROR", 0, None, "request"),
    (False, "DB_ERROR", 0, None, "provider"), (False, "", 0, "timeout", "timeout"),
    (False, "", 0, "parse", "parse"),
])
def test_outcomes_reuse_existing_diagnosis(ok, error, rows, cause, expected):
    assert outcome(result(ok=ok, error=error, rows=rows, cause=cause)) == expected


@pytest.mark.parametrize("accepted,sweep", [(True, False), (False, False), (True, True), (False, True)])
def test_successful_omission_relaxes_only_observed_required_names(tmp_path, monkeypatch, accepted, sweep):
    store = ExperienceStore(tmp_path)
    doc = spec()
    doc["request_fields"].append(request_field(doc["endpoints"][0]["endpoint_id"], "area", required=True))
    if sweep:
        doc["request_fields"].append(request_field("GET /getList", "period"))
        doc["request_fields"][-1]["semantic"] = {"kind": "period", "format": "YYYY", "granularity": "Y"}
    seen = []
    body = {"items": [{"actual": 1}]} if accepted else {"resultCode": "11", "resultMsg": "NO_MANDATORY_REQUEST_PARAMETERS_ERROR"}
    api = caller(lambda req: httpx.Response(200, json=body), document=doc, recorded=seen)
    api._experience = store
    monkeypatch.setattr(server, "_caller_for", lambda ctx: api)
    tools = server.create_server()
    arguments = {"service_id": SID, "operation_id": "getList", "params": {"pageNo": "1"}, "send_without": ["area"]}
    if sweep:
        arguments["sweep"] = {"param": "period", "from": "2024", "to": "2024"}
    _, observed = asyncio.run(tools.call_tool("call_public_api", arguments))
    assert observed["ok"] is accepted, observed
    assert len(seen) == 1 and "area" not in seen[0].url.params
    saved = store.read(SID, "getList")
    assert saved["successful_omissions"] == (["area"] if accepted else [])
    if accepted:
        assert asyncio.run(api.call(SID, "getList", {"pageNo": "1"})).ok
    else:
        with pytest.raises(PublicApiError, match="필수 인자"):
            asyncio.run(api.call(SID, "getList", {"pageNo": "1"}))
    with pytest.raises(PublicApiError, match="pageNo"):
        asyncio.run(api.call(SID, "getList", {}))
    if not accepted:
        assert "NO_MANDATORY_REQUEST_PARAMETERS_ERROR" in observed["error"]
        assert "send_without" in observed["diagnosis"]["next"] and "기관이 거절" in observed["diagnosis"]["next"]


def test_incomplete_spec_warns_but_accepts_extra_filters_without_allowing_keys(tmp_path):
    doc = detail_document([endpoint()])
    api = caller(lambda req: httpx.Response(200, json={"items": [{"actual": 1}]}), document=doc)
    observed = asyncio.run(api.call(SID, "getList", {"ctprvnNm": "PRIVATE_ADDRESS"}))
    assert observed.ok and observed.summary["spec_warning"]
    for unsafe in ("serviceKey", "url", "authorization", "password", "apiToken"):
        with pytest.raises(PublicApiError):
            asyncio.run(api.call(SID, "getList", {unsafe: "PRIVATE_KEY"}))


def test_probe_examples_only_verified_schema_values_and_corrupt_store_recovery(tmp_path):
    store = ExperienceStore(tmp_path)
    op = operations_from_detail(spec())[0]
    params, missing = probe_params(op)
    assert params == {"pageNo": "1", "numOfRows": "1"} and not missing
    store._path(SID, op.operation_id).parent.mkdir(parents=True)
    store._path(SID, op.operation_id).write_text("broken", encoding="utf-8")
    assert store.read(SID, op.operation_id) is None
    store.record(result(), op, params, mode="examples")
    assert store.summary(SID, op)["verified_examples"] == params
    store.record(result(), op, {"pageNo": "PRIVATE_INPUT"})
    assert "PRIVATE_INPUT" not in store._path(SID, op.operation_id).read_text(encoding="utf-8")
    assert store.summary(SID, op)["undocumented_response_fields"] == 1
    row = store.read(SID, op.operation_id)
    row["last_at"] = (utcnow() - timedelta(days=31)).isoformat()
    store.write(store._path(SID, op.operation_id), row)
    assert store.summary(SID, op)["status"] == "unknown"


def test_probe_parameters_use_required_defaults_format_and_declared_row_roles():
    doc = spec()
    for name, semantic in (("start", {"kind": "paging", "role": "offset"}),
                           ("end", {"kind": "paging", "role": "row_end"}),
                           ("wire", {"kind": "format"})):
        field = request_field("GET /getList", name, required=True)
        field["semantic"] = semantic
        doc["request_fields"].append(field)
    field = request_field("GET /getList", "period", required=True)
    field["default"] = "202601"
    doc["request_fields"].append(field)
    params, missing = probe_params(operations_from_detail(doc)[0])
    assert not missing and params == {"pageNo": "1", "numOfRows": "1", "start": "0", "end": "1", "wire": "json", "period": "202601"}


def test_probe_missing_example_is_authorization_only_and_request_rejection_means_accepted(tmp_path):
    store = ExperienceStore(tmp_path)
    doc = spec()
    doc["request_fields"].append(request_field("GET /getList", "businessNo", required=True))
    op = operations_from_detail(doc)[0]
    params, missing = probe_params(op)
    assert missing and "businessNo" not in params
    store.record(result(ok=False, error="NO_MANDATORY_REQUEST_PARAMETERS_ERROR", rows=0), op, params, mode="authorization")
    row = store.read(SID, op.operation_id)
    assert row["authorization"] == "accepted" and row["last_outcome"] == "request" and not row["verified_examples"]


def test_sample_balances_types_then_agencies_and_is_deterministic():
    docs = [{"service_id": f"{kind}:{i}", "provider": agency}
            for kind in ("standard", "openapi_new") for agency in ("one", "two") for i in range(100 if agency == "one" else 200, 104 if agency == "one" else 204)]
    sample = probe.sample_docs(docs, 4)
    assert sample == probe.sample_docs(list(reversed(docs)), 4)
    assert {r["service_id"].partition(":")[0] for r in sample[:2]} == {"standard", "openapi_new"}
    assert {(r["service_id"].partition(":")[0], r["provider"]) for r in sample} == {
        (kind, agency) for kind in ("standard", "openapi_new") for agency in ("one", "two")}


def test_probe_budget_enforces_actual_requests_daily_limit_and_pacing_across_instances(tmp_path):
    store = ExperienceStore(tmp_path)
    sleeps = []
    async def sleep(delay):
        sleeps.append(delay)
    budget = probe.ProbeBudget(store, 2, daily=2, sleep=sleep, clock=lambda: 0)
    asyncio.run(budget.reserve())
    asyncio.run(budget.reserve())
    assert sleeps == [2]
    with pytest.raises(probe.ProbeStop, match="max_requests"):
        asyncio.run(budget.reserve())
    other = probe.ProbeBudget(store, 10, daily=2)
    with pytest.raises(probe.ProbeStop, match="daily_budget"):
        asyncio.run(other.reserve())


def test_probe_uses_existing_caller_resumes_recent_and_report_never_requests(tmp_path, monkeypatch, capsys):
    store = ExperienceStore(tmp_path)
    monkeypatch.setattr(probe, "resolve_service_key", lambda: "FAKE_KEY")
    class Search:
        async def request(self, method, path):
            assert (method, path) == ("GET", "/catalog")
            return {"docs": [{"service_id": SID, "provider": "agency"}]}
        async def detail(self, sid):
            return spec()
    def factory(search, key, **kwargs):
        api = caller(lambda req: httpx.Response(200, json={"items": [{"actual": 1}]}), document=spec(), service_key=key)
        api._experience, api._probe_mode, api._before_request = kwargs["experience"], kwargs["probe_mode"], kwargs["before_request"]
        return api
    args = probe.parser().parse_args(["--max-requests", "1"])
    first = asyncio.run(probe.run(args, search=Search(), store=store, caller_factory=factory))
    assert first["requests"] == first["checked"] == 1
    second = asyncio.run(probe.run(args, search=Search(), store=store, caller_factory=factory))
    assert second["requests"] == 0 and second["skipped_recent"] == 1
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("report must not load key"))
    assert probe.main(["report"]) == 0
    assert json.loads(capsys.readouterr().out)["operations"] == 1


def test_probe_stops_after_ten_transport_failures_without_exceeding_budget(tmp_path, monkeypatch):
    store = ExperienceStore(tmp_path)
    monkeypatch.setattr(probe, "resolve_service_key", lambda: "FAKE_KEY")
    class Search:
        async def request(self, *args):
            return {"docs": [{"service_id": f"openapi_new:{i}", "provider": "agency"} for i in range(100, 115)]}
        async def detail(self, sid):
            return spec()
    async def no_sleep(delay):
        pass
    budget = probe.ProbeBudget(store, 12, daily=20, sleep=no_sleep, clock=lambda: 0)
    def factory(search, key, **kwargs):
        def failed(request):
            raise httpx.ConnectError("FAKE_CONNECTION_FAILURE", request=request)
        api = caller(failed, document=spec(), service_key=key)
        api._experience, api._probe_mode, api._before_request = kwargs["experience"], kwargs["probe_mode"], kwargs["before_request"]
        return api
    args = probe.parser().parse_args(["--max-requests", "12"])
    output = asyncio.run(probe.run(args, search=Search(), store=store, caller_factory=factory, budget=budget))
    assert output["stop"] == "consecutive_transport_failures" and output["requests"] == 10
    assert store.report()["operations"] == 10


def test_probe_request_cap_counts_redirects_before_send(tmp_path):
    store = ExperienceStore(tmp_path)
    budget = probe.ProbeBudget(store, 1)
    async def no_sleep(delay):
        pass
    budget.sleep = no_sleep
    seen = []
    api = caller(lambda req: httpx.Response(302, headers={"location": str(req.url)}), recorded=seen)
    api._experience, api._before_request = store, budget.reserve
    with pytest.raises(probe.ProbeStop, match="max_requests"):
        asyncio.run(api.call(SID, "getList", {"pageNo": "1"}))
    assert len(seen) == budget.requests == 1


def test_actual_parse_and_agency_key_failures_are_recorded_by_existing_caller(tmp_path):
    store = ExperienceStore(tmp_path)
    api = caller(lambda req: httpx.Response(200, content=b'{broken', headers={"content-type": "application/json"}))
    api._experience = store
    assert not asyncio.run(api.call(SID, "getList", {"pageNo": "1"})).ok
    assert store.read(SID, "getList")["last_outcome"] == "parse"
    refused = result(ok=False, error="SERVICE_KEY_IS_NOT_REGISTERED_ERROR", rows=0)
    refused.summary["agency_key_refused"] = True
    assert outcome(refused) == "agency_key"


def test_caller_uses_the_configured_experience_store_and_records_user_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(tmp_path))
    api = server._caller_for(None)
    assert api._experience.root == tmp_path and api._record_experience is True


def test_experience_field_bounds_corruption_and_concurrent_updates(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = ExperienceStore(tmp_path)
    op = operations_from_detail(spec())[0]
    sample = result()
    sample = sample.__class__(**{**sample.__dict__, "observed_fields": ("금액(원)", "행 이름")})
    store.record(sample, op, {"pageNo": "1"})
    assert store.read(SID, "getList")["response_fields"] == ["금액(원)", "행 이름"]
    sample = sample.__class__(**{**sample.__dict__, "observed_fields": tuple(f"field{i:03}" for i in range(100))})
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: store.record(sample, op, {"pageNo": "1"}), range(12)))
    row = store.read(SID, "getList")
    assert row["success_count"] == 13 and len(row["response_fields"]) == 64
    row["verified_examples"] = {"serviceKey": "NEVER_KEEP"}
    store.write(store._path(SID, "getList"), row)
    assert store.read(SID, "getList") is None
    store.record(result(), op, {"pageNo": "1"})
    assert store.read(SID, "getList")["success_count"] == 1
    assert "NEVER_KEEP" not in store._path(SID, "getList").read_text(encoding="utf-8")


def test_mcp_experience_decorates_operations_and_calls_without_reranking(tmp_path, monkeypatch):
    store = ExperienceStore(tmp_path)
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(tmp_path))
    doc = spec()
    op = operations_from_detail(doc)[0]
    store.record(result(), op, {"pageNo": "1", "numOfRows": "1"}, mode="examples")
    def handler(request):
        return httpx.Response(200, json=doc)
    use_search(monkeypatch, handler)
    card = {"service_id": SID, "name": "unchanged"}
    asyncio.run(server.attach_call_hints([card]))
    assert card["calls"][0]["experience"]["status"] == "verified"
    mcp = server.create_server()
    detail = asyncio.run(mcp.call_tool("get_api_detail", {"service_id": SID}))[1]
    listing = asyncio.run(mcp.call_tool("list_operations", {"service_id": SID}))[1]
    assert detail["endpoints"][0]["experience"] == listing["operations"][0]["experience"]
    store.record(result(ok=False, error="SERVICE_KEY_IS_NOT_REGISTERED_ERROR", rows=0), op, {})
    asyncio.run(server.attach_call_hints([card]))
    assert card["call_status"]["status"] == "registration_required" and card["name"] == "unchanged"


def test_registration_badge_requires_recent_failure_of_every_operation(tmp_path, monkeypatch):
    from dataportal_search.mcp.experience import all_unregistered
    from dataclasses import replace
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(tmp_path))
    store = ExperienceStore()
    first = operations_from_detail(spec())[0]
    second = replace(first, operation_id="another")
    failed = result(ok=False, error="SERVICE_KEY_IS_NOT_REGISTERED_ERROR", rows=0)
    store.record(failed, first, {})
    assert not all_unregistered(SID, [first, second])
    store.record(replace(failed, operation_id="another"), second, {})
    assert all_unregistered(SID, [first, second])
    row = store.read(SID, "another")
    row["last_at"] = (utcnow() - timedelta(days=31)).isoformat()
    store.write(store._path(SID, "another"), row)
    assert not all_unregistered(SID, [first, second])


def test_file_probe_counts_unsupported_without_downloading_or_loading_keys(tmp_path, monkeypatch):
    store = ExperienceStore(tmp_path)
    class Search:
        async def request(self, method, path):
            return {"docs": [{"service_id": "fileData_csv:15000001"}]}
        async def detail(self, sid):
            return {"service_id": sid, "file_info": {"extension": "SHP", "delivery": "agency"}, "endpoints": []}
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("file probe must not load API key"))
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--sample", "200", "--max-requests", "0"])
    output = asyncio.run(probe.run(args, search=Search(), store=store))
    assert output["file_outcomes"] == {"unsupported": 1} and output["requests"] == 0
    record = store.read_file("fileData_csv:15000001")
    assert record["last_outcome"] == "unsupported" and record["extension"] == "SHP"
    assert store.report()["files"]["documents"] == 1


def test_file_sample_is_proportional_by_delivery_and_extension_when_requested():
    from dataportal_search.mcp.file_probe import sample_file_docs
    docs = [{"service_id": f"fileData_csv:{i}", "file_info": {"delivery": "agency" if i < 90 else "portal", "extension": "CSV" if i < 80 else "PDF"}}
            for i in range(100)]
    chosen = sample_file_docs(docs, 20, stratify=True)
    assert chosen == sample_file_docs(list(reversed(docs)), 20, stratify=True)
    from collections import Counter
    assert Counter((d["file_info"]["delivery"], d["file_info"]["extension"]) for d in chosen) == {
        ("agency", "CSV"): 16, ("agency", "PDF"): 2, ("portal", "PDF"): 2}


@pytest.mark.parametrize("case,extension,expected,units", [
    ("table", "CSV", "table", 1), ("table", "TSV", "table", 1), ("table", "ZIP", "table", 1),
    ("cached_partial", "CSV", "table", 0), ("query_failed", "CSV", "read_failed", 1),
    ("text", "PDF", "text", 1), ("text", "PPTX", "text", 1), ("partial_text", "HWP", "text", 1),
    ("xlsx_fallback", "XLSX", "text", 2), ("encrypted", "DOCX", "read_failed", 1),
    ("agency_download", "CSV", "agency_download", 1), ("empty_file", "CSV", "empty_file", 1),
    ("zip_empty", "CSV", "zip_no_tables", 1), ("read_failed", "CSV", "read_failed", 1),
    ("format_mismatch", "CSV", "read_failed", 1), ("zip_invalid", "ZIP", "read_failed", 1),
    ("too_large", "CSV", "too_large", 1), ("download_failed", "CSV", "provider", 1),
    ("robots_denied", "CSV", "provider", 1), ("timeout", "PDF", "timeout", 1),
    ("unsupported", "SHP", "unsupported", 0), ("no_download", "CSV", "no_download", 0),
    ("daily_requests", "CSV", "daily_requests", 1), ("daily_bytes", "CSV", "daily_bytes", 1),
])
def test_file_reachability_contract(tmp_path, monkeypatch, case, extension, expected, units):
    sid, seen = "fileData_csv:15000593", []
    detail = file_document(service_id=sid)
    detail["file_info"] = {"extension": extension, "delivery": "agency", "agency_url": "https://PRIVATE_URL.test"}
    if case == "no_download": detail["endpoints"] = []
    table = {"table": "whole", "rows": 7}
    class Search:
        async def request(self, method, path): return {"docs": [{"service_id": sid}]}
        async def detail(self, sid): return detail
    class Files:
        async def request(self, method, path, **kwargs):
            seen.append((method, path, kwargs))
            if path.endswith("/query"):
                assert kwargs["json"] == {"aggregates": [{"fn": "count"}], "limit": 1}
                if case == "query_failed": raise ValueError("PRIVATE_RESPONSE serviceKey=PRIVATE_KEY")
                return {"columns": ["count"], "rows": [[7]]}
            if method == "GET":
                return {"tables": [table], "unavailable": [{"reason": "PRIVATE_RESPONSE"}]} if case == "cached_partial" else {"tables": []}
            assert method == "POST" and path.endswith("/prepare") and kwargs == {"json": {
                "files": [{"url": detail["endpoints"][0]["url"], "name": "CSV 다운로드"}], "delivery": "agency",
                "agency_url": "https://PRIVATE_URL.test"}, "timeout": None}
            if case in {"table", "query_failed"}:
                return {"ok": True, "tables": [table], "newly_fetched": True}
            cause = "unsupported" if case == "format_mismatch" else "read_failed" if case in {"zip_empty", "xlsx_fallback"} else case
            return {"ok": False, "diagnosis": {"cause": cause, "message": "ZIP에서 읽을 수 있는 표가 없습니다. PRIVATE_RESPONSE" if case == "zip_empty" else
                                               "PRIVATE_RESPONSE serviceKey=PRIVATE_KEY", "next": "https://PRIVATE_URL.test"}}
    def factory(search, key, **kwargs):
        assert key is None and kwargs["record_experience"] is False
        class Caller:
            async def operation_listing(self, sid): return [], None
            async def call(self, service_id, operation_id, params, selection, **options):
                assert params == {} and selection.fields == ("content",) and options == {"max_pages": 1}
                await kwargs["before_request"]()
                document = {"format": extension.lower(), "partial": case == "partial_text"}
                if case == "encrypted": document["status"] = "encrypted"
                ok = case not in {"encrypted", "timeout"}
                summary = {"provider_requests": 1, "document": document,
                           **({"failure_cause": "timeout" if case == "timeout" else "parse"} if not ok else {})}
                return PublicApiResult(sid, "download", ok, 200, "application/test", {}, "", True,
                                       "PRIVATE_RESPONSE" if not ok else "", summary, [{"content": "읽을 글" * 2000}] if ok else [])
            async def aclose(self): pass
        return Caller()
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("file scan must not load service key"))
    store = ExperienceStore(tmp_path)
    async def no_sleep(delay): pass
    budget = probe.ProbeBudget(store, 10, sleep=no_sleep, clock=lambda: 0)
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--sample", "1", "--max-requests", "10"])
    output = asyncio.run(probe.run(args, search=Search(), files=Files(), store=store, budget=budget, caller_factory=factory))
    row = store.read_file(sid)
    assert row["last_outcome"] == expected and row["request_units"] == output["requests"] == units
    assert output["file_outcomes"] == {expected: 1} and output["file_checked"] == 1
    if expected == "table": assert row["table_count"] == 1 and row["row_count"] == 7
    if expected == "text": assert row["char_count"] == 8000
    if case == "encrypted": assert row["document_status"] == "encrypted" and row["cause"] == "parse"
    assert row["partial"] is (case in {"cached_partial", "partial_text"})
    if expected in {"daily_requests", "daily_bytes"}: assert output["stop"] == expected
    if expected in {"unsupported", "no_download"}: assert not any(m == "POST" for m, _, _ in seen)
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))
    assert all(secret not in text for secret in ["PRIVATE_RESPONSE", "PRIVATE_KEY", "PRIVATE_URL", "읽을 글"])
    assert not (tmp_path / "operations").exists()


def test_file_probe_reserves_multifile_cost_atomically_and_resumes_quota_block(tmp_path):
    from dataportal_search.mcp.file_probe import probe_file
    store = ExperienceStore(tmp_path)
    budget = probe.ProbeBudget(store, 1, daily=1)
    detail = file_document()
    detail["file_info"] = {"extension": "CSV"}
    detail["endpoints"].append({**detail["endpoints"][0], "operation_id": "other", "url": detail["endpoints"][0]["url"].replace("FILE_1", "FILE_2")})
    class Files:
        async def request(self, method, path, **kwargs):
            assert method == "GET"
            return {"tables": []}
    with pytest.raises(probe.ProbeStop, match="max_requests"):
        asyncio.run(probe_file(detail["service_id"], detail, search=None, files=Files(), budget=budget, caller_factory=None))
    assert budget.requests == 0 and not (tmp_path / "probe-daily.json").exists()


def test_file_store_report_groups_latest_results_and_ignores_corrupt_rows(tmp_path):
    store = ExperienceStore(tmp_path)
    for n, (delivery, extension, classification, partial) in enumerate([
        ("portal", "CSV", "table", False), ("agency", "PDF", "text", True),
        ("agency", "CSV", "agency_download", False), ("portal", "PDF", "daily_bytes", False)]):
        store.record_file(f"fileData_csv:{n}", {"delivery": delivery, "extension": extension, "last_outcome": classification,
                                              "cause": classification, "partial": partial, "row_count": 4, "char_count": 100})
    report = store.report()["files"]
    assert report["documents"] == 4 and report["assessed"] == 3 and report["blocked"] == 1
    assert report["readable_ratio"] == 2 / 3 and report["full_readable_ratio"] == 1 / 3
    assert len(report["strata"]) == 4
    path = store._file_path("fileData_csv:0")
    (path.parent / "duplicate.json").write_bytes(path.read_bytes())
    assert store.file_report()["documents"] == 4
    path.write_text("broken", encoding="utf-8")
    assert store.read_file("fileData_csv:0") is None and store.report()["files"]["documents"] == 3
    store.record_file("fileData_csv:0", {"last_outcome": "unsupported", "cause": "unsupported", "extension": "JPG"})
    assert store.read_file("fileData_csv:0")["failure_count"] == 1


def test_file_quota_block_is_retried_on_resume_but_success_is_recent(tmp_path, monkeypatch):
    sid = "fileData_csv:15000593"
    store = ExperienceStore(tmp_path)
    store.record_file(sid, {"last_outcome": "daily_requests", "cause": "daily_requests", "extension": "CSV"})
    class Search:
        async def request(self, *args): return {"docs": [{"service_id": sid}]}
        async def detail(self, sid): return {"service_id": sid, "file_info": {"extension": "CSV"}}
    class Files:
        async def request(self, method, path, **kwargs):
            return {"tables": [{"table": "cached", "rows": 0}]} if method == "GET" else {"columns": ["count"], "rows": [[0]]}
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("file probe must not load key"))
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--sample", "1", "--max-requests", "0"])
    first = asyncio.run(probe.run(args, search=Search(), files=Files(), store=store))
    second = asyncio.run(probe.run(args, search=Search(), files=Files(), store=store))
    assert first["file_checked"] == 1 and first["file_outcomes"] == {"table": 1}
    assert second["file_checked"] == 0 and second["skipped_recent"] == 1
    assert store.read_file(sid)["success_count"] == store.read_file(sid)["failure_count"] == 1


def test_file_probe_stratifies_whole_metadata_then_limits_the_sample(tmp_path, monkeypatch):
    store = ExperienceStore(tmp_path)
    metadata_calls = []
    class Search:
        async def request(self, *args): return {"docs": [{"service_id": f"fileData_csv:{i}"} for i in range(100)]}
        async def detail(self, sid):
            metadata_calls.append(sid)
            n = int(sid.partition(":")[2])
            return {"file_info": {"extension": "SHP" if n < 80 else "MP4", "delivery": "agency" if n < 80 else "portal"}}
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("unsupported scan must not load key"))
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--sample", "20", "--limit", "10", "--stratify", "--seed", "99", "--max-requests", "0"])
    summary = asyncio.run(probe.run(args, search=Search(), store=store))
    assert summary["selected_documents"] == summary["file_checked"] == 10 and summary["stratified"]
    assert len(metadata_calls) == 110 and summary["requests"] == 0
    strata = store.file_report()["strata"]
    assert {(s["delivery"], s["extension"]): s["documents"] for s in strata} == {("agency", "SHP"): 8, ("portal", "MP4"): 2}


def test_file_budget_reservation_uses_same_daily_book_and_corruption_stops(tmp_path):
    store = ExperienceStore(tmp_path)
    first = probe.ProbeBudget(store, 5, daily=2)
    asyncio.run(first.reserve(2))
    assert json.loads((tmp_path / "probe-daily.json").read_bytes())["used"] == 2
    with pytest.raises(probe.ProbeStop, match="daily_budget"):
        asyncio.run(probe.ProbeBudget(store, 5, daily=2).reserve())
    (tmp_path / "probe-daily.json").write_text("broken", encoding="utf-8")
    with pytest.raises(probe.ProbeStop, match="daily_budget_unreadable"):
        asyncio.run(probe.ProbeBudget(store, 5).reserve(2))


def test_file_report_does_not_load_keys(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("NARA_DATAPORTAL_EXPERIENCE_DIR", str(tmp_path))
    monkeypatch.setattr(probe, "resolve_service_key", lambda: pytest.fail("report must not load key"))
    assert probe.main(["report"]) == 0
    assert json.loads(capsys.readouterr().out)["files"]["readable_ratio"] is None


def test_file_document_uses_existing_caller_without_operation_experience(tmp_path, monkeypatch):
    from dataportal_search.mcp.publicapi import transport
    from tests.dataportal_search.mcp.publicapi.helpers import skip_dns
    sid = "fileData_csv:15000593"
    document = file_document(service_id=sid)
    document["file_info"] = {"extension": "PDF", "delivery": "portal"}
    class Search:
        async def request(self, *args): return {"docs": [{"service_id": sid}]}
        async def detail(self, sid): return document
    async def parse(data, limits, **kwargs): return {"format": "pdf", "pages": ["읽을 본문" * 1000]}
    monkeypatch.setattr(transport, "extract_document", parse)
    def factory(search, key, **kwargs):
        api = skip_dns(caller(lambda req: httpx.Response(200, content=b"%PDF-fake"), document=document, service_key=key))
        api._before_request = kwargs["before_request"]
        api._record_experience = kwargs["record_experience"]
        return api
    store = ExperienceStore(tmp_path)
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--max-requests", "1"])
    output = asyncio.run(probe.run(args, search=Search(), store=store, caller_factory=factory))
    assert output["requests"] == 1 and store.read_file(sid)["last_outcome"] == "text"
    assert store.read_file(sid)["char_count"] >= len("읽을 본문" * 1000) and not store.read_file(sid)["partial"]


@pytest.mark.parametrize("extension,body,partial", [
    ("TXT", b"name,value\nA,1\nB,2\n", False),
    ("JSON", b'[{"name":"A"},{"name":"B"}]', False),
    ("XML", b"<items><item><name>A</name></item><item><name>B</name></item></items>", False),
    ("TXT", b"name,value\n" + b"A,1\n" * 100, True),
])
def test_file_row_formats_use_existing_caller_and_mark_prefixes(tmp_path, extension, body, partial):
    from dataclasses import replace
    from tests.dataportal_search.mcp.publicapi.helpers import skip_dns
    sid = "fileData_csv:15000593"
    document = file_document(service_id=sid)
    document["file_info"] = {"extension": extension, "delivery": "portal"}
    class Search:
        async def request(self, *args): return {"docs": [{"service_id": sid}]}
        async def detail(self, sid): return document
    def factory(search, key, **kwargs):
        api = skip_dns(caller(lambda _: httpx.Response(200, content=body), document=document))
        api._before_request = kwargs["before_request"]
        api._record_experience = kwargs["record_experience"]
        if partial: api.limits = replace(api.limits, max_file_bytes=80)
        return api
    store = ExperienceStore(tmp_path)
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--max-requests", "1"])
    summary = asyncio.run(probe.run(args, search=Search(), store=store, caller_factory=factory))
    saved = store.read_file(sid)
    assert saved["last_outcome"] == "table" and saved["row_count"] > 0 and saved["partial"] is partial
    assert saved["table_count"] == 0 and summary["requests"] == 1


@pytest.mark.parametrize("stage", ["detail", "factory", "call", "close", "prepare"])
def test_file_probe_records_unexpected_exception_and_resumes_without_repeating(tmp_path, stage):
    from dataportal_search.mcp.file_probe import sample_file_docs
    docs = [{"service_id": f"fileData_csv:{n}"} for n in range(3)]
    first = sample_file_docs(docs, 3)[0]["service_id"]
    seen = []
    class Search:
        async def request(self, *args): return {"docs": docs}
        async def detail(self, sid):
            seen.append(sid)
            if sid == first and stage == "detail": raise AttributeError("PRIVATE_KEY")
            doc = file_document(service_id=sid)
            doc["file_info"] = {"extension": "CSV" if stage == "prepare" else "PDF"}
            return doc
    class Files:
        async def request(self, method, path, **kwargs):
            if method == "GET": return {"tables": []}
            if first in path: raise httpx.RemoteProtocolError("PRIVATE_KEY")
            if path.endswith("/query"): return {"columns": ["count"], "rows": [[1]]}
            return {"tables": [{"table": "ready", "rows": 1}]}
    def factory(search, key, **kwargs):
        current = seen[-1]
        if current == first and stage == "factory": raise AttributeError("PRIVATE_KEY")
        class Caller:
            async def operation_listing(self, sid): return [], None
            async def call(self, *args, **options):
                await kwargs["before_request"]()
                if current == first and stage == "call": raise httpx.RemoteProtocolError("PRIVATE_KEY")
                return PublicApiResult(current, "download", True, 200, "application/pdf", {}, "", False, "",
                                       {"document": {}}, [{"content": "body"}])
            async def aclose(self):
                if current == first and stage == "close": raise AttributeError("PRIVATE_KEY")
        return Caller()
    store = ExperienceStore(tmp_path)
    async def no_sleep(delay): pass
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--sample", "3", "--max-requests", "10"])
    summary = asyncio.run(probe.run(args, search=Search(), files=Files(), store=store, caller_factory=factory,
                                   budget=probe.ProbeBudget(store, 10, sleep=no_sleep, clock=lambda: 0)))
    assert summary["file_checked"] == 3 and summary["file_outcomes"]["provider"] == 1
    assert store.read_file(first)["cause"] == "exception:" + ("RemoteProtocolError" if stage in {"call", "prepare"} else "AttributeError")
    seen.clear()
    again = asyncio.run(probe.run(args, search=Search(), files=Files(), store=store, caller_factory=factory))
    assert again["skipped_recent"] == 3 and not seen and again["requests"] == 0
    assert "PRIVATE_KEY" not in "".join(p.read_text(encoding="utf-8") for p in tmp_path.rglob("*.json"))


@pytest.mark.parametrize("cancel", [False, True])
@pytest.mark.parametrize("close_error", [False, True])
def test_file_probe_budget_and_cancellation_are_never_document_failures(tmp_path, cancel, close_error):
    sid = "fileData_csv:15000593"
    class Search:
        async def request(self, *args): return {"docs": [{"service_id": sid}]}
        async def detail(self, sid):
            return {**file_document(service_id=sid), "file_info": {"extension": "PDF"}}
    def factory(*args, **kwargs):
        class Caller:
            async def operation_listing(self, sid): return [], None
            async def call(self, *args, **kwargs):
                if cancel: raise asyncio.CancelledError()
                raise PublicApiError("max_requests", cause="probe_budget")
            async def aclose(self):
                if close_error: raise AttributeError("PRIVATE_CLEANUP_ERROR")
        return Caller()
    store = ExperienceStore(tmp_path)
    args = probe.parser().parse_args(["--doc-type", "fileData_csv", "--max-requests", "1"])
    action = probe.run(args, search=Search(), store=store, caller_factory=factory)
    if cancel:
        with pytest.raises(asyncio.CancelledError): asyncio.run(action)
    else:
        assert asyncio.run(action)["stop"] == "max_requests"
    assert store.read_file(sid) is None
