"""오프라인 질문 생성 계약. 모든 원격/로컬 모델 호출은 가짜다."""
import builtins
import copy
import importlib
import json
import sys
from types import SimpleNamespace as NS

import pytest


def test_binding_state_streams_job_bodies_and_keeps_only_selection_metadata():
    import io
    from backend.indexing.doc2query.binding_state import read_state

    class Stream(io.StringIO):
        def read(self, size=-1):
            assert size == 65536
            return super().read(size)

    state = {"identity": {"prompt_sha256": "test"}, "selection": {"sample": None, "seed": 0},
             "requests": {str(i): {"status": "done", "body": {"text": 'quotes" [ { \\ ' * 1000}}
                          for i in range(100)}, "batches": [{"status": "collected"}],
             "history": [{"text": "unused"}] * 1000}
    result = read_state(Stream(json.dumps(state)), require_complete=True)
    assert result == dict(identity=state["identity"], selection=state["selection"],
                          has_requests=True, requests_complete=True, batches_complete=True)
    state["requests"]["0"]["status"] = "ready"
    assert read_state(Stream(json.dumps(state)), require_complete=True)["requests_complete"] is False
    state["requests"] = None
    assert read_state(Stream(json.dumps(state)), require_complete=False)["identity"] == state["identity"]

from backend.indexing.doc2query import load_questions
from backend.indexing.doc2query.__main__ import main
from backend.indexing.doc2query.generators import AnthropicBatch, Ollama
from backend.indexing.doc2query.inputs import canonical, make_input, read_inputs, sha256, stratified_sample
from backend.indexing.doc2query.requests import estimate_cost, make_job, make_request, OUTPUT_SCHEMA, parse_output, valid_questions, split_batches
from backend.indexing.doc2query.runner import PROMPT_PATH, Settings, run
from backend.indexing.doc2query.store import InputIndex


QUESTIONS = ["어느 곳에서 물건을 받을 수 있나요?", "문을 여는 시각이 언제인가요?", "하루에 몇 명이 찾아왔나요?"]


def document(number=1, source="openapi_new"):
    return make_input({"api_id": str(number), "info": {"목록명": f"시설 안내 {number}",
                      "제공기관": "가상 공공기관", "설명": "시설별 이용 인원과 운영 시각"},
                      "api_spec": {"operations": [{"response_fields": [
                          {"name": "facility_nm", "description": "시설 이름"}]}]}}, source)


class FakeBatches:
    def __init__(self):
        self.created = []
        self.retrieved = []
        self.outputs = {}
        self.ended = False
        self.interrupt_retrieve = False

    def create(self, *, requests):
        self.created.append(requests)
        return NS(id=f"msgbatch_fake{len(self.created)}")

    def retrieve(self, batch_id):
        self.retrieved.append(batch_id)
        if self.interrupt_retrieve:
            raise KeyboardInterrupt()
        return NS(processing_status="ended" if self.ended else "in_progress")

    def results(self, batch_id):
        return iter(self.outputs[batch_id])

    def success(self, request, questions=None, stop_reason="end_turn"):
        documents = json.loads(request["params"]["messages"][0]["content"])["documents"]
        content = {"items": [{"service_id": doc["service_id"], "questions": list(questions or QUESTIONS)}
                             for doc in documents]}
        return NS(custom_id=request["custom_id"], result=NS(type="succeeded", message=NS(
            stop_reason=stop_reason, content=[NS(type="thinking"), NS(type="text", text=json.dumps(content))])))


def backend(fake):
    return AnthropicBatch(NS(messages=NS(batches=fake)))


def state(result):
    from pathlib import Path
    return json.loads((Path(result["directory"]) / "state.json").read_text(encoding="utf-8"))


def tags(*_):
    return {"models": [{"name": name} for name in ("qwen3:8b", "local", "claude-haiku-5-5")]}


@pytest.mark.parametrize("model,prices", [("claude-sonnet-test", (1, 5)),
    ("claude-haiku-test", (0.05, 0.25)), ("claude-opus-test", (2.5, 12.5))])
def test_model_price_contract(model, prices):
    settings = Settings(model=model)
    settings.validate()
    assert (settings.input_price, settings.output_price) == prices
    with pytest.raises(ValueError, match="price"):
        Settings(model="unknown").validate()
    Settings(model="unknown", input_price=3, output_price=4).validate()


