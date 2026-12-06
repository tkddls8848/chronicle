"""
FAISS 인덱스 빌드 로직. build_index.py 와 동일한 기능을 서비스 내부에서 제공한다.
"""
import hashlib
import json
import random
import threading
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from ..core import config, faiss_io
from ..core.metadata_store import MetadataStore, write_metadata
from ..catalog.coverage_map import region_scope, write_map
from ..catalog.document_coverage import coverage_parts, fields_text
from ..catalog.freshness import document_checksum
from ..catalog.file_profiles import file_profiles
from ..catalog.semantics import document_facets, facet_text
from ..catalog.source_inventory import build_flat_file_index, source_of
from ..embedding_runtime import OnnxTextEmbedder, resolve_device
from .doc2query.binding import load_binding
from .build_cache import BuildCache, QUESTION_COUNTS, input_row, rules_fingerprint

# 이전 빌드의 벡터를 텍스트 해시로 재사용할 때, 해시가 없던 옛 색인을 받아들이기 전에 다시 임베딩해
# 대조하는 표본 수와 허용 오차. 표본 하나라도 어긋나면 옛 벡터를 쓰지 않고 전부 다시 만든다.
ADOPT_SAMPLE = 48
ADOPT_MIN_COSINE = 0.999


# ── 데이터 경로 탐색 ─────────────────────────────────────────────────────────

def get_apidata_files() -> list[Path]:
    """문서 유형 폴더의 문서 파일. 상세 조회와 같은 인벤토리를 쓴다."""
    files = build_flat_file_index()
    if not files:
        raise FileNotFoundError(f"문서 폴더에 JSON이 없습니다: {config.APIDATA_ROOT}")
    return sorted(files.values())


# ── 텍스트 추출 헬퍼 ─────────────────────────────────────────────────────────

def _safe_get(d, key, default=""):
    if not isinstance(d, dict):
        return default
    v = d.get(key, default)
    return default if (v is None or v == "-") else v


def _operations(doc):
    """crawler가 소유한 공통 명세(api_spec)의 연산 목록. 출처와 관계없이 같은 모양이다.

    명세가 없는 문서는 api_spec이 null이라 연산이 없다. 그래도 개요 청크로 색인된다.
    """
    spec = doc.get("api_spec")
    operations = spec.get("operations") if isinstance(spec, dict) else None
    return [op for op in operations or [] if isinstance(op, dict)]


def _extract_field_descriptions(doc):
    out = []
    for op in _operations(doc):
        for row in op.get("response_fields") or []:
            desc = row.get("description", "") if isinstance(row, dict) else ""
            if desc and desc != "-":
                out.append(desc)
    return out


def _group_text_items(items, max_chars=None):
    """긴 엔드포인트·필드 목록을 임베딩 가능한 크기의 묶음으로 나눈다."""
    limit = max_chars or config.VECTOR_CHUNK_MAX_CHARS
    groups, current, current_len = [], [], 0
    for raw_item in items:
        item = str(raw_item or "").strip()
        if not item:
            continue
        pieces = [item[i : i + limit] for i in range(0, len(item), limit)]
        for piece in pieces:
            projected = current_len + len(piece) + (1 if current else 0)
            if current and projected > limit:
                groups.append(current)
                current, current_len = [], 0
            current.append(piece)
            current_len += len(piece) + (1 if current_len else 0)
    if current:
        groups.append(current)
    return groups


def _profile_search_items(doc, source, existing=()):
    """관측한 컬럼 이름과 상수 값만 더한다. 표본을 모집단 값으로 넓히지 않는다."""
    items, seen = [], set(existing)
    for profile in file_profiles(doc, source):
        if profile["status"] != "ok":
            continue
        for column in profile["columns"]:
            name = column["name"]
            if any(name in text for text in existing):
                seen.add(name)
            values = []
            if name in profile["constant_columns"]:
                values = [item["value"] for item in column["top_values"]]
                if not values:
                    sample = profile["sample_rows"]
                    if name in sample["columns"]:
                        index = sample["columns"].index(name)
                        values = [row[index] for row in sample["rows"] if row[index]]
            parts = [part for part in dict.fromkeys([name, *values]) if part and part not in seen]
            seen.update(parts)
            if parts:
                items.append(" : ".join(parts))
    return items


