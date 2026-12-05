"""Sistema de diseño del código: variables CSS, tipografía y componentes para alinear los .figcraft.

Lee el CSS de la app (archivos .css o bloques <style> de un .html) y produce:
- una colección de variables con los mismos nombres que las propiedades personalizadas (--bg → bg),
  sus modos (:root, prefers-color-scheme: dark, body.<clase>, [data-theme=x]) y codeSyntax WEB var(--bg);
- estilos de texto de las reglas con font-size, con la familia que fry dibuja para cada pila;
- candidatos a componente: clases con caja propia que el código usa.
"""
import colorsys
import functools
import json
import re
import subprocess
from pathlib import Path

GENERIC = {"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "ui-sans-serif", "ui-serif",
           "ui-monospace", "ui-rounded", "emoji", "math", "fangsong", "-apple-system", "blinkmacsystemfont"}
NAMED = {"white": "#ffffff", "black": "#000000", "transparent": "#00000000", "red": "#ff0000", "green": "#008000",
         "blue": "#0000ff", "gray": "#808080", "grey": "#808080", "orange": "#ffa500", "yellow": "#ffff00",
         "purple": "#800080", "silver": "#c0c0c0", "currentcolor": None}
HEX = re.compile(r"#([0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3,4})(?![0-9a-fA-F])")
FUNC = re.compile(r"(rgba?|hsla?)\(([^()]*)\)", re.I)
ALIAS = re.compile(r"var\(\s*--([\w-]+)\s*(?:,[^()]*)?\)")
NUMBER = re.compile(r"(-?\d*\.?\d+)(px|rem)?")
BOX = {"background", "background-color", "border", "border-radius", "padding", "box-shadow", "border-color", "outline"}
WEIGHTS = {"normal": 400, "bold": 700, "lighter": 300, "bolder": 700}
MAX_STYLES = 60
FONT_NAME = re.compile(r"(^|-)(sans|serif|mono|font|family|display|heading|body)($|-)", re.I)
MAX_COMPONENTS = 40


class TokenError(ValueError):
    pass


def css_from(path, data):
    text = data.decode("utf-8", errors="replace")
    if path.suffix.lower() in {".html", ".htm"}:
        text = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", text, re.S | re.I))
    return re.sub(r"/\*.*?\*/", "", text, flags=re.S)


def split_top(text, separator):
    parts, depth, quote, current = [], 0, None, []
    for char in text:
        if quote:
            quote = None if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == separator and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
    parts.append("".join(current))
    return [part.strip() for part in parts if part.strip()]


def rules(text, media=(), origin=""):
    """(media, selector, declarations, origin) de cada regla, entrando en @media/@supports/@layer."""
    index, found = 0, []
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            break
        prelude = text[index:start].strip()
        depth, cursor = 1, start + 1
        while cursor < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[cursor], 0)
            cursor += 1
        body = text[start + 1:cursor - 1]
        index = cursor
        prelude = prelude.split(";")[-1].strip()
        lowered = prelude.lower()
        if lowered.startswith(("@media", "@supports", "@layer", "@container")):
            found.extend(rules(body, media + (lowered,), origin))
        elif lowered.startswith("@font-face"):
            found.append((media, "@font-face", declarations(body), origin))
        elif lowered.startswith("@"):
            continue
        else:
            found.append((media, prelude, declarations(body), origin))
    return found


def declarations(body):
    result = []
    for item in split_top(body, ";"):
        if ":" in item:
            name, value = item.split(":", 1)
            value = re.sub(r"\s*!important\s*$", "", value.strip())
            result.append((name.strip(), value))
    return result


def mode_of(selector, media):
    """Nombre de modo si el selector define tokens globales; None si son tokens de un componente."""
    dark = any("prefers-color-scheme" in item and "dark" in item for item in media)
    light = any("prefers-color-scheme" in item and "light" in item for item in media)
    if any("prefers-color-scheme" not in item for item in media):
        return None
    names = set()
    for item in split_top(selector, ","):
        item = re.sub(r"\s+", " ", item.strip())
        if item in {":root", "html", "body", ":root:root", "html:root"}:
            names.add("dark" if dark else "light" if light else "default")
            continue
        match = re.fullmatch(r"(?::root|html|body)?\[data-(?:theme|mode|scheme|app)=[\"']?([\w-]+)[\"']?\]", item)
        match = match or re.fullmatch(r"(?::root|html|body)\.([\w-]+)", item)
        match = match or re.fullmatch(r"\.(theme-[\w-]+|dark|light)", item)
        if not match:
            return None
        names.add(match.group(1))
    return names.pop() if len(names) == 1 else None


