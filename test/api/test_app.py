import asyncio
import base64
import io
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image
from starlette.websockets import WebSocketDisconnect

import picframe.api.app as app_module
from picframe.api.app import _send_websocket_text, create_app, media_event_to_response_dto
from picframe.core.events.dto import Command
from picframe.core.exceptions import NetworkError
from picframe.core.models.network import NetworkStatus, WifiNetwork
from picframe.core.services.basic_auth import AUTH_COOKIE_NAME, BasicAuthStore
from picframe.core.services.media_ingest import MediaIngestService
from picframe.core.services.resource_paths import ResourcePaths
from picframe.core.utils.video_frame_extractor import (
    VideoFrameExtractor,
    VideoTransitionFrameMetadata,
)


@pytest.fixture
def client() -> "ASGITestClient":
    app = create_app(cors_allowed_origins=["*"])
    return ASGITestClient(app)


@pytest.fixture(autouse=True)
def isolate_default_resource_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "default-home"
    home.mkdir()
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())


class ASGITestClient:
    """Small sync wrapper around httpx ASGITransport for local API tests.

    Starlette's TestClient currently hangs in this environment when running on
    Python 3.14, while httpx's ASGITransport exercises the same ASGI app without
    the thread-portal deadlock.
    """

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    def request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        async def _request() -> httpx.Response:
            transport = httpx.ASGITransport(app=self._app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as async_client:
                return await async_client.request(method, url, **kwargs)

        return asyncio.run(_request())

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def options(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("OPTIONS", url, **kwargs)


class FakeSystemManager:
    def __init__(self, status: str = "active", restart_result: bool = True) -> None:
        self.status = status
        self.restart_result = restart_result
        self.restart_calls = 0

    def reboot(self) -> None:
        pass

    def shutdown(self) -> None:
        pass

    def picframe_service_status(self) -> str:
        return self.status

    def restart_picframe_service(self) -> bool:
        self.restart_calls += 1
        return self.restart_result


def basic_auth(username: str = "admin", password: str = "secret") -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def media_config_repo(media_root: Path) -> MagicMock:
    values: dict[str, Any] = {
        "model.pic_dir": str(media_root),
        "model.image_extensions": [".jpg", ".jpeg", ".png", ".gif", ".heic", ".heif"],
        "model.video_extensions": [".mp4", ".mov", ".mkv", ".avi", ".webm", ".flv", ".hevc"],
        "viewer.display_w": 0,
        "viewer.display_h": 0,
        "viewer.video_fit_display": False,
        "viewer.background": None,
        "viewer.blur_edges": False,
        "viewer.blur_amount": 12,
        "viewer.blur_zoom": 1.0,
        "viewer.edge_alpha": 0.5,
        "viewer.mat_images": 0.01,
        "viewer.mat_type": None,
        "viewer.outer_mat_color": None,
        "viewer.inner_mat_color": None,
        "viewer.outer_mat_border": 75,
        "viewer.inner_mat_border": 40,
        "viewer.outer_mat_use_texture": True,
        "viewer.inner_mat_use_texture": False,
        "viewer.mat_resource_folder": "${PICFRAME_DATA}/mat",
    }
    repo = MagicMock()
    repo.get_app_config.side_effect = lambda key, default=None: values.get(key, default)
    repo.get_app_config_bool.side_effect = lambda key, default=False: bool(values.get(key, default))
    repo.get_all_directories.return_value = []
    return repo


class FakeImageProcessingService:
    def __init__(self, cache_dir: Path) -> None:
        self._cache_dir = cache_dir


def test_health_check(client: ASGITestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert set(body) == {"status", "version", "commit"}


def test_health_stays_public_when_whole_site_is_protected(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path, auth_scope="site")

    assert library.client.get("/api/library/items").status_code == 401
    assert library.client.get("/health").status_code == 200


def test_update_status_without_remote_check(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)

    response = library.client.get("/api/system/update?check_remote=false")

    assert response.status_code == 200
    body = response.json()
    assert body["branch"] == "frame/stable"
    assert body["latest_commit"] is None
    assert body["job"]["state"] is None
    # A development checkout is not a regular install, so it cannot update itself.
    assert body["supported"] is False
    assert body["unsupported_reason"]


def test_update_start_refuses_on_unsupported_install(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)

    response = library.client.post("/api/system/update")

    assert response.status_code == 503


def test_update_source_change_is_checked_and_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import picframe.self_update as self_update_module

    looked_up: list[tuple[str, str]] = []

    def fake_resolve(runner: Any, repo_url: str, branch: str) -> str:
        looked_up.append((repo_url, branch))
        return "abcdef1230000000000000000000000000000000"

    monkeypatch.setattr(self_update_module, "resolve_branch", fake_resolve)
    library = _LibraryFixture(tmp_path)
    upstream = "https://github.com/helgeerbe/picframe.git"

    response = library.client.put(
        "/api/system/update/source", json={"repo_url": upstream, "branch": "main"}
    )

    assert response.status_code == 200
    body = response.json()
    assert body["repo_url"] == upstream
    assert body["branch"] == "main"
    assert body["default_branch"] == "frame/stable"
    assert body["latest_commit"] == "abcdef1230000000000000000000000000000000"
    assert (upstream, "main") in looked_up
    library.config.set_app_config.assert_any_call("update.repo_url", upstream)
    library.config.set_app_config.assert_any_call("update.branch", "main")


def test_update_source_rejects_bad_or_missing_sources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import picframe.self_update as self_update_module
    from picframe.self_update import UpdateError

    def missing_branch(runner: Any, repo_url: str, branch: str) -> str:
        raise UpdateError(f"Branch {branch} was not found in {repo_url}")

    monkeypatch.setattr(self_update_module, "resolve_branch", missing_branch)
    library = _LibraryFixture(tmp_path)

    bad = library.client.put(
        "/api/system/update/source",
        json={"repo_url": "git@github.com:helgeerbe/picframe.git", "branch": "main"},
    )
    missing = library.client.put(
        "/api/system/update/source",
        json={"repo_url": "https://github.com/helgeerbe/picframe.git", "branch": "nope"},
    )

    assert bad.status_code == 400
    assert "https://" in bad.json()["detail"]
    assert missing.status_code == 502
    assert "not found" in missing.json()["detail"]
    library.config.set_app_config.assert_not_called()
    status = library.client.get("/api/system/update?check_remote=false").json()
    assert status["branch"] == "frame/stable"


def test_update_routes_require_settings_password(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path, auth_scope="settings")

    assert library.client.get("/api/system/update?check_remote=false").status_code == 401
    assert library.client.post("/api/system/update").status_code == 401
    assert (
        library.client.put(
            "/api/system/update/source",
            json={"repo_url": "https://github.com/helgeerbe/picframe.git", "branch": "main"},
        ).status_code
        == 401
    )
    assert (
        library.client.get(
            "/api/system/update?check_remote=false", headers=basic_auth()
        ).status_code
        == 200
    )


def test_openapi_documents_rest_response_models(client: ASGITestClient) -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    paths = schema["paths"]

    expected_refs = {
        ("/health", "get"): "HealthResponse",
        ("/api/system/reboot", "post"): "StatusResponse",
        ("/api/system/restart-service", "post"): "StatusMessageResponse",
        ("/api/system/service-status", "get"): "SystemServiceStatusResponse",
        ("/api/system/shutdown", "post"): "StatusResponse",
        ("/api/system/locales", "get"): "LocaleOptionsResponse",
        ("/api/maintenance/purge-db", "post"): "StatusResponse",
        ("/api/maintenance/clear-cache", "post"): "StatusMessageResponse",
        ("/api/filesystem/browse", "get"): "FilesystemBrowseResponse",
        ("/api/filesystem/validate", "post"): "FilesystemValidateResponse",
        ("/api/media/filter-options", "get"): "MediaFilterOptionsResponse",
        ("/api/media/location-options", "get"): "MediaLocationOptionsResponse",
        ("/api/media/selection-count", "post"): "MediaSelectionCountResponse",
        ("/api/hardware-inputs", "get"): "HardwareInputsConfig",
        ("/api/hardware-inputs", "put"): "HardwareInputsUpdateResponse",
        ("/api/auth/config", "get"): "BasicAuthConfigResponse",
        ("/api/auth/config", "put"): "BasicAuthConfigResponse",
        ("/api/overlay/plugins/{plugin_id}/config", "get"): "OverlayPluginConfigResponse",
        ("/api/overlay/plugins/{plugin_id}/config", "put"): "OverlayPluginConfigUpdateResponse",
        ("/api/overlay/plugins/{plugin_id}/layout", "put"): "OverlayPluginLayoutUpdateResponse",
        ("/api/overlay/dock-layout", "put"): "OverlayDockLayoutUpdateResponse",
        ("/api/config/import-yaml", "post"): "StatusMessageResponse",
        ("/api/config", "put"): "StatusMessageResponse",
    }
    for (path, method), model_name in expected_refs.items():
        operation = paths[path][method]
        assert operation["summary"]
        response_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert response_schema["$ref"] == f"#/components/schemas/{model_name}"

    config_response_schema = paths["/api/config"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert {"$ref": "#/components/schemas/AppConfig"} in config_response_schema["anyOf"]
    assert {"$ref": "#/components/schemas/EmptyConfigResponse"} in config_response_schema["anyOf"]

    plugins_list_schema = paths["/api/overlay/plugins"]["get"]["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert plugins_list_schema["type"] == "array"
    assert plugins_list_schema["items"]["$ref"] == "#/components/schemas/OverlayPluginResponse"


def test_openapi_documents_expected_error_responses(client: ASGITestClient) -> None:
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]

    browse_responses = paths["/api/filesystem/browse"]["get"]["responses"]
    for status_code in ("400", "403", "404", "422"):
        assert (
            browse_responses[status_code]["content"]["application/json"]["schema"]["$ref"]
            == "#/components/schemas/APIErrorResponse"
        )

    media_responses = paths["/media"]["get"]["responses"]
    assert (
        media_responses["403"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/APIErrorResponse"
    )
    assert (
        media_responses["404"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/APIErrorResponse"
    )

    import_responses = paths["/api/config/import-yaml"]["post"]["responses"]
    assert "500" in import_responses
    assert (
        import_responses["500"]["content"]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/APIErrorResponse"
    )


def test_openapi_documents_websocket_contract(client: ASGITestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert "/ws/state" not in schema["paths"]
    assert "/ws/logs" not in schema["paths"]
    assert "/ws/state" in schema["info"]["description"]
    websocket_contract = schema["x-websocket-contracts"]["/ws/state"]
    assert websocket_contract["incoming"] == [
        {"$ref": "#/components/schemas/WebSocketCommandMessage"}
    ]
    assert websocket_contract["outgoing"] == [
        {"$ref": "#/components/schemas/MediaChangedWebSocketMessage"},
        {"$ref": "#/components/schemas/StateWebSocketMessage"},
        {"$ref": "#/components/schemas/SystemErrorWebSocketMessage"},
    ]

    components = schema["components"]["schemas"]
    assert "WebSocketCommandMessage" in components
    assert "MediaChangedWebSocketMessage" in components
    assert "StateWebSocketMessage" in components
    assert "SystemErrorWebSocketMessage" in components
    assert "LogEventMessage" in components
    assert "LogSnapshotMessage" in components
    assert schema["x-websocket-contracts"]["/ws/logs"]["outgoing"] == [
        {"$ref": "#/components/schemas/LogSnapshotMessage"},
        {"$ref": "#/components/schemas/LogEventMessage"},
    ]


def test_websocket_send_helper_treats_closed_socket_as_disconnect() -> None:
    websocket = MagicMock()
    websocket.send_text = AsyncMock(
        side_effect=RuntimeError(
            "Unexpected ASGI message 'websocket.send', after sending 'websocket.close'"
        )
    )

    assert asyncio.run(_send_websocket_text(websocket, '{"type":"StateEvent"}')) is False


def test_cors_headers(client: ASGITestClient) -> None:
    response = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:8080",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert response.status_code == 200
    # FastAPI's CORSMiddleware echoes back the Origin if allow_origins=["*"]
    # and allow_credentials=True are used together, or it just echoes it back
    # when a specific origin is requested.
    assert response.headers["access-control-allow-origin"] == "http://localhost:8080"


def test_spa_routing_with_html_dir(tmp_path: Path) -> None:
    # Create a mock html directory structure
    html_dir = tmp_path / "html"
    html_dir.mkdir()
    (html_dir / "index.html").write_text("<h1>Index</h1>")

    assets_dir = html_dir / "assets"
    assets_dir.mkdir()
    (assets_dir / "app.js").write_text("console.log('app');")

    app = create_app(cors_allowed_origins=["*"], html_dir=str(html_dir))
    client = ASGITestClient(app)

    # Test root route returns index.html
    response = client.get("/")
    assert response.status_code == 200
    assert response.text == "<h1>Index</h1>"

    # Test non-existent route falls back to index.html
    response = client.get("/some/vue/route")
    assert response.status_code == 200
    assert response.text == "<h1>Index</h1>"
    # The page is re-checked on every load so an update shows straight away.
    assert response.headers["cache-control"] == "no-cache"

    # Test assets route
    response = client.get("/assets/app.js")
    assert response.status_code == 200
    assert response.text == "console.log('app');"
    assert "cache-control" not in response.headers


def test_basic_auth_protects_settings_logs_and_admin_routes(tmp_path: Path) -> None:
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    html_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    auth_store = BasicAuthStore(resource_paths)

    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=auth_store,
    )
    client = ASGITestClient(app)

    assert client.get("/settings").status_code == 200
    response = client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": "secret"},
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert response.json()["scope"] == "settings"
    assert response.json()["password_set"] is True
    assert response.json()["password"] == "secret"

    assert client.get("/settings").status_code == 401
    assert client.get("/logs").status_code == 401
    assert client.get("/api/config").status_code == 401
    assert client.post("/api/system/reboot").status_code == 401
    assert client.get("/api/system/service-status").status_code == 401
    assert client.post("/api/system/restart-service").status_code == 401

    assert client.get("/").status_code == 200
    assert client.get("/api/workflow-config").status_code == 200
    assert client.get("/api/media/filter-options").status_code == 200

    assert client.get("/settings", headers=basic_auth()).status_code == 200
    assert client.get("/logs", headers=basic_auth()).status_code == 200
    assert client.get("/api/config", headers=basic_auth()).status_code == 200
    response = client.get("/api/auth/config", headers=basic_auth())
    assert response.status_code == 200
    assert response.json()["password"] == "secret"

    response = client.put(
        "/api/auth/config",
        headers=basic_auth(),
        json={"scope": "none", "username": "admin", "password": ""},
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is False
    assert response.json()["scope"] == "none"
    assert "password" not in response.json()
    assert client.get("/settings").status_code == 200
    response = client.get("/api/auth/config")
    assert response.status_code == 200
    assert "password" not in response.json()


def test_basic_auth_sets_cookie_for_protected_routes(tmp_path: Path) -> None:
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    html_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    auth_store = BasicAuthStore(resource_paths)

    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=auth_store,
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": "secret"},
    )
    assert response.status_code == 200

    response = client.get("/logs", headers=basic_auth())
    assert response.status_code == 200
    token = response.cookies.get(AUTH_COOKIE_NAME)
    assert token

    cookie_header = {"Cookie": f"{AUTH_COOKIE_NAME}={token}"}
    assert client.get("/logs", headers=cookie_header).status_code == 200
    assert client.get("/api/config", headers=cookie_header).status_code == 200
    assert client.get("/logs", headers={"Cookie": f"{AUTH_COOKIE_NAME}=bad"}).status_code == 401


def test_basic_auth_can_protect_complete_site(tmp_path: Path) -> None:
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    assets_dir = html_dir / "assets"
    assets_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    (assets_dir / "app.js").write_text("console.log('app');")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    auth_store = BasicAuthStore(resource_paths)

    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=auth_store,
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/auth/config",
        json={"scope": "site", "username": "admin", "password": "secret"},
    )
    assert response.status_code == 200
    assert response.json()["enabled"] is True
    assert response.json()["scope"] == "site"

    assert client.get("/").status_code == 401
    assert client.get("/assets/app.js").status_code == 401
    assert client.get("/api/workflow-config").status_code == 401
    assert client.get("/api/media/filter-options").status_code == 401
    assert client.get("/api/auth/config").status_code == 401

    assert client.get("/", headers=basic_auth()).status_code == 200
    assert client.get("/assets/app.js", headers=basic_auth()).status_code == 200
    assert client.get("/api/workflow-config", headers=basic_auth()).status_code == 200
    assert client.get("/api/media/filter-options", headers=basic_auth()).status_code == 200
    assert client.get("/api/auth/config", headers=basic_auth()).status_code == 200


def test_basic_auth_scope_matrix_for_http_routes(tmp_path: Path) -> None:
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    assets_dir = html_dir / "assets"
    assets_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    (assets_dir / "app.js").write_text("console.log('app');")
    media_path = tmp_path / "photo.jpg"
    media_path.write_text("jpg")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    auth_store = BasicAuthStore(resource_paths)

    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=auth_store,
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": "secret"},
    )
    assert response.status_code == 200

    settings_protected = [
        ("GET", "/api/auth/config", {}),
        ("GET", "/api/config", {}),
        ("PUT", "/api/config", {"json": {}}),
        ("POST", "/api/config/import-yaml", {}),
        ("GET", "/api/filesystem/browse", {}),
        ("POST", "/api/filesystem/validate", {"json": {}}),
        ("GET", "/api/hardware-inputs", {}),
        ("PUT", "/api/hardware-inputs", {"json": {}}),
        ("POST", "/api/maintenance/purge-db", {}),
        ("POST", "/api/maintenance/clear-cache", {}),
        ("POST", "/api/system/reboot", {}),
        ("POST", "/api/system/restart-service", {}),
        ("GET", "/api/system/service-status", {}),
        ("POST", "/api/system/shutdown", {}),
        # Per-plugin overlay config/layout carry secrets (e.g. weather api_key)
        # and write access, so they stay Settings-protected even though the
        # plugin *list* is public (#756).
        ("GET", "/api/overlay/plugins/test/config", {}),
        ("PUT", "/api/overlay/plugins/test/config", {"json": {}}),
        ("PUT", "/api/overlay/plugins/test/layout", {"json": {}}),
        # The dock-layout write carries placement prefs + write access and is
        # only relevant in Settings, so it stays Settings-protected (#758).
        ("PUT", "/api/overlay/dock-layout", {"json": {}}),
        ("GET", "/logs", {}),
        ("GET", "/settings", {}),
    ]
    for method, url, kwargs in settings_protected:
        assert client.request(method, url, **kwargs).status_code == 401, url

    settings_public = [
        ("GET", "/", {}),
        ("GET", "/assets/app.js", {}),
        ("GET", "/health", {}),
        ("GET", "/openapi.json", {}),
        ("GET", "/api/system/locales", {}),
        ("GET", "/api/workflow-config", {}),
        ("PUT", "/api/workflow-config", {"json": {}}),
        ("GET", "/api/media/filter-options", {}),
        ("GET", "/api/media/location-options?q=ber", {}),
        ("POST", "/api/media/selection-count", {"json": {}}),
        # The overlay plugin *list* is public under the Settings scope so
        # Remote/Appearance can render the dock/catalog without auth (#756).
        ("GET", "/api/overlay/plugins", {}),
        ("GET", f"/media?path={media_path}", {}),
    ]
    for method, url, kwargs in settings_public:
        assert client.request(method, url, **kwargs).status_code != 401, url

    response = client.put(
        "/api/auth/config",
        headers=basic_auth(),
        json={"scope": "site", "username": "admin", "password": ""},
    )
    assert response.status_code == 200

    # /health stays open under every scope so the self-updater can confirm a
    # restart; everything else is protected under the site scope.
    site_protected = [
        *settings_protected,
        *(route for route in settings_public if route[1] != "/health"),
        ("GET", "/docs", {}),
    ]
    for method, url, kwargs in site_protected:
        assert client.request(method, url, **kwargs).status_code == 401, url
    assert client.get("/health").status_code == 200

    assert client.options("/api/config").status_code != 401


def test_basic_auth_legacy_enabled_request_maps_to_settings_scope(tmp_path: Path) -> None:
    resource_paths = ResourcePaths.from_base_dir(tmp_path / "picframe")
    app = create_app(
        cors_allowed_origins=["*"],
        resource_paths=resource_paths,
        auth_store=BasicAuthStore(resource_paths),
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/auth/config",
        json={"enabled": True, "username": "admin", "password": "secret"},
    )

    assert response.status_code == 200
    assert response.json()["scope"] == "settings"


def test_basic_auth_requires_password_when_enabled(tmp_path: Path) -> None:
    resource_paths = ResourcePaths.from_base_dir(tmp_path / "picframe")
    app = create_app(
        cors_allowed_origins=["*"],
        resource_paths=resource_paths,
        auth_store=BasicAuthStore(resource_paths),
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": ""},
    )

    assert response.status_code == 400
    assert "Password is required" in response.json()["detail"]


def test_api_filesystem_browse_lists_home_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "Pictures").mkdir()
    (home / "notes.txt").write_text("hello")
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.get("/api/filesystem/browse")

    assert response.status_code == 200
    data = response.json()
    assert data["root"] == "~"
    assert data["path"] == "~"
    assert data["parent"] is None
    assert [entry["name"] for entry in data["entries"]] == ["Pictures", "notes.txt"]


def test_api_filesystem_browse_filters_files_by_extension(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    (home / "nested").mkdir()
    (home / "photo.jpg").write_text("jpg")
    (home / "movie.mov").write_text("mov")
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.get("/api/filesystem/browse?kind=file&extensions=.jpg")

    assert response.status_code == 200
    assert [entry["name"] for entry in response.json()["entries"]] == ["nested", "photo.jpg"]


def test_api_filesystem_browse_rejects_traversal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.get("/api/filesystem/browse?path=../")

    assert response.status_code == 403


def test_api_filesystem_validate_rejects_symlink_escape(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    outside = tmp_path / "outside"
    home.mkdir()
    outside.mkdir()
    (home / "escape").symlink_to(outside)
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.post(
        "/api/filesystem/validate",
        json={"path": "~/escape", "kind": "directory"},
    )

    assert response.status_code == 403


def test_api_filesystem_validate_allows_missing_mount_with_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.post(
        "/api/filesystem/validate",
        json={
            "path": "~/PicturesOnNas",
            "kind": "directory",
            "allow_missing": True,
            "field": "model.pic_dir",
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is True
    assert data["exists"] is False
    assert data["warnings"] == ["Path does not exist yet"]


def test_api_filesystem_validate_resolves_picframe_data_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    base_dir = home / ".picframe-dev"
    shader_dir = base_dir / "data" / "shaders"
    shader_dir.mkdir(parents=True)
    (shader_dir / "blend_new.fs").write_text("fragment")
    monkeypatch.setattr("picframe.api.app._path_picker_root", lambda: home.resolve())

    app = create_app(
        cors_allowed_origins=["*"],
        resource_paths=ResourcePaths.from_base_dir(base_dir),
    )
    client = ASGITestClient(app)

    response = client.post(
        "/api/filesystem/validate",
        json={
            "path": "${PICFRAME_DATA}/shaders/blend_new.fs",
            "kind": "file",
            "extensions": [".fs"],
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["valid"] is True
    assert data["path"] == "${PICFRAME_DATA}/shaders/blend_new.fs"


def test_media_event_dto_uses_payload_location_name_before_repository() -> None:
    mock_media_repo = MagicMock()

    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/a.jpg",
            "latitude": 52.5,
            "longitude": 13.4,
            "location": "Berlin",
        },
        media_repository=mock_media_repo,
    )

    assert dto.exif["location_name"] == "Berlin"
    mock_media_repo.get_location.assert_not_called()


def test_media_event_dto_uses_exif_location_before_repository() -> None:
    mock_media_repo = MagicMock()

    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/a.jpg",
            "latitude": 52.5,
            "longitude": 13.4,
            "exif": {"location": "Hamburg"},
        },
        media_repository=mock_media_repo,
    )

    assert dto.exif["location_name"] == "Hamburg"
    mock_media_repo.get_location.assert_not_called()


def test_media_event_dto_uses_injected_repository_for_location_fallback() -> None:
    mock_media_repo = MagicMock()
    mock_media_repo.get_location.return_value = "Repository Berlin"

    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/a.jpg",
            "latitude": 52.5,
            "longitude": 13.4,
            "exif": {"title": "A"},
        },
        media_repository=mock_media_repo,
    )

    assert dto.location == {"lat": 52.5, "lon": 13.4}
    assert dto.exif["location_name"] == "Repository Berlin"
    mock_media_repo.get_location.assert_called_once_with(52.5, 13.4, language=None)


def test_media_event_dto_uses_location_language_for_repository_fallback() -> None:
    mock_media_repo = MagicMock()
    mock_media_repo.get_location.return_value = "Repository Berlin"

    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/a.jpg",
            "latitude": 52.5,
            "longitude": 13.4,
            "exif": {"title": "A"},
        },
        media_repository=mock_media_repo,
        location_language="de",
    )

    assert dto.exif["location_name"] == "Repository Berlin"
    mock_media_repo.get_location.assert_called_once_with(52.5, 13.4, language="de")


def test_media_event_dto_without_repository_does_not_guess_location_path() -> None:
    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/a.jpg",
            "latitude": 52.5,
            "longitude": 13.4,
            "exif": {"title": "A"},
        },
        media_repository=None,
    )

    assert dto.location == {"lat": 52.5, "lon": 13.4}
    assert "location_name" not in dto.exif


