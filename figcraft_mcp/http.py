"""Serve the existing FigCraft tools over authenticated MCP Streamable HTTP."""
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
import argparse
import os
import re

import anyio
from mcp import types
from mcp.server import Server
from mcp.server.auth.routes import create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import AnyHttpUrl
from starlette.applications import Starlette
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route, compile_path

from .oauth import OwnerOAuth, SCOPE
from .server import TOOLS, handle
from .service import Service
from .store import Store


MUTATIONS = {"design_stage", "design_publish", "design_accept", "design_code_connect", "design_export_preview", "design_sync"}


class Endpoint:
    def __init__(self, provider, manager, metadata):
        self.provider = provider
        self.manager = manager
        self.metadata = metadata

    async def __call__(self, scope, receive, send):
        headers = Headers(scope=scope)
        sign, _, value = headers.get("authorization", "").partition(" ")
        token = await self.provider.load_access_token(value) if sign.lower() == "bearer" and value else None
        if not token:
            error = JSONResponse({"error": "authentication_required"}, 401,
                                 headers={"WWW-Authenticate": f'Bearer resource_metadata="{self.metadata}", scope="{SCOPE}"',
                                          "Cache-Control": "no-store"})
            return await error(scope, receive, send)
        await self.manager.handle_request(scope, receive, send)


async def health(_):
    return JSONResponse({"service": "frai-figcraft", "status": "ok"})


def issuer_origin(raw):
    url = urlsplit(raw)
    local = url.hostname in {"localhost", "127.0.0.1"} and url.scheme == "http"
    if not url.hostname or (url.scheme != "https" and not local) or url.username or url.password:
        raise ValueError("El origen público debe ser HTTPS")
    if (url.query or url.fragment or not re.fullmatch(r"(?:/[A-Za-z0-9_-]+)*/?", url.path)):
        raise ValueError("La ruta del issuer solo admite segmentos simples, sin consulta ni fragmento")
    return raw.rstrip("/")


def application(config, state, oauth_state, issuer, key, callbacks=(), write=True, bind_port=18776,
                trusted_peers=()):
    issuer = issuer_origin(issuer)
    address = urlsplit(issuer)
    prefix = address.path
    public_origin = f"{address.scheme}://{address.netloc}"
    resource_metadata = f"/.well-known/oauth-protected-resource{prefix}/mcp"
    provider = OwnerOAuth(issuer, oauth_state, key, callbacks)
    service = Service(Store(config, state))
    tools = types.ListToolsResult(tools=[types.Tool.model_validate(entry) for entry in TOOLS])
    render_limit = anyio.CapacityLimiter(3)

    async def list_tools(_context, _params):
        return tools

    async def call_tool(_context, params):
        args = params.arguments or {}
        if not write and params.name in MUTATIONS and (params.name == "design_stage" or args.get("apply")):
            return types.CallToolResult(isError=True, content=[
                types.TextContent(type="text", text="Esta conexión admite revisión y borradores privados.")])
        packet = {"jsonrpc": "2.0", "method": "tools/call",
                  "params": {"name": params.name, "arguments": args}}
        async with render_limit:
            result = await anyio.to_thread.run_sync(handle, service, packet)
        if "error" in result:
            return types.CallToolResult(isError=True, content=[
                types.TextContent(type="text", text=result["error"]["message"])])
        return types.CallToolResult.model_validate(result["result"])

    server = Server("frai-figcraft", version="1.1.0",
                    instructions="Usa design_index para resolver el repo y la carpeta FigCraft del servicio.",
                    on_list_tools=list_tools, on_call_tool=call_tool)
    security = TransportSecuritySettings(
        allowed_hosts=[address.netloc, f"127.0.0.1:{bind_port}", f"localhost:{bind_port}"],
        allowed_origins=[public_origin],
    )
    manager = StreamableHTTPSessionManager(server, json_response=True, stateless=True,
                                          security_settings=security, max_request_body_size=2 * 1024 * 1024)

    @asynccontextmanager
    async def lifespan(_):
        async with manager.run():
            yield

    routes = create_auth_routes(
        provider, AnyHttpUrl(issuer),
        client_registration_options=ClientRegistrationOptions(enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]),
        revocation_options=RevocationOptions(enabled=True),
    )
    if prefix:
        for route in routes:
            path = route.path + prefix if route.path.startswith("/.well-known/") else prefix + route.path
            route.path = path
            route.path_regex, route.path_format, route.param_convertors = compile_path(path)
    routes += create_protected_resource_routes(AnyHttpUrl(provider.resource), [AnyHttpUrl(issuer)],
                                               scopes_supported=[SCOPE], resource_name="Frai FigCraft")
    routes.extend([
        Route(prefix + "/oauth/login", provider.login, methods=["GET", "POST"]),
        Route(prefix + "/healthz", health, methods=["GET"]),
        Route(prefix + "/mcp", Endpoint(provider, manager, public_origin + resource_metadata),
              methods=["GET", "POST", "DELETE"]),
    ])
    app = Starlette(routes=routes, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[address.hostname, "127.0.0.1", "localhost"],
                       www_redirect=False)
    if trusted_peers:
        app.add_middleware(TrustedPeers, addresses=trusted_peers)
    return app


class TrustedPeers:
    def __init__(self, app, addresses):
        self.app = app
        self.addresses = frozenset(addresses)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (scope.get("client") or ("", 0))[0] not in self.addresses:
            return await PlainTextResponse("Forbidden", 403)(scope, receive, send)
        await self.app(scope, receive, send)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    config_dir = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "frai-figcraft"
    default_state = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "frai-figcraft"
    parser.add_argument("--config", type=Path, default=config_dir / "config.json")
    parser.add_argument("--state", type=Path, default=default_state)
    parser.add_argument("--oauth-state", type=Path, default=default_state / "http")
    parser.add_argument("--key-file", type=Path, default=config_dir / "remote-login.key")
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--callback", action="append", default=[])
    parser.add_argument("--read-only", action="store_true")
    parser.add_argument("--port", type=int, default=18776)
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--trusted-peer", action="append", default=[])
    args = parser.parse_args()
    if args.key_file.stat().st_mode & 0o077:
        parser.error("El archivo de llave requiere permisos 0600")
    key = args.key_file.read_bytes().strip()
    if len(key) < 32:
        parser.error("La llave OAuth debe ser aleatoria y tener al menos 32 bytes")
    if args.bind != "127.0.0.1" and not args.trusted_peer:
        parser.error("Una escucha LAN requiere --trusted-peer para el proxy")
    app = application(args.config, args.state, args.oauth_state, args.issuer, key, args.callback,
                      write=not args.read_only, bind_port=args.port, trusted_peers=args.trusted_peer)
    import uvicorn
    uvicorn.run(app, host=args.bind, port=args.port, access_log=False, proxy_headers=False,
                limit_concurrency=32)


if __name__ == "__main__":
    main()
