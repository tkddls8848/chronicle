"""두 생성기가 공유하는 요청·비용 추정·질문 형식 검사."""
import json
import re
import unicodedata

from .inputs import canonical, safe_text, sha256


OUTPUT_SCHEMA = {
    "type": "object", "properties": {
        "items": {"type": "array", "items": {
            "type": "object", "properties": {
                "service_id": {"type": "string"},
                "questions": {"type": "array", "items": {"type": "string"}},
            }, "required": ["service_id", "questions"], "additionalProperties": False,
        }},
    }, "required": ["items"], "additionalProperties": False,
}


def make_request(documents, settings, prompt):
    content = canonical({"question_count": settings.questions, "documents": documents})
    request = {
        "model": settings.model,
        # Haiku의 thinking도 출력 한도를 사용한다. 질문 수에 비례한 여유분이다.
        "max_tokens": 1024 + len(documents) * settings.questions * 128,
        "system": [{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": content}],
        "output_config": {"effort": "low", "format": {
            "type": "json_schema", "schema": OUTPUT_SCHEMA}},
    }
    custom_id = "d2q-" + sha256(canonical(request))[:48]
    return {"custom_id": custom_id, "params": request}


def make_job(documents, settings, prompt):
    request = make_request(documents, settings, prompt)
    return {"custom_id": request["custom_id"], "status": "ready",
            "documents": [[doc["service_id"], doc["input_sha256"]] for doc in documents]}


def split_batches(requests, max_requests=1_000, max_bytes=64_000_000):
    """JSON 겉틀·쉼표도 센다. 테스트에서는 더 작은 상한으로 분할한다."""
    if not 1 <= max_requests <= 100_000 or not 32 <= max_bytes <= 256_000_000:
        raise ValueError("invalid batch limits")
    batch, size = [], len(b'{"requests":[]}')
    for request in requests:
        # SDK의 보통 JSON(공백 포함)보다 보수적으로 ASCII 이스케이프로 센다.
        length = len(json.dumps(request, ensure_ascii=True).encode("utf-8"))
        if length + len(b'{"requests":[]}') > max_bytes:
            raise ValueError("one request exceeds batch byte limit")
        if batch and (len(batch) == max_requests or size + length + 2 > max_bytes):
            yield batch
            batch, size = [], len(b'{"requests":[]}')
        batch.append(request)
        size += length + 2
    if batch:
        yield batch


def estimate_cost(requests, input_price=0.05, output_price=0.25, measurement=None):
    # 사전 추정만 한다. 한국어까지 보수적으로 UTF-8 바이트당 1토큰으로 잡고,
    # 출력은 thinking 포함 max_tokens 한도 전부를 쓴다. 캐시 할인은 가정하지 않는다.
    count = input_tokens = output_tokens = 0
    for request in requests:
        count += 1
        size = len(canonical(request).encode("utf-8"))
        if measurement and measurement.get("requests") and measurement.get("request_bytes"):
            input_tokens += size * measurement["input_tokens"] / measurement["request_bytes"] * 1.2
            output_tokens += measurement["output_tokens"] / measurement["requests"] * 1.2
        else:
            input_tokens += size
            output_tokens += request["params"]["max_tokens"]
    return {"requests": count, "input_tokens_estimate": input_tokens,
            "output_tokens_budget": output_tokens,
            "input_usd_per_mtok": input_price, "output_usd_per_mtok": output_price,
            "estimated_usd": round((input_tokens * input_price + output_tokens * output_price) / 1e6, 6),
            "method": "measured_mean_x1.2" if measurement and measurement.get("requests") else
                      "utf8_bytes_upper_estimate; max_tokens_output_budget; no_cache_discount"}


def _normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


def valid_questions(questions, document, count):
    """구문·금지 낱말만 기계 검사한다. 답변 가능성/지역의 의미 검증은 프롬프트와 평가의 몫이다."""
    if not isinstance(questions, list):
        return []
    forbidden = ["데이터", "api", "조회서비스", "시스템", "데이터셋", "[가림]"]
    # 문서명과 원시 식별자를 그대로 복사한 질문도 걸러낸다.
    title = document.get("title", "")
    if title:
        forbidden.append(title)
    raw_names = [row["name"] for row in document.get("response_fields", [])
                 if row.get("name") and not re.search(r"[가-힣ㄱ-ㆎᄀ-ᇿꥠ-꥿ힰ-퟿]", row["name"])
                 and re.search(r"[a-z]", _normalized(row["name"]))]
    out = []
    for raw in questions:
        if not isinstance(raw, str):
            continue
        question = raw.strip()
        normalized = _normalized(question)
        compact = re.sub(r"\s+", "", normalized)
        if not (4 <= len(question) <= 240) or not re.search(r"[가-힣]", question):
            continue
        sentence = question[:-1] if question.endswith(("?", "？", ".")) else question
        if "\n" in question or re.search(r"[!?。！？]|\.(?:\s|$)", sentence):
            continue
        if safe_text(question, 1000) != question:
            continue
        if any(re.sub(r"\s+", "", _normalized(word)) in compact for word in forbidden):
            continue
        if any(re.search(r"(?<![\w가-힣])" + re.escape(_normalized(name)) + r"(?=$|[^\w가-힣]|은|는|이|가|을|를|의|에)",
                         normalized) for name in raw_names):
            continue
        if question not in out:
            out.append(question)
    return out[:count]


def parse_output(text, documents, count):
    parsed = json.loads(text)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
        raise ValueError("output must be an object with an items array")
    # 다른 custom_id의 문서를 끼워 보내도 현재 요청 문서만 받는다.
    requested = {doc["service_id"]: doc for doc in documents}
    seen = set()
    out = {}
    for item in parsed["items"]:
        if not isinstance(item, dict):
            continue
        service_id = item.get("service_id")
        if not isinstance(service_id, str) or service_id not in requested or service_id in seen:
            continue
        seen.add(service_id)
        questions = valid_questions(item.get("questions"), requested[service_id], count)
        if len(questions) == count:
            out[service_id] = questions
    return out