def test_media_event_dto_includes_media_type_for_video() -> None:
    dto = media_event_to_response_dto(
        {
            "filepath": "/photos/clip.mp4",
            "media_type": "video",
            "duration": 12.5,
        }
    )

    assert dto.media_type == "video"
    assert dto.exif["duration"] == 12.5


def test_media_event_dto_includes_media_type_for_display_items() -> None:
    dto = media_event_to_response_dto(
        {
            "layout": "single",
            "primary_index": 0,
            "items": [
                {
                    "filepath": "/photos/clip.mp4",
                    "media_type": "video",
                }
            ],
        }
    )

    assert dto.media_type == "video"
    assert dto.items[0].media_type == "video"


def test_api_get_config(client: ASGITestClient) -> None:
    # Test without config repository
    response = client.get("/api/config")
    assert response.status_code == 200
    assert response.json() == {}


def test_api_get_config_with_repo() -> None:
    mock_repo = MagicMock()
    mock_repo.get_all_app_config.return_value = {
        "viewer.fps": 60,
        "model.pic_dir": "/tmp",
        "model.date_from": "2024-01-01",
        "model.date_to": "2024-02-01",
        "mqtt.use_mqtt": False,
    }

    app = create_app(cors_allowed_origins=["*"], config_repository=mock_repo)
    client = ASGITestClient(app)

    response = client.get("/api/config")
    assert response.status_code == 200
    data = response.json()
    assert data["viewer"]["fps"] == 60
    assert data["model"]["pic_dir"] == "/tmp"
    assert data["model"]["date_from"] == "2024-01-01"
    assert data["model"]["date_to"] == "2024-02-01"
    assert data["mqtt"]["use_mqtt"] is False