def _build_search_chunks(doc, source=None):
    """서비스 문서를 개요·엔드포인트·응답필드 검색 청크로 구성한다.

    모든 청크에 제목·기관·분류·키워드를 반복해 긴 설명 때문에 API 인터페이스
    정보가 모델 입력 뒤쪽에서 잘리는 문제를 피한다.
    """
    info = doc.get("info") or {}
    title       = _safe_get(info, "목록명")
    provider    = _safe_get(info, "제공기관")
    category    = _safe_get(info, "분류체계")
    keywords    = _safe_get(info, "키워드")
    description = _safe_get(info, "설명")

    identity = []
    if title:    identity.append(f"[제목] {title}")
    if provider: identity.append(f"[기관] {provider}")
    if category: identity.append(f"[분류] {category}")
    if keywords: identity.append(f"[키워드] {keywords}")

    endpoint_lines = []
    for op in _operations(doc):
        # 경로가 없는 연산(파일 내려받기)은 호출 주소가 그 자리를 대신한다.
        line = f"- {op.get('method','')} {op.get('path') or op.get('url') or ''}"
        if op.get("summary"):
            line += f" : {op['summary']}"
        endpoint_lines.append(line)
    field_descs = _extract_field_descriptions(doc)
    profile_groups = _group_text_items(_profile_search_items(
        doc, source or doc.get("api_type", ""), field_descs
    ))

    description_groups = _group_text_items([description]) if description else [[]]
    endpoint_groups = _group_text_items(endpoint_lines)
    field_groups = _group_text_items(field_descs)

    # 조회 조건(지역 코드 체계·기간 단위)은 따로 한 청크로 둔다. 다른 청크의 텍스트를 바꾸지 않아야
    # 이전 빌드의 벡터를 그대로 재사용할 수 있다. 잘리지 않도록 첫 개요 청크 바로 뒤에 둔다.
    conditions = facet_text(document_facets(_operations(doc)))
    chunks = []
    for index in range(
        max(len(description_groups), len(endpoint_groups), len(field_groups))
    ):
        if index < len(description_groups):
            overview = [*identity]
            if description_groups[index]:
                overview.extend(["[설명]", *description_groups[index]])
            if overview:
                chunks.append(("overview", "\n".join(overview)))
            if index == 0 and conditions:
                chunks.append(("conditions", "\n".join([*identity, conditions])))
            if index == 0:
                for group in profile_groups:
                    chunks.append(("file_profiles", "\n".join([*identity, "[파일 프로파일: 관측 컬럼·상수 값]", *group])))
        if index < len(endpoint_groups):
            chunks.append(
                ("endpoints", "\n".join([*identity, "[엔드포인트]", *endpoint_groups[index]]))
            )
        if index < len(field_groups):
            chunks.append(
                ("response_fields", "\n".join([*identity, "[응답필드]", *field_groups[index]]))
            )
    return chunks[: config.VECTOR_MAX_CHUNKS_PER_DOCUMENT]


def _extract_metadata(doc, source_path, questions=None):
    info = doc.get("info") or {}
    description = _safe_get(info, "설명")
    facets = document_facets(_operations(doc))
    coverage, parts = coverage_parts(doc, source_of(source_path))
    return {
        "api_id":         doc.get("api_id", ""),
        "source":         source_of(source_path),
        "title":          _safe_get(info, "목록명"),
        "provider":       _safe_get(info, "제공기관"),
        "category":       _safe_get(info, "분류체계"),
        "keywords":       _safe_get(info, "키워드"),
        "description":    description,
        "fields":         fields_text(doc),
        "questions":      (questions if questions is not None else load_binding()).text(doc, source_of(source_path)),
        "coverage":       coverage,
        "region_scope":   region_scope(parts),
        "url":            doc.get("crawled_url", ""),
        "endpoint_count": len(_operations(doc)),
        "source_path":    str(source_path),
        "source_checksum": document_checksum(doc),
        # 검색 거르기·결과 표시에 쓰는 문서 요약(semantics.py가 판단).
        "callable":       facets["callable"],
        "region_codes":   facets["region_codes"],
        "periods":        facets["periods"],
        "sweepable":      facets["sweepable"],
        "conditions":     facet_text(facets),
        "file_profile_text": "\n".join(_profile_search_items(doc, source_of(source_path))),
    }


