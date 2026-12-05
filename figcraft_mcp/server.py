"""Servidor MCP stdio en el host donde corren FigCraft y Git."""
import argparse
import json
import os
from pathlib import Path
import sys

from .backend import DesignError
from .service import Service
from .store import Store


def string():
    return {"type": "string"}


def integer(minimum, maximum):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


def choice(*options):
    return {"type": "string", "enum": list(options)}


boolean = {"type": "boolean"}
ids = {"type": "array", "maxItems": 50, "items": {"anyOf": [string(), {"type": "integer"}]}}
steps = {"type": "array", "minItems": 1, "maxItems": 100, "items": {"type": "object"}}


def tool(identifier, description, required, readonly, **fields):
    return {"name": identifier, "description": description,
            "inputSchema": {"type": "object", "properties": fields,
                            "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": readonly, "openWorldHint": identifier in {"design_fetch", "design_publish", "design_accept"}}}


TOOLS = [
    tool("design_index", "Busca diseños versionados por repo, nombre de servicio, dominio o archivo. El catálogo de Frai decide sus carpetas.", (), True,
         repo=string(), query=string()),
    tool("design_request", "Pide un diseño con un brief. Prepara copia editable de un documento existente o una solicitud vacía para una ruta nueva. ref puede ser un commit o referencia Git local. Repite request_id para reintentos.", ("repo", "path", "brief"), False,
         repo=string(), path=string(), brief=string(), request_id=string(), ref=string()),
    tool("design_requests", "Lista las solicitudes de diseño guardadas en el MCP.", (), True, repo=string(), limit=integer(1, 100)),
    tool("design_status", "Muestra brief, archivo de trabajo, huellas y dirección de sincronización de una solicitud.", ("request_id",), True, request_id=string()),
    tool("design_commands", "Busca la documentación nativa para node.create, node.set y otros comandos FigCraft.", ("filter",), True, filter=string()),
    tool("design_edit", "Edita o crea el borrador nativo con un lote atómico de FigCraft. Cada paso tiene command, params y opcionalmente as para referencias entre pasos.", ("request_id", "commands"), False,
         request_id=string(), commands=steps, expected_sha256=string()),
    tool("design_context", "Devuelve árbol de capas, propiedades y contexto de implementación del diseño.", ("request_id",), True,
         request_id=string(), ids=ids, depth=integer(0, 8)),
    tool("design_preview", "Devuelve un PNG de las capas indicadas o de la página actual.", ("request_id",), True,
         request_id=string(), ids=ids, max_size=integer(100, 2400)),
    tool("design_export_preview", "Escribe un PNG revisable en png/ junto al diseño si apply=true. Para reemplazar uno distinto verifica expected_sha256 con la vista previa.", ("request_id", "name"), False,
         request_id=string(), name=string(), ids=ids, max_size=integer(100, 2400), apply=boolean, expected_sha256=string()),
    tool("design_sync", "Compara borrador, checkout y base. Con apply=true trae del checkout (pull) o entrega al checkout (send) si solo cambió un lado. Reporta conflicto binario si cambiaron ambos.", ("request_id",), False,
         request_id=string(), direction=choice("auto", "pull", "send"), apply=boolean),
    tool("design_stage", "Agrega solo el archivo de diseño ya sincronizado al staging de Git.", ("request_id",), False,
         request_id=string()),
    tool("design_code_connect", "Importa al borrador o exporta al repo las conexiones nativas de componentes figcraft.connect.json. Primero previsualiza el cambio; apply=true lo guarda.", ("request_id", "direction"), False,
         request_id=string(), direction=choice("import", "export"), mapping_path=string(), apply=boolean),
    tool("design_fetch", "Actualiza las referencias remotas de origin para un checkout autorizado. Conserva el checkout y los borradores.", ("repo",), False,
         repo=string()),
    tool("design_publish", "Prepara una rama de revisión con el archivo FigCraft y sus vistas png/ exportadas (las que difieren de origin). Con apply=true crea el commit local. Solo push=true envía la rama a origin, si el repo lo permite.", ("request_id",), False,
         request_id=string(), apply=boolean, push=boolean),
]
TOOLS.append(tool(
    "design_accept",
    "Acepta un diseño: integra su rama de revisión figcraft/* en la rama de edición del repo (fast-forward, o merge que solo cambia el .figcraft y sus png/). "
    "Sin apply muestra el plan. Con apply=true y push=true lo envía a origin si el repo tiene accept habilitado y borra la rama de revisión. "
    "Rechaza si el diseño cambió en la rama principal o si la rama toca archivos fuera del diseño, su png/ y sus metadatos. "
    "Después del push avanza el checkout local por fast-forward cuando nada local se pierde, para que design_index lo vea.",
    (), False, request_id=string(), repo=string(), branch=string(), apply=boolean, push=boolean, delete_branch=boolean))
TOOLS.append(tool(
    "design_system",
    "Devuelve el sistema de diseño de un repo: secciones de reglas visuales del README de cada carpeta de diseño, archivos de tokens "
    "(design-system.json, tokens.json, design-system.md) y variables, estilos y componentes nativos del .figcraft. Léelo antes de proponer o editar.",
    ("repo",), True, repo=string(), path=string()))
strings = {"type": "array", "maxItems": 40, "items": {"type": "string"}}
TOOLS.append(tool(
    "design_tokens",
    "Sistema de diseño del código para un diseño: variables CSS con su mismo nombre (--bg → bg, codeSyntax var(--bg)), modos "
    "(:root, prefers-color-scheme: dark, body.<clase>, [data-theme]), estilos de texto de las reglas con font-size, la familia que fry "
    "dibuja para cada pila, fuentes faltantes y clases candidatas a componente. sources = CSS o HTML con <style>; code = JS/HTML que usan las "
    "clases. Se guardan en design-system.json junto al diseño. Con apply=true y request_id los importa al borrador sin duplicar.",
    ("repo", "path"), False, repo=string(), path=string(), sources=strings, code=strings, collection=string(),
    request_id=string(), apply=boolean))