def test_api_put_config() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    # Setup mock to return existing config
    mock_repo.get_app_config.return_value = {"fps": 30, "blur_amount": 12}

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    payload = {"viewer": {"fps": 60}, "model": {"pic_dir": "/new/path", "date_from": "2024-01-01"}}

    response = client.put("/api/config", json=payload)
    assert response.status_code == 200
    assert response.json() == {"status": "success"}

    # Verify repository was updated
    assert mock_repo.set_app_config.call_count == 3
    mock_repo.set_app_config.assert_any_call("model.date_from", "2024-01-01")

    # Verify event was published
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert event.command.name == "SET_CONFIG"
    assert event.payload == payload


def test_workflow_config_is_public_and_allowlisted() -> None:
    mock_repo = MagicMock()
    mock_repo.get_all_app_config.return_value = {
        "model.shuffle": True,
        "model.shuffle_mode": "random",
        "model.subdirectory": "holiday",
        "model.date_from": "",
        "model.date_to": "",
        "model.location_filter": "",
        "model.tags_filter": "",
        "model.time_delay": 20.0,
        "model.fade_time": 2.0,
        "model.portrait_pairs": True,
        "viewer.show_clock": False,
        "viewer.show_text_enabled": True,
        "viewer.text_overlay_format": "title location",
        "overlay.enabled": True,
        "overlay.display_mode": "persistent",
        "overlay.idle_hide_seconds": 0.0,
        "overlay.enabled_input_types": ["touch", "mouse"],
        "overlay.enabled_plugins": ["clock", "weather"],
        "overlay.visible_plugins": ["clock"],
        "overlay.key_bindings.prev": ["ArrowLeft"],
        "overlay.key_bindings.next": ["ArrowRight"],
        "overlay.key_bindings.toggle": ["p"],
    }
    mock_publisher = MagicMock()
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    response = client.get("/api/workflow-config")

    assert response.status_code == 200
    data = response.json()
    assert data["model"]["subdirectory"] == "holiday"
    assert data["model"]["portrait_pairs"] is True
    assert "log_level" not in data["model"]
    assert data["viewer"]["text_overlay_format"] == "title location"
    assert data["overlay"]["enabled"] is True
    assert "display_mode" not in data["overlay"]
    assert data["overlay"]["enabled_input_types"] == ["touch", "mouse"]
    # #777: key_bindings is a public workflow key (non-sensitive) so the
    # Settings key-bindings table and the live /ws/state sync see it.
    assert data["overlay"]["key_bindings"] == {
        "prev": ["ArrowLeft"],
        "next": ["ArrowRight"],
        "toggle": ["p"],
    }
    # Overlay plugin activation/visibility are public workflow controls so the
    # Remote dock and Appearance catalog work without auth (#756).
    assert data["overlay"]["enabled_plugins"] == ["clock", "weather"]
    assert data["overlay"]["visible_plugins"] == ["clock"]
    # Advanced/plugin-specific keys stay on PUT /api/config, not workflow-config.
    assert "backend" not in data["overlay"]
    assert "plugin_dir" not in data["overlay"]
    assert "plugin_config" not in data["overlay"]
    assert "plugin_layout" not in data["overlay"]
    assert "content_offset" not in data["overlay"]
    assert "dock_layout" not in data["overlay"]

    update = {
        "model": {"shuffle": False, "portrait_pairs": False},
        "viewer": {"show_clock": True},
        "overlay": {"enabled": False},
    }
    response = client.put("/api/workflow-config", json=update)

    assert response.status_code == 200
    mock_repo.set_app_config.assert_any_call("model.shuffle", False)
    mock_repo.set_app_config.assert_any_call("model.portrait_pairs", False)
    mock_repo.set_app_config.assert_any_call("viewer.show_clock", True)
    mock_repo.set_app_config.assert_any_call("overlay.enabled", False)
    event = mock_publisher.publish.call_args[0][0]
    assert event.command is Command.SET_CONFIG
    assert event.payload == update


def test_workflow_config_rejects_non_workflow_keys() -> None:
    mock_repo = MagicMock()
    app = create_app(cors_allowed_origins=["*"], config_repository=mock_repo)
    client = ASGITestClient(app)

    response = client.put("/api/workflow-config", json={"model": {"log_level": "DEBUG"}})

    assert response.status_code == 403
    mock_repo.set_app_config.assert_not_called()


