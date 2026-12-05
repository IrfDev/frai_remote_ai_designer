"""Flujos de petición, revisión, entrega y sincronización de archivos nativos."""
import base64
import json
import re
from pathlib import Path, PurePosixPath
import tempfile

from .backend import DesignError, FigCraft, object_from_result
from .store import MAX_MAPPING, atomic, digest, git, normal_path, read_file

MAX_SVG = 2 * 1024 * 1024
MAX_SYSTEM_TEXT = 512 * 1024
TOKEN_FILES = ("design-system.json", "tokens.json", "design-system.md")
EXTERNAL_REF = re.compile(r"""(?:href|src)\s*=\s*["']\s*(?:https?:|file:|//|ftp:)|url\(\s*["']?\s*(?:https?:|file:|//)""", re.I)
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
        with self.store.lock():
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

    def design_import_svg(self, request_id, svg, name=None, x=None, y=None):
        """Convierte un mock SVG en capas editables del borrador (frame con formas y texto)."""
        if not isinstance(svg, str) or not 20 <= len(svg.encode()) <= MAX_SVG:
            raise DesignError("Envía el SVG como texto, de 20 bytes a 2 MiB")
        lowered = svg.lower()
        if "<svg" not in lowered[:4000]:
            raise DesignError("El texto no parece un SVG")
        if "<!doctype" in lowered or "<!entity" in lowered:
            raise DesignError("El SVG no puede declarar DOCTYPE ni entidades")
        if EXTERNAL_REF.search(svg):
            raise DesignError("El SVG no puede referenciar URLs ni archivos externos; incrusta imágenes como data:")
        if name is not None and (not isinstance(name, str) or not 1 <= len(name) <= 120):
            raise DesignError("name admite de 1 a 120 caracteres")
        with self.store.lock():
            record, directory = self.store.record(request_id)
            repo = self.store.repository(record["repo"])
            draft = directory / "design.figcraft"
            initial = read_file(draft)
            with tempfile.TemporaryDirectory(prefix=".figcraft-", dir=directory) as temp:
                folder = Path(temp)
                original = folder / "input.figcraft"
                if initial is not None:
                    atomic(original, initial)
                source = folder / "mock.svg"
                atomic(source, svg.encode())
                output = folder / "output.figcraft"
                engine = self.engine()
                imported = engine.import_svg(original, source, output, x, y)
                ids = [item.get("id") for item in imported if isinstance(item, dict) and "id" in item] \
                    if isinstance(imported, list) else []
                if name and ids:
                    renamed = folder / "renamed.figcraft"
                    engine.edit(output, renamed, [{"command": "node.set", "params": {"id": ids[0], "name": name}}])
                    output = renamed
                if read_file(draft) != initial:
                    raise DesignError("El editor cambió el borrador durante la importación; vuelve a abrirlo")
                atomic(draft, read_file(output), new_only=initial is None)
            self.store.save(directory, record)
            return {**self.describe(record, directory, repo), "importado": ids, "figcraft": imported}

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
        with self.store.lock():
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
        filename = normal_path(name)
        if len(filename.parts) != 1 or filename.suffix != ".png":
            raise DesignError("Indica un nombre de archivo .png sin subcarpetas")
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
            for relative, blob in self.preview_files(target, path):
                view_oid = git(checkout, "hash-object", "--stdin", input_data=blob).decode().strip()
                if blob_entry(checkout, parent, relative) != ("100644", view_oid):
                    views.append((relative, blob, view_oid))
            if base == (mode, oid) and not views:
                raise DesignError("El diseño y sus vistas coinciden con origin; no hay cambios que publicar")
            if views:
                combined = checksum + "".join(f"\n{relative}:{view_oid}" for relative, _, view_oid in views)
                suffix = digest(combined.encode())[:12]
            else:
                suffix = checksum[:12]
            branch = f"figcraft/{request_id}-{suffix}"
            full_ref = f"refs/heads/{branch}"
            result = {"repo": target.id, "ruta": path, "rama": branch, "base": parent, "sha256": checksum,
                      "vistas": [relative for relative, _, _ in views], "commit": None, "enviado": False}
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
            if any(Path(entry).suffix != ".png" or Path(entry).parent != views_dir for entry in views):
                raise DesignError("La rama de revisión cambia archivos fuera del diseño y su png/; revísala a mano")
            entry = target.tree_entry(path, review)
            if entry is None:
                raise DesignError("La rama de revisión borra el diseño; acéptala a mano")
            view_entries = {name: blob_entry(checkout, review, name) for name in views}
            if any(value is None for value in view_entries.values()):
                raise DesignError("La rama de revisión borra vistas; acéptala a mano")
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
                mode = "merge"
            result = {"repo": target.id, "ruta": path, "vistas": views, "rama": branch, "revision": review,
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
                    for name, (view_mode, view_oid) in view_entries.items():
                        git(checkout, "update-index", "--add", "--cacheinfo", view_mode, view_oid, name, index=index)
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
                target.remote_git("fetch", "--no-tags", "--prune", "origin")
                if record is not None:
                    record["aceptado"] = {"commit": commit, "rama": branch, "rama_principal": base_branch, "modo": mode}
                    self.store.save(directory, record)
            return result
