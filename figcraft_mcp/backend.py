"""FigCraft headless en una sesión confinada por operación."""
import json
from pathlib import Path
import re
import subprocess


class DesignError(Exception):
    pass


EDIT = re.compile(
    r"^(node|page|layer|text|shape|path|vector|layout|align|distribute|group|"
    r"frame|component|instance|style|variable|variables|prototype|proto|"
    r"boolean|stroke|fill|effect|comment|design|grid|guide|codeConnect|annotation|edit)\.[A-Za-z][\w.-]*$"
)


def object_from_result(result):
    blocks = result.get("content", [])
    if result.get("isError"):
        message = " ".join(item.get("text", "") for item in blocks if item.get("type") == "text")
        raise DesignError(message[:1200] or "FigCraft rechazó la operación")
    if "structuredContent" in result:
        return result["structuredContent"]
    for item in blocks:
        if item.get("type") == "text":
            try:
                return json.loads(item["text"])
            except (KeyError, ValueError):
                return item.get("text", "")
    return None


class FigCraft:
    def __init__(self, binary):
        self.binary = binary

    def call(self, folder, calls):
        cmd = [self.binary, "mcp", "--headless", "--automation-read-root", str(folder),
               "--automation-write-root", str(folder)]
        messages = [
            {"jsonrpc": "2.0", "id": 0, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                        "clientInfo": {"name": "frai-figcraft", "version": "1.0.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
        for number, (name, arguments) in enumerate(calls, 1):
            messages.append({"jsonrpc": "2.0", "id": number, "method": "tools/call",
                             "params": {"name": name, "arguments": arguments}})
        try:
            process = subprocess.run(cmd, cwd=folder, input="".join(json.dumps(m) + "\n" for m in messages),
                                     capture_output=True, text=True, timeout=120)
        except FileNotFoundError as error:
            raise DesignError(f"Instala figcraft-cli o revisa la configuración: {self.binary}") from error
        except subprocess.TimeoutExpired as error:
            raise DesignError("FigCraft superó el tiempo de espera de 120 segundos") from error
        try:
            replies = {item["id"]: item for line in process.stdout.splitlines()
                       if (item := json.loads(line)).get("id") is not None}
        except ValueError as error:
            raise DesignError("FigCraft devolvió una respuesta que no era JSON") from error
        if process.returncode or 0 not in replies or "error" in replies[0]:
            raise DesignError("No inició FigCraft: " + process.stderr.strip()[-700:])
        results = []
        for number, (name, _) in enumerate(calls, 1):
            message = replies.get(number)
            if message is None or "error" in message:
                detail = (message or {}).get("error", {}).get("message", "sin respuesta")
                raise DesignError(f"{name}: {detail}")
            result = message["result"]
            object_from_result(result)
            results.append(result)
        return results

    def document(self, path, tool, params):
        return self.call(path.parent, [("open_file", {"path": str(path)}), (tool, params)])[1]

    def edit(self, current, output, commands):
        if not 1 <= len(commands) <= 100:
            raise DesignError("Envía entre 1 y 100 comandos de edición")
        for step in commands:
            if (not isinstance(step, dict) or not isinstance(step.get("command"), str)
                    or not EDIT.fullmatch(step["command"])):
                raise DesignError("El lote admite comandos de diseño, por ejemplo node.create o node.set")
            if set(step) - {"command", "params", "as"}:
                raise DesignError("Cada paso admite command, params y as")
            if "params" in step and not isinstance(step["params"], dict):
                raise DesignError("params debe ser un objeto")
        calls = [("open_file", {"path": str(current)})] if current.is_file() else []
        calls.extend([("batch", {"commands": commands, "onError": "abort"}),
                      ("save_file", {"path": str(output)})])
        results = self.call(output.parent, calls)
        if not output.is_file():
            raise DesignError("FigCraft no guardó el archivo nativo")
        return object_from_result(results[-2])

    def tokens(self, document):
        commands = [{"command": name, "params": {}} for name in ("variable.export", "style.list", "component.list")]
        result = self.call(document.parent, [("open_file", {"path": str(document)}),
                                             ("batch", {"commands": commands, "onError": "continue"})])[1]
        return object_from_result(result)

    def native_json(self, document):
        """El documento como JSON nativo de FigCraft (nodos, variables, estilos)."""
        output = document.with_suffix(".json")
        try:
            process = subprocess.run([self.binary, "convert", str(document), str(output)], capture_output=True,
                                     text=True, timeout=120, cwd=document.parent)
        except subprocess.TimeoutExpired as error:
            raise DesignError("FigCraft superó el tiempo de espera al convertir el diseño") from error
        if process.returncode or not output.is_file():
            raise DesignError("No pude convertir el diseño a JSON: " + process.stderr.strip()[-400:])
        return json.loads(output.read_text(encoding="utf-8"))

    def mapping(self, current, copy, mappings, direction):
        if direction not in {"import", "export"}:
            raise DesignError("direction debe ser import o export")
        calls = [("open_file", {"path": str(current)}),
                 ("sync_mappings", {"direction": direction, "path": str(mappings)})]
        if direction == "import":
            calls.append(("save_file", {"path": str(copy)}))
        result = self.call(current.parent, calls)
        return object_from_result(result[1])