def test_media_endpoint_serves_full_allowed_file(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    media_file = media_root / "clip.mp4"
    media_file.write_bytes(b"0123456789")
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media?path={media_file}")

    assert response.status_code == 200
    assert response.content == b"0123456789"
    assert response.headers["accept-ranges"] == "bytes"


def test_media_endpoint_serves_bounded_range(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    media_file = media_root / "clip.mp4"
    media_file.write_bytes(b"0123456789")
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media?path={media_file}", headers={"Range": "bytes=2-5"})

    assert response.status_code == 206
    assert response.content == b"2345"
    assert response.headers["accept-ranges"] == "bytes"
    assert response.headers["content-range"] == "bytes 2-5/10"
    assert response.headers["content-length"] == "4"


def test_media_endpoint_serves_open_ended_and_suffix_ranges(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    media_file = media_root / "clip.mp4"
    media_file.write_bytes(b"0123456789")
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
    )
    client = ASGITestClient(app)

    open_ended = client.get(f"/media?path={media_file}", headers={"Range": "bytes=7-"})
    suffix = client.get(f"/media?path={media_file}", headers={"Range": "bytes=-3"})

    assert open_ended.status_code == 206
    assert open_ended.content == b"789"
    assert open_ended.headers["content-range"] == "bytes 7-9/10"
    assert suffix.status_code == 206
    assert suffix.content == b"789"
    assert suffix.headers["content-range"] == "bytes 7-9/10"


def test_media_endpoint_rejects_invalid_ranges(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    media_file = media_root / "clip.mp4"
    media_file.write_bytes(b"0123456789")
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
    )
    client = ASGITestClient(app)

    invalid = client.get(f"/media?path={media_file}", headers={"Range": "bytes=20-30"})
    multipart = client.get(
        f"/media?path={media_file}",
        headers={"Range": "bytes=0-1,3-4"},
    )

    assert invalid.status_code == 416
    assert invalid.headers["content-range"] == "bytes */10"
    assert multipart.status_code == 416
    assert multipart.headers["content-range"] == "bytes */10"


def write_cached_video_transition_frames(
    video_file: Path,
    cache_dir: Path,
    display_size: tuple[int, int] = (4, 4),
) -> None:
    cache_config = {
        "mat_images": 0.01,
        "mat_type": None,
        "outer_mat_color": None,
        "inner_mat_color": None,
        "outer_mat_border": 75,
        "inner_mat_border": 40,
        "outer_mat_use_texture": True,
        "inner_mat_use_texture": False,
        "mat_resource_folder": "${PICFRAME_DATA}/mat",
    }
    edge_config = {
        "blur_edges": False,
        "blur_amount": 12,
        "blur_zoom": 1.0,
        "edge_alpha": 0.5,
    }
    width, height = display_size
    extractor = VideoFrameExtractor(
        str(video_file),
        width,
        height,
        cache_dir=str(cache_dir),
        matting_config=cache_config,
        edge_config=edge_config,
    )
    first_path = Path(extractor.get_frame_path("first"))
    last_path = Path(extractor.get_frame_path("last"))
    first_path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", display_size, "red").save(first_path, format="JPEG")
    Image.new("RGB", display_size, "blue").save(last_path, format="JPEG")
    extractor._write_transition_metadata(
        VideoTransitionFrameMetadata(
            frame_size=display_size,
            content_rect=(0, 0, width, height),
        )
    )


def test_media_poster_serves_cached_video_first_frame(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    cache_dir = tmp_path / "cache"
    media_root.mkdir()
    video_file = media_root / "clip.mp4"
    video_file.write_bytes(b"video")
    config_repo = media_config_repo(media_root)
    media_repo = MagicMock()
    media_repo.get_media_by_path.return_value = {
        "filepath": str(video_file),
        "media_type": "video",
        "width": 4,
        "height": 4,
    }
    write_cached_video_transition_frames(video_file, cache_dir)
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=config_repo,
        media_repository=media_repo,
        image_processing_service=FakeImageProcessingService(cache_dir),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media/poster?path={video_file}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/jpeg")
    assert response.content


def test_media_poster_uses_requested_path_for_cache_key_after_authorization(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    cache_dir = tmp_path / "cache"
    media_root.mkdir()
    real_video = media_root / "real-clip.mp4"
    linked_video = media_root / "clip.mp4"
    real_video.write_bytes(b"video")
    try:
        linked_video.symlink_to(real_video)
    except OSError as exc:
        pytest.skip(f"Symlinks are unavailable in this environment: {exc}")

    config_repo = media_config_repo(media_root)
    media_repo = MagicMock()
    media_repo.get_media_by_path.side_effect = lambda filepath: (
        {
            "filepath": str(linked_video),
            "media_type": "video",
            "width": 4,
            "height": 4,
        }
        if filepath == str(linked_video)
        else None
    )
    write_cached_video_transition_frames(linked_video, cache_dir)
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=config_repo,
        media_repository=media_repo,
        image_processing_service=FakeImageProcessingService(cache_dir),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media/poster?path={linked_video}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/jpeg")


def test_media_poster_falls_back_to_existing_managed_cache_frame(
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    cache_dir = tmp_path / "cache"
    media_root.mkdir()
    video_file = media_root / "clip.mp4"
    video_file.write_bytes(b"video")
    config_repo = media_config_repo(media_root)
    media_repo = MagicMock()
    media_repo.get_media_by_path.return_value = {
        "filepath": str(video_file),
        "media_type": "video",
        "width": 4,
        "height": 4,
    }
    write_cached_video_transition_frames(video_file, cache_dir, display_size=(8, 8))
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=config_repo,
        media_repository=media_repo,
        image_processing_service=FakeImageProcessingService(cache_dir),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media/poster?path={video_file}")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/jpeg")
    assert response.content


def test_media_poster_rejects_non_video_and_outside_paths(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    image_file = media_root / "photo.jpg"
    outside_file = tmp_path / "outside.mp4"
    image_file.write_bytes(b"image")
    outside_file.write_bytes(b"video")
    media_repo = MagicMock()
    media_repo.get_media_by_path.return_value = {
        "filepath": str(image_file),
        "media_type": "image",
    }
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
        media_repository=media_repo,
    )
    client = ASGITestClient(app)

    non_video = client.get(f"/media/poster?path={image_file}")
    outside = client.get(f"/media/poster?path={outside_file}")

    assert non_video.status_code == 400
    assert outside.status_code == 403


def test_media_poster_returns_404_when_cached_frame_missing(tmp_path: Path) -> None:
    media_root = tmp_path / "media"
    cache_dir = tmp_path / "cache"
    media_root.mkdir()
    video_file = media_root / "clip.mp4"
    video_file.write_bytes(b"video")
    media_repo = MagicMock()
    media_repo.get_media_by_path.return_value = {
        "filepath": str(video_file),
        "media_type": "video",
        "width": 4,
        "height": 4,
    }
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=media_config_repo(media_root),
        media_repository=media_repo,
        image_processing_service=FakeImageProcessingService(cache_dir),
    )
    client = ASGITestClient(app)

    response = client.get(f"/media/poster?path={video_file}")

    assert response.status_code == 404


def test_api_media_filter_options() -> None:
    mock_config_repo = MagicMock()
    mock_config_repo.get_app_config.return_value = "/pictures"
    mock_media_repo = MagicMock()
    mock_media_repo.get_filter_options.return_value = {
        "subdirectories": ["holiday"],
        "locations": ["Berlin"],
        "tags": ["family"],
        "sort_columns": [{"key": "fname", "label": "File name"}],
    }

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_config_repo,
        media_repository=mock_media_repo,
    )
    client = ASGITestClient(app)

    response = client.get("/api/media/filter-options")

    assert response.status_code == 200
    assert response.json()["subdirectories"] == ["holiday"]
    mock_media_repo.get_filter_options.assert_called_once_with("/pictures")


def test_api_system_locales_lists_installed_locales(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    completed = MagicMock()
    completed.stdout = "C\nPOSIX\nen_US.utf8\n"
    run = MagicMock(return_value=completed)
    monkeypatch.setattr("picframe.api.app.subprocess.run", run)

    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.get("/api/system/locales")

    assert response.status_code == 200
    assert response.json() == {"locales": ["C", "en_US.utf8", "POSIX"]}
    run.assert_called_once()


def test_api_system_service_status_reports_active_service() -> None:
    system_manager = FakeSystemManager(status="active")
    app = create_app(cors_allowed_origins=["*"], system_manager=system_manager)
    client = ASGITestClient(app)

    response = client.get("/api/system/service-status")

    assert response.status_code == 200
    assert response.json() == {
        "status": "active",
        "active": True,
        "restart_available": True,
        "message": None,
    }


def test_api_system_service_status_reports_unavailable_without_manager() -> None:
    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.get("/api/system/service-status")

    assert response.status_code == 200
    assert response.json()["status"] == "unavailable"
    assert response.json()["restart_available"] is False


def test_api_restart_service_restarts_when_active() -> None:
    system_manager = FakeSystemManager(status="active", restart_result=True)
    app = create_app(cors_allowed_origins=["*"], system_manager=system_manager)
    client = ASGITestClient(app)

    response = client.post("/api/system/restart-service")

    assert response.status_code == 200
    assert response.json() == {"status": "restarting"}
    assert system_manager.restart_calls == 1


def test_api_restart_service_returns_manual_required_when_inactive() -> None:
    system_manager = FakeSystemManager(status="inactive", restart_result=True)
    app = create_app(cors_allowed_origins=["*"], system_manager=system_manager)
    client = ASGITestClient(app)

    response = client.post("/api/system/restart-service")

    assert response.status_code == 200
    assert response.json()["status"] == "manual_required"
    assert system_manager.restart_calls == 0


def test_api_media_location_options_searches_repository() -> None:
    mock_media_repo = MagicMock()
    mock_media_repo.search_location_options.return_value = [
        {"value": "Berlin", "count": 4},
        {"value": "Bern", "count": 1},
    ]

    app = create_app(cors_allowed_origins=["*"], media_repository=mock_media_repo)
    client = ASGITestClient(app)

    response = client.get("/api/media/location-options?q=ber&limit=10")

    assert response.status_code == 200
    assert response.json() == {
        "locations": [
            {"value": "Berlin", "count": 4},
            {"value": "Bern", "count": 1},
        ]
    }
    mock_media_repo.search_location_options.assert_called_once_with(
        "ber",
        10,
        location_language="en",
    )


def test_api_media_selection_count_uses_config_pic_dir() -> None:
    mock_config_repo = MagicMock()
    mock_config_repo.get_app_config.return_value = "/pictures"
    mock_media_repo = MagicMock()
    mock_media_repo.count_media.return_value = {
        "selected_count": 8,
        "total_count": 10000,
        "scope": "subdirectory",
        "scope_label": "holiday",
    }

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_config_repo,
        media_repository=mock_media_repo,
    )
    client = ASGITestClient(app)

    response = client.post(
        "/api/media/selection-count",
        json={
            "subdirectory": "holiday",
            "date_from": "2024-01-01",
            "date_to": "2024-02-01",
            "location_filter": "Berlin OR Hamburg",
            "tags_filter": "family AND beach",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "selected_count": 8,
        "total_count": 10000,
        "scope": "subdirectory",
        "scope_label": "holiday",
    }
    criteria = mock_media_repo.count_media.call_args.args[0]
    assert criteria.pic_dir == "/pictures"
    assert criteria.subdirectory == "holiday"
    assert criteria.date_from == "2024-01-01"
    assert criteria.date_to == "2024-02-01"
    assert criteria.location_filter == "Berlin OR Hamburg"
    assert criteria.tags_filter == "family AND beach"
    assert criteria.shuffle is False
    assert criteria.recent_n == 0
    # The mock answers "/pictures" for every key, which is no media type choice.
    assert criteria.media_types == "all"


def test_api_media_selection_count_applies_media_types_setting() -> None:
    mock_config_repo = MagicMock()
    mock_config_repo.get_app_config.side_effect = lambda key, default=None: {
        "model.pic_dir": "/pictures",
        "model.media_types": "videos",
    }.get(key, default)
    mock_media_repo = MagicMock()
    mock_media_repo.count_media.return_value = {
        "selected_count": 2,
        "total_count": 10,
        "scope": "pic_dir",
        "scope_label": "/pictures",
    }
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_config_repo,
        media_repository=mock_media_repo,
    )

    response = ASGITestClient(app).post("/api/media/selection-count", json={})

    assert response.status_code == 200
    assert mock_media_repo.count_media.call_args.args[0].media_types == "videos"


def test_api_media_selection_count_without_media_repo() -> None:
    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)

    response = client.post(
        "/api/media/selection-count",
        json={"subdirectory": "holiday"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "selected_count": 0,
        "total_count": 0,
        "scope": "subdirectory",
        "scope_label": "holiday",
    }


def test_api_get_hardware_inputs_returns_validated_config() -> None:
    mock_repo = MagicMock()
    mock_repo.get_all_app_config.return_value = {
        "hardware_inputs.enabled": True,
        "hardware_inputs.inputs.next_button.type": "button",
        "hardware_inputs.inputs.next_button.pin": 17,
        "hardware_inputs.inputs.next_button.actions.pressed": "NEXT",
    }
    app = create_app(cors_allowed_origins=["*"], config_repository=mock_repo)
    client = ASGITestClient(app)

    response = client.get("/api/hardware-inputs")

    assert response.status_code == 200
    assert response.json() == {
        "enabled": True,
        "inputs": {
            "next_button": {
                "label": "next_button",
                "type": "button",
                "pin": 17,
                "bounce_time": 0.1,
                "actions": {"pressed": "NEXT"},
            }
        },
    }


def test_api_get_hardware_inputs_returns_pir_no_motion_delay() -> None:
    mock_repo = MagicMock()
    mock_repo.get_all_app_config.return_value = {
        "hardware_inputs.enabled": True,
        "hardware_inputs.inputs.motion.type": "pir",
        "hardware_inputs.inputs.motion.pin": 27,
        "hardware_inputs.inputs.motion.no_motion_delay_seconds": 900,
        "hardware_inputs.inputs.motion.actions.motion_detected": "DISPLAY_ON",
        "hardware_inputs.inputs.motion.actions.no_motion": "DISPLAY_OFF",
    }
    app = create_app(cors_allowed_origins=["*"], config_repository=mock_repo)
    client = ASGITestClient(app)

    response = client.get("/api/hardware-inputs")

    assert response.status_code == 200
    assert response.json()["inputs"]["motion"] == {
        "label": "motion",
        "type": "pir",
        "pin": 27,
        "no_motion_delay_seconds": 900.0,
        "actions": {"motion_detected": "DISPLAY_ON", "no_motion": "DISPLAY_OFF"},
    }


def test_api_put_hardware_inputs_persists_and_publishes_config() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/hardware-inputs",
        json={
            "enabled": True,
            "inputs": {
                "next_button": {
                    "type": "button",
                    "pin": 17,
                    "actions": {"pressed": "NEXT"},
                }
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    mock_repo.set_app_config.assert_any_call("hardware_inputs.enabled", True)
    mock_repo.set_app_config.assert_any_call(
        "hardware_inputs.inputs.next_button.actions.pressed", "NEXT"
    )
    event = mock_publisher.publish.call_args[0][0]
    assert event.command.name == "SET_CONFIG"
    assert event.payload["hardware_inputs"]["inputs"]["next_button"]["pin"] == 17


def test_api_put_hardware_inputs_persists_pir_no_motion_delay() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()
    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    response = client.put(
        "/api/hardware-inputs",
        json={
            "enabled": True,
            "inputs": {
                "motion": {
                    "type": "pir",
                    "pin": 27,
                    "no_motion_delay_seconds": 900,
                    "actions": {
                        "motion_detected": "DISPLAY_ON",
                        "no_motion": "DISPLAY_OFF",
                    },
                }
            },
        },
    )

    assert response.status_code == 200
    mock_repo.set_app_config.assert_any_call(
        "hardware_inputs.inputs.motion.no_motion_delay_seconds", 900.0
    )
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["hardware_inputs"]["inputs"]["motion"]["no_motion_delay_seconds"] == 900.0


def test_api_put_hardware_inputs_rejects_duplicate_pins() -> None:
    app = create_app(cors_allowed_origins=["*"], config_repository=MagicMock())
    client = ASGITestClient(app)

    response = client.put(
        "/api/hardware-inputs",
        json={
            "enabled": True,
            "inputs": {
                "a": {"type": "button", "pin": 17, "actions": {"pressed": "NEXT"}},
                "b": {"type": "pir", "pin": 17, "actions": {"motion_detected": "DISPLAY_ON"}},
            },
        },
    )

    assert response.status_code == 422


def test_api_put_hardware_inputs_rejects_invalid_no_motion_delay() -> None:
    app = create_app(cors_allowed_origins=["*"], config_repository=MagicMock())
    client = ASGITestClient(app)

    response = client.put(
        "/api/hardware-inputs",
        json={
            "enabled": True,
            "inputs": {
                "motion": {
                    "type": "pir",
                    "pin": 27,
                    "no_motion_delay_seconds": -1,
                    "actions": {"no_motion": "DISPLAY_OFF"},
                }
            },
        },
    )

    assert response.status_code == 422


def test_api_put_config_rejects_invalid_hardware_inputs() -> None:
    app = create_app(cors_allowed_origins=["*"], config_repository=MagicMock())
    client = ASGITestClient(app)

    response = client.put(
        "/api/config",
        json={
            "hardware_inputs": {
                "enabled": True,
                "inputs": {
                    "bad": {
                        "type": "button",
                        "pin": 17,
                        "actions": {"pressed": "SET_BRIGHTNESS"},
                    }
                },
            }
        },
    )

    assert response.status_code == 422


def test_api_clear_cache_calls_image_processing_service() -> None:
    mock_image_processing_service = MagicMock()
    app = create_app(
        cors_allowed_origins=["*"],
        image_processing_service=mock_image_processing_service,
    )
    client = ASGITestClient(app)

    response = client.post("/api/maintenance/clear-cache")

    assert response.status_code == 200
    assert response.json() == {"status": "cache cleared"}
    mock_image_processing_service.clear_cache.assert_called_once_with()


def test_api_import_yaml() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  fps: 45
  blur_amount: 15
  unknown_field: "should be ignored"
model:
  pic_dir: "/new/yaml/path"
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "success",
        "message": "Legacy YAML configuration imported successfully",
    }

    # Verify repository was updated
    assert mock_repo.set_app_config.call_count > 0

    # Verify event was published
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert event.command.name == "SET_CONFIG"
    assert event.payload["viewer"]["fps"] == 45
    assert event.payload["viewer"]["blur_amount"] == 15
    assert event.payload["model"]["pic_dir"] == "/new/yaml/path"
    assert "unknown_field" not in event.payload["viewer"]


def test_api_import_yaml_maps_legacy_show_text() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_text: "name location"
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["viewer"]["text_overlay_format"] == "name location"
    assert event.payload["viewer"]["show_text_enabled"] is True
    assert "show_text" not in event.payload["viewer"]


def test_api_import_yaml_maps_empty_legacy_show_text_to_disabled() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_text: "  "
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["viewer"]["text_overlay_format"] == ""
    assert event.payload["viewer"]["show_text_enabled"] is False


def test_api_import_yaml_preserves_explicit_next_gen_text_keys() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_text: "name location"
  text_overlay_format: "title caption"
  show_text_enabled: false
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["viewer"]["text_overlay_format"] == "title caption"
    assert event.payload["viewer"]["show_text_enabled"] is False
    assert "show_text" not in event.payload["viewer"]


def test_api_import_yaml_maps_legacy_show_clock_to_clock_extra_source() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_clock: true
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["viewer"]["clock_extra_source"] == "clock_txt"


def test_api_import_yaml_preserves_explicit_clock_extra_source() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_clock: true
  clock_extra_source: "off"
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["viewer"]["clock_extra_source"] == "off"


def test_api_import_yaml_no_clock_extra_source_when_clock_disabled() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  show_clock: false
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    # clock_extra_source should NOT be injected when clock is off
    assert "clock_extra_source" not in event.payload["viewer"]


def test_api_import_yaml_imports_mqtt_port_and_ignores_startup_only_http_keys() -> None:
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
mqtt:
  port: 8883
http:
  use_http: true
  path: "/tmp/picframe-html"
  port: 9001
  password: null
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    event = mock_publisher.publish.call_args[0][0]
    assert event.payload["mqtt"]["port"] == 8883
    assert event.payload["http"]["password"] == ""
    assert "use_http" not in event.payload["http"]
    assert "path" not in event.payload["http"]
    assert "port" not in event.payload["http"]


def test_api_import_yaml_example_file() -> None:
    # Inlined legacy-format YAML fixture (mirrors the former
    # src/picframe/config/configuration_example.yaml). The on-disk file was
    # obsolete in next-gen (default_config.yaml is the seed) and is no longer
    # shipped; this fixture exercises the legacy import path with a compact,
    # representative subset of legacy keys.
    mock_repo = MagicMock()
    mock_publisher = MagicMock()

    app = create_app(
        cors_allowed_origins=["*"],
        config_repository=mock_repo,
        event_publisher=mock_publisher,
    )
    client = ASGITestClient(app)

    yaml_content = """
viewer:
  blur_amount: 12
  display_w: null
  display_h: null
model:
  pic_dir: "~/Pictures"
http:
  password: null
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("configuration_example.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 200
    assert response.json() == {
        "status": "success",
        "message": "Legacy YAML configuration imported successfully",
    }

    # Verify repository was updated
    assert mock_repo.set_app_config.call_count > 0

    # Verify event was published
    mock_publisher.publish.assert_called_once()
    event = mock_publisher.publish.call_args[0][0]
    assert event.command.name == "SET_CONFIG"

    # Verify some specific fields from the example fixture
    assert event.payload["viewer"]["blur_amount"] == 12
    assert event.payload["viewer"]["display_w"] is None
    assert event.payload["viewer"]["display_h"] is None
    assert event.payload["model"]["pic_dir"] == "~/Pictures"
    assert event.payload["http"]["password"] == ""


def test_api_import_yaml_invalid_format() -> None:
    mock_repo = MagicMock()
    app = create_app(cors_allowed_origins=["*"], config_repository=mock_repo)
    client = ASGITestClient(app)

    yaml_content = """
- just a list
- not a dict
"""

    response = client.post(
        "/api/config/import-yaml",
        files={"file": ("config.yaml", yaml_content, "application/x-yaml")},
    )

    assert response.status_code == 500
    assert "Error importing configuration" in response.json()["detail"]


def test_spa_routing_without_html_dir(tmp_path: Path) -> None:
    app = create_app(cors_allowed_origins=["*"], html_dir=str(tmp_path / "nonexistent"))
    client = ASGITestClient(app)

    # Test root route returns 404 since SPA is not mounted
    response = client.get("/")
    assert response.status_code == 404


class FakeOverlayController:
    """Minimal IOverlayController fake backed by an in-memory descriptor list."""

    def __init__(self, descriptors: list) -> None:
        self._descriptors = descriptors

    def list_plugins(self) -> list:
        return list(self._descriptors)

    def is_available(self) -> bool:
        return True

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass

    def set_opacity(self, opacity: float) -> None:
        pass

    def reload(self) -> None:
        pass


def _overlay_descriptor(**kwargs):
    from picframe.core.models.overlay import PluginDescriptor

    return PluginDescriptor(**kwargs)


def test_get_overlay_plugins_empty_without_controller() -> None:
    app = create_app(cors_allowed_origins=["*"])
    client = ASGITestClient(app)
    assert client.get("/api/overlay/plugins").json() == []


def test_get_overlay_plugins_lists_descriptors_with_redacted_config() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        description="Forecast.",
        icon="sun",
        config_schema={
            "api_key": {"type": "string", "required": True},
            "units": {"type": "string", "default": "metric", "enum": ["metric", "imperial"]},
        },
    )
    clock = _overlay_descriptor(id="clock", name="Clock")

    repo = SQLiteConfigRepository(":memory:")
    try:
        repo.set_app_config("overlay.plugin_config.weather.units", "imperial")
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            overlay_controller=FakeOverlayController([weather, clock]),
        )
        client = ASGITestClient(app)

        plugins = client.get("/api/overlay/plugins").json()
        assert [p["id"] for p in plugins] == ["clock", "weather"]

        weather_plugin = next(p for p in plugins if p["id"] == "weather")
        assert weather_plugin["has_config"] is True
        assert weather_plugin["config_schema"]["api_key"]["required"] is True
        # The public plugin *list* redacts effective config *values* (they may
        # carry secrets such as the weather api_key); fetch them from the
        # Settings-protected per-plugin endpoint when editing (#756).
        assert "config" not in weather_plugin
        # Schema and layout remain on the public list (needed to render the
        # Settings config editor skeleton without a round-trip).
        assert "config_schema" in weather_plugin
        assert "layout" in weather_plugin

        clock_plugin = next(p for p in plugins if p["id"] == "clock")
        assert clock_plugin["has_config"] is False
        assert "config" not in clock_plugin
    finally:
        repo.close()


def test_get_overlay_plugin_config_404_when_unknown() -> None:
    app = create_app(
        cors_allowed_origins=["*"],
        overlay_controller=FakeOverlayController([_overlay_descriptor(id="clock", name="Clock")]),
    )
    client = ASGITestClient(app)
    response = client.get("/api/overlay/plugins/bogus/config")
    assert response.status_code == 404


def test_get_overlay_plugin_config_returns_effective_config() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        config_schema={
            "api_key": {"type": "string", "required": True},
            "units": {"type": "string", "default": "metric", "enum": ["metric", "imperial"]},
        },
    )
    repo = SQLiteConfigRepository(":memory:")
    try:
        repo.set_app_config("overlay.plugin_config.weather.api_key", "secret")
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            overlay_controller=FakeOverlayController([weather]),
        )
        client = ASGITestClient(app)

        response = client.get("/api/overlay/plugins/weather/config")
        assert response.status_code == 200
        body = response.json()
        assert body["plugin_id"] == "weather"
        assert body["config"] == {"api_key": "secret", "units": "metric"}
    finally:
        repo.close()


def test_put_overlay_plugin_config_validates_and_persists() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        config_schema={
            "api_key": {"type": "string", "required": True},
            "units": {"type": "string", "default": "metric", "enum": ["metric", "imperial"]},
        },
    )
    repo = SQLiteConfigRepository(":memory:")
    try:
        publisher = MagicMock()
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            event_publisher=publisher,
            overlay_controller=FakeOverlayController([weather]),
        )
        client = ASGITestClient(app)

        response = client.put(
            "/api/overlay/plugins/weather/config",
            json={"api_key": "secret", "units": "imperial"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "success"
        assert body["plugin_id"] == "weather"
        assert body["config"] == {"api_key": "secret", "units": "imperial"}

        all_config = repo.get_all_app_config()
        assert all_config["overlay.plugin_config.weather.api_key"] == "secret"
        assert all_config["overlay.plugin_config.weather.units"] == "imperial"

        # a SET_CONFIG event is published so the long-running ConfigService
        # re-persists + publishes OverlayConfigChangedEvent
        from picframe.core.events.dto import Command, CommandEvent

        published = [call.args[0] for call in publisher.publish.call_args_list]
        assert any(
            isinstance(e, CommandEvent)
            and e.command == Command.SET_CONFIG
            and e.payload == {"overlay": {"plugin_config": {"weather": body["config"]}}}
            for e in published
        )
    finally:
        repo.close()


def test_put_overlay_plugin_config_422_on_invalid_payload() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        config_schema={"api_key": {"type": "string", "required": True}},
    )
    repo = SQLiteConfigRepository(":memory:")
    try:
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            overlay_controller=FakeOverlayController([weather]),
        )
        client = ASGITestClient(app)

        response = client.put("/api/overlay/plugins/weather/config", json={"bogus": 1})
        assert response.status_code == 422
    finally:
        repo.close()


def test_put_overlay_plugin_config_404_when_unknown() -> None:
    app = create_app(
        cors_allowed_origins=["*"],
        overlay_controller=FakeOverlayController([_overlay_descriptor(id="clock", name="Clock")]),
    )
    client = ASGITestClient(app)
    response = client.put("/api/overlay/plugins/bogus/config", json={})
    assert response.status_code == 404


def test_get_overlay_plugins_includes_effective_layout() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        position="bottom-left",
        size={"w": 300, "h": 150},
        default_display_mode="persistent",
    )
    repo = SQLiteConfigRepository(":memory:")
    try:
        repo.set_app_config("overlay.plugin_layout.weather.position", "top-right")
        repo.set_app_config("overlay.plugin_layout.weather.idle_hide_seconds", 12.0)
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            overlay_controller=FakeOverlayController([weather]),
        )
        client = ASGITestClient(app)

        plugins = client.get("/api/overlay/plugins").json()
        weather_plugin = next(p for p in plugins if p["id"] == "weather")
        assert weather_plugin["layout"] == {
            "position": "top-right",
            "width": None,
            "height": None,
            "scale": 1.0,
            "display_mode": "persistent",
            "idle_hide_seconds": 12.0,
            "z_order": 0,
        }
    finally:
        repo.close()


def test_get_overlay_plugins_layout_absent_when_no_repo() -> None:
    app = create_app(
        cors_allowed_origins=["*"],
        overlay_controller=FakeOverlayController([_overlay_descriptor(id="clock", name="Clock")]),
    )
    client = ASGITestClient(app)
    plugins = client.get("/api/overlay/plugins").json()
    clock = next(p for p in plugins if p["id"] == "clock")
    # no config repository -> manifest-default layout is computed
    assert clock["layout"]["position"] == "top-right"
    assert clock["layout"]["display_mode"] == "auto_hide"


def test_put_overlay_plugin_layout_validates_and_persists() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    weather = _overlay_descriptor(
        id="weather",
        name="Weather",
        position="bottom-left",
        size={"w": 300, "h": 150},
    )
    repo = SQLiteConfigRepository(":memory:")
    try:
        publisher = MagicMock()
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            event_publisher=publisher,
            overlay_controller=FakeOverlayController([weather]),
        )
        client = ASGITestClient(app)

        response = client.put(
            "/api/overlay/plugins/weather/layout",
            json={"position": "middle-center", "display_mode": "persistent", "z_order": 3},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "success"
        assert body["plugin_id"] == "weather"
        assert body["layout"]["position"] == "middle-center"
        assert body["layout"]["display_mode"] == "persistent"
        assert body["layout"]["z_order"] == 3
        # scale-mode plugin: width/height unused (None), scale defaults to 1.0
        assert body["layout"]["width"] is None
        assert body["layout"]["height"] is None
        assert body["layout"]["scale"] == 1.0

        all_config = repo.get_all_app_config()
        assert all_config["overlay.plugin_layout.weather.position"] == "middle-center"
        assert all_config["overlay.plugin_layout.weather.display_mode"] == "persistent"
        assert all_config["overlay.plugin_layout.weather.z_order"] == 3

        from picframe.core.events.dto import Command, CommandEvent

        published = [call.args[0] for call in publisher.publish.call_args_list]
        # The published SET_CONFIG payload carries the validated (None-dropped)
        # layout, not the effective layout returned in the response body.
        expected_publishable = {
            "position": "middle-center",
            "display_mode": "persistent",
            "z_order": 3,
        }
        assert any(
            isinstance(e, CommandEvent)
            and e.command == Command.SET_CONFIG
            and e.payload == {"overlay": {"plugin_layout": {"weather": expected_publishable}}}
            for e in published
        )
    finally:
        repo.close()


def test_put_overlay_plugin_layout_422_on_invalid_payload() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    repo = SQLiteConfigRepository(":memory:")
    try:
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            overlay_controller=FakeOverlayController(
                [_overlay_descriptor(id="weather", name="Weather")]
            ),
        )
        client = ASGITestClient(app)

        response = client.put(
            "/api/overlay/plugins/weather/layout",
            json={"position": "nowhere"},
        )
        assert response.status_code == 422
    finally:
        repo.close()


def test_put_overlay_plugin_layout_404_when_unknown() -> None:
    app = create_app(
        cors_allowed_origins=["*"],
        overlay_controller=FakeOverlayController([_overlay_descriptor(id="clock", name="Clock")]),
    )
    client = ASGITestClient(app)
    response = client.put("/api/overlay/plugins/bogus/layout", json={})
    assert response.status_code == 404


def test_put_overlay_dock_layout_validates_and_persists() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    repo = SQLiteConfigRepository(":memory:")
    try:
        publisher = MagicMock()
        app = create_app(
            cors_allowed_origins=["*"],
            config_repository=repo,
            event_publisher=publisher,
        )
        client = ASGITestClient(app)

        response = client.put(
            "/api/overlay/dock-layout",
            json={"position": "top-left", "margin": 32, "idle_hide_seconds": 7.5},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "success"
        assert body["dock_layout"] == {
            "position": "top-left",
            "margin": 32,
            "idle_hide_seconds": 7.5,
        }

        all_config = repo.get_all_app_config()
        assert all_config["overlay.dock_layout.position"] == "top-left"
        assert all_config["overlay.dock_layout.margin"] == 32
        assert all_config["overlay.dock_layout.idle_hide_seconds"] == 7.5

        from picframe.core.events.dto import Command, CommandEvent

        published = [call.args[0] for call in publisher.publish.call_args_list]
        expected_publishable = {"position": "top-left", "margin": 32, "idle_hide_seconds": 7.5}
        assert any(
            isinstance(e, CommandEvent)
            and e.command == Command.SET_CONFIG
            and e.payload == {"overlay": {"dock_layout": expected_publishable}}
            for e in published
        )
    finally:
        repo.close()


def test_put_overlay_dock_layout_skips_none_idle_hide_seconds() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    repo = SQLiteConfigRepository(":memory:")
    try:
        app = create_app(cors_allowed_origins=["*"], config_repository=repo)
        client = ASGITestClient(app)

        response = client.put(
            "/api/overlay/dock-layout",
            json={"position": "bottom-center", "margin": 16, "idle_hide_seconds": None},
        )
        assert response.status_code == 200
        body = response.json()
        # None (inherit global) is dropped from the publishable payload but the
        # validated layout returned in the response keeps it.
        assert body["dock_layout"]["idle_hide_seconds"] is None

        all_config = repo.get_all_app_config()
        assert all_config["overlay.dock_layout.position"] == "bottom-center"
        assert all_config["overlay.dock_layout.margin"] == 16
        # None (inherit global) is not stored.
        assert "overlay.dock_layout.idle_hide_seconds" not in all_config
    finally:
        repo.close()


def test_put_overlay_dock_layout_422_on_invalid_payload() -> None:
    from picframe.core.repositories.sqlite_config import SQLiteConfigRepository

    repo = SQLiteConfigRepository(":memory:")
    try:
        app = create_app(cors_allowed_origins=["*"], config_repository=repo)
        client = ASGITestClient(app)

        response = client.put("/api/overlay/dock-layout", json={"position": "nowhere"})
        assert response.status_code == 422
    finally:
        repo.close()


class _FakeEventSubscriber:
    """Captures callbacks registered by the /ws/state handler (mirrors the MQTT
    test double) so we can exercise the overlay-config filtering without a live
    WebSocket transport (httpx ASGITransport does not support ws://)."""

    def __init__(self) -> None:
        self.callbacks: dict[type, list[Any]] = {}

    def subscribe(self, event_type: type, callback: Any) -> None:
        self.callbacks.setdefault(event_type, []).append(callback)

    def unsubscribe(self, event_type: type, callback: Any) -> None:
        if event_type in self.callbacks:
            self.callbacks[event_type] = [
                cb for cb in self.callbacks[event_type] if cb is not callback
            ]


def test_overlay_config_websocket_message_strips_settings_scope_keys() -> None:
    """The public overlay subset pushed to browsers must include public dock
    toggles (visible_plugins/enabled_plugins) but strip settings-scope keys
    (plugin_config with api_keys, plugin_layout, backend) (#765)."""
    from picframe.api.app import overlay_config_websocket_message
    from picframe.core.events.dto import OverlayConfigChangedEvent

    event = OverlayConfigChangedEvent(
        overlay_config={
            "enabled": True,
            "idle_hide_seconds": 5.0,
            "enabled_input_types": ["touch"],
            "enabled_plugins": ["clock"],
            "visible_plugins": ["clock", "weather"],
            "key_bindings": {"prev": ["ArrowLeft"], "next": ["ArrowRight"], "toggle": ["p"]},
            # settings-scope keys that must never reach the browser
            "plugin_config": {"weather": {"api_key": "super-secret-key"}},
            "plugin_layout": {"weather": {"position": "top-right"}},
            "backend": {"shell": "picframe-shell"},
        },
        updated_plugin_id=None,
    )

    msg = overlay_config_websocket_message(event)
    assert msg is not None
    payload = json.loads(msg)
    assert payload["type"] == "OverlayConfigChangedEvent"
    overlay = payload["overlay"]
    # public keys forwarded
    assert overlay["visible_plugins"] == ["clock", "weather"]
    assert overlay["enabled_plugins"] == ["clock"]
    assert overlay["enabled"] is True
    assert overlay["idle_hide_seconds"] == 5.0
    assert overlay["enabled_input_types"] == ["touch"]
    # #777: key_bindings is public (non-sensitive) so it live-syncs to browsers.
    assert overlay["key_bindings"] == {
        "prev": ["ArrowLeft"],
        "next": ["ArrowRight"],
        "toggle": ["p"],
    }
    # settings-scope keys stripped — no secret leakage
    assert "plugin_config" not in overlay
    assert "plugin_layout" not in overlay
    assert "backend" not in overlay
    assert "api_key" not in json.dumps(overlay)


def test_overlay_config_websocket_message_returns_none_when_only_settings_scope() -> None:
    """An event that only touched settings-scope keys (no public key present)
    must forward nothing — the caller should not push an empty message."""
    from picframe.api.app import overlay_config_websocket_message
    from picframe.core.events.dto import OverlayConfigChangedEvent

    event = OverlayConfigChangedEvent(
        overlay_config={
            "plugin_config": {"weather": {"api_key": "super-secret-key"}},
            "backend": {"shell": "picframe-shell"},
        },
        updated_plugin_id="weather",
    )
    assert overlay_config_websocket_message(event) is None


def test_websocket_state_pushes_filtered_overlay_config() -> None:
    """Drive the /ws/state ASGI endpoint by hand (httpx has no ws:// support) to
    verify it subscribes to OverlayConfigChangedEvent on accept and that firing
    the registered callback pushes only the public overlay subset — secrets
    (plugin_config api_key, backend) are stripped (#765)."""
    from picframe.core.events.dto import OverlayConfigChangedEvent

    subscriber = _FakeEventSubscriber()
    app = create_app(cors_allowed_origins=["*"], event_subscriber=subscriber)

    captured: list[dict[str, Any]] = []

    async def drive() -> None:
        incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})

        async def receive() -> dict[str, Any]:
            return await incoming.get()

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "websocket.accept":
                # The subscriptions are registered synchronously right after
                # accept() returns. Defer the trigger to the next loop tick so
                # the endpoint has progressed past the subscribe() calls (it
                # reaches `await asyncio.wait(...)` and yields control).
                loop = asyncio.get_running_loop()

                def trigger() -> None:
                    cb = subscriber.callbacks[OverlayConfigChangedEvent][-1]
                    cb(
                        OverlayConfigChangedEvent(
                            overlay_config={
                                "visible_plugins": ["clock", "weather"],
                                "enabled_plugins": ["clock"],
                                "enabled": True,
                                # settings-scope secrets that must not leak
                                "plugin_config": {"weather": {"api_key": "super-secret"}},
                                "backend": {"shell": "picframe-shell"},
                            }
                        )
                    )

                loop.call_soon(trigger)
            elif message["type"] == "websocket.send":
                captured.append(message)
                # Now that the (only) outbound message is captured, disconnect so
                # the receive loop exits and the endpoint unwinds cleanly.
                await incoming.put({"type": "websocket.disconnect", "code": 1000})

        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "path": "/ws/state",
            "raw_path": b"/ws/state",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "root_path": "",
            "client": ("testclient", 12345),
            "server": ("testserver", 80),
            "app": app,
        }
        try:
            await app(scope, receive, send)
        except WebSocketDisconnect:
            pass

    asyncio.run(drive())

    assert captured, "expected the filtered overlay config message to be pushed"
    payload = json.loads(captured[0]["text"])
    assert payload["type"] == "OverlayConfigChangedEvent"
    overlay = payload["overlay"]
    assert overlay["visible_plugins"] == ["clock", "weather"]
    assert overlay["enabled_plugins"] == ["clock"]
    assert overlay["enabled"] is True
    assert "plugin_config" not in overlay
    assert "backend" not in overlay
    assert "api_key" not in json.dumps(overlay)


def test_overlay_visibility_websocket_message_serializes_on_screen_set() -> None:
    """The runtime on-screen plugin set is forwarded as an ordered id list under
    ``on_screen_plugins`` (#766). Unlike the config push there are no
    settings-scope secrets to strip, so the message is always emitted (even an
    empty list when every panel is auto-hidden)."""
    from picframe.api.app import overlay_visibility_websocket_message
    from picframe.core.events.dto import OverlayVisibilityChangedEvent

    event = OverlayVisibilityChangedEvent(on_screen_plugins=("clock", "weather"))
    msg = overlay_visibility_websocket_message(event)
    assert msg is not None
    payload = json.loads(msg)
    assert payload["type"] == "OverlayVisibilityChangedEvent"
    assert payload["on_screen_plugins"] == ["clock", "weather"]


def test_overlay_visibility_websocket_message_empty_on_screen_set() -> None:
    """Every panel auto-hidden → an empty on-screen list, still emitted (#766)."""
    from picframe.api.app import overlay_visibility_websocket_message
    from picframe.core.events.dto import OverlayVisibilityChangedEvent

    event = OverlayVisibilityChangedEvent(on_screen_plugins=())
    msg = overlay_visibility_websocket_message(event)
    assert msg is not None
    payload = json.loads(msg)
    assert payload["type"] == "OverlayVisibilityChangedEvent"
    assert payload["on_screen_plugins"] == []


def test_websocket_state_pushes_overlay_visibility_event() -> None:
    """Drive the /ws/state ASGI endpoint by hand (httpx has no ws:// support) to
    verify it subscribes to OverlayVisibilityChangedEvent on accept and that
    firing the registered callback pushes the on-screen plugin set to the
    browser (#766)."""
    from picframe.core.events.dto import OverlayVisibilityChangedEvent

    subscriber = _FakeEventSubscriber()
    app = create_app(cors_allowed_origins=["*"], event_subscriber=subscriber)

    captured: list[dict[str, Any]] = []

    async def drive() -> None:
        incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})

        async def receive() -> dict[str, Any]:
            return await incoming.get()

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "websocket.accept":
                loop = asyncio.get_running_loop()

                def trigger() -> None:
                    cb = subscriber.callbacks[OverlayVisibilityChangedEvent][-1]
                    cb(OverlayVisibilityChangedEvent(on_screen_plugins=("clock", "weather")))

                loop.call_soon(trigger)
            elif message["type"] == "websocket.send":
                captured.append(message)
                await incoming.put({"type": "websocket.disconnect", "code": 1000})

        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "path": "/ws/state",
            "raw_path": b"/ws/state",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "root_path": "",
            "client": ("testclient", 12345),
            "server": ("testserver", 80),
            "app": app,
        }
        try:
            await app(scope, receive, send)
        except WebSocketDisconnect:
            pass

    asyncio.run(drive())

    assert captured, "expected the overlay visibility message to be pushed"
    payload = json.loads(captured[0]["text"])
    assert payload["type"] == "OverlayVisibilityChangedEvent"
    assert payload["on_screen_plugins"] == ["clock", "weather"]


