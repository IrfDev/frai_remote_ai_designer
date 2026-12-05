from contextlib import redirect_stdout
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "frai-catalog"
SPEC = spec_from_loader("frai_catalog", SourceFileLoader("frai_catalog", str(SCRIPT)))
catalog = module_from_spec(SPEC)
SPEC.loader.exec_module(catalog)

DEMO = {
    "Fuentes": [
        ["src", "2026-12-05", "Fixture", "Datos de prueba"],
    ],
    "Repositorios": [
        ["demo", "Example/demo", "git@github.com:Example/demo.git", "main", "demo local", "Owner", "verificado", "src"],
    ],
    "Componentes": [
        ["api", "Catálogo", "demo.example<br>búsqueda", "api", "demo", "demo", "—", "verificado", "parcial", "src"],
        ["web", "Vista", "vista.test", "frontend", "demo", "demo/web", "—", "verificado", "completa", "src"],
        ["mobile", "Cliente móvil", "móvil", "cliente", "—", "—", "App de prueba › Conexiones", "documentado", "parcial", "src"],
    ],
    "Contratos": [
        ["entry", "api", "REST", "/api/items/{id}", "item", "lectura", "demo/api.py", "—", "verificado", "src"],
        ["prefix", "api", "REST", "/api/legacy/*", "—", "lectura", "demo/api.py", "—", "retirado", "src"],
        ["view", "web", "REST", "/api/view", "—", "lectura", "demo/web/index.html", "—", "verificado", "src"],
        ["other", "web", "REST", "/api/items/{id}", "otra ruta", "lectura", "demo/web/index.html", "—", "verificado", "src"],
    ],
    "Consumos": [
        ["web-entry", "web", "entry", "demo/web/index.html", "Abrir el listado", "verificado", "src"],
        ["mobile-view", "mobile", "view", "App › Conexiones", r"Comparar A \| B", "pendiente", "src"],
    ],
    "Propagaciones": [
        ["entry-view", "entry", "view", "Cambia la representación web", "verificado", "src"],
        ["view-entry", "view", "entry", "Ciclo de prueba", "pendiente", "src"],
    ],
    "Despliegues": [
        ["demo-api", "api", "producción", "demo.service", "demo/api.py", "1234567", "2026-12-05", "documentado", "src"],
    ],
    "Datos": [
        ["source", "api", "SQLite", "canónico", "demo.sqlite", "api", "web", "Copia de laboratorio", "Restaurar en laboratorio", "documentado", "src"],
    ],
    "Cobertura": [
        ["mobile-gap", "Rastreo del móvil", "Uso por confirmar", "Owner", "Comprobar uso de prueba", "pendiente", "src"],
    ],
    "Diseños": [],
}


