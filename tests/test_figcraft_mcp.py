from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from figcraft_mcp.backend import DesignError
from figcraft_mcp.service import Service, approved_change
from figcraft_mcp.store import Store, git
from test_catalog import note


ROOT = Path(__file__).resolve().parents[1]


class DesignTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        git(self.repo, "config", "user.email", "tests@example.test")
        git(self.repo, "config", "user.name", "Frai test")
        git(self.repo, "remote", "add", "origin", "https://github.com/Example/demo.git")
        (self.repo / "demo/diseno").mkdir(parents=True)
        (self.repo / "demo/diseno/README.md").write_text("Diseños de prueba")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-qm", "Fixture")
        self.catalog = self.root / "Catalog.md"
        self.catalog.write_text(note() + "\n| design-root | web | demo/diseno/ | verificado | src |\n")
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps({
            "catalog": str(self.catalog),
            "repositories": {"demo": {"checkout": str(self.repo), "writable": True}},
        }))
        self.state = self.root / "state"
        self.service = Service(Store(self.config, self.state))
        self.path = "demo/diseno/new.figcraft"

    def test_catalog_alias_and_exact_roots(self):
        entry = self.service.design_index("vista.test")["repositorios"][0]
        self.assertTrue(entry["escritura"])
        self.assertEqual(entry["carpetas"][0]["ruta"], "demo/diseno/")
        self.assertEqual(entry["archivos"], [])
        with self.assertRaisesRegex(DesignError, "fuera"):
            self.service.design_request("demo", "demo/not-authorized.figcraft", "Test")
        with self.assertRaises(DesignError):
            self.service.design_request("demo", "../new.figcraft", "Test")
        (self.repo / self.path).symlink_to(self.config)
        with self.assertRaisesRegex(DesignError, "enlaces simbólicos"):
            self.service.design_request("demo", self.path, "Test")

    def test_request_retry_and_conflict_comparison(self):
        expected = self.service.design_request("demo", self.path, "Test", "retry")
        self.assertEqual(expected["estado"], "requested")
        self.assertEqual(expected["id"], self.service.design_request("demo", self.path, "Test", "retry")["id"])
        with self.assertRaisesRegex(DesignError, "otra solicitud"):
            self.service.design_request("demo", self.path, "Other", "retry")
        self.assertEqual(self.service.design_requests()["solicitudes"][0]["id"], "retry")
        self.assertEqual(approved_change("A", "B", "C"), "conflict")
        self.assertEqual(approved_change("A", "A", None), "conflict")
        self.assertEqual(approved_change("A", "B", "A"), "send")
        self.assertEqual(approved_change("A", "A", "B"), "pull")

    def test_stdio_contract_validation(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "design_sync", "arguments": {"request_id": "missing", "apply": "yes"}}},
        ]
        result = subprocess.run([str(ROOT / "frai-figcraft-mcp"), "--config", str(self.config),
                                 "--state", str(self.state)], capture_output=True, text=True,
                                input="\n".join(map(json.dumps, requests)) + "\n", timeout=15, check=True)
        init, tools, rejected = map(json.loads, result.stdout.splitlines())
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertIn("design_sync", [item["name"] for item in tools["result"]["tools"]])
        self.assertTrue(rejected["result"]["isError"])

    @unittest.skipUnless(shutil.which("figcraft-cli"), "figcraft-cli no está instalado")
    def test_real_figcraft_round_trip_sync_staging_and_conflict(self):
        s = self.service
        s.design_request("demo", self.path, "Diseñar una caja", "one")
        cmd = {"command": "node.create", "params": {"type": "frame", "name": "Prueba MCP", "width": 400, "height": 200}}
        edited = s.design_edit("one", [cmd])
        self.assertEqual(edited["estado"], "send")
        self.assertFalse((self.repo / self.path).exists())
        self.assertEqual(s.design_sync("one")["accion"], "send")
        self.assertTrue(s.design_sync("one", "send", True)["aplicado"])
        self.assertTrue(s.design_stage("one")["staged"])
        git(self.repo, "commit", "-qm", "Diseño")
        self.assertEqual(s.design_index("demo")["repositorios"][0]["archivos"][0]["ruta"], self.path)
        context = s.design_context("one")
        self.assertIn("Prueba MCP", json.dumps(context, ensure_ascii=False))
        preview = s.design_preview("one")
        self.assertTrue(any(block.get("mimeType") == "image/png" for block in preview["content"]))
        exported = s.design_export_preview("one", "review.png", apply=True)
        self.assertEqual(exported["ruta"], "demo/diseno/png/review.png")
        self.assertTrue((self.repo / exported["ruta"]).read_bytes().startswith(b"\x89PNG"))
        mapped = s.design_code_connect("one", "export")
        self.assertEqual(mapped["direccion"], "export")
        self.assertFalse((self.repo / "demo/diseno/figcraft.connect.json").exists())

        s.design_request("demo", self.path, "Segundo editor", "two")
        s.design_request("demo", self.path, "Tercer editor", "three")
        s.design_edit("one", [dict(cmd, params={**cmd["params"], "name": "One"})])
        s.design_sync("one", "send", True)
        self.assertEqual(s.design_sync("two", "pull", True)["accion"], "pull")
        self.assertEqual(s.design_status("two")["draft_sha256"], s.design_status("one")["draft_sha256"])
        s.design_edit("three", [dict(cmd, params={**cmd["params"], "name": "Three"})])
        before = (self.repo / self.path).read_bytes()
        self.assertEqual(s.design_sync("three", "auto", True)["accion"], "conflict")
        self.assertEqual((self.repo / self.path).read_bytes(), before)
        self.assertEqual(sha256(before).hexdigest(), s.design_status("two")["draft_sha256"])

    @unittest.skipUnless(shutil.which("figcraft-cli"), "figcraft-cli no está instalado")
    def test_real_review_branch_fetch_publish_and_retry(self):
        bare = self.root / "remote.git"
        git(self.repo, "clone", "-q", "--bare", str(self.repo), str(bare))
        git(self.repo, "config", f"url.{bare.as_uri()}.insteadOf", "https://github.com/Example/demo.git")
        config = json.loads(self.config.read_text())
        config["repositories"]["demo"]["publish"] = True
        self.config.write_text(json.dumps(config))
        s = self.service
        self.assertIn("origin/main", s.design_fetch("demo")["ramas_remotas"])
        s.design_request("demo", self.path, "Publicar diseño de prueba", "share")
        s.design_edit("share", [
            {"command": "node.create", "params": {"type": "frame", "name": "Revisión", "width": 250, "height": 100}},
        ])
        (self.repo / "other.md").write_text("Cambios ajenos")
        git(self.repo, "add", "other.md")
        previous_head = git(self.repo, "rev-parse", "HEAD")
        plan = s.design_publish("share")
        self.assertTrue(plan["rama"].startswith("figcraft/share-"))
        self.assertIsNone(plan["commit"])
        sent = s.design_publish("share", apply=True, push=True)
        self.assertTrue(sent["enviado"])
        self.assertEqual(git(bare, "rev-parse", sent["rama"]).decode().strip(), sent["commit"])
        self.assertEqual(git(bare, "diff-tree", "--no-commit-id", "--name-only", "-r", sent["commit"]).decode().strip(), self.path)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), previous_head)
        self.assertEqual(git(self.repo, "diff", "--cached", "--name-only").decode().strip(), "other.md")
        self.assertEqual(s.design_publish("share", apply=True, push=True)["commit"], sent["commit"])