class _FakeDisplayPower:
    def __init__(self, on: bool) -> None:
        self.on = on

    def is_on(self) -> bool:
        return self.on


def _drive_state_websocket(app: Any, on_accept: Any, wanted: int) -> list[dict[str, Any]]:
    """Run /ws/state by hand until ``wanted`` messages were sent, then disconnect."""
    captured: list[dict[str, Any]] = []

    async def drive() -> None:
        incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})

        async def receive() -> dict[str, Any]:
            return await incoming.get()

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "websocket.accept":
                asyncio.get_running_loop().call_soon(on_accept)
            elif message["type"] == "websocket.send":
                captured.append(message)
                if len(captured) >= wanted:
                    await incoming.put({"type": "websocket.disconnect", "code": 1000})

        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "path": "/ws/state",
            "raw_path": b"/ws/state",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "root_path": "",
            "client": ("testclient", 12345),
            "server": ("testserver", 80),
            "app": app,
        }
        try:
            await asyncio.wait_for(app(scope, receive, send), timeout=5)
        except WebSocketDisconnect:
            pass

    asyncio.run(drive())
    return captured


def test_display_power_websocket_message() -> None:
    from picframe.api.app import display_power_websocket_message

    assert json.loads(display_power_websocket_message(False)) == {
        "type": "DisplayPowerEvent",
        "power_on": False,
    }