TOOLS.append(tool(
    "design_audit",
    "Audita la alineación de un diseño con su código: variables faltantes o con otro valor, pinturas sin ligar a variables del código "
    "(y las corregibles), colores fuera del sistema, fuentes fuera de las pilas del código, componentes sin instancias y frames. "
    "Con request_id y apply=true liga los colores literales que coinciden con una sola variable y fija el modo de cada frame.",
    (), False, repo=string(), path=string(), request_id=string(), apply=boolean))
TOOLS.append(tool(
    "design_refresh",
    "Trae origin y avanza por fast-forward los checkouts configurados, para que design_index muestre lo aceptado desde cualquier cliente.",
    (), False, repo=string()))
INSTRUCTIONS = ("Flujo de Frai FigCraft: 1) design_index para resolver repo y carpeta; 2) design_system para leer reglas, tokens y estilos del repo, y design_tokens (apply en la solicitud) para traer las variables CSS, "
                "modos y estilos de texto del código: construye con {$var: nombre CSS} y esos estilos, y convierte las clases del código "
                "(componentes_candidatos) en componentes nativos con el mismo nombre, usados como instancias en las pantallas; "
                "3) los mocks se bocetan como SVG dentro de la conversación del cliente y se iteran ahí con la persona (no se importan); "
                "4) cuando la persona aprueba, el diseño real se construye nativo en FigCraft con design_request y design_edit (frames, auto layout, texto, variables), "
                "fiel a los mocks aprobados, revisando con design_preview; 5) al aprobarse lo construido: design_export_preview, design_sync send, "
                "design_publish push y design_accept (plan sin apply, luego apply+push). Antes de publicar, design_audit debe salir alineado. "
                "Un diseño aprobado termina en el repo del servicio, no solo en el checkout.")
REGISTRY = {entry["name"]: entry for entry in TOOLS}
NATIVE_RESULTS = {"design_context", "design_preview"}
VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def validate(value, schema, trail):
    kind = schema.get("type")
    kinds = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
    if "anyOf" in schema:
        for choice_schema in schema["anyOf"]:
            try:
                validate(value, choice_schema, trail)
                return
            except DesignError:
                continue
        raise DesignError(f"{trail}: tipo inválido")
    if kind and type(value) is not kinds[kind]:
        raise DesignError(f"{trail}: se esperaba {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise DesignError(f"{trail}: usa uno de {schema['enum']}")
    if kind == "integer" and not schema.get("minimum", value) <= value <= schema.get("maximum", value):
        raise DesignError(f"{trail}: valor fuera de rango")
    if kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
            raise DesignError(f"{trail}: cantidad de elementos fuera de rango")
        for item in value:
            validate(item, schema["items"], trail)
    if kind == "object" and "properties" in schema:
        fields = schema["properties"]
        if set(schema.get("required", [])) - value.keys() or value.keys() - fields.keys():
            raise DesignError(f"{trail}: revisa los argumentos requeridos y sus nombres")
        for key, item in value.items():
            validate(item, fields[key], key)


def error(code, message):
    return {"error": {"code": code, "message": message}}


def handle(service, request):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return error(-32600, "Invalid Request")
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return error(-32602, "Invalid params")
    if method == "initialize":
        protocol = params.get("protocolVersion")
        return {"result": {
            "protocolVersion": protocol if isinstance(protocol, str) and protocol in VERSIONS else "2025-11-25",
            "serverInfo": {"name": "frai-figcraft", "version": "1.0.0"},
            "capabilities": {"tools": {"listChanged": False}},
            "instructions": INSTRUCTIONS,
        }}
    if method == "ping":
        return {"result": {}}
    if method == "tools/list":
        return {"result": {"tools": TOOLS}}
    if method != "tools/call":
        return error(-32601, "Method not found")
    name = params.get("name")
    entry = REGISTRY.get(name) if isinstance(name, str) else None
    if entry is None:
        return error(-32602, "Herramienta desconocida")
    try:
        args = params.get("arguments", {})
        validate(args, entry["inputSchema"], name)
        value = getattr(service, name)(**args)
        if name in NATIVE_RESULTS:
            result = value
        else:
            result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False)}],
                      "structuredContent": value}
    except (DesignError, OSError, ValueError) as failure:
        result = {"isError": True, "content": [{"type": "text", "text": str(failure)}]}
    return {"result": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "frai-figcraft/config.json"
    state = Path(os.getenv("XDG_STATE_HOME") or Path.home() / ".local/state") / "frai-figcraft"
    parser.add_argument("--config", default=config)
    parser.add_argument("--state", default=state)
    parser.add_argument("--refresh", action="store_true", help="trae origin, avanza los checkouts y termina")
    args = parser.parse_args()
    try:
        service = Service(Store(args.config, args.state))
    except (DesignError, OSError) as failure:
        parser.exit(2, f"{failure}\n")
    if args.refresh:
        print(json.dumps(service.design_refresh(), ensure_ascii=False, indent=2))
        return
    for raw in sys.stdin.buffer:
        try:
            request = json.loads(raw)
        except ValueError:
            response = error(-32700, "Parse error")
            request = {}
        else:
            if isinstance(request, dict) and request.get("jsonrpc") == "2.0" and "method" in request and "id" not in request:
                continue
            response = handle(service, request)
        identifier = request.get("id") if isinstance(request, dict) else None
        print(json.dumps({"jsonrpc": "2.0", "id": identifier, **response}, ensure_ascii=False), flush=True)
