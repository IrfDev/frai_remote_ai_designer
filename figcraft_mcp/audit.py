"""Auditoría de alineación entre un .figcraft y el sistema de diseño del código (tokens.Tokens)."""
import re

from .tokens import HEX, FUNC, hexcolor, to_number, to_rgba

PAINT_KEYS = ("fills", "strokes")
# Fuentes de respaldo para glifos (música, emoji, símbolos): el navegador también las usa cuando la pila del código no tiene el glifo.
GLYPH_FAMILIES = {"noto music", "noto color emoji", "noto emoji", "noto sans symbols", "noto sans symbols 2", "noto sans math"}


def native_hex(color):
    return hexcolor({"r": color.get("r", 0), "g": color.get("g", 0), "b": color.get("b", 0), "a": color.get("a", 1)})


def near(color):
    """El color y sus vecinos de ±1 en el alfa: CSS (.7) y FigCraft redondean distinto."""
    yield color
    if len(color) == 9:
        alpha = int(color[7:], 16)
        for step in (-1, 1):
            if 0 <= alpha + step <= 255:
                yield color[:7] + f"{alpha + step:02x}"


def code_colors(tokens):
    """Valor hex de cada variable de color por modo, y colores literales escritos en las reglas CSS."""
    by_value = {}
    for name in tokens.values:
        if tokens.kind(name) != "color":
            continue
        for mode in tokens.modes:
            rgba = to_rgba(tokens.resolved(name, mode) or "")
            if rgba:
                by_value.setdefault((mode, hexcolor(rgba)), set()).add(name)
    literals = set()
    for _, _, items, _ in tokens.rules:
        for prop, value in items:
            if prop.startswith("--"):
                continue
            for match in list(HEX.finditer(value)) + list(FUNC.finditer(value)):
                rgba = to_rgba(match.group(0))
                if rgba:
                    literals.add(hexcolor(rgba))
    return by_value, literals


def design_values(native):
    collections = {item["id"]: item for item in native.get("variables", {}).get("collections", [])}
    variables = {item["id"]: item for item in native.get("variables", {}).get("variables", [])}
    return collections, variables


def value_text(entry):
    value = (entry or {}).get("value")
    if isinstance(value, dict) and {"r", "g", "b"} <= value.keys():
        return native_hex(value)
    return value


def top_frame(nodes, node):
    cursor = node
    while cursor.get("parent") in nodes and nodes[cursor["parent"]].get("type") != "page":
        cursor = nodes[cursor["parent"]]
    return cursor