def test_websocket_state_reports_display_off_on_connect() -> None:
    """A browser that connects while the screen is off is told so straight away,
    so the Remote power button turns it on with one press."""
    app = create_app(
        cors_allowed_origins=["*"],
        event_subscriber=_FakeEventSubscriber(),
        display_power=_FakeDisplayPower(on=False),
    )

    captured = _drive_state_websocket(app, lambda: None, wanted=1)

    assert json.loads(captured[0]["text"]) == {"type": "DisplayPowerEvent", "power_on": False}


def test_websocket_state_pushes_display_power_changes() -> None:
    from picframe.core.events.dto import DisplayPowerEvent

    subscriber = _FakeEventSubscriber()
    app = create_app(
        cors_allowed_origins=["*"],
        event_subscriber=subscriber,
        display_power=_FakeDisplayPower(on=True),
    )

    def turn_off() -> None:
        subscriber.callbacks[DisplayPowerEvent][-1](DisplayPowerEvent(power_on=False))

    captured = _drive_state_websocket(app, turn_off, wanted=2)

    payloads = [json.loads(m["text"]) for m in captured]
    assert payloads == [
        {"type": "DisplayPowerEvent", "power_on": True},
        {"type": "DisplayPowerEvent", "power_on": False},
    ]


def test_websocket_state_dispatches_restart_playlist_command() -> None:
    """Drive the /ws/state ASGI endpoint by hand (httpx has no ws:// support) to
    verify an inbound ``{"command": "RESTART_PLAYLIST"}`` frame publishes a
    ``CommandEvent(command=Command.RESTART_PLAYLIST)`` on the event bus (#786).
    """
    publisher = MagicMock()
    app = create_app(cors_allowed_origins=["*"], event_publisher=publisher)

    async def drive() -> None:
        incoming: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        await incoming.put({"type": "websocket.connect"})
        await incoming.put(
            {"type": "websocket.receive", "text": json.dumps({"command": "RESTART_PLAYLIST"})}
        )
        await incoming.put({"type": "websocket.disconnect", "code": 1000})

        async def receive() -> dict[str, Any]:
            return await incoming.get()

        async def send(message: dict[str, Any]) -> None:
            # No outbound messages are expected for an inbound-only command; the
            # disconnect simply lets receive_messages unwind.
            if message["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(code=1000)

        scope: dict[str, Any] = {
            "type": "websocket",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "path": "/ws/state",
            "raw_path": b"/ws/state",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "root_path": "",
            "client": ("testclient", 12345),
            "server": ("testserver", 80),
            "app": app,
        }
        try:
            await app(scope, receive, send)
        except WebSocketDisconnect:
            pass

    asyncio.run(drive())

    from picframe.core.events.dto import Command, CommandEvent

    published = [call.args[0] for call in publisher.publish.call_args_list]
    assert any(
        isinstance(e, CommandEvent) and e.command == Command.RESTART_PLAYLIST for e in published
    ), f"expected RESTART_PLAYLIST command, got {published!r}"


def _ingest_service(
    tmp_path: Path, enabled: bool = True, upload_auth: bool = False
) -> MediaIngestService:
    values = {
        "model.ingest_dir": str(tmp_path / "incoming"),
        "model.pic_dir": str(tmp_path / "Pictures"),
    }
    flags = {"model.ingest_enabled": enabled, "model.ingest_upload_auth": upload_auth}
    config_repository = MagicMock()
    config_repository.get_app_config_bool.side_effect = lambda key, default=False: flags.get(
        key, default
    )
    config_repository.get_app_config.side_effect = lambda key, default=None: values.get(
        key, default
    )
    return MediaIngestService(config_repository, hardware_model="")


def test_api_ingest_jobs_reports_disabled_without_service(client: "ASGITestClient") -> None:
    response = client.get("/api/ingest/jobs")

    assert response.status_code == 200
    assert response.json() == {"enabled": False, "jobs": []}


def test_api_ingest_upload_saves_files_to_incoming_dir(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))

    response = client.post(
        "/api/ingest/upload",
        files=[
            ("files", ("IMG_0001.HEIC", b"photo", "image/heic")),
            ("files", ("clip.mov", b"video", "video/quicktime")),
        ],
    )

    assert response.status_code == 200
    assert response.json() == {"status": "success", "files": ["IMG_0001.HEIC", "clip.mov"]}
    assert (tmp_path / "incoming" / "IMG_0001.HEIC").read_bytes() == b"photo"
    assert (tmp_path / "incoming" / "clip.mov").read_bytes() == b"video"
    assert sorted(p.name for p in (tmp_path / "incoming").iterdir()) == [
        "IMG_0001.HEIC",
        "clip.mov",
    ]