@pytest.mark.parametrize("measured", [False, True])
def test_budget_stops_before_next_request_and_keeps_ready(tmp_path, measured):
    fake, logs = FakeBatches(), []
    settings = Settings(yes=True, documents_per_request=1, model="claude-sonnet-test")
    docs = [document(i) for i in range(4)]
    if measured:
        first = run(docs, Settings(yes=True, documents_per_request=1, max_requests=1,
                    model=settings.model), storage=tmp_path, generator=backend(fake), emit=logs.append)
        fake.ended = True
        row = fake.success(fake.created[0][0])
        row.result.message.usage = NS(input_tokens=100, output_tokens=100,
                                      cache_read_input_tokens=20, cache_creation_input_tokens=30)
        fake.outputs["msgbatch_fake1"] = [row]
        fake.retrieve = lambda batch_id: NS(processing_status="ended" if batch_id == "msgbatch_fake1" else "in_progress")
        # 이미 쓴 $0.00065와 실측의 1.2배인 한 요청분만 허용한다.
        settings.max_usd = 0.00065 + 0.00078 * 1.1
    else:
        request = make_request([docs[0]], settings, PROMPT_PATH.read_text(encoding="utf-8"))
        cost = estimate_cost([request], 1, 5)["estimated_usd"]
        settings.max_usd = cost * 1.1
    result = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=logs.append)
    assert len(fake.created[-1]) == 1
    assert result["ready_requests"] == (2 if measured else 3)
    assert any("--generator ollama" in line and "--generation-id" in line for line in logs)
    if measured:
        batch = state(result)["batches"][0]
        assert batch["usage"] == dict(input_tokens=100, output_tokens=100,
            cache_read_input_tokens=20, cache_creation_input_tokens=30)
        assert result["estimate"]["method"] == "measured_mean_x1.2"
    count = len(fake.created)
    resumed = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=logs.append)
    assert len(fake.created) == count  # 미회수 제출의 예약액도 다음 실행에 유지한다.
    assert resumed["ready_requests"] == result["ready_requests"]


@pytest.mark.parametrize("provider,group_size", [("anthropic_batch", 20), ("ollama", 4)])
def test_generator_defaults_contract(provider, group_size):
    assert Settings(generator=provider).documents_per_request == group_size


@pytest.mark.parametrize("corruption,accepted", [({}, True), ({"model": "different-model"}, True),
    ({"generator": "anthropic_batch"}, True), ({"model": ""}, False), ({"model": None}, False),
    ({"generator": " "}, False), ({"prompt_sha256": "other"}, False)])
def test_binding_record_provenance_contract(corruption, accepted):
    from backend.indexing.doc2query.binding import QuestionBinding
    raw = {"api_id": "x", "info": {"목록명": "시설"}}
    doc = make_input(raw, "openapi_new")
    record = {"service_id": doc["service_id"], "input_sha256": doc["input_sha256"],
              "prompt_sha256": "prompt", "generator": "ollama", "model": "local", "questions": QUESTIONS,
              **corruption}
    binding = QuestionBinding(records={doc["service_id"]: record},
                              questions={doc["service_id"]: QUESTIONS}, identity={"prompt_sha256": "prompt"})
    assert bool(binding.text(raw, "openapi_new")) == accepted


@pytest.mark.parametrize("status_error,status", [(True, 400), (False, 400), (False, 500)])
def test_create_failure_contract(tmp_path, monkeypatch, status_error, status):
    from backend.indexing.doc2query import generators
    monkeypatch.setattr(generators, "split_batches", lambda requests: split_batches(requests, max_requests=1))
    class APIStatusError(Exception):
        status_code = status
    class BadRequestError(APIStatusError):
        pass
    fake, logs = FakeBatches(), []
    def fail(**kwargs):
        fake.created.append(kwargs)
        raise (BadRequestError if status_error or status >= 500 else ConnectionError)("SECRET credit message")
    fake.create = fail
    settings = Settings(yes=True, documents_per_request=1)
    if status_error:
        result = run([document(1), document(2)], settings, storage=tmp_path,
                     generator=backend(fake), emit=logs.append)
        saved = state(result)
        assert saved["batches"][0]["status"] == "rejected"
        assert saved["batches"][0]["http_status"] == 400
        assert result["ready_requests"] == 2
        assert any("--generator ollama" in line for line in logs)
    else:
        with pytest.raises(APIStatusError if status >= 500 else ConnectionError):
            run([document(1)], settings, storage=tmp_path, generator=backend(fake), emit=logs.append)
        saved = json.loads(next(tmp_path.glob("doc2query/*/state.json")).read_text(encoding="utf-8"))
        assert saved["batches"][0]["status"] == "submitting"
    assert len(fake.created) == 1
    assert "SECRET" not in json.dumps(saved) + "".join(logs)


@pytest.mark.parametrize("limit,expected", [(16384, "done"), (1024, "retry")])
def test_ollama_context_contract(tmp_path, limit, expected):
    calls, logs = [], []
    def post(_, payload, __):
        calls.append(payload)
        [selected] = json.loads(payload["messages"][1]["content"])["documents"]
        return {"done": True, "message": {"content": json.dumps({"items": [
            {"service_id": selected["service_id"], "questions": QUESTIONS}]})}}
    settings = Settings(generator="ollama", model="local", documents_per_request=1,
                        ollama_num_ctx_max=limit, progress_every=1)
    result = run([document(i) for i in range(3)], settings, storage=tmp_path,
                 generator=Ollama(post, get=tags), emit=logs.append)
    jobs = list(state(result)["requests"].values())
    assert {job["status"] for job in jobs} == {expected}
    if calls:
        assert len(calls) == 3
        request = make_request([document()], settings, PROMPT_PATH.read_text(encoding="utf-8"))
        required = (len(canonical(request).encode("utf-8")) + 1) // 2 + request["params"]["max_tokens"]
        assert calls[0]["options"]["num_ctx"] == 1 << (required - 1).bit_length()
        assert calls[0]["think"] is False
        assert any("평균" in line and "남은" in line for line in logs)
    else:
        assert {job["reason"] for job in jobs} == {"context_too_large"}
        assert sum("--documents-per-request" in line for line in logs) == 1