def to_rgba(value):
    value = value.strip()
    if value.lower() in NAMED:
        value = NAMED[value.lower()]
        if value is None:
            return None
    match = HEX.fullmatch(value)
    if match:
        digits = match.group(1)
        if len(digits) in (3, 4):
            digits = "".join(c * 2 for c in digits)
        channels = [int(digits[i:i + 2], 16) / 255 for i in range(0, len(digits), 2)]
        return dict(zip("rgba", channels + [1.0] * (4 - len(channels))))
    match = FUNC.fullmatch(value)
    if not match:
        return None
    kind = match.group(1).lower()
    items = [item for item in re.split(r"[\s,/]+", match.group(2).strip()) if item]
    if len(items) not in (3, 4):
        return None

    def amount(item, scale):
        return float(item[:-1]) / 100 if item.endswith("%") else float(item) / scale

    try:
        alpha = amount(items[3], 1) if len(items) == 4 else 1.0
        if kind.startswith("rgb"):
            r, g, b = (amount(item, 255) for item in items[:3])
        else:
            hue = float(items[0].rstrip("deg")) / 360
            r, g, b = colorsys.hls_to_rgb(hue % 1, amount(items[2], 100), amount(items[1], 100))
    except ValueError:
        return None
    return {"r": min(max(r, 0), 1), "g": min(max(g, 0), 1), "b": min(max(b, 0), 1), "a": min(max(alpha, 0), 1)}


def to_number(value):
    match = NUMBER.fullmatch(value.strip())
    if not match:
        return None
    number = float(match.group(1))
    return number * 16 if match.group(2) == "rem" else number


def hexcolor(rgba):
    channels = [round(rgba[c] * 255) for c in "rgb"]
    text = "#" + "".join(f"{c:02x}" for c in channels)
    return text + (f"{round(rgba['a'] * 255):02x}" if rgba["a"] < 0.999 else "")


