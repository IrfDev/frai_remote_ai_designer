import base64
from hashlib import sha256
from importlib.util import find_spec
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from deploy.install_pi_nginx import INSTALL_LINE, render_site, render_snippet, wait_for_proxy
from test_catalog import note


ISSUER = "https://ancla.irf.rocks/figcraft"
ORIGIN = "https://ancla.irf.rocks"
RESOURCE = "/figcraft/mcp"
PROTECTED = "/.well-known/oauth-protected-resource/figcraft/mcp"
METADATA = "/.well-known/oauth-authorization-server/figcraft"
CALLBACK = "https://frai.irf.rocks/oauth/clients/mcp:frai-figcraft/callback"


class NginxConfigTests(unittest.TestCase):
    def test_only_adds_one_include_to_ancla(self):
        source = "server {\n    server_name ancla.irf.rocks;\n\n    location / { proxy_pass http://127.0.0.1:18740; }\n}\n"
        configured = render_site(source)
        self.assertEqual(configured.replace(INSTALL_LINE + "\n", ""), source)
        self.assertEqual(render_site(configured), configured)
        snippet = render_snippet("192.0.2.10:18777")
        self.assertIn("location ^~ /figcraft/", snippet)
        self.assertIn(f"location = {PROTECTED}", snippet)
        self.assertIn(f"location = {METADATA}", snippet)
        self.assertNotIn("server_name", snippet)

    def test_missing_or_multiple_hosts_refused(self):
        for original in ["server {}", "    server_name ancla.irf.rocks;\n    server_name ancla.irf.rocks;\n"]:
            with self.assertRaises(ValueError):
                render_site(original)

    def test_readiness_allows_previous_worker_to_finish(self):
        with patch("deploy.install_pi_nginx.proxy_smoke",
                   side_effect=[ValueError("worker aún sirviendo la config anterior"), None]) as probe:
            with patch("deploy.install_pi_nginx.sleep"):
                wait_for_proxy()
        self.assertEqual(probe.call_count, 2)


@unittest.skipUnless(find_spec("mcp"), "requiere requirements-http.txt")
class PiOAuthTests(unittest.TestCase):
    def setUp(self):
        from figcraft_mcp.http import application
        from starlette.testclient import TestClient
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        catalog = root / "source.md"
        catalog.write_text(note())
        config = root / "config.json"
        config.write_text(json.dumps({"catalog": str(catalog), "repositories": {}}))
        self.key = "synthetic-test-key-12345678901234567890"
        app = application(config, root / "designs", root / "oauth", ISSUER, self.key.encode(),
                          (CALLBACK,), bind_port=18777, trusted_peers=("192.0.2.1",))
        self.client = self.enterContext(TestClient(app, base_url=ORIGIN, follow_redirects=False,
                                                   client=("192.0.2.1", 10081)))

    def register(self, callback=CALLBACK):
        return self.client.post("/figcraft/register", json={
            "client_name": "Test", "redirect_uris": [callback], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": "figcraft",
        })

    def rpc(self, name, token=None, params=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if token:
            headers["Authorization"] = "Bearer " + token
        return self.client.post(RESOURCE, headers=headers,
                                json={"jsonrpc": "2.0", "id": 1, "method": name, "params": params or {}})

    def test_namespace_keeps_authentication_and_discovery_separate(self):
        metadata = self.client.get(METADATA).json()
        self.assertEqual(metadata["issuer"], ISSUER)
        self.assertEqual(metadata["registration_endpoint"], ISSUER + "/register")
        self.assertEqual(self.client.get(PROTECTED).json()["resource"], ORIGIN + RESOURCE)
        self.assertEqual(self.client.get("/.well-known/oauth-authorization-server").status_code, 404)
        rejection = self.rpc("tools/list")
        self.assertEqual(rejection.status_code, 401)
        self.assertIn(ORIGIN + PROTECTED, rejection.headers["WWW-Authenticate"])
        self.assertEqual(self.register("https://example.net/callback").status_code, 400)

    def test_pkce_discovery_use_and_revocation(self):
        client = self.register().json()
        verifier = "q" * 50
        challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        response = self.client.get("/figcraft/authorize", params={
            "client_id": client["client_id"], "redirect_uri": CALLBACK, "state": "s", "response_type": "code",
            "code_challenge_method": "S256", "code_challenge": challenge, "resource": ORIGIN + RESOURCE, "scope": "figcraft",
        })
        self.assertEqual(response.status_code, 302)
        login = response.headers["Location"]
        page = self.client.get(login)
        self.assertIn('action="/figcraft/oauth/login"', page.text)
        callback = urlsplit(CALLBACK)
        self.assertIn(f"form-action 'self' {callback.scheme}://{callback.netloc}",
                      page.headers["Content-Security-Policy"])
        response = self.client.post("/figcraft/oauth/login", data={
            "request": parse_qs(urlsplit(login).query)["request"][0], "key": self.key,
        })
        self.assertEqual(response.status_code, 303)
        params = parse_qs(urlsplit(response.headers["Location"]).query)
        self.assertEqual(params["state"], ["s"])
        token_request = {
            "client_id": client["client_id"], "grant_type": "authorization_code", "redirect_uri": CALLBACK,
            "code_verifier": verifier, "resource": ORIGIN + RESOURCE, "code": params["code"][0],
        }
        token = self.client.post("/figcraft/token", data=token_request).json()["access_token"]
        self.assertEqual(self.client.post("/figcraft/token", data=token_request).status_code, 400)
        init = self.rpc("initialize", token, {"protocolVersion": "2025-11-25", "capabilities": {},
                                             "clientInfo": {"name": "test", "version": "1"}})
        self.assertEqual(init.json()["result"]["serverInfo"]["name"], "frai-figcraft")
        names = {item["name"] for item in self.rpc("tools/list", token).json()["result"]["tools"]}
        self.assertIn("design_sync", names)
        revoke = self.client.post("/figcraft/revoke", data={"token": token, "token_type_hint": "access_token",
                                                            "client_id": client["client_id"], "client_secret": ""})
        self.assertEqual(revoke.status_code, 200)
        self.assertEqual(self.rpc("tools/list", token).status_code, 401)