@pytest.mark.parametrize("missing", ["server", "model"])
def test_ollama_preflight_contract(tmp_path, missing):
    logs, calls = [], []
    def get(url, timeout):
        assert url == "http://127.0.0.1:11434/api/tags" and timeout <= 5
        if missing == "server":
            raise ConnectionError("SECRET")
        return {"models": []}
    result = run([document()], Settings(generator="ollama", model="local"), storage=tmp_path,
                 generator=Ollama(lambda *args: calls.append(args), get=get), emit=logs.append)
    assert not calls and result["ready_requests"] == 1
    assert any(("ollama serve" if missing == "server" else "ollama pull local") in line for line in logs)
    assert "SECRET" not in "".join(logs)


def test_mixed_generation_and_original_batch_collection(tmp_path, monkeypatch):
    from pathlib import Path
    from backend.indexing.doc2query import runner
    from backend.indexing.doc2query.binding import _read_generation
    fake = FakeBatches()
    docs = [document(1), document(2)]
    first = run(docs, Settings(yes=True, documents_per_request=1, max_requests=1),
                storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    fake.ended = True
    fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    monkeypatch.setattr(runner, "get_generator", lambda name: backend(fake))
    def post(_, payload, __):
        selected = json.loads(payload["messages"][1]["content"])["documents"]
        return {"done": True, "message": {"content": json.dumps({"items": [
            {"service_id": doc["service_id"], "questions": QUESTIONS} for doc in selected]})}}
    result = run(docs, Settings(generator="ollama", model="local"), storage=tmp_path,
                 generator=Ollama(post, get=tags), emit=lambda _: None)
    assert first["directory"] == result["directory"]
    saved = state(result)
    assert set(saved["identity"]) == {"prompt_sha256", "questions", "input_version"}
    assert saved["identity"]["input_version"] == 3
    assert saved["documents_by_generator"] == {"anthropic_batch": 1, "ollama": 1}
    directory = Path(result["directory"])
    _, binding = _read_generation(directory, require_complete=True)
    assert {row["generator"] for row in binding.records.values()} == {"anthropic_batch", "ollama"}
    for number in (1, 2):
        assert binding.text({"api_id": str(number), "info": {"목록명": f"시설 안내 {number}",
            "제공기관": "가상 공공기관", "설명": "시설별 이용 인원과 운영 시각"},
            "api_spec": {"operations": [{"response_fields": [
                {"name": "facility_nm", "description": "시설 이름"}]}]}}, "openapi_new")
    assert binding.report()["documents_by_generator"] == {"anthropic_batch": 1, "ollama": 1}


def test_input_hash_privacy_and_profile_bounds():
    doc = {"api_id": "1", "info": {"목록명": "시설", "설명": "문의 a@b.test 010-1234-5678 인증키:abcdefg",
                                  "공간범위": "가상시", "시간범위": "2024년", "전체 행": "1,234"},
           "api_spec": {"operations": [{"response_fields": [
               {"name": f"field_{i}", "description": "값"} for i in range(30)]}]},
           "file_profiles": {"table.csv": {"status": "ok", "mode": "sample", "observed_rows": 40,
               "columns": [{"name": name} for name in ("성명", "시설명", "연락처", "비밀번호", "인원")],
               "constant_columns": ["시설명"], "sample_rows": {
                   "columns": ["성명", "시설명", "연락처", "비밀번호", "인원"],
                   "rows": [["개인성명", "솔빛센터", "010-1234-5678", "짧은비밀", "20"]] * 20}}}}
    first = make_input(doc, "fileData_csv")
    assert len(first["response_fields"]) == 20
    assert first["total_rows"] == 1234
    assert first["declared_spatial"] == "가상시"
    assert first["declared_temporal"] == "2024년"
    rendered = canonical(first)
    for secret in ("a@b.test", "010-1234-5678", "abcdefg", "개인성명", "짧은비밀"):
        assert secret not in rendered
    assert first == make_input(copy.deepcopy(doc), "fileData_csv")
    doc["crawled_at"] = "later"
    assert first["input_sha256"] == make_input(doc, "fileData_csv")["input_sha256"]
    doc["info"]["목록명"] = "다른 시설"
    assert first["input_sha256"] != make_input(doc, "fileData_csv")["input_sha256"]
    doc["api_spec"] = None
    sampled = make_input(doc, "fileData_csv")
    profile = sampled["file_profiles"][0]
    assert len(profile["sample_rows"]) == 3
    assert profile["sample_rows"][0] == {"시설명": "솔빛센터", "인원": "20"}
    assert profile["constant_columns"] == {"시설명": ["솔빛센터"]}
    assert sampled["file_profiles"][0]["mode"] == "sample"
    doc["file_profiles"]["table.csv"]["sample_rows"]["rows"][0][4] = "30"
    assert sampled["input_sha256"] != make_input(doc, "fileData_csv")["input_sha256"]


def test_inventory_matches_index_builder(monkeypatch, apidata_root_with_new_document_types):
    from backend.core import config
    from backend.indexing.index_builder import get_apidata_files
    monkeypatch.setattr(config, "APIDATA_ROOT", apidata_root_with_new_document_types)
    errors = []
    inputs = list(read_inputs(errors))
    assert not errors
    assert len(inputs) == len(get_apidata_files())
    assert {row["service_id"].split(":")[0] for row in inputs} >= {"standard", "fileData_api", "fileData_csv"}


def test_stratified_sampling_is_reproducible():
    docs = [document(i, "fileData_csv" if i < 10 else "openapi_new") for i in range(50)]
    sample = stratified_sample(docs, 10, 5)
    assert sample == stratified_sample(list(reversed(docs)), 10, 5)
    assert sample != stratified_sample(docs, 10, 6)
    assert len(sample) == 10
    assert sum(row["service_id"].startswith("fileData_csv:") for row in sample) == 2


def test_request_schema_cache_effort_and_cost():
    settings = Settings()
    request = make_request([document()], settings, PROMPT_PATH.read_text(encoding="utf-8"))
    params = request["params"]
    assert params["model"] == "claude-haiku-5-5"
    assert params["output_config"]["effort"] == "low"
    assert params["system"][0]["cache_control"] == {"type": "ephemeral"}
    schema = params["output_config"]["format"]["schema"]
    assert schema["required"] == ["items"]
    other = make_request([document(2), document(3)], settings, "다른 입력")
    assert json.dumps(schema).encode("utf-8") == json.dumps(
        other["params"]["output_config"]["format"]["schema"]).encode("utf-8")
    cost = estimate_cost(iter([request]), 2, 3)
    assert cost["input_tokens_estimate"] > 0
    assert cost["output_tokens_budget"] == params["max_tokens"]
    assert cost["estimated_usd"] == round((cost["input_tokens_estimate"] * 2 + params["max_tokens"] * 3) / 1e6, 6)
    assert estimate_cost([])["estimated_usd"] == 0


def test_batch_request_and_byte_limits():
    jobs = [make_request([document(i)], Settings(), "고정 지시문") for i in range(5)]
    assert [len(batch) for batch in split_batches(jobs, max_requests=2)] == [2, 2, 1]
    one_size = max(len(json.dumps(job, ensure_ascii=True).encode("utf-8")) for job in jobs)
    chunks = list(split_batches(jobs, max_bytes=one_size + 30))
    assert [len(batch) for batch in chunks] == [1] * 5
    with pytest.raises(ValueError, match="byte limit"):
        list(split_batches(jobs, max_bytes=50))
    assert [len(batch) for batch in split_batches(jobs[0] for _ in range(1001))] == [1000, 1]
    large = {"custom_id": "large", "params": {"content": "x" * 1_000_000}}
    assert [len(batch) for batch in split_batches(large for _ in range(65))] == [63, 2]


@pytest.mark.parametrize("items, expected", [
    ([(1, QUESTIONS), (2, QUESTIONS)], [1, 2]),
    ([(9, QUESTIONS), (1, QUESTIONS), (1, ["API를 알려주세요?"])], [1]),
    ([(1, ["API를 알려주세요?"]), (1, QUESTIONS), (2, QUESTIONS)], [2]),
    ([], []),
])
def test_output_items_are_bound_to_request_and_first_occurrence(items, expected):
    text = json.dumps({"items": [{"service_id": document(i)["service_id"], "questions": questions}
                                 for i, questions in items]})
    assert parse_output(text, [document(1), document(2)], 3) == {
        document(i)["service_id"]: QUESTIONS for i in expected}


@pytest.mark.parametrize("output", [[], {}, {"openapi_new:1": QUESTIONS},
                                    {"items": None}, {"items": {}}, {"items": "invalid"}])
def test_output_requires_items_array(output):
    with pytest.raises(ValueError):
        parse_output(json.dumps(output), [document()], 3)


def test_no_yes_and_dry_run_never_construct_sdk(tmp_path, monkeypatch):
    original = builtins.__import__
    def no_anthropic(name, *args, **kwargs):
        if name.startswith("anthropic"):
            raise AssertionError("SDK should not be imported")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_anthropic)
    logs = []
    first = run([document(i) for i in range(41)], Settings(), storage=tmp_path, emit=logs.append)
    assert first["ready_requests"] == 3
    assert [len(job["documents"]) for job in state(first)["requests"].values()] == [20, 20, 1]
    assert not state(first)["batches"]
    assert any("--yes" in line for line in logs)
    dry = run([document(i) for i in range(41)], Settings(dry_run=True, max_requests=1), storage=tmp_path, emit=logs.append)
    assert dry["estimate"]["requests"] == 1
    assert not state(dry)["batches"]


