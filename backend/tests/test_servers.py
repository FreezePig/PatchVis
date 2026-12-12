"""Service registry and streaming proxy tests, using MockTransport and no sockets."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json

import httpx
import pytest
from starlette.requests import Request

from conftest import API, assert_no_private_config, error, image_array, ok, ref
from patchvis.api.service_routes import ProxyResponse, proxy_request
from patchvis.infrastructure.database import dumps
from patchvis.infrastructure.servers import endpoint_url

TOKEN = "target-secret-token"
ENDPOINT = "https://target.patchvis.test"
SERVICE = {"status": "ok", "service_id": "service-remote", "name": "Remote",
           "capabilities": {"directory_browser": True, "directory_workspaces": True,
                            "slide_extensions": [".svs", ".tif", ".tiff"]}}


@dataclass
class Gateway:
    api: object
    calls: list = field(default_factory=list)
    control: dict = field(default_factory=lambda: {"service": SERVICE, "offline": False, "redirect": False})

    def handler(self, request):
        self.calls.append(request)
        if self.control["offline"]:
            raise httpx.ConnectError("offline", request=request)
        if self.control["redirect"]:
            return httpx.Response(307, headers={"Location": "https://evil.test/token-catcher"})
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": {"code": "authentication_required"}})
        if request.url.path.endswith("/service"):
            return httpx.Response(200, json=self.control["service"], headers={"Set-Cookie": "remote-cookie=secret"})
        return httpx.Response(200, json={"path": request.url.path, "query": str(request.url.query, "ascii"),
            "method": request.method, "body": request.content.decode()}, headers={"Set-Cookie": "do-not-forward=secret",
                "Authorization": f"Bearer {TOKEN}", "X-Secret-Token": TOKEN, "ETag": '"json-tag"'})

    def add(self, **changes):
        return self.api.client.post(f"{API}/servers", json={"name": "Target", "endpoint": ENDPOINT,
                                                           "token": TOKEN, **changes})

    def base(self, record):
        return f"{API}/servers/{record['server_id']}/proxy"


@pytest.fixture
def gateway(api):
    instance = Gateway(api)
    asyncio.run(api.runtime.servers.http.aclose())
    api.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(instance.handler), trust_env=False)
    return instance


def test_registry_secrets_never_appear_in_public_records(gateway):
    assert ok(gateway.api.client.get(f"{API}/servers")) == {"items": [{"server_id": "local", "name": "本地", "kind": "local"}]}
    record = ok(gateway.add())
    assert record == {"server_id": record["server_id"], "name": "Target", "kind": "remote", "endpoint": ENDPOINT,
                      "service_id": SERVICE["service_id"]}
    public = ok(gateway.api.client.get(f"{API}/servers"))
    assert public["items"][1] == record
    assert_no_private_config(public)
    assert TOKEN not in json.dumps(public)
    stored = gateway.api.runtime.db.read(lambda db: db.execute("SELECT token FROM servers").fetchone()[0])
    assert stored == TOKEN
    assert gateway.calls[0].url.path == f"{API}/service"
    assert TOKEN not in str(gateway.calls[0].url)
    # An upstream Set-Cookie during verification must never enter proxy requests.
    assert ok(gateway.api.client.get(gateway.base(record) + "/workspaces"))["method"] == "GET"
    assert all("cookie" not in request.headers for request in gateway.calls)


def test_registration_rejects_bad_auth_old_api_redirect_and_offline(gateway):
    error(gateway.add(token="wrong-token"), 401, "authentication_required")
    gateway.control["service"] = {"service_id": "old-provider"}
    error(gateway.add(), 422, "incompatible_service")
    gateway.control["service"] = {**SERVICE, "capabilities": {**SERVICE["capabilities"], "directory_workspaces": False}}
    error(gateway.add(), 422, "incompatible_service")
    gateway.control["redirect"] = True
    error(gateway.add(), 502, "remote_redirect_disallowed")
    assert not any(request.url.host == "evil.test" for request in gateway.calls)
    gateway.control.update(redirect=False, offline=True)
    error(gateway.add(), 502, "remote_unavailable", retryable=True)
    assert len(ok(gateway.api.client.get(f"{API}/servers"))["items"]) == 1


@pytest.mark.parametrize("endpoint", ["http://example.test", "http://localhost:8000", "http://127.0.0.1.example.test",
    "https://user:password@example.test", "https://example.test?token=bad", "https://example.test#fragment",
    "https://example.test/../private", "https://example.test/%2e%2e", "https://example.test/%252e%252e",
    "https://example.test//api/v1", "https://example.test:bad", "file:///tmp", "https://example.test\\@evil.test",
    "https://example.test/with\nnewline"])
def test_registration_endpoint_boundaries(gateway, endpoint):
    error(gateway.add(endpoint=endpoint), 422, "invalid_endpoint")
    assert gateway.calls == []


@pytest.mark.parametrize("raw,expected", [("http://127.0.0.1:8000/api/v1/", "http://127.0.0.1:8000"),
    ("http://[::1]:8000", "http://[::1]:8000"), ("https://EXAMPLE.test:443/api/v1", "https://example.test"),
    ("https://example.test/prefix/api/v1", "https://example.test/prefix")])
def test_endpoint_canonicalization(raw, expected):
    assert endpoint_url(raw) == expected


def test_reconnect_retains_identity_and_deduplicates_endpoints(gateway):
    first = ok(gateway.add(endpoint=ENDPOINT + "/api/v1/"))
    assert first["endpoint"] == ENDPOINT
    assert ok(gateway.add())["server_id"] == first["server_id"]
    endpoint = f"{API}/servers/{first['server_id']}"
    renamed = ok(gateway.api.client.put(endpoint, json={"name": "Updated", "endpoint": "https://relocated.test/api/v1"}))
    assert renamed["server_id"] == first["server_id"] and renamed["endpoint"] == "https://relocated.test"
    assert gateway.calls[-1].url.host == "relocated.test" and gateway.calls[-1].headers["authorization"] == f"Bearer {TOKEN}"
    error(gateway.api.client.put(endpoint, json={"token": "wrong-token"}), 401, "authentication_required")
    gateway.control["service"] = {**SERVICE, "service_id": "different-provider"}
    error(gateway.api.client.put(endpoint, json={"endpoint": ENDPOINT}), 409, "provider_changed")
    error(gateway.add(endpoint="https://relocated.test"), 409, "provider_changed")
    assert ok(gateway.api.client.get(f"{API}/servers"))["items"][1] == renamed
    error(gateway.api.client.put(f"{API}/servers/local", json={"endpoint": ENDPOINT}), 422, "invalid_server")
    error(gateway.api.client.put(endpoint, json={"token": None}), 422, "invalid_input")


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_proxy_write_rechecks_identity_after_same_endpoint_and_token_are_replaced(gateway, method):
    record = ok(gateway.add())
    base = gateway.base(record)
    def service_checks():
        return sum(request.url.path == f"{API}/service" for request in gateway.calls)
    assert service_checks() == 1
    # A normal tile read reuses the verified connection without a fresh handshake.
    tile = "/workspaces/example/sources/source/slides/slide/versions/v1/zoom_files/9/0_0.jpeg"
    assert gateway.api.client.get(base + tile).status_code == 200
    assert gateway.api.client.head(base + tile).status_code == 200
    assert service_checks() == 1
    # The endpoint and token stay identical while its persistent database identity changes.
    gateway.control["service"] = {**SERVICE, "service_id": "service-after-data-dir-rebuild"}
    before = len(gateway.calls)
    error(gateway.api.client.request(method, base + "/workspaces/example/view-state",
        json={"viewer_mode": "slide"}), 409, "provider_changed")
    attempted = gateway.calls[before:]
    assert len(attempted) == 1 and attempted[0].method == "GET" and attempted[0].url.path == f"{API}/service"
    assert attempted[0].headers["authorization"] == f"Bearer {TOKEN}"
    assert ok(gateway.api.client.get(f"{API}/servers"))["items"][1] == record
    # Once the original service returns, the same saved profile can write again.
    gateway.control["service"] = SERVICE
    before = len(gateway.calls)
    assert gateway.api.client.request(method, base + "/workspaces/example/view-state",
        json={"viewer_mode": "slide"}).status_code == 200
    assert [(request.method, request.url.path) for request in gateway.calls[before:]] == [
        ("GET", f"{API}/service"), (method, f"{API}/workspaces/example/view-state")]


def test_legacy_sources_migrate_once_without_rewriting_or_revealing_config(gateway):
    api = gateway.api
    ws = api.workspace()
    def seed(db):
        for sid, endpoint in (("a", ENDPOINT + "/api/v1"), ("b", ENDPOINT), ("c", "https://other-alias.test")):
            description = {"source_id": sid, "name": "server211·Old workspace", "kind": "patchvis", "provider_service_id": SERVICE["service_id"]}
            config = {"endpoint": endpoint, "token": TOKEN}
            db.execute("INSERT INTO sources VALUES (?,?,?,?)", (ws.wid, sid, dumps(description), dumps(config)))
    api.runtime.db.write(seed)
    before = api.runtime.db.read(lambda db: [tuple(row) for row in db.execute("SELECT * FROM sources ORDER BY rowid")])
    public = ok(api.client.get(f"{API}/servers"))["items"]
    assert len(public) == 2 and public[1]["name"] == "server211" and public[1]["endpoint"] == ENDPOINT
    assert len(gateway.calls) == 0
    again = ok(api.client.get(f"{API}/servers"))["items"]
    assert again == public and TOKEN not in json.dumps(public)
    after = api.runtime.db.read(lambda db: [tuple(row) for row in db.execute("SELECT * FROM sources ORDER BY rowid")])
    assert after == before
    # Migrated records must pass the new authenticated capability check before proxying.
    assert ok(api.client.get(gateway.base(public[1]) + "/workspaces"))["method"] == "GET"
    assert [request.url.path for request in gateway.calls] == [f"{API}/service", f"{API}/workspaces"]


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE", "HEAD", "PATCH"])
def test_proxy_preserves_methods_query_upload_bytes_and_safe_headers(gateway, method):
    record = ok(gateway.add())
    gateway.api.client.cookies.set("browser-secret", "must-not-leave")
    body = b'{"viewer_mode":"slide"}' if method != "HEAD" else b""
    response = gateway.api.client.request(method, gateway.base(record) + "/workspaces?tag=one&tag=two&x=%2F",
        content=body, headers={"Content-Type": "application/json", "Authorization": "Bearer browser-token",
                              "If-None-Match": '"old-tag"', "Origin": "https://browser.test"})
    assert response.status_code == 200
    call = gateway.calls[-1]
    assert call.method == method and call.url.query == b"tag=one&tag=two&x=%2F"
    assert call.content == body
    assert call.headers["authorization"] == f"Bearer {TOKEN}"
    assert call.headers["content-type"] == "application/json" and call.headers["if-none-match"] == '"old-tag"'
    assert not {"cookie", "origin", "x-forwarded-for"} & set(call.headers)
    assert not {"set-cookie", "authorization", "x-secret-token"} & set(response.headers)
    assert response.headers["etag"] == '"json-tag"'
    assert "Cookie" in response.headers["vary"] and "Authorization" in response.headers["vary"]
    assert TOKEN not in response.text
    if method == "HEAD":
        assert response.content == b""
    else:
        assert response.json()["path"] == f"{API}/workspaces"


@pytest.mark.parametrize("path", ["servers", "servers/local/proxy/workspaces", "%73ervers/local/proxy/workspaces",
    "%252e%252e/workspaces", "%2e%2e/workspaces", "http:%2F%2Fevil.test", "workspaces%5C..%5Cservers",
    "workspaces//sources", "workspaces/%2e%2e/servers", "workspaces%00"])
def test_proxy_rejects_urls_traversal_and_recursive_registry(gateway, path):
    record = ok(gateway.add())
    before = len(gateway.calls)
    response = gateway.api.client.get(gateway.base(record) + "/" + path)
    assert response.status_code in {403, 404}, response.text
    assert len(gateway.calls) == before


def test_proxy_and_connection_configuration_obey_local_auth(api_factory):
    with api_factory(api_token="local-secret") as api:
        gateway = Gateway(api)
        asyncio.run(api.runtime.servers.http.aclose())
        api.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(gateway.handler), trust_env=False)
        error(api.client.get(f"{API}/servers"), 401, "authentication_required")
        error(gateway.add(), 401, "authentication_required")
        assert gateway.calls == []
        ok(api.client.post(f"{API}/session", json={"token": "local-secret"}))
        record = ok(gateway.add())
        assert api.client.get(gateway.base(record) + "/workspaces").status_code == 200
        assert gateway.calls[-1].headers["authorization"] == f"Bearer {TOKEN}"
        assert "cookie" not in gateway.calls[-1].headers
        api.client.cookies.clear()
        before = len(gateway.calls)
        error(api.client.get(gateway.base(record) + "/workspaces"), 401, "authentication_required")
        assert len(gateway.calls) == before
        assert api.client.get(gateway.base(record) + "/workspaces", headers={"Authorization": "Bearer local-secret"}).status_code == 200
        assert gateway.calls[-1].headers["authorization"] == f"Bearer {TOKEN}"


def test_proxy_network_failures_and_redirects_are_controlled(gateway):
    record = ok(gateway.add())
    gateway.control["redirect"] = True
    error(gateway.api.client.get(gateway.base(record) + "/workspaces"), 502, "remote_redirect_disallowed")
    gateway.control.update(redirect=False, offline=True)
    error(gateway.api.client.get(gateway.base(record) + "/workspaces"), 502, "remote_unavailable", retryable=True)
    async def timeout(request):
        raise httpx.ReadTimeout("test timeout", request=request)
    asyncio.run(gateway.api.runtime.servers.http.aclose())
    gateway.api.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(timeout))
    error(gateway.api.client.get(gateway.base(record) + "/workspaces"), 504, "remote_timeout", retryable=True)
    error(gateway.api.client.get(f"{API}/servers/local/proxy/workspaces"), 422, "invalid_server")
    error(gateway.api.client.get(f"{API}/servers/missing/proxy/workspaces"), 404, "server_unavailable")


def test_proxy_real_workspace_writes_native_dzi_tiles_etag_and_multipart(api_factory, input_images, tmp_path):
    with api_factory(data_dir=tmp_path / "provider", api_token=TOKEN) as provider:
        provider.client.headers["Authorization"] = f"Bearer {TOKEN}"
        ws = provider.workspace("Provider workspace")
        source = ws.source(input_images.root)
        slide = ws.register(source["source_id"], "slide", "slide.tif")
        with api_factory(data_dir=tmp_path / "gateway") as owner:
            requests = []
            async def bridge(request):
                requests.append(request)
                content = await request.aread()
                headers = {key: value for key, value in request.headers.items() if key in {"authorization", "content-type", "if-none-match"}}
                assert "cookie" not in request.headers
                response = provider.client.request(request.method, request.url.path, params=request.url.params,
                                                   content=content, headers=headers)
                return httpx.Response(response.status_code, content=response.content, headers=response.headers)
            asyncio.run(owner.runtime.servers.http.aclose())
            owner.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(bridge), trust_env=False)
            record = ok(owner.client.post(f"{API}/servers", json={"name": "Provider", "endpoint": ENDPOINT, "token": TOKEN}))
            base = f"{API}/servers/{record['server_id']}/proxy"
            remote_ws = base + f"/workspaces/{ws.wid}"
            assert ok(owner.client.get(base + "/workspaces"))["items"][0]["workspace_id"] == ws.wid
            assert ok(owner.client.put(remote_ws + "/view-state", json={"viewer_mode": "slide"})) == {"viewer_mode": "slide"}
            assert ws.json("GET", "/view-state")["viewer_mode"] == "slide"
            assert ok(owner.client.post(remote_ws + "/collections", json={"name": "Remote write"}))["name"] == "Remote write"
            prefix = remote_ws + f"/sources/{source['source_id']}/slides/{slide['slide_id']}/versions/{slide['content_version']}"
            dzi = owner.client.get(prefix + "/zoom.dzi")
            assert dzi.status_code == 200 and "<Image" in dzi.text and "application/xml" in dzi.headers["content-type"]
            etag = dzi.headers["etag"]
            cached = owner.client.get(prefix + "/zoom.dzi", headers={"If-None-Match": etag})
            assert cached.status_code == 304 and cached.content == b"" and cached.headers["etag"] == etag
            tile = owner.client.get(prefix + "/zoom_files/9/0_0.jpeg")
            image_array(tile, format="JPEG", size=(255, 255))
            tile304 = owner.client.get(prefix + "/zoom_files/9/0_0.jpeg", headers={"If-None-Match": tile.headers["etag"]})
            assert tile304.status_code == 304
            image_array(owner.client.get(prefix + "/thumbnail"))
            region = owner.client.post(remote_ws + "/regions", json={"slide_ref": ref(slide),
                "geometry_l0": {"x": 0, "y": 0, "width": 16, "height": 16}, "sampling": {"output_size_px": [16, 16]}})
            image_array(region, size=(16, 16))
            upload = ok(owner.client.post(remote_ws + "/uploads?kind=asset", files={"file": ("asset.png", (input_images.root / "asset-a.png").read_bytes(), "image/png")}))
            assert upload["metadata"]["pixel_size_px"] == [40, 32]
            assert "multipart/form-data; boundary=" in requests[-1].headers["content-type"]
            assert ws.query()["total"] == 0
            assert ok(owner.client.get(f"{API}/workspaces"))["items"] == []


@pytest.mark.parametrize("failure,status,code", [("large", 422, "incompatible_service"),
    ("timeout", 504, "remote_timeout"), ("json", 422, "incompatible_service")])
def test_service_verification_bounds_metadata_and_closes_failed_stream(api, failure, status, code):
    class VerificationStream(httpx.AsyncByteStream):
        closed = False
        async def __aiter__(self):
            if failure == "timeout":
                raise httpx.ReadTimeout("metadata timeout")
            yield b"x" * (65 * 1024 if failure == "large" else 10)
        async def aclose(self):
            self.closed = True
    stream = VerificationStream()
    asyncio.run(api.runtime.servers.http.aclose())
    api.runtime.servers.http = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, stream=stream)))
    error(api.client.post(f"{API}/servers", json={"name": "Target", "endpoint": ENDPOINT, "token": TOKEN}), status, code)
    assert stream.closed
    assert len(ok(api.client.get(f"{API}/servers"))["items"]) == 1


def test_upload_disconnect_is_cleaned_up_without_starting_a_response():
    async def run():
        class Registry:
            async def connection(self, sid):
                return {}
            async def open_proxy(self, record, method, rest, query, headers, content):
                async for chunk in content:
                    pass
                raise AssertionError("Disconnected upload must not finish")
        incoming = iter([{"type": "http.request", "body": b"partial", "more_body": True}, {"type": "http.disconnect"}])
        async def receive():
            return next(incoming)
        request = Request({"type": "http", "method": "POST", "path": "/", "query_string": b"", "headers": [],
                           "scheme": "http", "server": ("testserver", 80)}, receive)
        response = await proxy_request(request, Registry(), "remote", "workspaces/x/uploads")
        assert response.status_code == 499
    asyncio.run(run())


class TrackedStream(httpx.AsyncByteStream):
    def __init__(self, *, fail=False):
        self.closed = False
        self.fail = fail
        self.iterated = False

    async def __aiter__(self):
        self.iterated = True
        yield b"first"
        if self.fail:
            raise httpx.ReadError("simulated mid-stream failure")
        yield b"second"

    async def aclose(self):
        self.closed = True


@pytest.mark.parametrize("method,status", [("GET", 200), ("HEAD", 200), ("GET", 304)])
def test_streamed_response_closes_preserves_raw_bytes_and_etag(method, status):
    async def run():
        stream = TrackedStream()
        upstream = httpx.Response(status, headers={"ETag": '"stream"', "Content-Type": "image/jpeg",
            "Content-Encoding": "gzip", "Content-Length": "11", "Set-Cookie": "secret=x"}, stream=stream)
        response = ProxyResponse(upstream, method)
        messages = []
        async def receive():
            return {"type": "http.disconnect"}
        async def send(message):
            messages.append(message)
        await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert stream.closed and upstream.is_closed
        assert response.headers["content-encoding"] == "gzip" and response.headers["etag"] == '"stream"'
        assert "set-cookie" not in response.headers
        chunks = b"".join(message.get("body", b"") for message in messages)
        assert chunks == (b"firstsecond" if method == "GET" and status == 200 else b"")
        assert stream.iterated is (method == "GET" and status == 200)
    asyncio.run(run())


@pytest.mark.parametrize("cancel", [True, False])
def test_stream_close_on_browser_cancellation_or_upstream_failure(cancel):
    async def run():
        stream = TrackedStream(fail=not cancel)
        upstream = httpx.Response(200, stream=stream)
        response = ProxyResponse(upstream, "GET")
        async def receive():
            return {"type": "http.disconnect"}
        async def send(message):
            if cancel and message["type"] == "http.response.body":
                raise asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError if cancel else httpx.ReadError):
            await response({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
        assert stream.closed and upstream.is_closed
    asyncio.run(run())


@pytest.mark.parametrize("during_verification", [False, True])
def test_preheader_disconnect_cancels_pending_upstream_request(during_verification):
    async def run():
        cancelled = asyncio.Event()
        class Registry:
            async def connection(self, sid):
                if during_verification:
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cancelled.set()
                return {}
            async def open_proxy(self, *args):
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
        async def receive():
            return {"type": "http.disconnect"}
        request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": [],
                           "scheme": "http", "server": ("testserver", 80)}, receive)
        response = await proxy_request(request, Registry(), "remote", "workspaces")
        assert response.status_code == 499 and cancelled.is_set()
    asyncio.run(run())