def note():
    lines = [
        "# Demo", "<!-- frai-catalog:v1 -->", "", "```markdown", "## Repositorios", "```", "",
    ]
    for section, schema in catalog.SCHEMA.items():
        columns = schema.split()
        lines.extend([f"## {section}", "", "| " + " | ".join(columns) + " |",
                      "| " + " | ".join("---" for _ in columns) + " |"])
        lines.extend("| " + " | ".join(row) + " |" for row in DEMO[section])
        lines.append("")
    return "\n".join(lines)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "catalog.md"
        self.path.write_text(note(), encoding="utf-8")
        self.tables = catalog.read_catalog(self.path)

    def cli(self, *args):
        return subprocess.run([str(SCRIPT), "--catalog", str(self.path), *args],
                              capture_output=True, text=True, check=False)

    def test_search_by_accent_domain_url_and_wildcard(self):
        for term in ("busqueda", "demo.example", "https://demo.example/", "git@github.com:Example/demo.git",
                     "https://github.com/Example/demo", "/api/legacy/old"):
            with self.subTest(term=term):
                self.assertIn("api", catalog.find(self.tables, term))
        exact = catalog.find(self.tables, "https://demo.example/api/items/17?limit=1")
        self.assertEqual(list(exact), ["api"])
        self.assertEqual(exact["api"][0]["id"], "entry")
        self.assertEqual(set(catalog.find(self.tables, "/api/items/17")), {"api", "web"})

    def test_repo_folder_is_narrowed_to_the_most_specific_component(self):
        self.assertEqual(list(catalog.find(self.tables, "", "demo", "demo/web/index.html")), ["web"])
        self.assertEqual(set(catalog.find(self.tables, "", "example/demo", "demo/")), {"api", "web"})
        self.assertFalse(catalog.find(self.tables, "", "demo", "demo-other"))

    def test_direct_and_transitive_impact_and_cycle(self):
        for flags, count in [([], 1), (["--transitive"], 2)]:
            result = self.cli("impact", "demo.example", "--contract", "entry", "--format", "json", *flags)
            self.assertEqual(result.returncode, 0, result.stderr)
            response = json.loads(result.stdout)
            self.assertEqual(len(response["consumidores"]), count)
            self.assertEqual(response["cobertura"], "parcial")
            self.assertEqual(response["consumidores"][0]["alcance"], "directo")
            if count == 2:
                self.assertEqual(len(response["propagaciones"]), 2)
                self.assertEqual(response["consumidores"][1]["alcance"], "indirecto")
                self.assertEqual(response["consumidores"][1]["consumo"]["prueba"], "Comparar A | B")
                self.assertEqual(response["consumidores"][1]["consumo"]["estado"], "pendiente")

    def test_validation_rejects_broken_references_and_duplicate_relations(self):
        self.path.write_text(note().replace("| mobile | view |", "| missing | view |"), encoding="utf-8")
        with self.assertRaisesRegex(catalog.CatalogError, "hace referencia a missing"):
            catalog.read_catalog(self.path)
        self.path.write_text(note().replace("| mobile-view | mobile | view |",
                                            "| mobile-view | web | entry |"), encoding="utf-8")
        with self.assertRaisesRegex(catalog.CatalogError, "relación duplicada"):
            catalog.read_catalog(self.path)

    def test_mcp_impact_includes_resource_clients_when_requested(self):
        operation = self.tables["Contratos"]["entry"]
        self.tables["Contratos"]["tools"] = {**operation, "id": "tools", "tipo": "MCP", "entrada": "/api/mcp"}
        operation["recurso"] = "tools"
        self.tables["Consumos"]["mobile-tools"] = {
            "id": "mobile-tools", "cliente": "mobile", "contrato": "tools", "estado": "documentado",
        }
        direct = catalog.impact(self.tables, {"api": [operation]}, None, False)
        self.assertEqual([item["contrato"]["id"] for item in direct["consumidores"]], ["entry"])
        indirect = catalog.impact(self.tables, {"api": [operation]}, None, True)
        mobile = next(item for item in indirect["consumidores"] if item["contrato"]["id"] == "tools")
        self.assertEqual((mobile["componente"]["id"], mobile["alcance"]), ("mobile", "indirecto"))

    def test_validation_rejects_invalid_date_and_missing_table(self):
        self.path.write_text(note().replace("2026-12-05", "2026-02-30"), encoding="utf-8")
        self.assertIn("fecha inválida", self.cli("validate").stderr)
        self.path.write_text(note().split("## Cobertura")[0], encoding="utf-8")
        self.assertIn("Falta la tabla Cobertura", self.cli("validate").stderr)

    def test_export_round_trip_and_coverage(self):
        result = self.cli("export")
        file = self.path.with_name("export.md")
        file.write_text(result.stdout, encoding="utf-8")
        self.assertEqual(catalog.read_catalog(file), self.tables)
        coverage = json.loads(self.cli("coverage", "--format", "json").stdout)
        self.assertEqual(coverage["pendientes"]["Consumos"], ["mobile-view"])
        self.assertEqual(set(coverage["componentes_parciales"]), {"api", "mobile"})
        self.assertEqual(coverage["interfaces_sin_diseno"], ["web"])
        self.path.write_text(note() + "\n| web-diseno | api | demo/web/diseno/ | documentado | src |\n", encoding="utf-8")
        covered = json.loads(self.cli("coverage", "--format", "json").stdout)
        self.assertEqual(covered["interfaces_sin_diseno"], [])

    def test_errors_are_distinguishable(self):
        self.assertEqual(self.cli("find", "desconocido").returncode, 1)
        self.assertEqual(self.cli("impact", "demo.example", "--contract", "missing").returncode, 2)
        self.assertEqual(self.cli("find", "--path", "../demo").returncode, 2)

    def test_checkout_checks_git_tree_and_remote(self):
        directory = self.path.parent
        subprocess.run(["git", "init", "-q", str(directory)], check=True)
        def git(*args):
            subprocess.run(["git", "-C", str(directory), *args], check=True)
        git("remote", "add", "origin", "https://github.com/Example/demo.git")
        (directory / "demo/web").mkdir(parents=True)
        (directory / "demo/api.py").touch()
        (directory / "demo/web/index.html").touch()
        git("add", "demo")
        git("-c", "user.name=Catalog Test", "-c", "user.email=test@example.test", "commit", "-qm", "Fixture")
        with redirect_stdout(io.StringIO()):
            catalog.checkouts(self.tables, [f"demo={directory}"])
        (directory / "demo/api.py").unlink()
        git("add", "-u")
        git("-c", "user.name=Catalog Test", "-c", "user.email=test@example.test", "commit", "-qm", "Remove")
        git("remote", "set-url", "origin", "https://github.com/Example/unrelated.git")
        result = self.cli("validate", "--checkout", f"demo={directory}")
        self.assertEqual(result.returncode, 2)
        self.assertIn("falta demo/api.py", result.stderr)
        self.assertIn("origin difiere", result.stderr)


if __name__ == "__main__":
    unittest.main()