def test_state_contains_only_compact_document_references(tmp_path):
    docs = [document(i) for i in range(41)]
    result = run(iter(docs), Settings(dry_run=True), storage=tmp_path, emit=lambda _: None)
    saved = state(result)
    assert saved["version"] == 2
    assert "input_sha256" not in saved
    rendered = json.dumps(saved, ensure_ascii=False)
    for forbidden in ('"params"', '"messages"', '"title"', '"description"',
                      PROMPT_PATH.read_text(encoding="utf-8").splitlines()[0]):
        assert forbidden not in rendered
    for job in saved["requests"].values():
        assert set(job) == {"custom_id", "status", "documents"}
        assert all(isinstance(ref, list) and len(ref) == 2 for ref in job["documents"])
        assert len(json.dumps(job).encode("utf-8")) <= 200 * len(job["documents"]) + 100


def legacy_job(documents, settings, prompt):
    """수정 전 make_job 계약을 고정해 요청 직렬화의 변화를 잡는다."""
    params = {
        "model": settings.model,
        "max_tokens": 1024 + len(documents) * settings.questions * 128,
        "system": [{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": canonical({
            "question_count": settings.questions, "documents": documents})}],
        "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": {
            **OUTPUT_SCHEMA}}},
    }
    return {"custom_id": "d2q-" + sha256(canonical(params))[:48], "params": params,
            "documents": documents, "status": "ready"}


