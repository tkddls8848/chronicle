"""재개 상태와 질문 파일. 원자 교체와 단일 작성자 잠금으로 저장한다."""
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path


def _replace(temporary, path, attempts=12):
    """Windows에서 백신·색인기가 막 쓴 큰 파일을 잠깐 붙잡으면 교체가 PermissionError로 실패한다. 잠깐 기다려 다시 한다."""
    for attempt in range(attempts):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(min(0.25 * 2 ** attempt, 5.0))


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    _replace(temporary, path)


class InputIndex:
    """본문 대신 식별자·해시·표본 층·바이트 위치만 메모리에 둔다."""
    def __init__(self, path, rows):
        self.path = Path(path)
        self.rows = rows
        self.by_id = {row["service_id"]: row for row in rows}

    @staticmethod
    def entry(document, offset):
        return {"service_id": document["service_id"], "input_sha256": document["input_sha256"],
                "stratum": document["service_id"].split(":", 1)[0], "offset": offset}

    @classmethod
    def write(cls, path, documents):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        rows = []
        try:
            with temporary.open("wb") as stream:
                for document in documents:
                    rows.append(cls.entry(document, stream.tell()))
                    stream.write((json.dumps(document, ensure_ascii=False) + "\n").encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            _replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return cls(path, rows)

    @classmethod
    def load(cls, path):
        rows = []
        with Path(path).open("rb") as stream:
            while True:
                offset = stream.tell()
                line = stream.readline()
                if not line:
                    break
                if line.strip():
                    rows.append(cls.entry(json.loads(line), offset))
        return cls(path, rows)

    def documents(self, references):
        documents = []
        with self.path.open("rb") as stream:
            for service_id, input_hash in references:
                row = self.by_id.get(service_id)
                if row is None or row["input_sha256"] != input_hash:
                    return None
                stream.seek(row["offset"])
                document = json.loads(stream.readline())
                if document["service_id"] != service_id or document["input_sha256"] != input_hash:
                    return None
                documents.append(document)
        return documents

    def hashes(self):
        return {key: row["input_sha256"] for key, row in self.by_id.items()}


def load_questions(path) -> dict[str, list[str]]:
    """questions.jsonl의 마지막 문서 기록을 읽는다. 없는 파일은 빈 매핑이다."""
    path = Path(path)
    if not path.exists():
        return {}
    out = {}
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                row = json.loads(line)
                out[row["service_id"]] = list(row["questions"])
    return out


def consolidate(directory, input_hashes):
    rows = {}
    for path in sorted((directory / "results").glob("*.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            # 오래 걸린 옛 입력의 배치가 나중에 끝나도 현재 입력을 덮지 않는다.
            if input_hashes.get(row["service_id"]) != row["input_sha256"]:
                continue
            old = rows.get(row["service_id"])
            if old is None or old["created_at"] <= row["created_at"]:
                rows[row["service_id"]] = row
    path = directory / "questions.jsonl"
    temporary = path.with_suffix(".jsonl.tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as stream:
        for key in sorted(rows):
            stream.write(json.dumps(rows[key], ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    _replace(temporary, path)
    return rows


@contextmanager
def writer_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "writer.lock"
    with path.open("a+b") as stream:
        stream.seek(0)
        stream.write(b"0")
        stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