def test_api_ingest_upload_failure_leaves_nothing_behind(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))
    real_copy = app_module.shutil.copyfileobj
    calls = {"count": 0}

    def failing_copy(source: Any, destination: Any, length: int = 0) -> None:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError(28, "No space left on device")
        real_copy(source, destination, length)

    with patch.object(app_module.shutil, "copyfileobj", side_effect=failing_copy):
        response = client.post(
            "/api/ingest/upload",
            files=[
                ("files", ("a.jpg", b"x", "image/jpeg")),
                ("files", ("b.jpg", b"y", "image/jpeg")),
            ],
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "Could not save upload."
    assert list((tmp_path / "incoming").iterdir()) == []
    assert service.get_jobs() == []


def test_api_ingest_upload_reports_files_saved_before_a_queue_failure(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))
    real_complete = service.complete_upload
    calls = {"count": 0}

    def failing_complete(staging_path: str) -> str:
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError(5, "Input/output error")
        return real_complete(staging_path)

    with patch.object(service, "complete_upload", side_effect=failing_complete):
        response = client.post(
            "/api/ingest/upload",
            files=[
                ("files", ("a.jpg", b"x", "image/jpeg")),
                ("files", ("b.jpg", b"y", "image/jpeg")),
            ],
        )

    assert response.status_code == 500
    assert response.json()["detail"] == "Could not save upload. Already saved: a.jpg."
    assert [p.name for p in (tmp_path / "incoming").iterdir()] == ["a.jpg"]


def test_api_ingest_upload_rejects_overlong_name(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))

    response = client.post(
        "/api/ingest/upload", files=[("files", ("a" * 250 + ".jpg", b"x", "image/jpeg"))]
    )

    assert response.status_code == 400


def test_api_ingest_jobs_lists_uploaded_files_without_paths(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))
    client.post("/api/ingest/upload", files=[("files", ("a.jpg", b"x", "image/jpeg"))])

    response = client.get("/api/ingest/jobs")

    assert response.status_code == 200
    assert response.json() == {
        "enabled": True,
        "jobs": [{"filename": "a.jpg", "state": "queued", "message": ""}],
    }


def test_api_ingest_upload_rejects_when_disabled(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path, enabled=False)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))

    response = client.post("/api/ingest/upload", files=[("files", ("a.jpg", b"x", "image/jpeg"))])

    assert response.status_code == 503
    assert not (tmp_path / "incoming").exists()


def test_api_ingest_upload_rejects_batch_with_invalid_name(tmp_path: Path) -> None:
    service = _ingest_service(tmp_path)
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], media_ingest_service=service))

    response = client.post(
        "/api/ingest/upload",
        files=[
            ("files", ("good.jpg", b"x", "image/jpeg")),
            ("files", (".hidden.jpg", b"x", "image/jpeg")),
        ],
    )

    assert response.status_code == 400
    assert "Invalid upload filename" in response.json()["detail"]
    assert list((tmp_path / "incoming").iterdir()) == []


class FakeNetworkManager:
    def __init__(
        self,
        networks: list[WifiNetwork] | None = None,
        error: NetworkError | None = None,
    ) -> None:
        self.networks = networks or []
        self.error = error
        self.connect_calls: list[tuple[str, str | None]] = []

    def status(self) -> NetworkStatus:
        return NetworkStatus(
            connected=True,
            connection="Home",
            device_type="wifi",
            wifi_available=True,
            hostname="picframe.local",
            ip_address="192.168.1.42",
        )

    def scan_wifi(self) -> list[WifiNetwork]:
        if self.error is not None:
            raise self.error
        return self.networks

    def connect_wifi(self, ssid: str, password: str | None = None) -> None:
        self.connect_calls.append((ssid, password))
        if self.error is not None:
            raise self.error


def test_api_network_status_reports_disconnected_without_manager(
    client: "ASGITestClient",
) -> None:
    response = client.get("/api/network/status")

    assert response.status_code == 200
    assert response.json() == {
        "connected": False,
        "connection": None,
        "device_type": None,
        "wifi_available": False,
        "hostname": None,
        "ip_address": None,
    }


def test_api_network_status_reports_active_connection() -> None:
    app = create_app(cors_allowed_origins=["*"], network_manager=FakeNetworkManager())
    client = ASGITestClient(app)

    response = client.get("/api/network/status")

    assert response.json() == {
        "connected": True,
        "connection": "Home",
        "device_type": "wifi",
        "wifi_available": True,
        "hostname": "picframe.local",
        "ip_address": "192.168.1.42",
    }


def test_api_network_wifi_lists_networks() -> None:
    manager = FakeNetworkManager(
        networks=[
            WifiNetwork(ssid="Home", signal=81, secured=True, in_use=True),
            WifiNetwork(ssid="Cafe", signal=40, secured=False),
        ]
    )
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))

    response = client.get("/api/network/wifi")

    assert response.status_code == 200
    assert response.json() == {
        "networks": [
            {"ssid": "Home", "signal": 81, "secured": True, "in_use": True},
            {"ssid": "Cafe", "signal": 40, "secured": False, "in_use": False},
        ]
    }


def test_api_network_wifi_reports_scan_failure() -> None:
    manager = FakeNetworkManager(error=NetworkError("Wi-Fi is disabled"))
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))

    response = client.get("/api/network/wifi")

    assert response.status_code == 503
    assert response.json()["detail"] == "Wi-Fi is disabled"


def test_api_network_wifi_unavailable_without_manager(client: "ASGITestClient") -> None:
    assert client.get("/api/network/wifi").status_code == 503
    response = client.post("/api/network/wifi/connect", json={"ssid": "Home"})
    assert response.status_code == 503


def test_api_network_wifi_connect_passes_credentials() -> None:
    manager = FakeNetworkManager()
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))

    response = client.post(
        "/api/network/wifi/connect", json={"ssid": "Home", "password": "hunter22"}
    )

    assert response.status_code == 200
    assert response.json() == {"status": "success", "message": "Connected to Home."}
    assert manager.connect_calls == [("Home", "hunter22")]


def test_api_network_wifi_connect_reports_failure() -> None:
    manager = FakeNetworkManager(error=NetworkError("Secrets were required, but not provided."))
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))

    response = client.post("/api/network/wifi/connect", json={"ssid": "Home", "password": "x"})

    assert response.status_code == 400
    assert "Secrets were required" in response.json()["detail"]


@pytest.mark.parametrize(
    ("origin", "host", "expected_status"),
    [
        ("http://evil.example", "picframe.local:9000", 403),
        ("null", "picframe.local:9000", 403),
        ("http://picframe.local:9000", "picframe.local:9000", 200),
        ("http://picframe.local:5173", "picframe.local:9000", 200),
        (None, "picframe.local:9000", 200),
    ],
)
def test_api_network_wifi_connect_rejects_cross_site_requests(
    origin: str | None, host: str, expected_status: int
) -> None:
    manager = FakeNetworkManager()
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))
    headers = {"host": host}
    if origin is not None:
        headers["origin"] = origin

    response = client.post(
        "/api/network/wifi/connect", json={"ssid": "Home", "password": "x"}, headers=headers
    )

    assert response.status_code == expected_status
    assert len(manager.connect_calls) == (1 if expected_status == 200 else 0)


def test_api_network_wifi_connect_rejects_empty_ssid() -> None:
    manager = FakeNetworkManager()
    client = ASGITestClient(create_app(cors_allowed_origins=["*"], network_manager=manager))

    response = client.post("/api/network/wifi/connect", json={"ssid": ""})

    assert response.status_code == 422
    assert manager.connect_calls == []


def test_basic_auth_settings_scope_protects_network_routes(tmp_path: Path) -> None:
    resource_paths = ResourcePaths.from_base_dir(tmp_path / "picframe")
    app = create_app(
        cors_allowed_origins=["*"],
        resource_paths=resource_paths,
        auth_store=BasicAuthStore(resource_paths),
        network_manager=FakeNetworkManager(),
    )
    client = ASGITestClient(app)
    client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": "secret"},
    )

    assert client.get("/api/network/status").status_code == 401
    assert client.get("/api/network/wifi").status_code == 401
    assert client.post("/api/network/wifi/connect", json={"ssid": "Home"}).status_code == 401
    assert client.get("/api/network/status", headers=basic_auth()).status_code == 200


def _ingest_auth_client(tmp_path: Path, scope: str, upload_auth: bool) -> "ASGITestClient":
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    html_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=BasicAuthStore(resource_paths),
        media_ingest_service=_ingest_service(tmp_path, upload_auth=upload_auth),
    )
    client = ASGITestClient(app)
    response = client.put(
        "/api/auth/config",
        json={"scope": scope, "username": "admin", "password": "secret"},
    )
    assert response.status_code == 200
    return client


def test_ingest_routes_are_public_under_settings_scope_by_default(tmp_path: Path) -> None:
    client = _ingest_auth_client(tmp_path, "settings", upload_auth=False)

    assert client.get("/upload").status_code == 200
    assert client.get("/api/ingest/jobs").status_code == 200
    response = client.post("/api/ingest/upload", files=[("files", ("a.jpg", b"x", "image/jpeg"))])
    assert response.status_code == 200


