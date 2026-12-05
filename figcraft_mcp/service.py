"""Flujos de petición, revisión, entrega y sincronización de archivos nativos."""
import base64
import json
import re
from pathlib import Path, PurePosixPath
import tempfile

from .backend import DesignError, FigCraft, object_from_result
from .store import MAX_MAPPING, META_FILES, atomic, digest, git, normal_path, read_file
from . import tokens as code_tokens
from .audit import audit as audit_design

MAX_SYSTEM_TEXT = 512 * 1024
TOKEN_FILES = ("design-system.json", "tokens.json", "design-system.md")
CODE_SUFFIXES = {".css", ".html", ".htm", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".vue", ".svelte", ".mc", ".xml", ".py"}
MAX_CODE = 4 * 1024 * 1024
SYSTEM_HEADINGS = re.compile(r"sistema visual|reglas visuales|design system|tokens|tipograf|colores|componentes", re.I)


def system_sections(text):
    """Secciones del README sobre el sistema visual; si no hay, el README completo (recortado)."""
    sections, current, keep = [], [], False
    for line in text.splitlines():
        if line.startswith("## "):
            if keep and current:
                sections.append("\n".join(current).strip())
            current, keep = [line], bool(SYSTEM_HEADINGS.search(line))
        elif keep:
            current.append(line)
    if keep and current:
        sections.append("\n".join(current).strip())
    return "\n\n".join(sections) if sections else text[:20000]


REVIEW_BRANCH = re.compile(r"figcraft/[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}-[0-9a-f]{12}")


def blob_entry(directory, revision, path):
    result = git(directory, "--literal-pathspecs", "ls-tree", "-z", revision, "--", path)
    if not result:
        return None
    metadata, _ = result.rstrip(b"\0").split(b"\t", 1)
    mode, kind, oid = metadata.decode().split()
    return (mode, oid) if kind == "blob" else None


def is_ancestor(directory, ancestor, descendant):
    try:
        git(directory, "merge-base", "--is-ancestor", ancestor, descendant)
        return True
    except DesignError:
        return False


def approved_change(base, draft, checkout):
    if draft == checkout:
        return "aligned"
    if draft == base:
        return "pull" if checkout is not None else "conflict"
    if checkout == base:
        return "send" if draft is not None else "conflict"
    return "conflict"


