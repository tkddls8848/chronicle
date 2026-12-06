"""계획·증분·재개의 소유자. 서버나 색인은 수정하지 않는다."""
import json
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from ...core import config
from .generators import get_generator
from .inputs import canonical, sha256, stratified_sample
from .requests import estimate_cost, make_job, make_request, parse_output
from .store import InputIndex, atomic_json, consolidate, writer_lock

PROMPT_PATH = Path(__file__).with_name("doc2query_prompt.txt")


@dataclass
class Settings:
    generator: str = "anthropic_batch"
    model: str | None = None
    questions: int = 3
    documents_per_request: int | None = None
    sample: int | None = None
    seed: int = 0
    max_requests: int | None = None
    dry_run: bool = False
    yes: bool = False
    concurrency: int = 1
    ollama_url: str = "http://127.0.0.1:11434"
    timeout: float = 300
    input_price: float | None = None
    output_price: float | None = None
    max_usd: float | None = None
    ollama_num_ctx_max: int = 16384
    progress_every: int = 10
    generation_id: str | None = None
    recover_batch_id: str | None = None

    def __post_init__(self):
        if self.model is None:
            self.model = "claude-haiku-5-5" if self.generator == "anthropic_batch" else "qwen3:8b"
        if self.documents_per_request is None:
            self.documents_per_request = 20 if self.generator == "anthropic_batch" else 4
        prices = (0, 0) if self.generator == "ollama" else next(
            (prices for name, prices in (("sonnet", (1, 5)), ("haiku", (0.05, 0.25)),
                                        ("opus", (2.5, 12.5))) if name in self.model.casefold()), (None, None))
        if self.input_price is None:
            self.input_price = prices[0]
        if self.output_price is None:
            self.output_price = prices[1]

    def validate(self):
        if self.generator not in ("anthropic_batch", "ollama"):
            raise ValueError("unknown generator")
        if not 1 <= self.questions <= 20 or not 1 <= self.documents_per_request <= 100:
            raise ValueError("questions: 1..20; documents-per-request: 1..100")
        # 큰 요청은 JSON 출력과 thinking을 합한 토큰 예산도 제한한다.
        if 1024 + self.questions * self.documents_per_request * 128 > 64_000:
            raise ValueError("request output budget exceeds 64000 tokens")
        if self.sample is not None and self.sample < 1 or self.max_requests is not None and self.max_requests < 0:
            raise ValueError("sample must be positive; max-requests must be nonnegative")
        if self.concurrency < 1 or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError("concurrency and timeout must be positive")
        if any(price is None or not math.isfinite(price) or price < 0
               for price in (self.input_price, self.output_price)):
            raise ValueError("unknown model requires --input-price and --output-price; prices must be finite and nonnegative")
        if self.max_usd is not None and (not math.isfinite(self.max_usd) or self.max_usd < 0):
            raise ValueError("max-usd must be finite and nonnegative")
        if self.ollama_num_ctx_max < 1 or self.progress_every < 1:
            raise ValueError("ollama-num-ctx-max and progress-every must be positive")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,150}", self.model):
            raise ValueError("invalid model name")
        if self.generation_id and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", self.generation_id):
            raise ValueError("invalid generation id")
        url = urlsplit(self.ollama_url)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.query or url.fragment:
            raise ValueError("ollama-url must be an HTTP origin without credentials/query")
        if self.recover_batch_id and not re.fullmatch(r"msgbatch_[A-Za-z0-9_-]+", self.recover_batch_id):
            raise ValueError("invalid recovery batch id")


def now():
    return datetime.now(timezone.utc).isoformat()


def output_directory(storage, generation_id):
    storage = Path(storage).resolve()
    # api_storage 안에서는 Search 소유 폴더만 쓴다. resolve로 원문을 향한 링크도 거절한다.
    data_root = config.DATA_ROOT.resolve()
    owned = data_root / "search"

    def protected(path):
        return (path.is_relative_to(data_root) or "api_storage" in {part.casefold() for part in path.parts}) and not path.is_relative_to(owned)

    if protected(storage):
        raise ValueError("doc2query output inside api_storage must use api_storage/search")
    target = (storage / "doc2query" / generation_id).resolve()
    if storage not in target.parents or protected(target):
        raise ValueError("invalid output directory")
    return target