def test_ingest_routes_require_auth_when_upload_auth_enabled(tmp_path: Path) -> None:
    client = _ingest_auth_client(tmp_path, "settings", upload_auth=True)
    files = [("files", ("a.jpg", b"x", "image/jpeg"))]

    assert client.get("/upload").status_code == 401
    assert client.get("/api/ingest/jobs").status_code == 401
    assert client.post("/api/ingest/upload", files=files).status_code == 401
    assert not (tmp_path / "incoming").exists()

    assert client.get("/upload", headers=basic_auth()).status_code == 200
    assert client.get("/api/ingest/jobs", headers=basic_auth()).status_code == 200
    response = client.post("/api/ingest/upload", headers=basic_auth(), files=files)
    assert response.status_code == 200
    assert (tmp_path / "incoming" / "a.jpg").read_bytes() == b"x"
    assert client.get("/api/workflow-config").status_code == 200
    assert client.options("/api/ingest/upload").status_code != 401


def test_ingest_upload_auth_has_no_effect_without_password_protection(tmp_path: Path) -> None:
    client = _ingest_auth_client(tmp_path, "none", upload_auth=True)

    assert client.get("/upload").status_code == 200
    assert client.get("/api/ingest/jobs").status_code == 200


class _LibraryFixture:
    def __init__(self, tmp_path: Path, auth_scope: str | None = None) -> None:
        from picframe.core.repositories.sqlite_media import SQLiteMediaRepository

        self.pic_dir = tmp_path / "Pictures"
        self.pic_dir.mkdir()
        self.bin_dir = tmp_path / "DeletedPictures"
        self.cache_dir = tmp_path / "frame-cache"
        self.media_repo = SQLiteMediaRepository(":memory:")
        config = media_config_repo(self.pic_dir)
        self.config = config
        base_lookup = config.get_app_config.side_effect
        overrides = {"model.deleted_pictures": str(self.bin_dir)}
        config.get_app_config.side_effect = lambda key, default=None: overrides.get(
            key, base_lookup(key, default)
        )
        self.publisher = MagicMock()
        self.subscriber = MagicMock()
        base_dir = tmp_path / "picframe"
        html_dir = base_dir / "html"
        html_dir.mkdir(parents=True)
        (html_dir / "index.html").write_text("<h1>Index</h1>")
        resource_paths = ResourcePaths.from_base_dir(base_dir)
        self.app = create_app(
            cors_allowed_origins=["*"],
            event_publisher=self.publisher,
            event_subscriber=self.subscriber,
            config_repository=config,
            media_repository=self.media_repo,
            image_processing_service=FakeImageProcessingService(self.cache_dir),
            html_dir=str(html_dir),
            resource_paths=resource_paths,
            auth_store=BasicAuthStore(resource_paths),
        )
        self.client = ASGITestClient(self.app)
        if auth_scope is not None:
            response = self.client.put(
                "/api/auth/config",
                json={"scope": auth_scope, "username": "admin", "password": "secret"},
            )
            assert response.status_code == 200

    def add(self, name: str, media_type: str = "image", exif_datetime: float = 100.0) -> int:
        path = self.pic_dir / name
        if media_type == "image":
            Image.new("RGB", (800, 600), "green").save(path, format="JPEG")
        else:
            path.write_bytes(b"video-bytes")
        return self.media_repo.add_media_item(
            {
                "filepath": str(path),
                "filename": name,
                "directory_id": 1,
                "media_type": media_type,
                "file_size": path.stat().st_size,
                "last_modified": 1.0,
                "exif_datetime": exif_datetime,
                "width": 800,
                "height": 600,
            }
        )

    def show_on_screen(self, media_id: int) -> None:
        from picframe.core.events.dto import CurrentMediaChangedEvent

        handler = next(
            call.args[1]
            for call in self.subscriber.subscribe.call_args_list
            if call.args[0] is CurrentMediaChangedEvent
            and getattr(call.args[1], "__name__", "") == "track_on_screen_media"
        )
        item = MagicMock()
        item.items = [MagicMock(id=media_id)]
        handler(CurrentMediaChangedEvent(media_item=item))


def test_library_lists_media_newest_first_with_counts(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    older = library.add("older.jpg", exif_datetime=100.0)
    newer = library.add("newer.mp4", media_type="video", exif_datetime=200.0)

    response = library.client.get("/api/library/items")
    videos = library.client.get("/api/library/items?media_type=video")

    assert response.status_code == 200
    body = response.json()
    assert [item["id"] for item in body["items"]] == [newer, older]
    assert body["total"] == 2
    assert body["photo_count"] == 1
    assert body["video_count"] == 1
    assert "filepath" not in body["items"][0]
    assert videos.json()["total"] == 1


def test_library_item_detail_and_missing_item(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("a.jpg")

    response = library.client.get(f"/api/library/items/{media_id}")

    assert response.status_code == 200
    assert response.json()["filename"] == "a.jpg"
    assert response.json()["width"] == 800
    assert library.client.get("/api/library/items/9999").status_code == 404


def test_library_photo_thumbnail_is_small_jpeg(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("a.jpg")

    response = library.client.get(f"/api/library/items/{media_id}/thumbnail?size=100")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == (100, 75)


def test_library_video_thumbnail_uses_cached_first_frame(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("clip.mp4", media_type="video")
    write_cached_video_transition_frames(library.pic_dir / "clip.mp4", library.cache_dir)

    response = library.client.get(f"/api/library/items/{media_id}/thumbnail")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/jpeg"


def test_library_video_thumbnail_missing_before_first_showing(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("clip.mp4", media_type="video")

    response = library.client.get(f"/api/library/items/{media_id}/thumbnail")

    assert response.status_code == 404


def test_library_file_supports_byte_ranges(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("clip.mp4", media_type="video")

    full = library.client.get(f"/api/library/items/{media_id}/file")
    part = library.client.get(f"/api/library/items/{media_id}/file", headers={"Range": "bytes=0-4"})

    assert full.status_code == 200
    assert full.content == b"video-bytes"
    assert part.status_code == 206
    assert part.content == b"video"


def test_library_file_download_is_an_attachment(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("clip.mp4", media_type="video")

    plain = library.client.get(f"/api/library/items/{media_id}/file")
    download = library.client.get(f"/api/library/items/{media_id}/file?download=true")

    assert "content-disposition" not in plain.headers
    assert download.status_code == 200
    assert download.content == b"video-bytes"
    assert download.headers["content-disposition"] == 'attachment; filename="clip.mp4"'


def test_library_download_zips_the_selected_files(tmp_path: Path) -> None:
    import io
    import zipfile

    library = _LibraryFixture(tmp_path)
    clip = library.add("clip.mp4", media_type="video")
    photo = library.add("a.jpg")

    response = library.client.get(
        "/api/library/download", params=[("ids", clip), ("ids", photo), ("ids", clip)]
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    assert "picframe-media.zip" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert archive.namelist() == ["clip.mp4", "a.jpg"]
        assert archive.read("clip.mp4") == b"video-bytes"
        assert archive.read("a.jpg") == (library.pic_dir / "a.jpg").read_bytes()


def test_library_download_rejects_missing_items(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    photo = library.add("a.jpg")

    response = library.client.get("/api/library/download", params=[("ids", photo), ("ids", 999)])

    assert response.status_code == 404


def test_library_zip_names_stay_unique() -> None:
    from picframe.api.app import _zip_arcnames

    names = _zip_arcnames([Path("/a/IMG.jpg"), Path("/b/IMG.jpg"), Path("/c/img.JPG")])

    assert names == ["IMG.jpg", "IMG (1).jpg", "img (2).JPG"]


def test_library_trash_and_restore_round_trip(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("a.jpg")

    trashed = library.client.post("/api/library/trash", json={"media_ids": [media_id]})
    in_bin = library.client.get("/api/library/bin")
    bin_thumb = library.client.get("/api/library/bin/a.jpg/thumbnail")
    restored = library.client.post("/api/library/bin/restore", json={"names": ["a.jpg"]})

    assert trashed.json() == {"trashed": [media_id], "failed": []}
    assert [item["name"] for item in in_bin.json()["items"]] == ["a.jpg"]
    assert in_bin.json()["items"][0]["original_path"] == str(library.pic_dir / "a.jpg")
    assert bin_thumb.status_code == 200
    assert restored.json() == {"restored": ["a.jpg"], "failed": []}
    assert (library.pic_dir / "a.jpg").exists()
    library.publisher.publish.assert_not_called()


def test_library_trash_moves_on_when_item_is_on_screen(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    media_id = library.add("a.jpg")
    library.show_on_screen(media_id)

    library.client.post("/api/library/trash", json={"media_ids": [media_id]})

    published = [call.args[0] for call in library.publisher.publish.call_args_list]
    assert any(getattr(event, "command", None) == Command.NEXT for event in published)


def test_library_trash_rejects_empty_request(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)

    assert library.client.post("/api/library/trash", json={"media_ids": []}).status_code == 422


def test_library_bin_thumbnail_rejects_paths(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    library.bin_dir.mkdir()
    Image.new("RGB", (50, 50)).save(tmp_path / "secret.jpg", format="JPEG")
    Image.new("RGB", (50, 50)).save(library.bin_dir / ".hidden.jpg", format="JPEG")

    # An encoded slash decodes to a different path that no longer matches the
    # route; whatever answers, it must not be the image outside the bin.
    escaped = library.client.get("/api/library/bin/..%2Fsecret.jpg/thumbnail")
    hidden = library.client.get("/api/library/bin/.hidden.jpg/thumbnail")

    assert escaped.headers.get("content-type") != "image/jpeg"
    assert hidden.status_code == 404


def test_library_empty_bin(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path)
    library.client.post("/api/library/trash", json={"media_ids": [library.add("a.jpg")]})

    response = library.client.post("/api/library/bin/empty")

    assert response.json() == {"removed": 1}
    assert library.client.get("/api/library/bin").json()["items"] == []


def test_library_routes_require_settings_password(tmp_path: Path) -> None:
    library = _LibraryFixture(tmp_path, auth_scope="settings")
    media_id = library.add("a.jpg")

    assert library.client.get("/library").status_code == 401
    assert library.client.get("/api/library/items").status_code == 401
    assert library.client.get(f"/api/library/items/{media_id}/thumbnail").status_code == 401
    assert (
        library.client.post("/api/library/trash", json={"media_ids": [media_id]}).status_code == 401
    )
    assert (library.pic_dir / "a.jpg").exists()
    assert library.client.get("/api/library/items", headers=basic_auth()).status_code == 200
    assert library.client.get("/library", headers=basic_auth()).status_code == 200


class _FakeTimeZoneService:
    def __init__(self, error: Exception | None = None) -> None:
        self.zone = "America/Edmonton"
        self.error = error

    def status(self) -> dict[str, Any]:
        return {"timezone": self.zone, "timezones": ["America/Edmonton", "Europe/Berlin"]}

    def set(self, zone: str) -> str:
        if self.error is not None:
            raise self.error
        self.zone = zone
        return zone


def _time_zone_client(tmp_path: Path, service: Any) -> ASGITestClient:
    base_dir = tmp_path / "picframe"
    html_dir = base_dir / "html"
    html_dir.mkdir(parents=True)
    (html_dir / "index.html").write_text("<h1>Index</h1>")
    resource_paths = ResourcePaths.from_base_dir(base_dir)
    app = create_app(
        cors_allowed_origins=["*"],
        html_dir=str(html_dir),
        resource_paths=resource_paths,
        auth_store=BasicAuthStore(resource_paths),
        time_zone_service=service,
    )
    return ASGITestClient(app)


def test_time_zone_can_be_read_and_changed(tmp_path: Path) -> None:
    service = _FakeTimeZoneService()
    client = _time_zone_client(tmp_path, service)

    status = client.get("/api/system/timezone")
    changed = client.put("/api/system/timezone", json={"timezone": "Europe/Berlin"})

    assert status.status_code == 200
    assert status.json()["timezone"] == "America/Edmonton"
    assert "Europe/Berlin" in status.json()["timezones"]
    assert changed.status_code == 200
    assert changed.json()["timezone"] == "Europe/Berlin"
    assert service.zone == "Europe/Berlin"


@pytest.mark.parametrize(
    ("error", "status_code"),
    [("invalid", 400), ("permission", 403), ("other", 503)],
)
def test_time_zone_errors_map_to_status_codes(tmp_path: Path, error: str, status_code: int) -> None:
    from picframe.system_time import InvalidTimeZone, TimeZoneError, TimeZonePermissionError

    exc = {
        "invalid": InvalidTimeZone("Unknown time zone: 'Mars'"),
        "permission": TimeZonePermissionError("not allowed; re-run the installer"),
        "other": TimeZoneError("timedatectl is not available"),
    }[error]
    client = _time_zone_client(tmp_path, _FakeTimeZoneService(error=exc))

    response = client.put("/api/system/timezone", json={"timezone": "Mars"})

    assert response.status_code == status_code
    assert response.json()["detail"] == str(exc)


def test_time_zone_is_behind_the_settings_password(tmp_path: Path) -> None:
    client = _time_zone_client(tmp_path, _FakeTimeZoneService())
    client.put(
        "/api/auth/config",
        json={"scope": "settings", "username": "admin", "password": "secret"},
    )

    assert client.get("/api/system/timezone").status_code == 401
    assert client.put("/api/system/timezone", json={"timezone": "UTC"}).status_code == 401
    assert client.get("/api/system/timezone", headers=basic_auth()).status_code == 200