def text_hash(text):
    """청크 텍스트와 임베딩 조건의 해시. 모델·리비전·최대 길이가 바뀌면 다른 값이 된다."""
    salt = f"{config.HF_MODEL_ID}@{config.HF_MODEL_REVISION}:{config.MODEL_MAX_SEQ_LENGTH}"
    return hashlib.sha256(f"{salt}\n{text}".encode("utf-8")).hexdigest()


def _chunk_keys(vector_metadata):
    """(api_id, chunk_type, 같은 유형 안의 순번). 청크를 끼워 넣어도 기존 청크의 열쇠는 그대로다."""
    seen = Counter()
    keys = []
    for row in vector_metadata:
        base = (str(row.get("api_id", "")), str(row.get("chunk_type", "")))
        keys.append((*base, seen[base]))
        seen[base] += 1
    return keys


def previous_vectors(texts, vector_metadata, embedder):
    """이전 빌드에서 그대로 쓸 수 있는 벡터: {text_hash: vector}.

    이전 메타데이터에 ``text_hash``가 있으면 그 해시로 고른다. 해시가 없던 옛 색인은 같은 문서·같은
    청크 유형·같은 순번의 청크가 지금 텍스트와 같다고 가정하되, 표본을 다시 임베딩해 맞는지 확인하고
    하나라도 어긋나면 옛 벡터를 버린다. 어떤 실패도 전체 재임베딩으로 떨어질 뿐 빌드를 막지 않는다.
    """
    index_path, meta_path = config.FAISS_INDEX_PATH, config.STORAGE_META_PATH
    if not index_path.exists() or not meta_path.exists():
        return {}
    try:
        store = MetadataStore(meta_path)
        try:
            old_rows = list(store.chunks())
        finally:
            store.close()
        old_index = faiss_io.read_index(index_path)
        if old_index.ntotal != len(old_rows) or not old_rows:
            return {}
        old_vectors = old_index.reconstruct_n(0, old_index.ntotal)
    except Exception:
        return {}

    cache = {}
    legacy = {}
    for row, key, vector in zip(old_rows, _chunk_keys(old_rows), old_vectors):
        if row.get("text_hash"):
            cache[row["text_hash"]] = vector
        else:
            legacy[key] = vector
    if legacy:
        adopted = {}
        for text, key in zip(texts, _chunk_keys(vector_metadata)):
            if key in legacy:
                adopted[text_hash(text)] = (text, legacy[key])
        sample = random.Random(0).sample(list(adopted.values()), min(ADOPT_SAMPLE, len(adopted)))
        if sample:
            import numpy as np

            fresh = embedder.encode([text for text, _ in sample])
            cosine = [float(np.dot(a, b)) for a, (_, b) in zip(fresh, sample)]
            if min(cosine) >= ADOPT_MIN_COSINE:
                cache.update({h: vector for h, (_, vector) in adopted.items()})
    return cache


# ── 빌드 상태 ────────────────────────────────────────────────────────────────