class Context:
    def __init__(self, directory, state, settings, emit, inputs, prompt):
        self.directory, self.state, self.settings, self.emit = directory, state, settings, emit
        self.jobs = state["requests"]
        self.inputs, self.prompt = inputs, prompt
        self.completed_ids = set()

    now = staticmethod(now)

    def save(self):
        self.state["retry_custom_ids"] = [key for key, job in self.jobs.items() if job["status"] == "retry"]
        atomic_json(self.directory / "state.json", self.state)

    def retry(self, job, reason):
        if job["status"] != "superseded":
            job.update(status="retry", reason=reason)

    def execution(self, job):
        if job["status"] in ("submitted", "submitting"):
            for batch in self.state["batches"]:
                if batch["status"] in ("submitted", "submitting") and job["custom_id"] in batch["custom_ids"]:
                    return batch
        return {"generator": self.settings.generator, "model": self.settings.model}

    def request(self, job, execution=None):
        if job["status"] == "superseded":
            return None
        documents = self.inputs.documents(job["documents"])
        execution = execution or self.execution(job)
        settings = replace(self.settings, generator=execution["generator"], model=execution["model"])
        request = make_request(documents, settings, self.prompt) if documents is not None else None
        if request is None or request["custom_id"] != job["custom_id"]:
            job.update(status="superseded", reason="input_changed")
            return None
        return request

    def requests(self, jobs):
        for job in jobs:
            request = self.request(job)
            if request is not None:
                yield request

    def estimate(self, jobs):
        return estimate_cost(self.requests(jobs), self.settings.input_price, self.settings.output_price,
                             self.observations())

    def observations(self):
        totals = Counter()
        for batch in self.state["batches"]:
            if batch.get("model") == self.settings.model:
                totals.update(batch.get("measurement", {}))
        return totals

    def committed_usd(self):
        total = 0
        for batch in self.state["batches"]:
            if batch["status"] == "rejected":
                continue
            if batch["status"] == "collected" and batch.get("usage"):
                usage = batch["usage"]
                total += (sum(usage.get(key, 0) for key in ("input_tokens", "cache_read_input_tokens",
                          "cache_creation_input_tokens")) * batch["input_price"]
                          + usage.get("output_tokens", 0) * batch["output_price"]) / 1e6
            else:
                total += batch.get("estimated_usd", 0)
        return total

    def local_resume(self):
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        command = (f"& {quote(sys.executable)} -m backend.indexing.doc2query --generator ollama --model qwen3:8b"
                   f" --generation-id {quote(self.directory.name)} --storage-dir {quote(self.directory.parent.parent)}"
                   f" --questions {self.settings.questions} --seed {self.settings.seed}")
        if self.settings.sample is not None:
            command += f" --sample {self.settings.sample}"
        self.emit(command)

    def report_estimate(self, jobs):
        self.emit(json.dumps(self.estimate(jobs), ensure_ascii=False))

    def accept(self, job, text, execution=None):
        execution = execution or self.execution(job)
        if job["status"] == "superseded" or self.request(job, execution) is None:
            return
        documents = self.inputs.documents(job["documents"])
        try:
            output = parse_output(text, documents, self.settings.questions)
        except (ValueError, TypeError):
            self.retry(job, "invalid_json")
            return
        stamp = now()
        records = [{"service_id": doc["service_id"], "input_sha256": doc["input_sha256"],
                    "questions": output[doc["service_id"]], "generator": execution["generator"],
                    "model": execution["model"], "prompt_sha256": self.state["identity"]["prompt_sha256"],
                    "created_at": stamp}
                   for doc in documents if doc["service_id"] in output]
        # 부분 성공 문서는 저장하고 빠진 문서만 다음 실행에서 다시 만든다.
        result_path = self.directory / "results" / (job["custom_id"] + ".json")
        if result_path.exists():
            previous = {row["service_id"]: row for row in json.loads(result_path.read_text(encoding="utf-8"))}
            previous.update({row["service_id"]: row for row in records})
            records = list(previous.values())
        atomic_json(result_path, records)
        self.completed_ids.update(row["service_id"] for row in records)
        if len(records) == len(job["documents"]):
            job.update(status="done")
            job.pop("reason", None)
        else:
            self.retry(job, "invalid_questions")


