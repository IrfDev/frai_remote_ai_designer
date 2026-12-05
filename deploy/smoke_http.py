"""Verify public MCP OAuth end to end without printing credentials."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import secrets
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def smoke(base, callback, key_file):
    opener = build_opener(NoRedirect)
    resource = base + "/mcp"
    address = urlsplit(base)
    origin = f"{address.scheme}://{address.netloc}"

    def http(path, data=None, content=None, bearer=None, *, expected=200):
        url = path if path.startswith(origin + "/") else base + path
        headers = {"Accept": "application/json, text/event-stream", "User-Agent": "Frai-FigCraft-Smoke/1.1"}
        if content:
            headers["Content-Type"] = content
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        request = Request(url, data=data, headers=headers)
        try:
            response = opener.open(request, timeout=20)
        except HTTPError as error:
            response = error
        with response:
            payload = response.read()
            if response.code != expected:
                raise RuntimeError(f"{urlsplit(url).path}: esperaba {expected}, recibí {response.code}.")
            return response.headers, json.loads(payload) if payload and "json" in response.headers.get("Content-Type", "") else payload

    def post_form(url, fields, *, expected=200):
        return http(url, urlencode(fields).encode(), "application/x-www-form-urlencoded", expected=expected)

    def rpc(number, method, params, token, *, expected=200):
        return http("/mcp", json.dumps({
            "jsonrpc": "2.0", "id": number, "method": method, "params": params,
        }).encode(), "application/json", token, expected=expected)

    rpc(0, "tools/list", {}, None, expected=401)
    _, meta = http(origin + "/.well-known/oauth-protected-resource" + address.path + "/mcp")
    assert meta["resource"] == resource
    _, oauth = http(origin + "/.well-known/oauth-authorization-server" + address.path)
    assert oauth["issuer"].rstrip("/") == base
    _, client = http(oauth["registration_endpoint"], json.dumps({
        "redirect_uris": [callback], "client_name": "Frai FigCraft test",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "scope": "figcraft", "token_endpoint_auth_method": "none",
    }).encode(), "application/json", expected=201)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(18)
    headers, _ = http(oauth["authorization_endpoint"] + "?" + urlencode({
        "client_id": client["client_id"], "response_type": "code", "redirect_uri": callback,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "resource": resource, "scope": "figcraft", "state": state,
    }), expected=302)
    login = headers["Location"]
    request_id = parse_qs(urlsplit(login).query)["request"][0]
    _, form = http(login)
    assert b"Conectar Frai FigCraft" in form
    headers, _ = post_form("/oauth/login", {"request": request_id, "key": key_file.read_text().strip()}, expected=303)
    returned = parse_qs(urlsplit(headers["Location"]).query)
    assert returned["state"] == [state]
    token_request = {"grant_type": "authorization_code", "client_id": client["client_id"],
                     "redirect_uri": callback, "code_verifier": verifier, "code": returned["code"][0], "resource": resource}
    _, tokens = post_form(oauth["token_endpoint"], token_request)
    try:
        post_form(oauth["token_endpoint"], token_request, expected=400)
        token = tokens["access_token"]
        _, data = rpc(1, "initialize", {
            "protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "fry-smoke", "version": "1"},
        }, token)
        assert data["result"]["serverInfo"]["name"] == "frai-figcraft"
        _, data = rpc(2, "tools/list", {}, token)
        count = len(data["result"]["tools"])
        _, data = rpc(3, "tools/call", {"name": "design_index", "arguments": {"repo": "studio-web"}}, token)
        rutas = [item["ruta"] for repo in data["result"]["structuredContent"]["repositorios"] for item in repo["archivos"]]
        assert "studio/diseno/frai-studio.figcraft" in rutas, rutas
        _, tokens = post_form(oauth["token_endpoint"], {"grant_type": "refresh_token", "client_id": client["client_id"],
                                                       "refresh_token": tokens["refresh_token"], "resource": resource})
        rpc(4, "tools/list", {}, token, expected=401)
    finally:
        post_form(oauth["revocation_endpoint"], {"client_id": client["client_id"], "token": tokens["access_token"],
                                                "token_type_hint": "access_token", "client_secret": ""})
    rpc(5, "tools/list", {}, tokens["access_token"], expected=401)
    print(f"OAuth/PKCE, Streamable HTTP, Studio y revocación correctos. Herramientas: {count}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("issuer")
    parser.add_argument("--callback", required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    args = parser.parse_args()
    smoke(args.issuer.rstrip("/"), args.callback, args.key_file)
