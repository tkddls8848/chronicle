"""생성 세대를 한 번 고정하고 현재 입력과 맞는 질문만 BM25에 연결한다."""
import json
import re
import tempfile
from pathlib import Path
from collections.abc import Mapping
from collections import Counter
from dataclasses import dataclass, field

from ...core import config
from ...core.metadata_store import ReadDatabase, writer, encode
from ...core.service_id import to_canonical
from .inputs import make_input, stratified_sample
from .store import InputIndex
from .binding_state import read_state


class BoundRecords(Mapping):
    """원문 fallback에서도 생성 질문 본문 전체를 보관하지 않는다."""
    def __init__(self, database, questions=False):
        self.database, self.questions = database, questions

    def __len__(self):
        return self.database.scalar("SELECT count(*) FROM records")

    def __iter__(self):
        return (row[0] for row in self.database.rows("SELECT service_id FROM records ORDER BY rowid"))

    def __getitem__(self, key):
        row = next(self.database.rows("SELECT payload FROM records WHERE service_id=?", (key,)), None)
        if row is None:
            raise KeyError(key)
        value = json.loads(row[0])
        return list(value["questions"]) if self.questions else value


def _bound_records(path):
    temporary = tempfile.TemporaryDirectory(prefix="nara-questions-")
    database = ReadDatabase(Path(temporary.name) / "questions.sqlite3")
    database.temporary = temporary
    conn = writer(database.path)
    try:
        with conn:
            conn.execute("CREATE TABLE records (service_id TEXT PRIMARY KEY,payload TEXT)")
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    if line.strip():
                        row = json.loads(line)
                        list(row["questions"])
                        conn.execute("INSERT INTO records VALUES (?,?) ON CONFLICT(service_id) DO UPDATE SET payload=excluded.payload",
                                     (row["service_id"], encode(row)))
    finally:
        conn.close()
    return BoundRecords(database), BoundRecords(database, questions=True)


@dataclass
class QuestionBinding:
    generation_id: str | None = None
    records: dict = field(default_factory=dict)
    questions: dict = field(default_factory=dict)
    identity: dict = field(default_factory=dict)
    applied_documents: int = 0
    stale_documents: int = 0
    rejected_documents: int = 0

    def text(self, doc, source):
        service_id = to_canonical(str(doc.get("api_id", "")), source)
        record = self.records.get(service_id)
        if record is None:
            return ""
        if record.get("input_sha256") != make_input(doc, source)["input_sha256"]:
            self.stale_documents += 1
            return ""
        values = self.questions.get(service_id, [])
        if (record.get("prompt_sha256") != self.identity["prompt_sha256"]
                or any(not isinstance(record.get(key), str) or not record[key].strip() for key in ("generator", "model"))
                or not isinstance(record.get("questions"), list)
                or not values or any(not isinstance(value, str) or not value.strip() for value in values)):
            self.rejected_documents += 1
            return ""
        self.applied_documents += 1
        return " ".join(values)

    def report(self):
        return dict(generation_id=self.generation_id, applied_documents=self.applied_documents,
                    stale_documents=self.stale_documents, rejected_documents=self.rejected_documents,
                    identity=self.identity,
                    documents_by_generator=dict(Counter(row.get("generator") for row in self.records.values()
                        if isinstance(row.get("generator"), str) and row["generator"].strip())))


def _read_generation(directory, *, require_complete):
    try:
        with (directory / "state.json").open(encoding="utf-8") as stream:
            state = read_state(stream, require_complete=require_complete)
        identity = state["identity"]
        if not isinstance(identity.get("prompt_sha256"), str) or not identity["prompt_sha256"]:
            return None
        path = directory / "questions.jsonl"
        stamp = path.stat().st_mtime_ns
        records, questions = _bound_records(path)
        if path.stat().st_mtime_ns != stamp:
            return None  # 생성기의 원자 교체와 겹친 읽기는 다음 색인까지 미룬다.
        if require_complete:
            selection = state["selection"]
            inputs = stratified_sample(InputIndex.load(directory / "inputs.jsonl").rows,
                                       selection["sample"], selection["seed"])
            if (not inputs or not state["has_requests"] or not state["requests_complete"]
                    or not state["batches_complete"]
                    or any(records.get(row["service_id"], {}).get("input_sha256") != row["input_sha256"]
                           for row in inputs)):
                return None
        return stamp, QuestionBinding(directory.name, records, questions, identity)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def load_binding():
    """명시한 id, 없으면 질문 파일 수정 시각이 가장 최근인 완료 세대(동률은 id 순)."""
    root = config.STORAGE_DIR / "doc2query"
    selected = config.DOC2QUERY_GENERATION
    if selected:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", selected):
            raise ValueError("invalid NARA_SEARCH_DOC2QUERY_GENERATION")
        result = _read_generation(root / selected, require_complete=False)
        return result[1] if result else QuestionBinding()
    candidates = []
    for path in root.glob("*/questions.jsonl"):
        try:
            candidates.append((path.stat().st_mtime_ns, path.parent.name, path.parent))
        except OSError:
            continue
    # 오래된 세대의 전체 질문을 메모리에 함께 올리지 않는다.
    for _, _, directory in sorted(candidates, reverse=True):
        result = _read_generation(directory, require_complete=True)
        if result:
            return result[1]
    return QuestionBinding()