def run(inputs, settings, storage=None, generator=None, emit=print):
    settings.validate()
    prompt = PROMPT_PATH.read_text(encoding="utf-8")
    identity = {"prompt_sha256": sha256(prompt), "questions": settings.questions, "input_version": 3}
    generation_id = settings.generation_id or sha256(canonical(identity))[:20]
    directory = output_directory(storage if storage is not None else config.STORAGE_DIR, generation_id)
    with writer_lock(directory):
        state_path = directory / "state.json"
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {
            "version": 2, "identity": identity, "created_at": now(), "requests": {}, "batches": []}
        if state["version"] != 2:
            raise ValueError("state version must be 2; convert the generation before resuming")
        if state["identity"] != identity:
            raise ValueError("generation id already belongs to different settings/prompt")
        inputs = InputIndex.write(directory / "inputs.jsonl", inputs)
        selected = stratified_sample(inputs.rows, settings.sample, settings.seed)
        # 본문은 전량 보존하고 완료 판정에 필요한 작은 표본 계획만 남긴다.
        state["selection"] = {"sample": settings.sample, "seed": settings.seed}
        state["execution"] = {"generator": settings.generator, "model": settings.model,
                              "documents_per_request": settings.documents_per_request,
                              "ollama_url": settings.ollama_url}
        input_hashes = inputs.hashes()
        context = Context(directory, state, settings, emit, inputs, prompt)
        if settings.recover_batch_id and not settings.dry_run:
            uncertain = [batch for batch in state["batches"] if batch["status"] == "submitting"]
            if len(uncertain) != 1:
                raise ValueError("recovery needs exactly one uncertain submission")
            batch = uncertain[0]
            batch.update(id=settings.recover_batch_id, status="submitted")
            for key in batch["custom_ids"]:
                context.jobs[key]["status"] = "submitted"
            context.save()
        # 결과 저장 후 state 갱신 전에 중단돼도 결과에서 재개한다.
        completed = consolidate(directory, input_hashes)
        context.completed_ids.update(completed)
        active = {}
        for job in context.jobs.values():
            if job["status"] in ("submitted", "submitting"):
                if context.request(job) is not None:
                    for reference in job["documents"]:
                        active[tuple(reference)] = True
            elif job["status"] in ("ready", "retry"):
                # 미제출 계획은 현재 입력으로 다시 묶어 옛 입력을 재제출하지 않는다.
                job["status"] = "superseded"
        pending = [doc for doc in selected
                   if completed.get(doc["service_id"], {}).get("input_sha256") != doc["input_sha256"]
                   and (doc["service_id"], doc["input_sha256"]) not in active]
        new_jobs = []
        for start in range(0, len(pending), settings.documents_per_request):
            references = [[doc["service_id"], doc["input_sha256"]]
                          for doc in pending[start:start + settings.documents_per_request]]
            new_jobs.append(make_job(inputs.documents(references), settings, prompt))
        for job in new_jobs:
            context.jobs[job["custom_id"]] = job
        context.eligible = {job["custom_id"] for job in new_jobs}
        # dry-run은 SDK를 만들거나 회수하지 않는다. 입력·계획은 검토할 수 있다.
        context.save()
        limited = new_jobs if settings.max_requests is None else new_jobs[:settings.max_requests]
        estimate = context.estimate(limited)
        emit(f"생성 {generation_id}: 문서 {len(selected)}, 완료 재사용 {sum(completed.get(d['service_id'], {}).get('input_sha256') == d['input_sha256'] for d in selected)}, 대기 요청 {len(new_jobs)}")
        emit(json.dumps(estimate, ensure_ascii=False))
        if not settings.dry_run:
            try:
                # 미확정 제출은 원래 공급자에서 확인하기 전까지 다시 보내지 않는다.
                if any(batch["status"] == "submitting" for batch in state["batches"]):
                    raise ValueError("submission outcome unknown; use --recover-batch-id after checking provider console")
                for batch in state["batches"]:
                    if batch["status"] == "submitted":
                        owner = (generator if generator is not None and batch["generator"] == settings.generator
                                 else get_generator(batch["generator"]))
                        owner.collect(context, batch)
                estimate = context.estimate(limited)
                (generator or get_generator(settings.generator)).run(context)
            finally:
                # 호출 오류의 원문은 저장/출력하지 않는다. 결과가 있으면 질문 파일에 반영한다.
                records = consolidate(directory, input_hashes)
                state["documents_by_generator"] = dict(Counter(row["generator"] for row in records.values()))
                context.save()
        return {"directory": str(directory), "estimate": estimate,
                "pending_batches": sum(batch["status"] in ("submitting", "submitted") for batch in state["batches"]),
                "retry_custom_ids": state.get("retry_custom_ids", []),
                "ready_requests": sum(job["status"] == "ready" for job in context.jobs.values())}