class Service:
    def __init__(self, store):
        self.store = store

    def engine(self):
        return FigCraft(self.store.settings().get("figcraft_cli", "figcraft-cli"))

    def design_index(self, repo="", query=""):
        result = []
        for entry, config, roots in self.store.targets(repo):
            row = {"repo": entry["id"], "remoto": entry["remoto"], "rama": entry["rama"],
                   "carpetas": roots, "archivos": [], "checkout_configurado": bool(config)}
            if config and roots:
                try:
                    target = self.store.repository(entry["id"])
                    row["archivos"] = target.inventory(query)
                    row["revision_checkout"] = target.revision()
                    row["escritura"] = target.writable
                except DesignError as error:
                    row["error"] = str(error)
            result.append(row)
        return {"repositorios": result}

    def design_request(self, repo, path, brief, request_id=None, ref=None):
        target = self.store.repository(repo)
        with self.store.lock():
            record = self.store.create(target, path, brief, request_id, ref)
            return self.describe(record, self.store.state / record["id"], target)

    def design_requests(self, repo="", limit=25):
        target = self.store.repository(repo).id if repo else ""
        requests = []
        with self.store.lock():
            for meta in self.store.state.glob("*/request.json"):
                item = json.loads(meta.read_text())
                if not target or item["repo"] == target:
                    requests.append(item)
        return {"solicitudes": sorted(requests, key=lambda item: item["updated_at"], reverse=True)[:limit]}

    def describe(self, record, directory, repo=None):
        repo = repo or self.store.repository(record["repo"])
        source = repo.file(record["ruta"])
        draft = directory / "design.figcraft"
        source_hash = digest(read_file(source))
        draft_hash = digest(read_file(draft))
        state = approved_change(record["base"], draft_hash, source_hash)
        if draft_hash is None and source_hash is None and record["base"] is not None:
            state = "conflict"
        if draft_hash is None and state == "aligned":
            state = "requested"
        checkout_branch = repo.branch()
        if record.get("checkout_branch", checkout_branch) != checkout_branch:
            state = "branch_changed"
        return {**record, "checkout_sha256": source_hash, "draft_sha256": draft_hash, "estado": state,
                "design_file": str(draft) if draft_hash else None, "rama_actual": checkout_branch}

    def design_status(self, request_id):
        with self.store.lock():
            record, directory = self.store.record(request_id)
            return self.describe(record, directory)

    def design_commands(self, filter):
        with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=self.store.state) as temp:
            result = self.engine().call(Path(temp), [("list_commands", {"filter": filter})])[0]
        return {"comandos": object_from_result(result)}

    def design_edit(self, request_id, commands, expected_sha256=None):
        with self.store.lock(request_id):
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"])
            draft = directory / "design.figcraft"
            initial = read_file(draft)
            if expected_sha256 is not None and digest(initial) != expected_sha256:
                raise DesignError("El borrador cambió; lee design_status antes de editar")
            with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=directory) as temp:
                folder = Path(temp)
                original = folder / "input.figcraft"
                if initial is not None:
                    atomic(original, initial)
                output = folder / "output.figcraft"
                native = self.engine().edit(original, output, commands)
                if read_file(draft) != initial:
                    raise DesignError("El editor cambió el borrador durante el lote; vuelve a abrirlo")
                rendered = read_file(output)
                atomic(draft, rendered, new_only=initial is None)
            self.store.save(directory, record)
            return {**self.describe(record, directory, repo), "figcraft": native}

    def design_system(self, repo, path=None):
        """Sistema de diseño de un repo: reglas del README, tokens versionados y estilos nativos de FigCraft."""
        target = self.store.repository(repo)
        documents = [row["ruta"] for row in target.inventory()]
        if path is not None:
            chosen = target.file(path).relative_to(target.directory).as_posix()
            if chosen not in documents:
                raise DesignError(f"{chosen} no es un diseño versionado de {target.id}")
            documents = [chosen]
        if not documents:
            raise DesignError(f"{target.id} todavía no tiene diseños .figcraft versionados")
        result = []
        for relative in documents:
            folder = target.directory.joinpath(*PurePosixPath(relative).parent.parts)
            entry = {"ruta": relative, "reglas": None, "tokens": {}, "nativo": None}
            readme = read_file(folder / "README.md", MAX_SYSTEM_TEXT)
            if readme is not None:
                entry["reglas"] = system_sections(readme.decode("utf-8", errors="replace"))
            for name in TOKEN_FILES:
                data = read_file(folder / name, MAX_SYSTEM_TEXT)
                if data is not None and not (folder / name).is_symlink():
                    entry["tokens"][name] = data.decode("utf-8", errors="replace")
            snapshot = read_file(target.directory.joinpath(*PurePosixPath(relative).parts))
            if snapshot is not None:
                with tempfile.TemporaryDirectory(prefix=".system-", dir=self.store.state) as temp:
                    document = Path(temp) / "design.figcraft"
                    atomic(document, snapshot)
                    native = {}
                    for step in self.engine().tokens(document):
                        value = step.get("result")
                        if isinstance(value, dict) and isinstance(value.get("text"), str):
                            try:
                                value = json.loads(value["text"])
                            except ValueError:
                                pass
                        native[step.get("command", "?")] = value if step.get("ok") else {"error": step.get("error")}
                    entry["nativo"] = native
            result.append(entry)
        return {"repo": target.id, "revision_checkout": target.revision(), "disenos": result,
                "nota": "Usa estos tokens y reglas antes de inventar colores, tipografías o componentes. "
                        "Si nativo está vacío, el sistema vive en las reglas del README."}

    def read_native(self, request_id, tool, params):
        with self.store.lock(request_id):
            _, directory = self.store.record(request_id)
            draft = directory / "design.figcraft"
            snapshot = read_file(draft)
            if snapshot is None:
                raise DesignError("La solicitud todavía no tiene un documento; usa design_edit o design_sync")
            with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=directory) as temp:
                document = Path(temp) / "design.figcraft"
                atomic(document, snapshot)
                return self.engine().document(document, tool, params)

    def design_context(self, request_id, ids=None, depth=3):
        params = {"depth": depth}
        if ids:
            params["ids"] = ids
        return self.read_native(request_id, "design_context", params)

    def design_preview(self, request_id, ids=None, max_size=1200):
        params = {"maxSize": max_size}
        if ids:
            params["ids"] = ids
        return self.read_native(request_id, "screenshot", params)

    def design_export_preview(self, request_id, name, ids=None, max_size=1200, apply=False, expected_sha256=None):
        name = name if str(name).lower().endswith(".png") else f"{name}.png"
        filename = normal_path(name)
        if len(filename.parts) != 1:
            raise DesignError("Indica un nombre de archivo sin subcarpetas (la extensión .png es opcional)")
        with self.store.lock():
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"], write=apply)
            draft = directory / "design.figcraft"
            if not draft.is_file():
                raise DesignError("La solicitud todavía no tiene un documento")
            output = repo.file(str(Path(record["ruta"]).parent / "png" / filename), preview=True)
            previous = read_file(output)
            params = {"maxSize": max_size}
            if ids:
                params["ids"] = ids
            result = self.engine().document(draft, "screenshot", params)
            image = next((item for item in result.get("content", [])
                          if item.get("type") == "image" and item.get("mimeType") == "image/png"), None)
            if image is None:
                raise DesignError("FigCraft no devolvió una imagen PNG")
            data = base64.b64decode(image["data"], validate=True)
            if apply:
                if repo.branch() != record.get("checkout_branch"):
                    raise DesignError("Vuelve a la rama en la que se abrió la solicitud")
                if previous is not None and previous != data and digest(previous) != expected_sha256:
                    raise DesignError("El PNG ya existe; previsualiza y confirma su sha256 anterior antes de sustituirlo")
                if read_file(output) != previous:
                    raise DesignError("Cambió el PNG mientras se generaba la previsualización")
                output.parent.mkdir(parents=True, exist_ok=True)
                atomic(output, data, new_only=previous is None)
            return {"repo": repo.id, "ruta": output.relative_to(repo.directory).as_posix(), "aplicado": apply,
                    "sha256_anterior": digest(previous), "sha256_png": digest(data)}

    def design_sync(self, request_id, direction="auto", apply=False):
        with self.store.lock():
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"])
            before = self.describe(record, directory, repo)
            action = before["estado"]
            if action in {"conflict", "requested", "branch_changed"}:
                return {**before, "accion": action, "aplicado": False}
            if action in {"pull", "send"} and direction not in {"auto", action}:
                return {**before, "accion": action, "aplicado": False,
                        "motivo": "La dirección solicitada descartaría cambios; elige la dirección indicada"}
            if not apply:
                return {**before, "accion": action, "aplicado": False}
            draft, checkout = directory / "design.figcraft", repo.file(record["ruta"])
            mine, theirs = read_file(draft), read_file(checkout)
            if digest(mine) != before["draft_sha256"] or digest(theirs) != before["checkout_sha256"]:
                raise DesignError("Cambió el archivo mientras se preparaba la sincronización; vuelve a consultar")
            if action == "send":
                if not repo.writable:
                    raise DesignError(f"El checkout {repo.id} está habilitado solo para lectura")
                # Comprueba el documento con FigCraft antes de entregar cualquier edición externa.
                with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=directory) as temp:
                    sandbox = Path(temp) / "design.figcraft"
                    atomic(sandbox, mine)
                    self.engine().document(sandbox, "inspect_document", {"depth": 0})
                checkout.parent.mkdir(parents=True, exist_ok=True)
                checkout = repo.file(record["ruta"])
                if digest(read_file(checkout)) != before["checkout_sha256"]:
                    raise DesignError("El checkout cambió mientras FigCraft verificaba el borrador")
                atomic(checkout, mine, new_only=theirs is None)
            elif action == "pull":
                if digest(read_file(draft)) != before["draft_sha256"]:
                    raise DesignError("El borrador cambió mientras se leía el checkout")
                atomic(draft, theirs, new_only=mine is None)
            record["base"] = before["checkout_sha256"] if action == "pull" else before["draft_sha256"]
            if action in {"pull", "send"}:
                record["last_sync"] = action
                record["checkout_revision_at_sync"] = repo.revision()
            self.store.save(directory, record)
            return {**self.describe(record, directory, repo), "accion": action, "aplicado": True}

    def design_stage(self, request_id):
        with self.store.lock():
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"], write=True)
            status = self.describe(record, directory, repo)
            if status["estado"] != "aligned" or status["checkout_sha256"] is None:
                raise DesignError("Sincroniza el documento antes de agregarlo al índice de Git")
            path = record["ruta"]
            git(repo.directory, "--literal-pathspecs", "add", "--", path)
            git_hash = git(repo.directory, "show", ":" + path)
            if digest(git_hash) != status["checkout_sha256"]:
                raise DesignError("El área de staging contiene una versión distinta; revisa el diff")
            return {"repo": repo.id, "ruta": path, "sha256": status["checkout_sha256"], "staged": True}

    def design_code_connect(self, request_id, direction, mapping_path=None, apply=False):
        with self.store.lock():
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"], write=apply and direction == "export")
            if apply and direction == "export" and repo.branch() != record.get("checkout_branch", repo.branch()):
                raise DesignError("Vuelve a la rama en la que se abrió la solicitud")
            relative = str(Path(record["ruta"]).with_name("figcraft.connect.json"))
            target = repo.file(mapping_path or relative, mapping=True)
            draft = directory / "design.figcraft"
            initial, mapping = read_file(draft), read_file(target, MAX_MAPPING)
            if initial is None:
                raise DesignError("La solicitud todavía no tiene documento")
            if direction == "import" and mapping is None:
                raise DesignError("No existe figcraft.connect.json en la carpeta registrada")
            if mapping is not None:
                try:
                    json.loads(mapping)
                except ValueError as error:
                    raise DesignError("figcraft.connect.json no es JSON válido") from error
            with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=directory) as temp:
                folder = Path(temp)
                source, output = folder / "design.figcraft", folder / "connected.figcraft"
                config = folder / "figcraft.connect.json"
                atomic(source, initial)
                if mapping is not None:
                    atomic(config, mapping)
                result = self.engine().mapping(source, output, config, direction)
                if apply and direction == "import":
                    changed = read_file(output)
                    if changed is None:
                        raise DesignError("FigCraft no guardó el documento con los vínculos")
                    if read_file(draft) != initial or read_file(target, MAX_MAPPING) != mapping:
                        raise DesignError("Cambiaron los archivos durante la importación")
                    atomic(draft, changed)
                    self.store.save(directory, record)
                if apply and direction == "export":
                    changed = read_file(config, MAX_MAPPING)
                    if changed is None:
                        raise DesignError("FigCraft no generó el mapa de componentes")
                    if read_file(draft) != initial or read_file(target, MAX_MAPPING) != mapping:
                        raise DesignError("Cambiaron los archivos durante la exportación")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target = repo.file(target.relative_to(repo.directory).as_posix(), mapping=True)
                    atomic(target, changed, new_only=mapping is None)
            return {"repo": repo.id, "ruta": target.relative_to(repo.directory).as_posix(),
                    "direccion": direction, "aplicado": apply, "figcraft": result}

    def fast_forward(self, target):
        """Lleva el checkout a origin/<rama> si es la rama de edición y nada local se perdería."""
        base = target.repo["rama"]
        if not base or target.branch() != base:
            return f"sin cambios: el checkout está en {target.branch()}, no en {base}"
        remote = f"refs/remotes/origin/{base}"
        directory = target.directory

        def same_as_remote(name):
            entry = blob_entry(directory, remote, name)
            return entry is not None and git(directory, "hash-object", "--", name).decode().strip() == entry[1]

        for name in filter(None, git(directory, "ls-files", "--others", "--exclude-standard", "-z").decode().split("\0")):
            if same_as_remote(name):
                (directory / name).unlink()
        for name in filter(None, git(directory, "diff", "--name-only", "--diff-filter=M", "-z").decode().split("\0")):
            if same_as_remote(name):
                git(directory, "checkout", "--", name)
        for name in filter(None, git(directory, "ls-files", "--deleted", "-z").decode().split("\0")):
            if blob_entry(directory, remote, name) is None:
                git(directory, "checkout", "--", name)  # también borrado en origin: el merge lo quita
        try:
            git(directory, "merge", "--ff-only", "-q", remote)
        except DesignError as error:
            return "no avanzó: " + str(error)[:300]
        return "al día con " + target.revision()[:12]

    def design_refresh(self, repo=""):
        """Trae origin y avanza cada checkout configurado, para que el índice muestre lo aceptado en cualquier cliente."""
        rows = []
        for entry, config, roots in self.store.targets(repo):
            if not config or not roots:
                continue
            try:
                target = self.store.repository(entry["id"])
                with self.store.lock():
                    target.remote_git("fetch", "--no-tags", "--prune", "origin")
                    state = self.fast_forward(target)
                rows.append({"repo": target.id, "checkout": state, "disenos": len(target.inventory())})
            except DesignError as error:
                rows.append({"repo": entry["id"], "error": str(error)[:300]})
        return {"repositorios": rows}

    def code_file(self, target, relative):
        path = normal_path(relative)
        if path.suffix.lower() not in CODE_SUFFIXES:
            raise DesignError(f"{relative}: usa archivos de código de interfaz ({', '.join(sorted(CODE_SUFFIXES))})")
        cursor = target.directory
        for part in path.parts:
            cursor /= part
            if cursor.is_symlink():
                raise DesignError(f"{relative}: no se admiten enlaces simbólicos")
        data = read_file(cursor, MAX_CODE)
        if data is None:
            raise DesignError(f"{relative} no existe en el checkout de {target.id}")
        return data

    def code_system(self, target, path, sources=None, code=None, collection=None):
        design = target.file(path)
        folder = PurePosixPath(design.relative_to(target.directory).as_posix()).parent
        config_file = target.file((folder / "design-system.json").as_posix(), meta=True)
        try:
            config = code_tokens.load_config(read_file(config_file, MAX_SYSTEM_TEXT))
        except code_tokens.TokenError as error:
            raise DesignError(str(error)) from error
        sources = list(sources or config.get("sources") or [])
        code = list(code or config.get("code") or [])
        name = collection or config.get("collection") or PurePosixPath(path).stem
        tokens = code_tokens.Tokens(name).add([(item, self.code_file(target, item)) for item in sources])
        code_files = [(item, self.code_file(target, item)) for item in code]
        settings = {"version": 1, "collection": name, "sources": sources, "code": code}
        return tokens, code_files, settings, config_file, config

    def design_tokens(self, repo, path, sources=None, code=None, collection=None, request_id=None, apply=False):
        """Variables CSS, modos, estilos de texto, fuentes y componentes del código para el diseño de path."""
        target = self.store.repository(repo, write=apply)
        tokens, code_files, settings, config_file, config = self.code_system(target, path, sources, code, collection)
        if not settings["sources"]:
            raise DesignError("Indica sources: los .css (o .html con <style>) que definen el sistema visual de la app")
        result = {"repo": target.id, "ruta": path, "fuentes_codigo": settings["sources"], **tokens.summary(code_files),
                  "aplicado": False}
        if not apply:
            return result
        if not request_id:
            raise DesignError("Con apply=true indica request_id: los tokens se importan al borrador de esa solicitud")
        with self.store.lock():
            record, directory = self.store.record(request_id)
            if record["repo"] != target.id or PurePosixPath(record["ruta"]).parent != PurePosixPath(path).parent:
                raise DesignError("La solicitud no corresponde a la carpeta de este diseño")
            draft = directory / "design.figcraft"
            initial = read_file(draft)
            with tempfile.TemporaryDirectory(prefix=".tokens-", dir=directory) as temp:
                folder = Path(temp)
                existing = []
                if draft.is_file():
                    snapshot = folder / "current.figcraft"
                    atomic(snapshot, read_file(draft))
                    styles = next((step.get("result") for step in self.engine().tokens(snapshot)
                                   if step.get("command") == "style.list" and step.get("ok")), None)
                    existing = styles if isinstance(styles, list) else []
                document = folder / "tokens-import.json"
                atomic(document, json.dumps(tokens.import_document(), ensure_ascii=False).encode())
                commands = [{"command": "variable.import", "params": {"variables": str(document)}}]
                commands += code_tokens.style_commands(result["estilos_texto"], existing)
                current = folder / ("current.figcraft" if draft.is_file() else "missing.figcraft")
                outputs = []
                for start in range(0, len(commands), 100):
                    output = folder / f"step-{start}.figcraft"
                    outputs.append(self.engine().edit(current, output, commands[start:start + 100]))
                    current = output
                if read_file(draft) != initial:
                    raise DesignError("El borrador cambió durante la importación")
                atomic(draft, read_file(current))
            encoded = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode()
            if read_file(config_file, MAX_SYSTEM_TEXT) != encoded and target.writable:
                config_file.parent.mkdir(parents=True, exist_ok=True)
                atomic(config_file, encoded)
            self.store.save(directory, record)
            result.update({"aplicado": True, "importacion": outputs[0] if outputs else None,
                           "design_system_json": config_file.relative_to(target.directory).as_posix(),
                           "estado": self.describe(record, directory, target)["estado"]})
        return result

    def design_audit(self, repo=None, path=None, request_id=None, apply=False):
        """Compara el diseño con el sistema del código: variables, valores, pinturas sin ligar, fuentes, componentes y frames."""
        if request_id:
            record, directory = self.store.record(request_id)
            target, path = self.store.repository(record["repo"]), record["ruta"]
            document = directory / "design.figcraft"
        else:
            if not repo or not path:
                raise DesignError("Indica request_id, o repo y path de un diseño versionado")
            target = self.store.repository(repo)
            document = target.file(path)
        if read_file(document) is None:
            raise DesignError("No hay documento que auditar todavía")
        tokens, _, settings, _, config = self.code_system(target, path)
        allowed = set()
        for info in tokens.stacks().values():
            allowed.add(info["fry_dibuja"])
        allowed.update(entry["value"]["fontFamily"] for entry in tokens.text_styles())
        with tempfile.TemporaryDirectory(prefix=".audit-", dir=self.store.state) as temp:
            snapshot = Path(temp) / "design.figcraft"
            atomic(snapshot, read_file(document))
            report = audit_design(self.engine().native_json(snapshot), tokens, sorted(allowed))
        report.update({"repo": target.id, "ruta": path, "design_system_json": bool(config),
                       "fuentes_codigo": settings["sources"]})
        if not config:
            report["aviso"] = "La carpeta no tiene design-system.json: corre design_tokens con sources y apply en una solicitud"
        if not apply:
            return report
        if not request_id:
            raise DesignError("Las correcciones se aplican sobre el borrador de una solicitud (request_id)")
        fixes = report["correcciones"]
        if fixes:
            with self.store.lock():
                record, directory = self.store.record(request_id)
                draft = directory / "design.figcraft"
                with tempfile.TemporaryDirectory(prefix=".fix-", dir=directory) as temp:
                    current = Path(temp) / "current.figcraft"
                    atomic(current, read_file(draft))
                    for start in range(0, len(fixes), 100):
                        output = Path(temp) / f"fix-{start}.figcraft"
                        self.engine().edit(current, output, fixes[start:start + 100])
                        current = output
                    atomic(draft, read_file(current))
                self.store.save(directory, record)
        after = self.design_audit(request_id=request_id)
        after["corregido"] = len(fixes)
        return after

    def design_fetch(self, repo):
        target = self.store.repository(repo)
        with self.store.lock():
            target.remote_git("fetch", "--no-tags", "origin")
            return {"repo": target.id, "checkout_revision": target.revision(),
                    "ramas_remotas": git(target.directory, "for-each-ref", "--format=%(refname:short)",
                                         "refs/remotes/origin").decode().splitlines()}

    def preview_files(self, target, path):
        """Vistas PNG versionables junto al diseño (png/ al lado del .figcraft) en el checkout."""
        folder = target.directory.joinpath(*Path(path).parent.parts, "png")
        found = []
        if folder.is_dir() and not folder.is_symlink():
            for item in sorted(folder.iterdir()):
                if item.suffix == ".png" and item.is_file() and not item.is_symlink():
                    relative = item.relative_to(target.directory).as_posix()
                    target.file(relative, preview=True)
                    found.append((relative, read_file(item)))
        return found

    def removed_views(self, target, path, parent):
        """PNG de la carpeta png/ del diseño que se borraron en el checkout y siguen en origin."""
        folder = (PurePosixPath(path).parent / "png").as_posix() + "/"
        names = git(target.directory, "ls-files", "--deleted", "-z", "--", folder).decode().split("\0")
        return sorted(name for name in names if name.endswith(".png") and blob_entry(target.directory, parent, name))

    def meta_files(self, target, path):
        """design-system.json, tokens.json, design-system.md y README.md de la carpeta del diseño."""
        found = []
        for name in sorted(META_FILES):
            relative = (PurePosixPath(path).parent / name).as_posix()
            item = target.file(relative, meta=True)
            if item.is_file() and not item.is_symlink():
                found.append((relative, read_file(item, MAX_SYSTEM_TEXT)))
        return [(relative, blob) for relative, blob in found if blob is not None]

    def design_publish(self, request_id, apply=False, push=False):
        if push and not apply:
            raise DesignError("Para enviar una rama a origin, indica apply=true y push=true")
        with self.store.lock():
            record, directory = self.store.record(request_id)
            target = self.store.repository(record["repo"], write=apply)
            settings = self.store.settings()["repositories"][target.id]
            if push and settings.get("publish", False) is not True:
                raise DesignError("La publicación remota está deshabilitada para este checkout")
            path = record["ruta"]
            data = read_file(directory / "design.figcraft")
            if data is None:
                raise DesignError("La solicitud todavía no tiene un diseño para publicar")
            checksum = digest(data)
            base_branch = target.repo["rama"]
            if not base_branch:
                raise DesignError("Registra la rama de edición del repo en el catálogo")
            if push:
                target.remote_git("fetch", "--no-tags", "origin")
            base_ref = f"refs/remotes/origin/{base_branch}"
            parent = target.revision(base_ref)
            original = target.tree_entry(path, record["source_revision"])
            base = target.tree_entry(path, parent)
            if original != base:
                raise DesignError(f"El diseño cambió en {base_ref}; abre una nueva solicitud sobre esa revisión y reaplica tus cambios")
            checkout = target.directory
            mode = base[0] if base else "100644"
            oid = git(checkout, "hash-object", "--stdin", input_data=data).decode().strip()
            views = []
            for relative, blob in self.preview_files(target, path) + self.meta_files(target, path):
                view_oid = git(checkout, "hash-object", "--stdin", input_data=blob).decode().strip()
                if blob_entry(checkout, parent, relative) != ("100644", view_oid):
                    views.append((relative, blob, view_oid))
            removed = self.removed_views(target, path, parent)
            if base == (mode, oid) and not views and not removed:
                raise DesignError("El diseño y sus vistas coinciden con origin; no hay cambios que publicar")
            if views or removed:
                combined = checksum + "".join(f"\n{relative}:{view_oid}" for relative, _, view_oid in views)
                combined += "".join(f"\n-{relative}" for relative in removed)
                suffix = digest(combined.encode())[:12]
            else:
                suffix = checksum[:12]
            branch = f"figcraft/{request_id}-{suffix}"
            full_ref = f"refs/heads/{branch}"
            result = {"repo": target.id, "ruta": path, "rama": branch, "base": parent, "sha256": checksum,
                      "vistas": [relative for relative, _, _ in views], "vistas_borradas": removed,
                      "commit": None, "enviado": False}
            if not apply:
                return result
            with tempfile.TemporaryDirectory(prefix=".review-", dir=directory) as temp:
                sandbox = Path(temp) / "design.figcraft"
                atomic(sandbox, data)
                self.engine().document(sandbox, "inspect_document", {"depth": 0})
                index = Path(temp) / "git-index"
                git(checkout, "hash-object", "-w", "--stdin", input_data=data)
                git(checkout, "read-tree", parent, index=index)
                git(checkout, "update-index", "--add", "--cacheinfo", mode, oid, path, index=index)
                for relative, blob, view_oid in views:
                    git(checkout, "hash-object", "-w", "--stdin", input_data=blob)
                    git(checkout, "update-index", "--add", "--cacheinfo", "100644", view_oid, relative, index=index)
                for relative in removed:
                    git(checkout, "update-index", "--force-remove", "--", relative, index=index)
                tree = git(checkout, "write-tree", index=index).decode().strip()
            existing = git(checkout, "for-each-ref", "--format=%(objectname)", full_ref).decode().strip()
            if existing:
                tree_and_parent = git(checkout, "show", "-s", "--format=%T %P", existing).decode().strip()
                if tree_and_parent != f"{tree} {parent}":
                    raise DesignError("La rama de revisión ya existe con otra base o contenido")
                commit = existing
            else:
                message = f"FigCraft: {path}\n\nSolicitud {request_id}\n".encode()
                if views:
                    message += ("Vistas: " + ", ".join(Path(relative).name for relative, _, _ in views) + "\n").encode()
                if removed:
                    message += ("Vistas borradas: " + ", ".join(Path(relative).name for relative in removed) + "\n").encode()
                commit = git(checkout, "commit-tree", tree, "-p", parent, input_data=message).decode().strip()
                git(checkout, "update-ref", full_ref, commit, "0" * len(commit))
            if push:
                target.remote_git("push", "origin", f"{full_ref}:{full_ref}")
            record["publicado"] = {"rama": branch, "commit": commit, "enviado": push, "vistas": result["vistas"]}
            self.store.save(directory, record)
            result["commit"] = commit
            result["enviado"] = push
            return result

    def design_accept(self, request_id=None, repo=None, branch=None, apply=False, push=False, delete_branch=True):
        """Integra una rama de revisión figcraft/* en la rama de edición sin tocar el checkout."""
        if push and not apply:
            raise DesignError("Para integrar en origin, indica apply=true y push=true")
        if (request_id is None) == (branch is None):
            raise DesignError("Indica request_id, o repo y branch")
        with self.store.lock():
            if request_id is not None:
                record, directory = self.store.record(request_id)
                data = read_file(directory / "design.figcraft")
                if data is None:
                    raise DesignError("La solicitud todavía no tiene un diseño publicado")
                branch = (record.get("publicado") or {}).get("rama") or f"figcraft/{request_id}-{digest(data)[:12]}"
                selector = record["repo"]
                done = record.get("aceptado") or {}
                if done.get("rama") == branch:
                    return {"repo": record["repo"], "ruta": record["ruta"], "rama": branch,
                            "rama_principal": done.get("rama_principal"), "modo": "ya integrada",
                            "commit": done.get("commit"), "enviado": False, "rama_borrada": False}
            else:
                if not isinstance(branch, str) or not REVIEW_BRANCH.fullmatch(branch):
                    raise DesignError("La rama debe tener la forma figcraft/<solicitud>-<huella>")
                if not repo:
                    raise DesignError("Con branch indica también repo")
                record, directory, selector = None, None, repo
            target = self.store.repository(selector, write=apply)
            settings = self.store.settings()["repositories"][target.id]
            if push and settings.get("accept", False) is not True:
                raise DesignError("Aceptar diseños en la rama principal está deshabilitado para este checkout (accept)")
            base_branch = target.repo["rama"]
            if not base_branch:
                raise DesignError("Registra la rama de edición del repo en el catálogo")
            target.remote_git("fetch", "--no-tags", "--prune", "origin")
            checkout = target.directory
            remote_ref = f"refs/remotes/origin/{branch}"
            local_ref = f"refs/heads/{branch}"
            if git(checkout, "for-each-ref", "--format=%(objectname)", remote_ref).decode().strip():
                review_ref = remote_ref
            elif not push and git(checkout, "for-each-ref", "--format=%(objectname)", local_ref).decode().strip():
                review_ref = local_ref
            else:
                raise DesignError(f"No existe la rama de revisión {branch} en origin; publícala con design_publish push=true")
            review = target.revision(review_ref)
            parents = git(checkout, "show", "-s", "--format=%P", review).decode().split()
            if len(parents) != 1:
                raise DesignError("La rama de revisión debe tener un solo commit sobre la rama de edición")
            parent = parents[0]
            changed = git(checkout, "diff-tree", "--no-commit-id", "--name-only", "-r", "-z", parent, review).decode().rstrip("\0").split("\0")
            changed = [entry for entry in changed if entry]
            designs = [entry for entry in changed if entry.endswith(".figcraft")]
            if len(designs) != 1:
                raise DesignError("La rama de revisión debe cambiar exactamente un .figcraft")
            path = designs[0]
            views_dir = Path(path).parent / "png"
            views = [entry for entry in changed if entry != path]
            allowed_meta = {(Path(path).parent / name).as_posix() for name in META_FILES}
            if any((Path(entry).suffix != ".png" or Path(entry).parent != views_dir) and entry not in allowed_meta
                   for entry in views):
                raise DesignError("La rama de revisión cambia archivos fuera del diseño, su png/ y sus metadatos; revísala a mano")
            entry = target.tree_entry(path, review)
            if entry is None:
                raise DesignError("La rama de revisión borra el diseño; acéptala a mano")
            view_entries = {name: blob_entry(checkout, review, name) for name in views}
            deleted = [name for name, value in view_entries.items() if value is None]
            if any(Path(name).suffix != ".png" for name in deleted):
                raise DesignError("La rama de revisión borra metadatos del diseño; acéptala a mano")
            if record is not None and record["ruta"] != path:
                raise DesignError("La rama no corresponde al archivo de la solicitud")
            base_ref = f"refs/remotes/origin/{base_branch}"
            tip = target.revision(base_ref)
            if is_ancestor(checkout, review, tip):
                return {"repo": target.id, "ruta": path, "rama": branch, "rama_principal": base_branch,
                        "modo": "ya integrada", "commit": tip, "enviado": False, "rama_borrada": False}
            if tip == parent:
                mode = "fast-forward"
            else:
                if not is_ancestor(checkout, parent, tip):
                    raise DesignError(f"La revisión no parte de la historia de {base_branch}")
                if target.tree_entry(path, parent) != target.tree_entry(path, tip):
                    raise DesignError(f"El diseño cambió en {base_branch} después de la revisión; abre otra solicitud desde {base_branch} y reaplica")
                clashes = [name for name in views
                           if blob_entry(checkout, parent, name) != blob_entry(checkout, tip, name)
                           and blob_entry(checkout, review, name) != blob_entry(checkout, tip, name)]
                if clashes:
                    raise DesignError(f"{', '.join(clashes)} cambió en {base_branch} después de la revisión; "
                                      "abre otra solicitud desde esa revisión y vuelve a publicar")
                mode = "merge"
            result = {"repo": target.id, "ruta": path, "vistas": [name for name in views if name not in deleted],
                      "vistas_borradas": deleted, "rama": branch, "revision": review,
                      "rama_principal": base_branch, "base": tip, "modo": mode,
                      "commit": None, "enviado": False, "rama_borrada": False}
            if not apply:
                return result
            if mode == "fast-forward":
                commit = review
            else:
                with tempfile.TemporaryDirectory(prefix=".accept-", dir=self.store.state) as temp:
                    index = Path(temp) / "git-index"
                    git(checkout, "read-tree", tip, index=index)
                    git(checkout, "update-index", "--add", "--cacheinfo", entry[0], entry[1], path, index=index)
                    for name, value in view_entries.items():
                        if value is None:
                            git(checkout, "update-index", "--force-remove", "--", name, index=index)
                        else:
                            git(checkout, "update-index", "--add", "--cacheinfo", value[0], value[1], name, index=index)
                    tree = git(checkout, "write-tree", index=index).decode().strip()
                label = request_id or branch
                message = f"Acepta diseño FigCraft: {path}\n\nSolicitud {label}, rama {branch}\n".encode()
                commit = git(checkout, "commit-tree", tree, "-p", tip, "-p", review, input_data=message).decode().strip()
            result["commit"] = commit
            if push:
                target.remote_git("push", "origin", f"{commit}:refs/heads/{base_branch}")
                result["enviado"] = True
                if delete_branch and review_ref == remote_ref:
                    target.remote_git("push", "origin", f":refs/heads/{branch}")
                    result["rama_borrada"] = True
                if git(checkout, "for-each-ref", "--format=%(objectname)", local_ref).decode().strip():
                    git(checkout, "update-ref", "-d", local_ref)
                if record is not None:
                    record["aceptado"] = {"commit": commit, "rama": branch, "rama_principal": base_branch, "modo": mode}
                    self.store.save(directory, record)
                try:
                    target.remote_git("fetch", "--no-tags", "--prune", "origin")
                    result["checkout"] = self.fast_forward(target)
                except DesignError as error:  # ya quedó integrado en origin: el checkout se pone al día después
                    result["checkout"] = "no avanzó: " + str(error)[:300]
            return result
