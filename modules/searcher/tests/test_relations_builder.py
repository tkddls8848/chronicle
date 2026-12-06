import json


def _doc(api_id, request, response):
    return {
        "api_id": api_id, "info": {"목록명": api_id},
        "api_spec": {"spec_version": 1, "source": "data.go.kr_swagger", "operations": [{
            "method": "GET", "path": "/op", "url": f"https://apis.data.go.kr/{api_id}/op",
            "request_params": request, "response_fields": response}]},
    }


def test_build_relations_writes_derived_jsonl(monkeypatch, tmp_path):
    from backend.core import config
    from backend.relations.builder import build_relations

    apidata = tmp_path / "apidata" / "openapi_new"
    apidata.mkdir(parents=True)
    listing = _doc("15000101", [{"name": "sidoName", "description": "시도 이름", "required": True}],
                   [{"name": "hpid", "description": "기관ID"}, {"name": "sidoName", "description": "시도 이름"}])
    detail = _doc("15000102", [{"name": "HPID", "description": "기관ID", "required": True},
                               {"name": "sidoName", "description": "시도 이름", "required": True}], [])
    for doc in (listing, detail):
        (apidata / f"{doc['api_id']}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "APIDATA_ROOT", tmp_path / "apidata")
    output = tmp_path / "relations.jsonl"

    summary = build_relations(output_path=output)

    assert summary["documents"] == 2
    lines = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    # 전량 파일의 io-chain은 식별자 출력 → 필수 입력만 잇는다. 지역 이름(sidoName)은 조건이라 잇지 않는다.
    assert [(e["type"], e["source"], e["target"], e["evidence"]) for e in lines] == [
        ("io-chain", "openapi_new:15000101", "openapi_new:15000102", ["응답 hpid → 요청 HPID"])]
    assert all(edge["status"] == "derived" for edge in lines)


def test_build_relations_skips_non_object_json(monkeypatch, tmp_path, fixture_apidata_dir):
    import shutil
    from backend.core import config
    from backend.relations.builder import build_relations

    apidata = tmp_path / "apidata"
    (apidata / "openapi_new").mkdir(parents=True)
    for name in ("15000001_20260101120000.json", "15000003_20260101120000.json"):
        shutil.copy(fixture_apidata_dir / "openapi_new" / name, apidata / "openapi_new" / name)
    # 지역 이름 같은 조건 값은 전량 파일에서 잇지 않으므로 이 두 문서 사이에는 관계가 없다.
    (apidata / "openapi_new" / "15999998_20260101120000.json").write_text("[1, 2, 3]", encoding="utf-8")

    monkeypatch.setattr(config, "APIDATA_ROOT", apidata)
    summary = build_relations(output_path=tmp_path / "relations.jsonl")
    assert summary["documents"] == 2  # 불량 파일은 건너뛴다
    assert summary["relations"] == 0


def test_boilerplate_names_of_a_host_are_not_evidence():
    from backend.relations.builder import strip_boilerplate

    def sig(i, host, names):
        return {"service_id": f"openapi_link:{i}", "host": host, "request_params": {n.lower(): n for n in names},
                "response_fields": {}, "chain_params": {}, "id_outputs": {}}

    signatures = [sig(i, "openapi.gg.go.kr", ["KEY", "pIndex", "SIGUN_CD", f"only{i}"]) for i in range(12)]
    signatures.append(sig(99, "apis.data.go.kr", ["SIGUN_CD"]))

    stripped = strip_boilerplate(signatures)

    assert stripped[0]["request_params"] == {"only0": "only0"}
    assert stripped[-1]["request_params"] == {"sigun_cd": "SIGUN_CD"}  # 다른 호스트에서는 틀이 아니다
