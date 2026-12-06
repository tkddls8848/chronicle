"""모델 제공자 교체 경계. SDK·HTTP는 실제 생성/회수 때만 연다."""
import json
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Protocol
from urllib.request import Request, urlopen

from .inputs import canonical
from .requests import estimate_cost, split_batches


def field(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def error_type(value):
    value = field(value, "error", value)
    kind = field(value, "type", "unknown_error")
    return kind if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,80}", kind) else "unknown_error"


class Generator(Protocol):
    def run(self, context) -> None:
        """context의 준비 요청을 실행하고 결과·재개 상태를 저장한다."""
        ...


class AnthropicBatch:
    def __init__(self, client=None):
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic
            # 키는 SDK 기본 해석에 맡긴다. 설정/상태/로그에 복사하지 않는다.
            # create 응답 유실 때 SDK가 다시 제출하지 않게 자동 재시도를 끈다.
            self._client = anthropic.Anthropic(max_retries=0)
        return self._client

    def collect(self, context, batch):
        endpoint = self.client.messages.batches
        remote = endpoint.retrieve(batch["id"])
        if field(remote, "processing_status") != "ended":
            return
        expected = set(batch["custom_ids"])
        seen = set()
        usage, measurement = Counter(), Counter()
        for row in endpoint.results(batch["id"]):
            custom_id = field(row, "custom_id")
            if custom_id not in expected or custom_id in seen:
                raise ValueError("unexpected or duplicate custom_id")
            seen.add(custom_id)
            job = context.jobs[custom_id]
            result = field(row, "result")
            kind = field(result, "type")
            if kind == "succeeded":
                message = field(result, "message")
                observed = field(message, "usage")
                tokens = {key: field(observed, key, 0) or 0 for key in (
                    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")}
                has_usage = observed is not None and all(isinstance(value, int) and value >= 0 for value in tokens.values())
                if has_usage:
                    usage.update(tokens)
                request = context.request(job, batch)
                if has_usage and request is not None and field(message, "stop_reason") == "end_turn":
                    measurement.update(requests=1, request_bytes=len(canonical(request).encode("utf-8")),
                                       input_tokens=sum(value for key, value in tokens.items() if key != "output_tokens"),
                                       output_tokens=tokens["output_tokens"])
                if job["status"] == "superseded" or request is None:
                    continue
                if field(message, "stop_reason") != "end_turn":
                    context.retry(job, "incomplete_message")
                    continue
                text = next((field(block, "text") for block in field(message, "content", [])
                             if field(block, "type") == "text"), "")
                context.accept(job, text, batch)
            else:
                reason = "errored:" + error_type(field(result, "error")) if kind == "errored" else kind
                context.retry(job, reason if kind in ("errored", "expired", "canceled") else "unknown_result")
        # 스트림이 정상 종료해도 누락을 성공으로 보지 않는다.
        for custom_id in expected - seen:
            context.retry(context.jobs[custom_id], "missing_result")
        batch["status"] = "collected"
        batch["usage"], batch["measurement"] = dict(usage), dict(measurement)
        context.save()

    def run(self, context):
        # 이번 회수에서 실패한 요청은 다음 실행의 재제출 목록에 남긴다.
        jobs = [context.jobs[key] for key in sorted(context.eligible)
                if context.jobs[key]["status"] in ("ready", "retry")]
        if context.settings.max_requests is not None:
            jobs = jobs[:context.settings.max_requests]
        if not jobs:
            return
        context.report_estimate(jobs)
        if not context.settings.yes:
            context.emit("--yes가 없어 제출하지 않았습니다. 저장된 배치의 결과 회수는 가능합니다.")
            return
        stopped = False
        for group in split_batches(context.requests(jobs)):
            estimate = 0
            allowed = []
            committed = context.committed_usd()
            for request in group:
                cost_estimate = estimate_cost([request], context.settings.input_price, context.settings.output_price,
                                              context.observations())
                cost = (cost_estimate["input_tokens_estimate"] * context.settings.input_price
                        + cost_estimate["output_tokens_budget"] * context.settings.output_price) / 1e6
                if context.settings.max_usd is not None and committed + estimate + cost > context.settings.max_usd:
                    stopped = True
                    break
                allowed.append(request)
                estimate += cost
            group = allowed
            if not group:
                context.emit("--max-usd 상한에 도달해 제출을 멈췄습니다. 로컬로 이어 하기:")
                context.local_resume()
                return
            plans = [context.jobs[request["custom_id"]] for request in group]
            batch = {"id": None, "submitted_at": context.now(), "request_count": len(group),
                     "custom_ids": [request["custom_id"] for request in group], "status": "submitting",
                     "generator": context.settings.generator, "model": context.settings.model,
                     "input_price": context.settings.input_price, "output_price": context.settings.output_price,
                     "estimated_usd": estimate}
            context.state["batches"].append(batch)
            for job in plans:
                job["status"] = "submitting"
            context.save()  # 제출 직전 중단도 중복 제출로 이어지지 않게 한다.
            try:
                remote = self.client.messages.batches.create(requests=group)
            except Exception as exc:
                # 확정 응답 오류만 재제출 가능하다. 연결/시간 초과는 결과 불명으로 보존한다.
                # 5xx는 서버가 배치를 만든 뒤 실패했을 수 있어 4xx만 미제출로 확정한다.
                status = field(exc, "status_code")
                if (not any(cls.__name__ == "APIStatusError" for cls in type(exc).__mro__)
                        or not isinstance(status, int) or not 400 <= status < 500):
                    raise
                batch.update(status="rejected", error_type=type(exc).__name__,
                             http_status=field(exc, "status_code"))
                for job in plans:
                    job["status"] = "ready"
                context.save()
                context.emit(f"배치 제출 거절: {batch['error_type']} HTTP {batch['http_status']}. 로컬로 이어 하기:")
                context.local_resume()
                return
            batch.update(id=field(remote, "id"), status="submitted")
            for job in plans:
                job["status"] = "submitted"
            context.save()
            context.emit(f"배치 {batch['id']} 제출: {len(group)}개 요청")
            self.collect(context, batch)
            if stopped:
                context.emit("--max-usd 상한에 도달해 제출을 멈췄습니다. 로컬로 이어 하기:")
                context.local_resume()
                return


class ContextTooLarge(ValueError):
    pass


class Ollama:
    def __init__(self, post=None, get=None):
        self.post = post or self._post
        self.get = get or self._get

    @staticmethod
    def _get(url, timeout):
        with urlopen(url, timeout=timeout) as response:
            body = response.read(4 * 1024 * 1024 + 1)
            if len(body) > 4 * 1024 * 1024:
                raise ValueError("ollama tags response too large")
            return json.loads(body)

    def available(self, context):
        try:
            response = self.get(context.settings.ollama_url.rstrip("/") + "/api/tags",
                                min(context.settings.timeout, 5))
            models = {row.get("name") for row in response["models"]}
        except Exception:
            context.emit("Ollama 서버를 확인할 수 없습니다. ollama serve 실행 후 다시 시도하세요.")
            return False
        model = context.settings.model
        if model not in models and (":" in model or model + ":latest" not in models):
            context.emit(f"Ollama 모델이 없습니다. ollama pull {model} 실행 후 다시 시도하세요.")
            return False
        return True

    @staticmethod
    def _post(url, payload, timeout):
        request = Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                          headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=timeout) as response:
            # 로컬에서도 예기치 않은 거대 응답을 상태로 들이지 않는다.
            body = response.read(4 * 1024 * 1024 + 1)
            if len(body) > 4 * 1024 * 1024:
                raise ValueError("ollama response too large")
            return json.loads(body)

    def generate(self, request, settings):
        params = request["params"]
        required = (len(canonical(request).encode("utf-8")) + 1) // 2 + params["max_tokens"]
        num_ctx = 1 << (required - 1).bit_length()
        if num_ctx > settings.ollama_num_ctx_max:
            raise ContextTooLarge()
        payload = {"model": settings.model, "stream": False,
                   "think": False,
                   "messages": [{"role": "system", "content": params["system"][0]["text"]},
                                *params["messages"]],
                   "format": params["output_config"]["format"]["schema"],
                   "options": {"temperature": 0, "num_predict": params["max_tokens"], "num_ctx": num_ctx}}
        response = self.post(settings.ollama_url.rstrip("/") + "/api/chat", payload, settings.timeout)
        if not isinstance(response, dict) or response.get("error") or response.get("done") is not True:
            raise ValueError("incomplete ollama response")
        if response.get("done_reason") == "length":
            raise ValueError("truncated ollama response")
        message = response.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if not isinstance(text, str):
            raise ValueError("missing ollama content")
        return text

    def run(self, context):
        jobs = [context.jobs[key] for key in sorted(context.eligible)
                if context.jobs[key]["status"] in ("ready", "retry")]
        if context.settings.max_requests is not None:
            jobs = jobs[:context.settings.max_requests]
        # 변경된 입력은 서버 확인조차 하기 전에 제외한다.
        jobs = [job for job in jobs if context.request(job) is not None]
        if not jobs or not self.available(context):
            return
        started = time.monotonic()
        finished = 0
        warned = False
        def generate(request):
            begin = time.monotonic()
            try:
                text, error = self.generate(request, context.settings), None
            except Exception as exc:
                text, error = None, exc
            return text, error, time.monotonic() - begin
        elapsed_requests = 0
        with ThreadPoolExecutor(max_workers=context.settings.concurrency) as executor:
            # 실행 중인 요청만 본문을 가지도록 큐도 동시 실행 수로 제한한다.
            for start in range(0, len(jobs), context.settings.concurrency):
                futures = {}
                for job in jobs[start:start + context.settings.concurrency]:
                    request = context.request(job)
                    if request is not None:
                        futures[executor.submit(generate, request)] = job
                for future in as_completed(futures):
                    job = futures[future]
                    text, error, duration = future.result()
                    elapsed_requests += duration
                    if isinstance(error, ContextTooLarge):
                        context.retry(job, "context_too_large")
                        if not warned:
                            context.emit("컨텍스트 상한 초과: --documents-per-request를 줄여 다시 실행하세요.")
                            warned = True
                    elif error is not None:
                        context.retry(job, "ollama_failed")
                    else:
                        context.accept(job, text)
                    finished += 1
                    if finished % context.settings.progress_every == 0 or finished == len(jobs):
                        remaining = (time.monotonic() - started) / finished * (len(jobs) - finished)
                        context.emit(f"완료 문서 {len(context.completed_ids)}, 요청 {finished}/{len(jobs)}, 평균 요청 {elapsed_requests / finished:.1f}초, 남은 예상 {remaining:.0f}초")
                    # 저장은 호출 스레드 한 곳에서만 한다. 끝난 요청은 재기동 때 건너뛴다.
                    context.save()


def get_generator(name):
    return {"anthropic_batch": AnthropicBatch, "ollama": Ollama}[name]()