def test_offset_reads_sampling_and_request_match_legacy(tmp_path):
    docs = [document(i, "fileData_csv" if i < 10 else "openapi_new") for i in range(50)]
    inputs = InputIndex.write(tmp_path / "inputs.jsonl", iter(docs))
    loaded = InputIndex.load(inputs.path)
    assert inputs.rows == loaded.rows
    assert all(set(row) == {"service_id", "input_sha256", "stratum", "offset"} for row in loaded.rows)
    assert loaded.rows[1]["offset"] == len((json.dumps(docs[0], ensure_ascii=False) + "\n").encode("utf-8"))
    selected = stratified_sample(loaded.rows, 10, 5)
    references = [[row["service_id"], row["input_sha256"]] for row in selected]
    documents = loaded.documents(references)
    assert documents == stratified_sample(docs, 10, 5)
    assert loaded.documents([["absent", "unknown"]]) is None
    assert loaded.documents([[docs[0]["service_id"], "changed"]]) is None
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    old = legacy_job(documents, Settings(), prompt)
    job = make_job(documents, Settings(), prompt)
    request = make_request(loaded.documents(job["documents"]), Settings(), prompt)
    assert request == {key: old[key] for key in ("custom_id", "params")}
    assert job["custom_id"] == old["custom_id"]


def test_input_writer_streams_and_preserves_previous_file_on_failure(tmp_path):
    import weakref

    class TrackedDocument(dict):
        pass

    references = []
    def documents():
        for i in range(100):
            assert sum(ref() is not None for ref in references) <= 1
            doc = TrackedDocument(document(i))
            references.append(weakref.ref(doc))
            yield doc

    path = tmp_path / "inputs.jsonl"
    inputs = InputIndex.write(path, documents())
    assert len(inputs.rows) == 100
    assert all(ref() is None for ref in references)
    before = path.read_bytes()
    def interrupted():
        yield document()
        raise RuntimeError("interrupted")
    with pytest.raises(RuntimeError, match="interrupted"):
        InputIndex.write(path, interrupted())
    assert path.read_bytes() == before
    assert not path.with_suffix(".jsonl.tmp").exists()


