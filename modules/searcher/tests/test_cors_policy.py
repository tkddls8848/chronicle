"""standalone searcher는 다른 origin에 API를 열지 않는다.

화면과 API가 같은 origin이므로 CORS가 필요 없다. 열어 두면 아무 웹페이지나
loopback의 `/build`로 색인 재생성을 시작할 수 있다.
"""

EVIL_ORIGIN = "https://evil.example"


def test_cross_origin_preflight_is_not_allowed(app_client):
    response = app_client.options(
        "/build",
        headers={
            "Origin": EVIL_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert "access-control-allow-origin" not in response.headers
    assert response.status_code != 200


def test_cross_origin_get_carries_no_allow_origin(app_client):
    response = app_client.get("/health", headers={"Origin": EVIL_ORIGIN})

    assert "access-control-allow-origin" not in response.headers


def test_component_carries_no_middleware(app_client, monkeypatch):
    from backend import component as component_module

    # 미들웨어 구조만 확인한다. 비동기 warming이 격리 설정 복원 뒤 실행되지 않게 한다.
    monkeypatch.setattr(component_module, "_warm_catalog", lambda: None)
    component = component_module.create_component()

    assert component.user_middleware == []
