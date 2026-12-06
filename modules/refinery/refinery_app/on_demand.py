"""요청이 실어 온 포털 파일 주소로만 받는, 한도와 실패 만료가 있는 전량 표 캐시."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time
import uuid

from .config import Settings
from .fetch import RobotsUnavailable, fetch_all, make_client
from .process import process_all
from .query import NotFound, list_tables, parse_service_id
from .store import Manifest, atomic_write_bytes

_LOCKS: dict[Path, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()


@contextmanager
def _process_lock(root):
    """한 캐시를 여러 서버 프로세스가 쓰더라도 수신·예산 갱신은 하나씩 한다."""
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a+b") as stream:
        stream.seek(0, 2)
        if not stream.tell():
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            while True:
                try:
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


class OnDemandTables:
    def __init__(self, settings: Settings, *, client_factory=make_client, clock=time.time):
        self.settings, self.client_factory, self.clock = settings, client_factory, clock
        self.root = settings.storage_dir / "on_demand"
        with _LOCKS_GUARD:
            self.lock = _LOCKS.setdefault(self.root.resolve(), threading.RLock())

    def _load(self):
        path = self.root / "state.json"
        state = json.loads(path.read_bytes()) if path.exists() else {}
        state.setdefault("documents", {})
        state.setdefault("failures", {})
        day = datetime.fromtimestamp(self.clock(), timezone.utc).date().isoformat()
        if state.get("day") != day:
            state.update(day=day, requests=0, bytes=0)
        return state

    def _save(self, state):
        atomic_write_bytes(self.root / "state.json", json.dumps(state, ensure_ascii=False).encode("utf-8"))

    def _directory(self, api_id):
        return self.root / "documents" / api_id

    def _remove(self, path):
        resolved, root = path.resolve(), self.root.resolve()
        if (resolved == root or not resolved.is_relative_to(root)
                or path.parent.resolve() not in (root / "documents", root / "staging") or path.is_symlink()):
            raise ValueError("unsafe_cache_path")
        if path.exists():
            shutil.rmtree(path)

    def _size(self, path):
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())

    @contextmanager
    def reading(self):
        # 질의 중 LRU가 그 Parquet을 지우지 않게 한다. 기존 표만 읽을 때는 디렉터리를 만들지 않는다.
        with self.lock:
            if self.root.exists():
                with _process_lock(self.root):
                    yield
            else:
                yield

    def list_tables(self, service_id):
        api_id = parse_service_id(service_id)
        directory = self._directory(api_id)
        if not (directory / "manifest.json").is_file():
            return None
        state = self._load()
        if api_id not in state["documents"]:
            return None
        try:
            found, unavailable = list_tables(Manifest.load(directory), directory, service_id)
        except (OSError, ValueError, KeyError, NotFound):
            return None
        if not found or any(not table.path.is_file() for table in found):
            return None
        state["documents"][api_id]["last_used"] = self.clock()
        self._save(state)
        return found, unavailable

    def _failure(self, state, api_id, source_hash, reason, message, next_step=""):
        result = {"ok": False, "newly_fetched": False, "diagnosis": {"cause": reason, "message": message},
                  "retry_after": self.clock() + self.settings.on_demand_failure_ttl}
        if next_step:
            result["diagnosis"]["next"] = next_step
        state["failures"][api_id] = {"source_hash": source_hash, "expires": result["retry_after"], "result": result}
        self._save(state)
        return result

    def prepare(self, service_id, targets):
        """`targets`는 요청 본문에서 `targets_from_request`가 검사해 좁힌 포털 내려받기 주소다."""
        api_id = parse_service_id(service_id)
        with self.lock, _process_lock(self.root):
            ready = self.list_tables(service_id)
            if ready is not None:
                return {"ok": True, "newly_fetched": False, "cache_hit": True}
            state = self._load()
            now = self.clock()
            state["failures"] = {key: value for key, value in state["failures"].items() if value["expires"] > now}
            # 같은 요청(주소·이름·제공형태)이 같은 이유로 실패한 것만 만료까지 다시 받지 않는다. 요청이 달라지면 다시 시도한다.
            source_hash = hashlib.sha256(json.dumps(
                [[t.key, t.url, t.name, t.delivery, t.agency_url] for t in targets], ensure_ascii=False).encode("utf-8")).hexdigest()
            previous = state["failures"].get(api_id)
            if previous and previous["source_hash"] == source_hash:
                return {**previous["result"], "failure_cached": True}
            if not targets:
                return self._failure(state, api_id, source_hash, "no_download", "요청에 포털 내려받기 주소가 없습니다.")
            if self.settings.on_demand_cache_bytes <= 0:
                return self._failure(state, api_id, source_hash, "cache_full", "요청 시 수신 캐시가 꺼져 있습니다.")
            for stale in list((self.root / "staging").glob("*")):
                self._remove(stale)
            # 공개되지 못하고 중단된 파일도 캐시 한도 밖에 남기지 않는다.
            for stale in list((self.root / "documents").glob("*")):
                if stale.name not in state["documents"] or stale.name == api_id:
                    self._remove(stale)
            state["documents"].pop(api_id, None)
            stage = self.root / "staging" / uuid.uuid4().hex
            stage.mkdir(parents=True)
            reason = message = next_step = ""
            try:
                for target in targets:
                    remaining = self.settings.on_demand_daily_bytes - state["bytes"]
                    if state["requests"] >= self.settings.on_demand_daily_requests:
                        reason, message = "daily_requests", "하루 파일 수신 횟수 상한에 도달했습니다."
                        break
                    cap = min(self.settings.max_bytes, self.settings.on_demand_max_bytes, remaining)
                    if cap <= 0:
                        reason, message = "daily_bytes", "하루 수신 바이트 또는 파일 크기 상한에 도달했습니다."
                        break
                    state["requests"] += 1
                    state["bytes"] += cap  # 중단돼도 사용량을 잃지 않도록 먼저 예약한다.
                    self._save(state)
                    current = replace(self.settings, storage_dir=stage, max_bytes=cap)
                    size = cap
                    try:
                        with self.client_factory(current) as client:
                            [outcome] = fetch_all(current, [target], client=client)
                        # 상한을 감지한 마지막 청크의 버린 부분은 수신 허용량으로 세지 않는다.
                        size = min(outcome.charged_bytes if outcome.charged_bytes is not None else outcome.size or 0, cap)
                    except RobotsUnavailable:
                        size = 0
                        reason, message = "robots_unavailable", "robots.txt를 읽지 못해 받지 않았습니다."
                        break
                    finally:
                        state["bytes"] += size - cap
                        self._save(state)
                    if outcome.action != "fetched":
                        reason, message = outcome.reason or "download_failed", outcome.detail
                        if reason == "agency_download":
                            next_step = (f"제공기관 사이트에서 파일 제공 여부를 확인하고 내려받으세요: {target.agency_url}" if target.agency_url else
                                         "문서 화면에서 제공기관 사이트 주소를 확인하고 내려받으세요.")
                        if reason == "too_large" and remaining < min(self.settings.max_bytes, self.settings.on_demand_max_bytes):
                            reason = "daily_bytes"
                        break
                    [processed] = process_all(current, [target])
                    if processed.action != "processed":
                        reason, message = "read_failed", processed.detail
                        break
                    if self.settings.request_delay:
                        time.sleep(self.settings.request_delay)
                if reason:
                    return self._failure(state, api_id, source_hash, reason, message, next_step)
                manifest = Manifest.load(stage)
                for entry in manifest.files.values():
                    entry["origin"] = "on_demand"
                manifest.save()
                size = self._size(stage)
                if size > self.settings.on_demand_cache_bytes:
                    return self._failure(state, api_id, source_hash, "cache_full", "이 문서의 원본·표가 캐시 전체 크기 상한을 넘습니다.")
                while sum(item["bytes"] for item in state["documents"].values()) + size > self.settings.on_demand_cache_bytes:
                    oldest = min(state["documents"], key=lambda key: state["documents"][key]["last_used"])
                    self._remove(self._directory(oldest))
                    del state["documents"][oldest]
                    self._save(state)
                directory = self._directory(api_id)
                directory.parent.mkdir(parents=True, exist_ok=True)
                stage.replace(directory)
                state["documents"][api_id] = {"last_used": self.clock(), "bytes": size}
                state["failures"].pop(api_id, None)
                self._save(state)
                return {"ok": True, "newly_fetched": True, "cache_hit": False}
            except (OSError, ValueError, RuntimeError) as exc:
                return self._failure(state, api_id, source_hash, "read_failed", f"파일을 준비하지 못했습니다: {type(exc).__name__}")
            finally:
                self._remove(stage)