@pytest.mark.parametrize("submitted", [False, True])
@pytest.mark.parametrize("change", ["hash", "body", "removed"])
def test_changed_plans_are_superseded_and_old_results_discarded(tmp_path, submitted, change):
    from pathlib import Path
    fake = FakeBatches()
    original = document()
    first = run([original], Settings(yes=submitted), storage=tmp_path,
                generator=backend(fake), emit=lambda _: None)
    old_id = next(iter(state(first)["requests"]))
    if submitted:
        fake.ended = True
        fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    changed = {**original, "description": "바뀐 본문"}
    if change == "hash":
        changed["input_sha256"] = "changed"
    current = [] if change == "removed" else [changed]
    result = run(iter(current), Settings(), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == int(submitted)
    assert state(result)["requests"][old_id]["status"] == "superseded"
    assert not result["retry_custom_ids"]
    assert not load_questions(Path(result["directory"]) / "questions.jsonl")
    assert not (Path(result["directory"]) / "results" / (old_id + ".json")).exists()


@pytest.mark.parametrize("provider", ["anthropic_batch", "ollama"])
def test_request_is_checked_again_immediately_before_sending(tmp_path, provider):
    fake = FakeBatches()
    def forbidden_post(*_):
        raise AssertionError("changed request must not be sent")

    class ChangedInput:
        def run(self, context):
            path = context.inputs.path
            doc = json.loads(path.read_text(encoding="utf-8"))
            doc["description"] = "해시 필드가 같아도 본문 변경을 잡는다"
            path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
            (backend(fake) if provider == "anthropic_batch" else Ollama(forbidden_post, get=tags)).run(context)

    result = run([document()], Settings(generator=provider, yes=True), storage=tmp_path,
                 generator=ChangedInput(), emit=lambda _: None)
    assert not fake.created
    assert not state(result)["batches"]
    assert {job["status"] for job in state(result)["requests"].values()} == {"superseded"}


def test_sampled_generation_remains_complete_for_binding(tmp_path):
    from pathlib import Path
    from backend.indexing.doc2query.binding import _read_generation
    fake = FakeBatches()
    docs = [document(i) for i in range(10)]
    settings = Settings(yes=True, sample=2, seed=5)
    first = run(iter(docs), settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    fake.ended = True
    fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    result = run(iter(docs), settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    directory = Path(result["directory"])
    assert len(InputIndex.load(directory / "inputs.jsonl").rows) == 10
    _, binding = _read_generation(directory, require_complete=True)
    assert set(binding.questions) == {doc["service_id"] for doc in stratified_sample(docs, 2, 5)}


def test_version_one_is_rejected_without_consuming_inputs(tmp_path):
    from pathlib import Path
    first = run([document()], Settings(dry_run=True), storage=tmp_path, emit=lambda _: None)
    directory = Path(first["directory"])
    saved = state(first)
    saved["version"] = 1
    path = directory / "state.json"
    path.write_text(json.dumps(saved), encoding="utf-8")
    before = path.read_bytes(), (directory / "inputs.jsonl").read_bytes()
    def forbidden_inputs():
        raise AssertionError("old state must be rejected before rewriting inputs")
        yield
    with pytest.raises(ValueError, match="version must be 2"):
        run(forbidden_inputs(), Settings(), storage=tmp_path, emit=lambda _: None)
    assert before == (path.read_bytes(), (directory / "inputs.jsonl").read_bytes())


def test_batch_resume_only_collects_shuffled_results_and_incremental(tmp_path):
    fake = FakeBatches()
    docs = [document(i) for i in range(5)]
    settings = Settings(yes=True, documents_per_request=2)
    first = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 1
    assert state(first)["batches"][0]["request_count"] == 3
    assert state(first)["batches"][0]["submitted_at"]
    fake.outputs["msgbatch_fake1"] = [fake.success(request) for request in reversed(fake.created[0])]
    fake.ended = True
    settings.yes = False
    resumed = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 1
    assert resumed["pending_batches"] == 0
    from pathlib import Path
    questions = load_questions(Path(resumed["directory"]) / "questions.jsonl")
    assert questions == {doc["service_id"]: QUESTIONS for doc in docs}
    skipped = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert skipped["estimate"]["requests"] == 0
    docs[0] = {**docs[0], "description": "바뀐 설명", "input_sha256": "changed"}
    changed = run(docs, settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert changed["ready_requests"] == 1


def test_interruption_after_submission_recovers_saved_batch(tmp_path):
    fake = FakeBatches()
    fake.interrupt_retrieve = True
    with pytest.raises(KeyboardInterrupt):
        run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    saved = json.loads(next(tmp_path.glob("doc2query/*/state.json")).read_text(encoding="utf-8"))
    assert saved["batches"][0]["id"] == "msgbatch_fake1"
    fake.interrupt_retrieve = False
    fake.ended = True
    fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    result = run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 1
    assert not result["pending_batches"]


@pytest.mark.parametrize("kind,error,reason", [("errored", {"type": "error", "error": {
    "type": "invalid_request_error", "message": "SECRET"}}, "errored:invalid_request_error"),
    ("expired", None, "expired"), ("canceled", None, "canceled")])
def test_failed_results_are_resubmitted_on_next_command(tmp_path, kind, error, reason):
    fake = FakeBatches()
    first = run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    request = fake.created[0][0]
    fake.ended = True
    fake.outputs["msgbatch_fake1"] = [NS(custom_id=request["custom_id"], result=NS(type=kind, error=error))]
    collected = run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert collected["retry_custom_ids"] == [request["custom_id"]]
    assert state(collected)["requests"][request["custom_id"]]["reason"] == reason
    assert "SECRET" not in json.dumps(state(collected))
    assert len(fake.created) == 1
    fake.outputs["msgbatch_fake2"] = [fake.success(request)]
    final = run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 2
    assert not final["retry_custom_ids"]
    assert state(first)["requests"][request["custom_id"]]["status"] == "done"


def test_unknown_submission_blocks_duplicate_and_can_attach_id(tmp_path):
    fake = FakeBatches()
    create = fake.create
    def lost_response(**kwargs):
        create(**kwargs)
        raise ConnectionError("SECRET must never persist")
    fake.create = lost_response
    with pytest.raises(ConnectionError):
        run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    with pytest.raises(ValueError, match="outcome unknown"):
        run([document()], Settings(yes=True), storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 1
    saved_text = next(tmp_path.glob("doc2query/*/state.json")).read_text(encoding="utf-8")
    assert "SECRET" not in saved_text
    fake.create = create
    fake.ended = True
    fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    final = run([document()], Settings(recover_batch_id="msgbatch_fake1"), storage=tmp_path,
                generator=backend(fake), emit=lambda _: None)
    assert not final["pending_batches"]
    assert len(fake.created) == 1


@pytest.mark.parametrize("bad", ["API를 어디서 보나요?", "데 이 터를 알려주세요?", "어느 시스템에서 확인하나요?",
                                "조회서비스를 쓸 수 있나요?", "facility_nm은 무엇인가요?",
                                "어디인가요? 언제인가요?", "연락처가 010-1234-5678인가요?"])
def test_question_rules_reject_forbidden_terms(bad):
    assert valid_questions([bad], document(), 3) == []
    assert valid_questions(QUESTIONS, document(), 3) == QUESTIONS


@pytest.mark.parametrize("name, question, accepted", [
    ("주소", "주소를 알려 주세요?", True),
    ("확진자 수", "확진자 수를 알려 주세요?", True),
    ("2020년", "2020년 인원은 몇 명인가요?", True),
    ("도로명주소", "도로명주소를 알려 주세요?", True),
    ("용량", "용량이 얼마인가요?", True),
    ("size등급", "size등급을 알려 주세요?", True),
    ("BSSH_NM", "BSSH_NM을 알려 주세요?", False),
    ("sigunguCd", "sigunguCd를 알려 주세요?", False),
    ("addr", "addr를 알려 주세요?", False),
    ("", "운영 시각을 알려 주세요.", True),
    ("", "가. 나.", False),
    ("", "운영 시각을 알려 주세요..", False),
    ("", "운영 시각! 알려 주세요.", False),
    ("", "시설 안내 1을 알려 주세요.", False),
])
def test_question_field_shape_and_sentence_contract(name, question, accepted):
    doc = {**document(), "response_fields": [{"name": name}]}
    assert valid_questions([question], doc, 1) == ([question] if accepted else [])


def test_ollama_schema_parsing_concurrency_and_resume(tmp_path):
    calls = []
    def post(url, payload, timeout):
        calls.append((url, payload, timeout))
        documents = json.loads(payload["messages"][1]["content"])["documents"]
        return {"done": True, "done_reason": "stop", "message": {"content": json.dumps(
            {"items": [{"service_id": doc["service_id"], "questions": QUESTIONS} for doc in documents]})}}
    settings = Settings(generator="ollama", model="qwen3:8b", documents_per_request=1, concurrency=2)
    result = run([document(i) for i in range(3)], settings, storage=tmp_path, generator=Ollama(post, get=tags), emit=lambda _: None)
    assert len(calls) == 3
    assert all(url == "http://127.0.0.1:11434/api/chat" for url, _, _ in calls)
    assert all(payload["format"] == OUTPUT_SCHEMA for _, payload, _ in calls)
    assert calls[0][1]["messages"][0]["content"] == PROMPT_PATH.read_text(encoding="utf-8")
    assert "num_gpu" not in calls[0][1]["options"]
    assert all(job["status"] == "done" for job in state(result)["requests"].values())
    run([document(i) for i in range(3)], settings, storage=tmp_path, generator=Ollama(post, get=tags), emit=lambda _: None)
    assert len(calls) == 3


@pytest.mark.parametrize("response", [{"error": "failed"}, {"done": False},
                                      {"done": True, "done_reason": "length"},
                                      {"done": True, "message": {"content": 123}}])
def test_ollama_invalid_response(response):
    def post(_, payload, __):
        assert payload["think"] is False
        assert payload["options"]["num_ctx"] >= payload["options"]["num_predict"]
        return response
    generator = Ollama(post)
    with pytest.raises(ValueError):
        generator.generate(make_request([document()], Settings(), "prompt"), Settings())


def test_cli_unknown_price_fails_before_reading_inputs(monkeypatch, capsys):
    from backend.indexing.doc2query import __main__ as cli
    def forbidden(*_):
        raise AssertionError("settings must fail before reading documents")
    monkeypatch.setattr(cli, "read_inputs", forbidden)
    assert cli.main(["--model", "unknown-model", "--dry-run"]) == 2
    assert "--input-price and --output-price" in capsys.readouterr().out


def test_partial_invalid_questions_retry_only_missing_document(tmp_path):
    calls = []
    def post(_, payload, __):
        docs = json.loads(payload["messages"][1]["content"])["documents"]
        calls.append(docs)
        return {"done": True, "message": {"content": json.dumps({"items": [
            {"service_id": doc["service_id"], "questions":
             QUESTIONS if doc["service_id"].endswith(":1") or len(calls) > 1
             else ["API를 알려주세요?"]} for doc in docs]})}}
    settings = Settings(generator="ollama", model="local")
    first = run([document(1), document(2)], settings, storage=tmp_path, generator=Ollama(post, get=tags), emit=lambda _: None)
    assert first["retry_custom_ids"]
    final = run([document(1), document(2)], settings, storage=tmp_path, generator=Ollama(post, get=tags), emit=lambda _: None)
    assert len(calls[1]) == 1
    assert calls[1][0]["service_id"] == "openapi_new:2"
    assert not final["retry_custom_ids"]


def test_cli_dry_run_and_no_yes_use_fixture_only(monkeypatch, tmp_path, fixture_apidata_dir, capsys):
    from backend.core import config
    monkeypatch.setattr(config, "APIDATA_ROOT", fixture_apidata_dir)
    assert main(["--storage-dir", str(tmp_path), "--sample", "2", "--dry-run"]) == 0
    assert main(["--storage-dir", str(tmp_path), "--sample", "2"]) == 0
    assert "--yes" in capsys.readouterr().out


def test_optional_sdk_is_not_required_for_package_or_server(monkeypatch, app_client):
    original = builtins.__import__
    def no_anthropic(name, *args, **kwargs):
        if name.startswith("anthropic"):
            raise ModuleNotFoundError("anthropic is intentionally absent")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", no_anthropic)
    for name in ("backend.indexing.doc2query", "backend.indexing.doc2query.generators"):
        importlib.reload(sys.modules[name])
    from backend import main as server
    importlib.reload(server)
    assert app_client.get("/health").status_code == 200


@pytest.mark.parametrize("settings", [Settings(generation_id="../outside"), Settings(input_price=-1),
    Settings(input_price=float("nan")), Settings(questions=0), Settings(documents_per_request=0),
    Settings(ollama_url="http://user:secret@localhost:11434"), Settings(max_requests=-1)])
def test_invalid_settings_fail_before_any_submission(tmp_path, settings):
    with pytest.raises(ValueError):
        run([document()], settings, storage=tmp_path)


def test_api_storage_output_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="api_storage"):
        run([document()], Settings(dry_run=True), storage=tmp_path / "api_storage")


@pytest.mark.parametrize("relative,allowed", [
    ("search/index", True), ("search/isolated", True), ("openapi_new", False),
    ("detail_lists", False), ("refinery", False), ("dataportal", False), ("", False),
])
def test_doc2query_allows_only_search_owned_storage(tmp_path, monkeypatch, relative, allowed):
    from backend.core import config
    from backend.indexing.doc2query.runner import output_directory
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path / "api_storage")
    storage = tmp_path / "api_storage" / relative
    if allowed:
        assert output_directory(storage, "generation") == storage / "doc2query/generation"
        with pytest.raises(ValueError, match="invalid output"):
            output_directory(storage, "../../../openapi_new")
    else:
        with pytest.raises(ValueError, match="api_storage"):
            output_directory(storage, "generation")
    assert not (tmp_path / "api_storage").exists()


def test_input_redacts_quoted_credentials_and_private_labels():
    doc = {"api_id": "1", "info": {"목록명": "시설 안내", "설명":
        '설정 {"serviceKey": "short-secret", "password": "private-pass"}; 성명: 홍길동'},
        "api_spec": None}
    rendered = canonical(make_input(doc, "openapi_new"))
    assert all(value not in rendered for value in ("short-secret", "private-pass", "홍길동"))
    assert "시설 안내" in rendered


def test_late_old_batch_cannot_replace_current_input_result(tmp_path):
    fake = FakeBatches()
    ended = set()
    fake.retrieve = lambda batch_id: NS(processing_status="ended" if batch_id in ended else "in_progress")
    settings = Settings(yes=True)
    original = document()
    changed = {**original, "description": "운영 시각 수정", "input_sha256": "changed"}
    run([original], settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    run([changed], settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert len(fake.created) == 2
    fake.outputs["msgbatch_fake2"] = [fake.success(fake.created[1][0])]
    ended.add("msgbatch_fake2")
    run([changed], settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    fake.outputs["msgbatch_fake1"] = [fake.success(fake.created[0][0])]
    ended.add("msgbatch_fake1")
    final = run([changed], settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    from pathlib import Path
    row = json.loads((Path(final["directory"]) / "questions.jsonl").read_text(encoding="utf-8"))
    assert row["input_sha256"] == "changed"
    skipped = run([changed], settings, storage=tmp_path, generator=backend(fake), emit=lambda _: None)
    assert skipped["estimate"]["requests"] == 0
    assert len(fake.created) == 2


def test_atomic_save_retries_a_briefly_locked_target(tmp_path, monkeypatch):
    """Windows에서 막 쓴 큰 상태 파일을 다른 프로세스가 잠깐 잡으면 교체가 PermissionError로 실패한다."""
    from pathlib import Path
    from backend.indexing.doc2query import store

    real_replace = Path.replace
    calls = {"n": 0}

    def flaky(self, target):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError(5, "Access is denied")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    monkeypatch.setattr(store.time, "sleep", lambda seconds: None)
    store.atomic_json(tmp_path / "state.json", {"ok": True})
    assert calls["n"] == 3
    assert (tmp_path / "state.json").read_text(encoding="utf-8") == '{"ok": true}'