class BuildStatus:
    def __init__(self):
        self._lock = threading.Lock()
        self.state    = "idle"   # idle / running / done / error
        self.step     = 0        # 1~4
        self.step_name = ""
        self.progress = 0
        self.total    = 0
        self.message  = ""
        self.data_path = ""
        self.device   = ""      # cpu / cuda
        self.questions = {}
        self.started_at: float | None  = None
        self.finished_at: float | None = None

    def try_start(self) -> bool:
        """idle일 때만 running으로 잡고 True를 준다.

        검사와 예약이 한 잠금 안에서 끝나야 한다. 호출부가 state를 읽고 나서
        스레드를 띄우면 running을 세우는 것은 그 스레드 안이므로, 그 사이에
        들어온 요청도 idle을 본다. 빌드 두 개가 같은 인덱스 파일을 덮어쓴다.
        """
        with self._lock:
            if self.state == "running":
                return False
            self.state = "running"
            return True

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)

    def to_dict(self) -> dict:
        with self._lock:
            elapsed = None
            if self.started_at:
                end = self.finished_at or time.time()
                elapsed = round(end - self.started_at, 1)
            return {
                "state":     self.state,
                "step":      self.step,
                "step_name": self.step_name,
                "progress":  self.progress,
                "total":     self.total,
                "message":   self.message,
                "data_path": self.data_path,
                "device":    self.device,
                "elapsed_s": elapsed,
                "questions": dict(self.questions),
            }


build_status = BuildStatus()


# ── 빌드 실행 ────────────────────────────────────────────────────────────────