@functools.lru_cache(maxsize=1)
def installed_families():
    try:
        output = subprocess.run(["fc-list", "--format", "%{file}\t%{family}\n"], capture_output=True, text=True,
                                timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    families = set()
    for line in output.splitlines():
        file, _, names = line.partition("\t")
        if file.lower().endswith((".woff", ".woff2")):
            continue  # fontconfig las lista, pero FigCraft no las carga: conviértelas a TTF/OTF
        families.update(part.strip().replace("\\-", "-").lower() for part in names.split(","))
    return frozenset(families)


@functools.lru_cache(maxsize=256)
def generic_family(name):
    pattern = {"system-ui": "sans-serif", "-apple-system": "sans-serif", "blinkmacsystemfont": "sans-serif",
               "ui-sans-serif": "sans-serif", "ui-serif": "serif", "ui-monospace": "monospace"}.get(name, name)
    try:
        return subprocess.run(["fc-match", "-f", "%{family[0]}", pattern], capture_output=True, text=True,
                              timeout=30).stdout.strip() or "sans-serif"
    except (OSError, subprocess.SubprocessError):
        return "sans-serif"


def font_stack(value):
    return [item.strip().strip("\"'") for item in split_top(value, ",")]


METRIC_ALIASES = ("liberation", "carlito", "caladea", "tinos", "arimo", "cousine", "tex gyre")
KEYWORDS = {"inherit", "initial", "unset", "revert"}


@functools.lru_cache(maxsize=256)
def metric_alias(family):
    """Sustituto métrico que fontconfig (y Chrome en Linux) usan para una familia ausente, p. ej. Times → Liberation Serif."""
    match = generic_family(family)
    return match if match.lower().startswith(METRIC_ALIASES) and match.lower() in installed_families() else None


def render_family(stack):
    """Familia que fry dibuja: la primera instalada de la pila (o su alias métrico); si no, la del genérico."""
    families = installed_families()
    missing = []
    for family in stack:
        key = family.lower()
        if key in KEYWORDS:
            continue
        if key in GENERIC:
            return generic_family(key), missing
        if key in families:
            return family, missing
        alias = metric_alias(family)
        if alias:
            return alias, missing + [family]
        missing.append(family)
    return generic_family("sans-serif"), missing


class Tokens:
    def __init__(self, collection):
        self.collection = collection
        self.modes = ["default"]
        self.values = {}          # nombre → {modo: texto}
        self.origin = {}
        self.rules = []
        self.faces = []
        self.warnings = []

    def add(self, files):
        for path, data in files:
            for media, selector, items, _ in rules(css_from(Path(path), data), origin=str(path)):
                if selector == "@font-face":
                    face = dict(items)
                    self.faces.append({"familia": face.get("font-family", "").strip("\"'"),
                                       "peso": face.get("font-weight", ""), "src": face.get("src", ""), "css": str(path)})
                    continue
                self.rules.append((media, selector, items, str(path)))
                custom = [(name[2:], value) for name, value in items if name.startswith("--")]
                if not custom:
                    continue
                mode = mode_of(selector, media)
                if mode is None:
                    self.warnings.append(f"{path}: {selector[:60]} define {len(custom)} variables locales; quedan fuera de la colección")
                    continue
                if mode not in self.modes:
                    self.modes.append(mode)
                for name, value in custom:
                    self.values.setdefault(name, {})[mode] = value
                    self.origin.setdefault(name, str(path))
        if "dark" in self.modes and "default" in self.modes:
            self.modes[self.modes.index("default")] = "light"
            for values in self.values.values():
                if "default" in values:
                    values["light"] = values.pop("default")
        return self

    @property
    def default(self):
        return self.modes[0]

    def raw(self, name, mode):
        values = self.values.get(name, {})
        return values.get(mode, values.get(self.default, next(iter(values.values()), None)))

    def kind(self, name, seen=()):
        types = set()
        for mode in self.modes:
            value = self.raw(name, mode)
            if value is None:
                continue
            alias = ALIAS.fullmatch(value)
            if alias and alias.group(1) in self.values and alias.group(1) not in seen:
                types.add(self.kind(alias.group(1), seen + (name,)))
            elif to_rgba(value) is not None:
                types.add("color")
            elif to_number(value) is not None:
                types.add("number")
            else:
                types.add("string")
        return types.pop() if len(types) == 1 else "string"

    def resolved(self, name, mode, seen=()):
        value = self.raw(name, mode)
        if value is None:
            return None
        alias = ALIAS.fullmatch(value or "")
        if alias and alias.group(1) in self.values and alias.group(1) not in seen:
            return self.resolved(alias.group(1), mode, seen + (name,))
        return value

    def stacks(self):
        """Pilas tipográficas: variables de fuente y font-family literales."""
        found = {}
        for name in self.values:
            if self.kind(name) != "string" or not FONT_NAME.search(name) or re.search(r"size|weight|height", name):
                continue
            default = self.resolved(name, self.default) or ""
            found[f"var(--{name})"] = font_stack(default)
            for mode in self.modes:  # una app o tema puede cambiar la pila (p. ej. body.app-ancla { --font: … })
                value = self.resolved(name, mode) or ""
                if value and value != default:
                    found[f"var(--{name}) · {mode}"] = font_stack(value)
        for _, _, items, _ in self.rules:
            for prop, value in items:
                if prop == "font":
                    value = self.expand_font([(prop, value)]).get("font-family", "")
                    prop = "font-family" if value else prop
                if prop == "font-family" and not ALIAS.search(value) and value.strip().lower() not in KEYWORDS:
                    found.setdefault(value, font_stack(value))
        result = {}
        for key, stack in found.items():
            family, missing = render_family(stack)
            result[key] = {"pila": stack, "fry_dibuja": family, "faltan": missing}
        return result

    def family_variables(self):
        """Variables auxiliares <var>/family con la familia que fry dibuja para cada variable de fuente."""
        return {key[6:-1]: info["fry_dibuja"] for key, info in self.stacks().items()
                if key.startswith("var(--") and key.endswith(")")}

    @staticmethod
    def expand_font(items):
        """Expande el atajo `font: [estilo] [peso] tamaño[/interlínea] familia` en sus propiedades largas."""
        props = dict(items)
        shorthand = props.get("font", "").strip()
        if not shorthand or shorthand.lower() in KEYWORDS:
            return props
        parts = split_top(shorthand, " ")
        for index, part in enumerate(parts):
            size, _, line = part.partition("/")
            if re.fullmatch(r"-?\d*\.?\d+(px|rem|em|%|vw|vh|vmin|vmax)|(var|calc|clamp|min|max)\(.*\)|(xx?-)?(small|large)|medium",
                            size.strip()):
                before, family = parts[:index], " ".join(parts[index + 1:])
                if not family and line == "" and index + 1 == len(parts):
                    break
                props.setdefault("font-size", size)
                if line:
                    props.setdefault("line-height", line)
                if family:
                    props.setdefault("font-family", family)
                for word in before:
                    if word in WEIGHTS or re.fullmatch(r"[1-9]00", word):
                        props.setdefault("font-weight", word)
                break
        return props

    def text_styles(self):
        base = None
        for media, selector, items, _ in self.rules:
            if not media and mode_of(selector, media) in {"default", "light"} or selector.strip() == "body":
                for prop, value in self.expand_font(items).items():
                    if prop == "font-family":
                        base = value
        styles, seen = [], {}
        for media, selector, items, path in self.rules:
            if media and mode_of(":root", media) is None:
                continue
            props = self.expand_font(items)
            if "font-size" not in props:
                continue
            size = self.length(props["font-size"])
            if size is None:
                continue
            family_value = props.get("font-family", base or "sans-serif")
            alias = ALIAS.fullmatch(family_value.strip())
            stack = font_stack(self.resolved(alias.group(1), self.default) if alias and alias.group(1) in self.values
                               else family_value)
            family, _ = render_family(stack)
            weight = props.get("font-weight", "400").strip()
            weight = WEIGHTS.get(weight) or self.number(weight) or 400
            line = props.get("line-height", "").strip()
            if ALIAS.fullmatch(line):
                line = (self.resolved(ALIAS.fullmatch(line).group(1), self.default) or "").strip()
            if to_number(line) is not None and not line.endswith(("px", "rem")):
                line_px = round(to_number(line) * size, 2)
            elif line.endswith("%"):
                line_px = round(float(line[:-1]) / 100 * size, 2)
            else:
                line_px = self.length(line)
            spacing = props.get("letter-spacing", "").strip()
            em = to_number(spacing[:-2]) if spacing.endswith("em") and not spacing.endswith("rem") else None
            spacing_px = round(em * size, 2) if em is not None else self.length(spacing)
            key = (family, size, weight, line_px, spacing_px)
            name = re.sub(r"\s+", " ", split_top(selector, ",")[0])[:60]
            if key in seen:
                seen[key]["selectores"].append(selector.strip()[:80])
                continue
            value = {"fontFamily": family, "fontSize": size, "fontWeight": int(weight)}
            if line_px:
                value["lineHeight"] = line_px
            if spacing_px:
                value["letterSpacing"] = spacing_px
            entry = {"name": name, "value": value, "selectores": [selector.strip()[:80]], "css": path,
                     "variable_familia": f"{alias.group(1)}/family" if alias and alias.group(1) in self.values else None}
            seen[key] = entry
            styles.append(entry)
            if len(styles) >= MAX_STYLES:
                self.warnings.append(f"Más de {MAX_STYLES} estilos de texto; se tomaron los primeros")
                break
        names = {}
        for entry in styles:
            count = names[entry["name"]] = names.get(entry["name"], 0) + 1
            if count > 1:
                entry["name"] = f"{entry['name']} ({count})"
        return styles

    def number(self, value):
        value = (value or "").strip()
        alias = ALIAS.fullmatch(value)
        if alias:
            value = self.resolved(alias.group(1), self.default) or "" if alias.group(1) in self.values else ""
        return to_number(value)

    def length(self, value):
        value = (value or "").strip()
        alias = ALIAS.fullmatch(value)
        if alias and alias.group(1) in self.values:
            value = (self.resolved(alias.group(1), self.default) or "").strip()
        if value.endswith("em") and not value.endswith("rem"):
            try:
                return round(float(value[:-2]) * 16, 2)
            except ValueError:
                return None
        if value.endswith("%"):
            try:
                return round(float(value[:-1]) * 16 / 100, 2)
            except ValueError:
                return None
        number = to_number(value)
        return round(number, 2) if number is not None and (value.endswith(("px", "rem")) or number == 0) else None

    def components(self, code_files):
        usage_text = "\n".join(data.decode("utf-8", errors="replace") for _, data in code_files)
        candidates = {}
        for media, selector, items, path in self.rules:
            if media and mode_of(":root", media) is None:
                continue
            props = {name for name, _ in items}
            if not props & BOX:
                continue
            for item in split_top(selector, ","):
                match = re.fullmatch(r"\.([a-zA-Z][\w-]*)((?:\.[\w-]+)*)(?::[\w-]+(?:\([^)]*\))?)*", item.strip())
                if not match:
                    continue
                name = match.group(1)
                entry = candidates.setdefault(name, {"clase": name, "variantes": set(), "propiedades": set(), "css": path})
                entry["variantes"].update(part for part in match.group(2).split(".") if part)
                entry["propiedades"].update(props & BOX)
        result = []
        for name, entry in candidates.items():
            uses = len(re.findall(rf"(?<![\w-]){re.escape(name)}(?![\w-])", usage_text))
            if uses:
                result.append({**entry, "variantes": sorted(entry["variantes"]), "propiedades": sorted(entry["propiedades"]),
                               "usos_en_codigo": uses})
        result.sort(key=lambda item: -item["usos_en_codigo"])
        return result[:MAX_COMPONENTS]

    def variables(self):
        rows = []
        for name in self.values:
            kind = self.kind(name)
            rows.append({"nombre": name, "css": f"var(--{name})", "tipo": kind,
                         "valores": {mode: self.raw(name, mode) for mode in self.modes}})
        return rows

    def import_document(self, styles=None):
        """JSON de variables locales que variable.import de FigCraft integra por nombre (sin duplicar)."""
        modes = [{"modeId": f"m{i}", "name": mode} for i, mode in enumerate(self.modes, 1)]
        ids = {name: f"v{i}" for i, name in enumerate(self.values, 1)}
        variables = {}
        for name in self.values:
            kind = self.kind(name)
            by_mode = {}
            for spec in modes:
                value = self.raw(name, spec["name"])
                alias = ALIAS.fullmatch(value or "")
                if alias and alias.group(1) in ids and self.kind(alias.group(1)) == kind:
                    by_mode[spec["modeId"]] = {"type": "VARIABLE_ALIAS", "id": ids[alias.group(1)]}
                elif kind == "color":
                    by_mode[spec["modeId"]] = to_rgba(self.resolved(name, spec["name"]) or "") or {"r": 0, "g": 0, "b": 0, "a": 1}
                elif kind == "number":
                    by_mode[spec["modeId"]] = to_number(self.resolved(name, spec["name"]) or "0") or 0
                else:
                    by_mode[spec["modeId"]] = value or ""
            variables[ids[name]] = {"id": ids[name], "name": name, "resolvedType": {"number": "FLOAT"}.get(kind, kind.upper()),
                                    "variableCollectionId": "c1", "valuesByMode": by_mode,
                                    "codeSyntax": {"WEB": f"var(--{name})"},
                                    "description": f"--{name} · {self.origin.get(name, '')}"}
        for offset, (name, family) in enumerate(self.family_variables().items(), len(ids) + 1):
            identifier = f"v{offset}"
            variables[identifier] = {"id": identifier, "name": f"{name}/family", "resolvedType": "STRING",
                                     "variableCollectionId": "c1", "codeSyntax": {},
                                     "valuesByMode": {spec["modeId"]: family for spec in modes},
                                     "description": f"Familia con la que fry dibuja var(--{name})"}
        return {"meta": {"variableCollections": {"c1": {"id": "c1", "name": self.collection, "defaultModeId": "m1",
                                                        "modes": modes, "variableIds": list(variables)}},
                         "variables": variables}}

    def summary(self, code_files=()):
        stacks = self.stacks()
        return {"coleccion": self.collection, "modos": self.modes, "variables": self.variables(),
                "estilos_texto": self.text_styles(), "fuentes": stacks,
                "fuentes_faltantes": sorted({family for info in stacks.values() for family in info["faltan"]}),
                "fuentes_del_repo": self.faces, "componentes_candidatos": self.components(code_files),
                "avisos": self.warnings[:40]}


def style_commands(styles, existing):
    """Crea o actualiza los estilos de texto por nombre y liga la familia a <var>/family."""
    commands = []
    names = {item.get("name") for item in existing if item.get("type") == "text"}
    for entry in styles:
        description = "CSS: " + ", ".join(entry["selectores"])[:400]
        if entry["name"] in names:
            commands.append({"command": "style.update", "params": {"style": entry["name"], "value": entry["value"],
                                                                     "description": description}})
        else:
            commands.append({"command": "style.create", "params": {"type": "text", "name": entry["name"],
                                                                     "value": entry["value"], "description": description}})
        if entry["variable_familia"]:
            commands.append({"command": "style.bind", "params": {"style": entry["name"], "field": "fontFamily",
                                                                   "variable": entry["variable_familia"]}})
    return commands


def load_config(data):
    try:
        config = json.loads(data) if data else {}
    except ValueError as error:
        raise TokenError("design-system.json no es JSON válido") from error
    if not isinstance(config, dict):
        raise TokenError("design-system.json debe ser un objeto")
    return config
