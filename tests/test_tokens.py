"""Tokens del código: variables CSS, modos, estilos de texto y auditoría."""
import unittest

from figcraft_mcp import tokens as T
from figcraft_mcp.audit import audit

CSS = b"""
:root { --bg: #f7f3ea; --ink: rgb(29, 26, 20); --accent: var(--ink); --radius: 14px; --gap: 1.5rem;
        --sans: "Missing Sans", serif; }
@media (prefers-color-scheme: dark) { :root { --bg: #15130f; --ink: hsl(40, 20%, 90%); } }
body.app-tv { --bg: #000; }
.card { background: var(--bg); border-radius: var(--radius); padding: 8px; --local: 1px; }
.card.big { box-shadow: 0 1px 2px #0003; }
h1 { font-family: var(--sans); font-size: 2rem; font-weight: 700; line-height: 1.25; letter-spacing: -0.02em; }
@media (max-width: 600px) { h1 { font-size: 20px; } }
@font-face { font-family: "Pixel"; src: url(/fonts/pixel.woff2); }
"""


class TokensTests(unittest.TestCase):
    def setUp(self):
        self.tokens = T.Tokens("demo").add([("ui/style.css", CSS)])

    def test_modes_names_and_types(self):
        self.assertEqual(self.tokens.modes, ["light", "dark", "app-tv"])
        kinds = {row["nombre"]: row["tipo"] for row in self.tokens.variables()}
        self.assertEqual(kinds, {"bg": "color", "ink": "color", "accent": "color", "radius": "number",
                                 "gap": "number", "sans": "string"})
        self.assertEqual(T.to_number("1.5rem"), 24)
        self.assertTrue(any("variables locales" in warning for warning in self.tokens.warnings))

    def test_import_document_keeps_css_names_aliases_and_modes(self):
        document = self.tokens.import_document()
        variables = {item["name"]: item for item in document["meta"]["variables"].values()}
        self.assertEqual(variables["bg"]["codeSyntax"], {"WEB": "var(--bg)"})
        self.assertEqual(variables["accent"]["valuesByMode"]["m1"]["type"], "VARIABLE_ALIAS")
        self.assertAlmostEqual(variables["bg"]["valuesByMode"]["m3"]["r"], 0)
        self.assertIn("sans/family", variables)

    def test_text_styles_skip_responsive_rules(self):
        styles = self.tokens.text_styles()
        self.assertEqual(len(styles), 1)
        value = styles[0]["value"]
        self.assertEqual((value["fontSize"], value["fontWeight"], value["lineHeight"], value["letterSpacing"]),
                         (32, 700, 40, -0.64))
        self.assertEqual(styles[0]["variable_familia"], "sans/family")
        self.assertEqual(self.tokens.faces[0]["familia"], "Pixel")

    def test_components_need_usage_in_code(self):
        found = self.tokens.components([("ui/app.js", b"el.className = 'card big'")])
        self.assertEqual([(item["clase"], item["variantes"]) for item in found], [("card", ["big"])])

    def test_audit_reports_literals_and_missing_variables(self):
        native = {"variables": {"collections": [{"id": "C", "name": "demo", "modes": [{"id": "M", "name": "light"}]}],
                                "variables": [{"id": "V", "collection": "C", "name": "bg", "resolvedType": "color",
                                               "values": {"M": {"type": "color", "value": {"r": 0.9686, "g": 0.9529, "b": 0.9176, "a": 1}}}}]},
                  "nodes": {"1": {"id": 1, "type": "page"},
                            "2": {"id": 2, "type": "frame", "parent": 1, "name": "01 Inicio", "width": 390, "height": 844,
                                  "fills": [{"type": "solid", "color": {"r": 0.0824, "g": 0.0745, "b": 0.0588, "a": 1}}]},
                            "3": {"id": 3, "type": "text", "parent": 2, "style": {"font_family": "Comic"}}}}
        report = audit(native, self.tokens, ["DejaVu Serif"])
        self.assertIn("ink", report["variables_faltantes"])
        self.assertEqual(report["pinturas"]["literal_corregible"], 1)
        self.assertEqual(report["correcciones"][0]["params"]["variable"], "bg")
        self.assertEqual(report["correcciones"][1]["command"], "variable.setMode")
        self.assertEqual(report["fuentes"]["fuera_del_sistema"], {"Comic": 1})
        self.assertFalse(report["alineado"])


if __name__ == "__main__":
    unittest.main()


class ShorthandAndHexTests(unittest.TestCase):
    def test_six_digit_hex_is_not_cut_and_font_shorthand_counts(self):
        from figcraft_mcp import tokens as T
        self.assertEqual(T.HEX.findall("a:#1c1c1c b:#abc c:#11223344 d:#12345"), ["1c1c1c", "abc", "11223344"])
        styles = T.Tokens("demo")
        styles.add([("demo.css", b":root{--sans: Arial, sans-serif} .title{font: 700 20px/1.5 var(--sans)}")])
        found = [entry for entry in styles.text_styles() if entry["name"] == ".title"]
        self.assertEqual(len(found), 1)
        self.assertEqual((found[0]["value"]["fontSize"], found[0]["value"]["fontWeight"], found[0]["value"]["lineHeight"]),
                         (20, 700, 30))


class ModeFontTests(unittest.TestCase):
    def test_font_stacks_per_mode_and_calc_shorthand(self):
        from figcraft_mcp import tokens as T
        styles = T.Tokens("demo")
        styles.add([("demo.css", b":root{--font: Arial, sans-serif} body.app-x{--font: 'JetBrains Mono', monospace}"
                                 b" .app-x .t{font: 900 calc(2 * var(--u))/1 'Orbitron', sans-serif}")])
        stacks = styles.stacks()
        self.assertIn("var(--font) · app-x", stacks)
        self.assertIn("'Orbitron', sans-serif", stacks)
        self.assertEqual(set(styles.family_variables()), {"font"})