def run_build(on_complete=None, device="cpu", *, incremental=True):
    """백그라운드 스레드에서 실행. 완료 후 on_complete() 호출.

    device: 'cpu' 또는 'gpu'/'cuda'. 임베딩 단계를 지정한 디바이스에서 수행한다.
    incremental: 원문·규칙이 같은 문서의 파생 결과를 재사용한다.
    """
    s = build_status
    s.update(state="running", started_at=time.time(), finished_at=None,
             step=0, progress=0, total=0, device="", questions={}, message="시작 중...")
    document_cache = None
    try:
        # 무거운 의존성은 빌드 시작 시점에만 import (미설치 시 build 오류로 보고)
        import faiss

        resolved_device = resolve_device(device)
        s.update(device=resolved_device)

        # 1단계: 파일 탐색
        s.update(step=1, step_name="파일 탐색")
        s.update(data_path=str(config.APIDATA_ROOT), message=f"탐색 중: {config.APIDATA_ROOT}")
        json_files = get_apidata_files()
        s.update(total=len(json_files), message=f"{len(json_files)}개 파일 발견")

        # 2단계: JSON 파싱
        s.update(step=2, step_name="JSON 파싱", progress=0)
        texts, vector_metadata, service_metadata, skipped = [], [], [], 0
        questions = load_binding()
        fingerprint = rules_fingerprint(questions)
        document_cache = BuildCache(fingerprint, incremental)
        build_inputs, reused_documents, calculated_documents = [], 0, 0
        for i, fp in enumerate(json_files):
            try:
                raw = fp.read_bytes()
                raw_checksum = hashlib.sha256(raw).hexdigest()
                cached = document_cache.get(fp, raw_checksum)
                if cached is None:
                    doc = json.loads(raw.decode("utf-8"))
                    if document_cache.store is not None:
                        cached = document_cache.get(fp, raw_checksum, document_checksum(doc))
                if cached is not None:
                    metadata, chunks, counts = cached
                    for key, count in zip(QUESTION_COUNTS, counts):
                        setattr(questions, key, getattr(questions, key) + count)
                    reused_documents += 1
                else:
                    calculated_documents += 1
                    chunks = _build_search_chunks(doc, source_of(fp))
                    before = [getattr(questions, key) for key in QUESTION_COUNTS]
                    metadata = _extract_metadata(doc, fp, questions) if chunks else None
                    counts = [getattr(questions, key) - value for key, value in zip(QUESTION_COUNTS, before)]
                if not chunks:
                    skipped += 1
                else:
                    build_inputs.append(input_row(fp, raw_checksum, metadata, chunks, counts))
                    service_metadata.append(metadata)
                    for chunk_index, (chunk_type, text) in enumerate(chunks):
                        texts.append(text)
                        vector_metadata.append(
                            {
                                "api_id": str(metadata["api_id"]),
                                "chunk_type": chunk_type,
                                "chunk_index": chunk_index,
                            }
                        )
            except Exception:
                skipped += 1
            s.update(progress=i + 1,
                     message=f"파싱 중 {i+1}/{len(json_files)} (스킵 {skipped})")

        document_cache.close()

        question_report = questions.report()
        print("[build] questions: " + json.dumps(question_report, ensure_ascii=False))
        s.update(questions=question_report)
        s.update(
            message=(
                f"파싱 완료: 서비스 {len(service_metadata)}건 / "
                f"벡터 청크 {len(texts)}건 / 스킵 {skipped}건"
            )
        )

        # 3단계: 임베딩. 같은 모델·같은 텍스트의 벡터는 이전 빌드에서 그대로 쓴다.
        s.update(step=3, step_name=f"임베딩 생성 ({resolved_device})",
                 progress=0, total=len(texts))
        model_path = config.ensure_local_model()
        embedder = OnnxTextEmbedder(
            model_path,
            device=resolved_device,
            max_seq_length=config.MODEL_MAX_SEQ_LENGTH,
        )

        import numpy as np
        hashes = [text_hash(text) for text in texts]
        for row, digest in zip(vector_metadata, hashes):
            row["text_hash"] = digest
        cache = previous_vectors(texts, vector_metadata, embedder)
        missing = list(dict.fromkeys(digest for digest in hashes if digest not in cache))
        text_of = dict(zip(hashes, texts))
        batch_size = config.EMBEDDING_BATCH_SIZE
        reused = len(texts) - sum(1 for digest in hashes if digest not in cache)
        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            for digest, vector in zip(batch, embedder.encode([text_of[d] for d in batch])):
                cache[digest] = vector
            done = min(start + batch_size, len(missing))
            s.update(progress=reused + done,
                     message=f"임베딩 {done}/{len(missing)} (재사용 {reused}) ({resolved_device})")
        embeddings = (
            np.vstack([cache[digest] for digest in hashes]).astype("float32")
            if hashes else np.zeros((0, 0), dtype="float32")
        )
        s.update(message=f"임베딩 완료: 새로 {len(missing)} / 재사용 {reused}")

        # 4단계: 인덱스 저장
        s.update(step=4, step_name="인덱스 저장", progress=0, total=1)
        dim = embeddings.shape[1]
        index = faiss.IndexFlatIP(dim)
        index.add(embeddings)

        out_dir = config.STORAGE_DIR
        out_dir.mkdir(parents=True, exist_ok=True)
        # 기존 manifest가 남은 채 산출물을 덮어쓰면 부분 빌드도 성공한 빌드처럼
        # 보인다. 첫 산출물을 쓰기 전에 이전 완료 기록을 무효화한다.
        config.BUILD_MANIFEST_PATH.unlink(missing_ok=True)
        # 한글 경로에 직접 쓰면 faiss가 EILSEQ로 실패하므로 헬퍼로 저장한다.
        faiss_io.write_index(index, out_dir / "faiss.index")
        write_metadata(config.STORAGE_META_PATH, service_metadata, vector_metadata, build_inputs=build_inputs,
                       derived=lambda conn: write_map(conn, service_metadata))
        from ..catalog.field_providers import save_field_providers
        save_field_providers()

        if on_complete:
            on_complete()

        built_at = datetime.now().astimezone().isoformat()
        manifest_tmp_path = config.BUILD_MANIFEST_PATH.with_suffix(".json.tmp")
        manifest_tmp_path.write_text(
            json.dumps({"built_at": built_at, "questions": question_report,
                        "rules_fingerprint": fingerprint,
                        "documents": {"reused": reused_documents, "calculated": calculated_documents}}, ensure_ascii=False),
            encoding="utf-8",
        )
        manifest_tmp_path.replace(config.BUILD_MANIFEST_PATH)

        s.update(
            state="done", step=4, progress=1,
            finished_at=time.time(),
            message=(
                f"완료: 서비스 {len(service_metadata)}건 / "
                f"벡터 청크 {index.ntotal}건 (새로 임베딩 {len(missing)}건, 스킵 {skipped}개)"
            ),
        )

    except Exception as exc:
        s.update(state="error", finished_at=time.time(), message=str(exc))
    finally:
        if document_cache is not None:
            document_cache.close()
