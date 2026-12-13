"""Local connection registry. Secrets remain in SQLite and outbound Bearer headers."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import sqlite3
from urllib.parse import unquote, urlsplit

import anyio
import httpx

from patchvis.domain.errors import AppError
from patchvis.infrastructure.database import loads
from patchvis.infrastructure.resources import new_id

LOCAL_SERVER = {"server_id": "local", "name": "本地", "kind": "local"}


def endpoint_url(raw):
    if not isinstance(raw, str) or not raw or len(raw) > 2048 or any(ord(c) < 33 for c in raw) or "\\" in raw:
        raise AppError("invalid_endpoint", "Use an absolute HTTPS service endpoint", 422)
    try:
        parts = urlsplit(raw)
        port = parts.port
        host = parts.hostname
    except ValueError as exc:
        raise AppError("invalid_endpoint", "Invalid service endpoint", 422) from exc
    if not host or parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise AppError("invalid_endpoint", "Endpoint must not contain credentials, query or fragment", 422)
    loopback = False
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    if parts.scheme != "https" and not (parts.scheme == "http" and loopback):
        raise AppError("invalid_endpoint", "Use HTTPS; HTTP is allowed only for literal loopback addresses", 422)
    path = parts.path.rstrip("/")
    decoded = unquote(path)
    if decoded != path or any(part in {".", ".."} for part in path.split("/")) or "//" in path:
        raise AppError("invalid_endpoint", "Endpoint path must not contain escapes or traversal", 422)
    if path.endswith("/api/v1"):
        path = path[:-7]
    authority = f"[{host}]" if ":" in host else host
    if port is not None:
        authority += f":{port}"
    try:
        return str(httpx.URL(f"{parts.scheme}://{authority}{path}")).rstrip("/")
    except httpx.InvalidURL as exc:
        raise AppError("invalid_endpoint", "Invalid service endpoint", 422) from exc


def api_base(endpoint):
    return endpoint + "/api/v1"


def proxy_path(rest):
    if (not rest or rest.startswith("/") or any(c in rest for c in "\\%?#:")
            or any(ord(c) < 32 for c in rest) or any(part in {"", ".", ".."} for part in rest.split("/"))):
        raise AppError("invalid_proxy_path", "Proxy path must be a relative API path without traversal", 403)
    if rest.split("/", 1)[0].casefold() == "servers":
        raise AppError("invalid_proxy_path", "Service registries and nested service proxies cannot be proxied", 403)
    if rest.casefold() == "filesystem/pick":
        raise AppError("invalid_proxy_path", "Native dialogs require the local service", 403)
    return rest


class ServerRegistry:
    def __init__(self, db):
        self.db = db
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(60, connect=5, pool=5),
                                     limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
                                     follow_redirects=False, trust_env=False)
        self.migrate()

    async def close(self):
        await self.http.aclose()

    @staticmethod
    def _public(row):
        return {"server_id": row["server_id"], "name": row["name"], "kind": "remote",
                "endpoint": row["endpoint"], "service_id": row["service_id"]}

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not name.strip() or len(name) > 200:
            raise AppError("invalid_input", "Connection name must contain 1..200 characters", 422)
        return name.strip()

    @staticmethod
    def _token(token):
        if not isinstance(token, str) or len(token) > 8192 or any(ord(c) < 32 or ord(c) > 126 for c in token):
            raise AppError("invalid_input", "Token must be a single ASCII header value", 422)
        return token

    def migrate(self):
        # No network on startup. Existing provider identity is retained and its
        # modern /service capabilities are verified before its first proxy use.
        rows = self.db.read(lambda db: db.execute("SELECT description,config FROM sources "
            "WHERE json_extract(description,'$.kind')='patchvis' ORDER BY rowid").fetchall())
        candidates = []
        for row in rows:
            description, config = loads(row["description"]), loads(row["config"])
            service_id = description.get("provider_service_id")
            if not isinstance(service_id, str) or not service_id:
                continue
            try:
                endpoint = endpoint_url(config.get("endpoint"))
                token = self._token(config.get("token", ""))
                raw_name = description.get("name")
                name = self._name((raw_name if isinstance(raw_name, str) and raw_name else urlsplit(endpoint).hostname).split("·", 1)[0])
            except AppError:
                continue
            candidates.append((new_id("server"), name, endpoint, token, service_id))
        if candidates:
            self.db.write(lambda db: db.executemany("INSERT OR IGNORE INTO servers "
                "(server_id,name,endpoint,token,service_id,verified) VALUES (?,?,?,?,?,0)", candidates))

    def list(self):
        self.migrate()
        return [dict(LOCAL_SERVER), *self.db.read(lambda db: [self._public(row) for row in db.execute(
            "SELECT server_id,name,endpoint,service_id FROM servers ORDER BY rowid")])]

    def _private(self, sid):
        if sid == "local":
            raise AppError("invalid_server", "The built-in local service uses /api/v1 directly", 422)
        row = self.db.read(lambda db: db.execute("SELECT * FROM servers WHERE server_id=?", (sid,)).fetchone())
        if row is None:
            raise AppError("server_unavailable", "Service connection does not exist", 404)
        return dict(row)

    async def _send(self, request, *, stream=False):
        try:
            # Requests are constructed directly, avoiding the client's cookie jar
            # and every browser-supplied authentication header.
            return await self.http.send(request, stream=stream, follow_redirects=False)
        except httpx.TimeoutException as exc:
            raise AppError("remote_timeout", "Remote service request timed out", 504, True) from exc
        except httpx.HTTPError as exc:
            raise AppError("remote_unavailable", "Remote service is unreachable", 502, True) from exc

    async def verify(self, endpoint, token, expected=None):
        response = await self._send(httpx.Request("GET", api_base(endpoint) + "/service",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}), stream=True)
        try:
            if response.status_code in {401, 403}:
                raise AppError("authentication_required", "Remote service access token was rejected", 401)
            if response.is_redirect:
                raise AppError("remote_redirect_disallowed", "Remote service redirects are not allowed", 502)
            if response.status_code != 200:
                raise AppError("incompatible_service", "Endpoint does not expose the current PatchVis service API", 422)
            payload = bytearray()
            async for chunk in response.aiter_bytes():
                payload.extend(chunk)
                if len(payload) > 64 * 1024:
                    raise AppError("incompatible_service", "Remote service metadata exceeds the size limit", 422)
            try:
                body = json.loads(payload)
            except ValueError as exc:
                raise AppError("incompatible_service", "Remote service returned invalid service metadata", 422) from exc
            capabilities = body.get("capabilities") if isinstance(body, dict) else None
            sid = body.get("service_id") if isinstance(body, dict) else None
            if (not isinstance(sid, str) or not sid or len(sid) > 200 or body.get("status") != "ok"
                    or not isinstance(capabilities, dict) or capabilities.get("directory_browser") is not True
                    or capabilities.get("directory_workspaces") is not True
                    or not isinstance(capabilities.get("slide_extensions"), list)):
                raise AppError("incompatible_service", "Remote service lacks directory workspace capabilities", 422)
            if expected is not None and not hmac.compare_digest(sid.encode(), expected.encode()):
                raise AppError("provider_changed", "This endpoint belongs to a different service; create a new connection", 409)
            return sid
        except httpx.TimeoutException as exc:
            raise AppError("remote_timeout", "Remote service metadata request timed out", 504, True) from exc
        except httpx.HTTPError as exc:
            raise AppError("remote_unavailable", "Remote service metadata is unavailable", 502, True) from exc
        finally:
            with anyio.CancelScope(shield=True):
                await response.aclose()

    async def add(self, body):
        name, endpoint, token = self._name(body["name"]), endpoint_url(body["endpoint"]), self._token(body["token"])
        sid = await self.verify(endpoint, token)
        def save(db):
            old = db.execute("SELECT * FROM servers WHERE endpoint=? OR service_id=?", (endpoint, sid)).fetchall()
            if old:
                if len(old) != 1 or old[0]["service_id"] != sid:
                    raise AppError("provider_changed", "Endpoint is already bound to another service", 409)
                server_id = old[0]["server_id"]
                db.execute("UPDATE servers SET name=?,endpoint=?,token=?,verified=1 WHERE server_id=?",
                           (name, endpoint, token, server_id))
            else:
                server_id = new_id("server")
                db.execute("INSERT INTO servers VALUES (?,?,?,?,?,1)", (server_id, name, endpoint, token, sid))
            return self._public({"server_id": server_id, "name": name, "endpoint": endpoint, "service_id": sid})
        return await asyncio.to_thread(self.db.write, save)

    async def update(self, server_id, body):
        old = await asyncio.to_thread(self._private, server_id)
        if any(value is None for value in body.values()):
            raise AppError("invalid_input", "Connection fields cannot be null", 422)
        name = self._name(body.get("name", old["name"]))
        endpoint = endpoint_url(body.get("endpoint", old["endpoint"]))
        token = self._token(body.get("token", old["token"]))
        sid = await self.verify(endpoint, token, old["service_id"])
        def save(db):
            current = db.execute("SELECT * FROM servers WHERE server_id=?", (server_id,)).fetchone()
            if not current or dict(current) != old:
                raise AppError("server_conflict", "Connection changed while reconnecting; retry", 409, True)
            try:
                db.execute("UPDATE servers SET name=?,endpoint=?,token=?,verified=1 WHERE server_id=?",
                           (name, endpoint, token, server_id))
            except sqlite3.IntegrityError as exc:
                raise AppError("server_conflict", "Endpoint is already used by another connection", 409) from exc
            return self._public({"server_id": server_id, "name": name, "endpoint": endpoint, "service_id": sid})
        return await asyncio.to_thread(self.db.write, save)

    async def connection(self, server_id):
        record = await asyncio.to_thread(self._private, server_id)
        if not record["verified"]:
            await self.verify(record["endpoint"], record["token"], record["service_id"])
            # Do not let a concurrent reconnect mark different credentials verified.
            await asyncio.to_thread(self.db.write, lambda db: db.execute(
                "UPDATE servers SET verified=1 WHERE server_id=? AND endpoint=? AND token=? AND service_id=?",
                (server_id, record["endpoint"], record["token"], record["service_id"])))
        return record

    async def open_proxy(self, record, method, rest, query, headers, content):
        target = httpx.URL(api_base(record["endpoint"]) + "/" + proxy_path(rest)).copy_with(query=query)
        if method.upper() in {"POST", "PUT", "DELETE", "PATCH"}:
            # A saved endpoint can be rebuilt with the same token and a new
            # data directory. Check its persistent identity before each write;
            # GET/HEAD image traffic does not pay for another handshake.
            await self.verify(record["endpoint"], record["token"], record["service_id"])
        headers = {**headers, "Authorization": f"Bearer {record['token']}", "X-PatchVis-Proxy": "1"}
        response = await self._send(httpx.Request(method, target, headers=headers, content=content), stream=True)
        if response.is_redirect and response.status_code != 304:
            await response.aclose()
            raise AppError("remote_redirect_disallowed", "Remote service redirects are not allowed", 502)
        return response
