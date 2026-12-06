"""Embeddable search API; only API routes are exported, not the standalone UI page or static mount."""
import threading

from fastapi import FastAPI
from fastapi.routing import APIRoute


def _warm_catalog():
    from . import main
    try:
        main.catalog_listing.prepare()
    except Exception:
        pass
    try:
        main.detail_provider.prepare()
    except Exception:
        pass
    try:
        # BM25 토큰화·임베딩 모델·항목 색인은 첫 검색 때 읽는다. 요청이 그 비용(5동시 30초 이상,
        # MCP 제한 30초)을 치르지 않게 기동 때 검색을 한 번 한다. 질의 내용은 결과에 쓰지 않는다.
        main.search(main.SearchRequest(query="공공데이터 안내", include_detail_items=True))
    except Exception:
        pass
    finally:
        main.warm_done.set()


def create_component():
    from . import main
    from .main import app
    # 저장본이 유효하면 서명만 확인한다. 저장본이 없으면 첫 원문 스캔을 기동 때 시작한다.
    # 그동안 health.warming이 참이다. 평가·부하는 warming이 끝난 뒤에 시작한다.
    main.warm_started.set()
    main.warm_done.clear()
    threading.Thread(target=_warm_catalog, name="catalog-warm", daemon=True).start()
    component = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    component.router.routes.extend(route for route in app.routes
                                   if isinstance(route, APIRoute) and route.path != '/')
    return component