def audit(native, tokens, allowed_families):
    nodes = {item["id"]: item for item in native.get("nodes", {}).values()} if isinstance(native.get("nodes"), dict) \
        else {item["id"]: item for item in native.get("nodes", [])}
    collections, variables = design_values(native)
    own = next((cid for cid, item in collections.items() if item.get("name") == tokens.collection), None)
    mode_ids = {}
    if own:
        mode_ids = {mode["name"]: mode["id"] for mode in collections[own].get("modes", [])}
    in_design = {item["name"]: item for item in variables.values() if item.get("collection") == own}
    report = {"coleccion": tokens.collection, "coleccion_en_diseno": bool(own), "variables_faltantes": [],
              "valores_distintos": [], "otras_colecciones": {}, "pinturas": {}, "fuentes": {}, "componentes": {},
              "frames": [], "correcciones": []}
    for name in tokens.values:
        item = in_design.get(name)
        if item is None:
            report["variables_faltantes"].append(name)
            continue
        kind = tokens.kind(name)
        for mode in tokens.modes:
            expected = tokens.resolved(name, mode)
            raw = item.get("values", {}).get(mode_ids.get(mode)) or {}
            if raw.get("type") == "alias":
                continue
            actual = value_text(raw)
            if kind == "color":
                rgba = to_rgba(expected or "")
                expected = hexcolor(rgba) if rgba else expected
            elif kind == "number":
                expected = to_number(expected or "")
            if actual is not None and expected is not None and str(actual).lower() != str(expected).lower():
                if kind != "number" or abs(float(actual) - float(expected)) > 0.01:
                    report["valores_distintos"].append({"variable": name, "modo": mode, "codigo": expected, "diseno": actual})
    by_value, literals = code_colors(tokens)
    names_by_id = {vid: item.get("name") for vid, item in variables.items()}
    counts = {"total": 0, "codigo": 0, "otra_coleccion": 0, "literal_del_sistema": 0, "literal_corregible": 0,
              "literal_fuera_del_sistema": 0}
    outside, frame_modes = {}, {}
    for node in nodes.values():
        bound = node.get("bound") or {}
        for key in PAINT_KEYS:
            paints = [paint for paint in node.get(key) or [] if paint.get("type") == "solid" and paint.get("visible", True)]
            if not paints:
                continue
            field = "fill" if key == "fills" else "stroke"
            counts["total"] += len(paints)
            reference = bound.get(field) or bound.get(f"{key}/0/color")
            if reference:
                if variables.get(reference, {}).get("collection") == own:
                    counts["codigo"] += 1
                    continue
                counts["otra_coleccion"] += 1
                source = variables.get(reference, {})
                report["otras_colecciones"].setdefault(collections.get(source.get("collection"), {}).get("name", "?"), 0)
                report["otras_colecciones"][collections.get(source.get("collection"), {}).get("name", "?")] += 1
            if len(paints) != 1:
                continue
            color = native_hex(paints[0]["color"]) if "color" in paints[0] else None
            if color is None:
                continue
            if paints[0].get("opacity", 1) < 0.999:
                color = hexcolor({**to_rgba(color[:7]), "a": paints[0]["opacity"]})
            frame = top_frame(nodes, node)
            preferred = [tokens.default] + [mode for mode in tokens.modes if mode != tokens.default]
            if re.search(r"oscuro|dark|noche", frame.get("name", ""), re.I) and "dark" in tokens.modes:
                preferred = ["dark"] + [mode for mode in preferred if mode != "dark"]
            match = next(((mode, by_value[(mode, candidate)]) for mode in preferred for candidate in near(color)
                          if len(by_value.get((mode, candidate), ())) == 1), None)
            if match and own:
                mode, (variable,) = match
                counts["literal_corregible"] += 1
                report["correcciones"].append({"command": "variable.bind",
                                               "params": {"ids": [node["id"]], "field": field, "variable": variable}})
                if mode != tokens.default:
                    frame_modes.setdefault(frame["id"], set()).add(mode)
                else:
                    frame_modes.setdefault(frame["id"], set()).add(None)
            elif any(candidate in literals or any(key[1] == candidate for key in by_value) for candidate in near(color)):
                counts["literal_del_sistema"] += 1
            else:
                counts["literal_fuera_del_sistema"] += 1
                outside[color] = outside.get(color, 0) + 1
    for frame_id, modes in frame_modes.items():
        if len(modes) == 1 and None not in modes and own:
            report["correcciones"].append({"command": "variable.setMode",
                                           "params": {"ids": [frame_id], "collection": tokens.collection, "mode": modes.pop()}})
    report["pinturas"] = {**counts, "colores_fuera_del_sistema": dict(sorted(outside.items(), key=lambda item: -item[1])[:20])}
    families = {}
    for node in nodes.values():
        if node.get("type") == "text":
            family = (node.get("style") or {}).get("font_family")
            families[family] = families.get(family, 0) + 1
    allowed = {family.lower() for family in allowed_families} | GLYPH_FAMILIES
    report["fuentes"] = {"usadas": families, "permitidas": sorted(allowed_families),
                         "fuera_del_sistema": {family: count for family, count in families.items()
                                               if family and family.lower() not in allowed}}
    mains = {nid: node for nid, node in nodes.items() if node.get("type") in {"component", "component_set"}}
    instances = [node for node in nodes.values() if node.get("type") == "instance"]
    used = {node.get("component") or node.get("main") for node in instances}
    report["componentes"] = {"principales": len(mains), "instancias": len(instances),
                             "sin_usar": sorted(node.get("name", "") for nid, node in mains.items() if nid not in used)[:40]}
    for node in nodes.values():
        if node.get("type") in {"frame", "section", "component", "component_set"} and nodes.get(node.get("parent"), {}).get("type") == "page":
            report["frames"].append({"id": node["id"], "nombre": node.get("name"),
                                     "tamano": f"{round(node.get('width', 0))}×{round(node.get('height', 0))}"})
    report["variables_sin_codeSyntax"] = sorted(item["name"] for item in in_design.values()
                                                if item["name"] in tokens.values and not (item.get("codeSyntax") or {}).get("WEB")) \
        if any("codeSyntax" in item for item in in_design.values()) else []
    issues = (len(report["variables_faltantes"]) + len(report["valores_distintos"]) + counts["otra_coleccion"]
              + counts["literal_corregible"] + len(report["fuentes"]["fuera_del_sistema"]) + len(report["componentes"]["sin_usar"]))
    report["alineado"] = issues == 0 and bool(own)
    report["resumen"] = (f"{counts['codigo']}/{counts['total']} pinturas ligadas a variables del código; "
                         f"{len(report['variables_faltantes'])} variables faltantes; {len(report['valores_distintos'])} valores distintos; "
                         f"{counts['literal_corregible']} literales corregibles; {len(report['fuentes']['fuera_del_sistema'])} fuentes fuera del sistema; "
                         f"{report['componentes']['instancias']} instancias de {report['componentes']['principales']} componentes")
    return report
