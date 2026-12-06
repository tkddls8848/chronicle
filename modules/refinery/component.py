"""로컬 표 질의 API. 사용자 PC의 파일 서버(`dataportal_search.server.files`, :8011)가 `/data/files` 아래에 허용 목록으로 올린다.

질의는 읽기 전용이고 prepare만 요청이 실어 온 포털 파일 주소를 한도 안에서 받아 캐시한다. 매니페스트는
수정 시각이 바뀌었을 때만 다시 읽으므로 refinery가 새 표를 만들면 재시작 없이 보인다.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import JSONResponse

from .refinery_app.config import Settings, get_settings
from .refinery_app.local_csv import LocalCsvTables
from .refinery_app.on_demand import OnDemandTables
from .refinery_app.query import NotFound, QueryError, QueryTimeout, list_tables, parse_query, parse_service_id, run_query
from .refinery_app.store import ManifestCache
from .refinery_app.targets import TargetError, targets_from_request


def create_component(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    cache = ManifestCache(settings.storage_dir)
    local_csv = LocalCsvTables(settings)
    demand = OnDemandTables(settings)
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    def tables_of(service_id: str):
        try:
            local = local_csv.list_tables(service_id)
            if local is not None:
                return local
            try:
                found, unavailable = list_tables(cache.get(), settings.storage_dir, service_id)
            except NotFound:
                found, unavailable = [], []
            if found:
                return found, unavailable
            cached = demand.list_tables(service_id)
            if cached is not None:
                return cached
            if unavailable:
                return found, unavailable
            raise NotFound(f"{service_id.strip()}의 로컬 표가 없습니다.")
        except QueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except NotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/health")
    def health() -> dict[str, Any]:
        files = list(cache.get().files.values())
        return {
            "ok": True,
            "tables": sum(len(entry.get("tables") or []) for entry in files if entry.get("process_status") == "ok"),
            "fetch": dict(Counter(entry.get("fetch_status") for entry in files)),
            "process": dict(Counter(entry.get("process_status") for entry in files if entry.get("fetch_status") == "ok")),
        }

    @app.get("/services/{service_id}/tables")
    def tables(service_id: str) -> dict[str, Any]:
        with demand.reading():
            found, unavailable = tables_of(service_id)
        return {"service_id": service_id.strip(), "tables": [table.describe() for table in found], "unavailable": unavailable}

    @app.post("/services/{service_id}/prepare")
    def prepare(service_id: str, payload: dict[str, Any] | None = Body(default=None)) -> dict[str, Any]:
        try:
            # 주소는 요청이 실어 온다. 포털 파일 내려받기 주소가 아니면 받을지 따지기 전에 400이다.
            targets = targets_from_request(parse_service_id(service_id), payload)
        except TargetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except QueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        try:
            with demand.reading():
                local = local_csv.list_tables(service_id)
                if local is not None:
                    found, unavailable = local
                    return {"service_id": service_id.strip(), "ok": bool(found), "newly_fetched": False,
                            "tables": [t.describe() for t in found], "unavailable": unavailable,
                            **({"diagnosis": {"cause": "read_failed", "message": "문서번호 CSV를 읽지 못했습니다."}} if not found else {})}
                try:
                    found, unavailable = list_tables(cache.get(), settings.storage_dir, service_id)
                except NotFound:
                    found, unavailable = [], []
                if found:
                    return {"service_id": service_id.strip(), "ok": True, "newly_fetched": False,
                            "tables": [t.describe() for t in found], "unavailable": unavailable}
            result = demand.prepare(service_id, targets)
            if not result["ok"]:
                return {"service_id": service_id.strip(), **result, "tables": []}
            with demand.reading():
                found, unavailable = tables_of(service_id)
                return {"service_id": service_id.strip(), **result,
                        "tables": [t.describe() for t in found], "unavailable": unavailable}
        except QueryError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/services/{service_id}/tables/{table}/query")
    def query(service_id: str, table: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        with demand.reading():
            found, _ = tables_of(service_id)
            ref = next((item for item in found if item.table == table), None)
            if ref is None:
                raise HTTPException(status_code=404, detail=f"{service_id.strip()}에 표 {table}이(가) 없습니다.")
            try:
                return run_query(ref, parse_query(payload, ref))
            except QueryError as exc:
                return JSONResponse(status_code=400, content={"detail": str(exc), "diagnosis": {
                    "cause": "request", "message": str(exc),
                    "columns": [f"{name}({kind})" for name, kind in ref.columns],
                    **({"statement_type": exc.statement_type} if exc.statement_type else {}),
                }})
            except QueryTimeout as exc:
                return JSONResponse(status_code=504, content={"detail": str(exc), "diagnosis": {
                    "cause": "timeout", "message": str(exc),
                    "columns": [f"{name}({kind})" for name, kind in ref.columns],
                }})

    return app
