"""Checkouts autorizados por operador, catálogo y estado de trabajo."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import stat
import subprocess
import tempfile
import uuid

from .backend import DesignError


CATALOG = runpy.run_path(str(Path(__file__).resolve().parents[1] / "frai-catalog"))
MAX_DESIGN = 64 * 1024 * 1024
MAX_MAPPING = 4 * 1024 * 1024
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")


def git(directory, *args, input_data=None, index=None):
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    try:
        proc = subprocess.run(["git", "-C", str(directory), *args], input=input_data,
                              capture_output=True, timeout=90, env=env)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise DesignError(f"No se pudo completar la operación Git {args[0]}") from error
    if proc.returncode:
        raise DesignError(f"Git {args[0]} falló: {proc.stderr.decode(errors='replace').strip()[:900]}")
    return proc.stdout


def read_file(path, maximum=MAX_DESIGN):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise DesignError(f"No es un archivo regular: {path.name}")
            data = handle.read(maximum + 1)
    except FileNotFoundError:
        return None
    if len(data) > maximum:
        raise DesignError(f"Archivo mayor que {maximum // (1024 * 1024)} MiB: {path.name}")
    return data


def digest(data):
    return sha256(data).hexdigest() if data is not None else None


def atomic(path, data, *, new_only=False):
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".frai-", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            os.fchmod(handle.fileno(), mode)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
            if new_only:
                os.link(temporary, path)
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normal_path(value):
    if not isinstance(value, str) or not value or "\\" in value or any(ord(c) < 32 for c in value):
        raise DesignError("Usa una ruta relativa al repositorio")
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or any(part in {"..", ".git"} for part in path.parts):
        raise DesignError("Ruta fuera del área autorizada")
    return path


class Repository:
    def __init__(self, repo, settings, roots):
        self.repo = repo
        self.id = repo["id"]
        self.directory = Path(settings["checkout"]).expanduser().resolve()
        self.writable = settings.get("writable", False) is True
        self.git_transport = settings.get("git_transport", "origin")
        self.roots = roots
        head_dir = git(self.directory, "rev-parse", "--show-toplevel").decode().strip()
        if Path(head_dir).resolve() != self.directory:
            raise DesignError(f"Configura la raíz del checkout para {self.id}")
        origin = git(self.directory, "config", "--get", "remote.origin.url").decode().strip()
        if not repo["remoto"] or CATALOG["repo_key"](origin) != CATALOG["repo_key"](repo["remoto"]):
            raise DesignError(f"origin no coincide con el remoto del catálogo para {self.id}")

    def remote_git(self, *args):
        if self.git_transport == "github-https":
            return git(self.directory, "-c", "url.https://github.com/.insteadOf=git@github.com:",
                       "-c", "url.https://github.com/.insteadOf=ssh://git@github.com/",
                       "-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential", *args)
        if self.git_transport != "origin":
            raise DesignError(f"Transporte Git desconocido: {self.git_transport}")
        return git(self.directory, *args)

    def file(self, value, *, mapping=False, preview=False, meta=False):
        path = normal_path(value)
        if meta:
            if path.name not in META_FILES:
                raise DesignError("Los metadatos del diseño son " + ", ".join(sorted(META_FILES)))
        elif mapping:
            if path.name != "figcraft.connect.json":
                raise DesignError("El archivo de vínculos debe llamarse figcraft.connect.json")
        elif preview:
            if path.suffix != ".png" or path.parent.name != "png":
                raise DesignError("La previsualización debe ser un PNG dentro de png/")
        elif path.suffix != ".figcraft":
            raise DesignError("Usa la extensión nativa .figcraft")
        if not any(path.is_relative_to(normal_path(row["ruta"])) for row in self.roots):
            raise DesignError(f"{path} queda fuera de las carpetas FigCraft aprobadas de {self.id}")
        destination = self.directory.joinpath(*path.parts)
        cursor = self.directory
        for part in path.parts:
            cursor /= part
            if cursor.is_symlink():
                raise DesignError(f"El flujo FigCraft no admite enlaces simbólicos: {path}")
        if destination.exists() and not destination.is_file():
            raise DesignError(f"El destino no es un archivo regular: {path}")
        return destination

    def revision(self, ref="HEAD"):
        if not isinstance(ref, str) or len(ref) > 250:
            raise DesignError("Referencia Git inválida")
        return git(self.directory, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()

    def branch(self):
        return git(self.directory, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()

    def tree_entry(self, path, revision):
        self.file(path)
        result = git(self.directory, "--literal-pathspecs", "ls-tree", "-z", revision, "--", path)
        if not result:
            return None
        metadata, _ = result.rstrip(b"\0").split(b"\t", 1)
        mode, kind, oid = metadata.decode().split()
        if mode not in {"100644", "100755"} or kind != "blob":
            raise DesignError("La referencia no contiene un archivo FigCraft regular")
        return mode, oid

    def at_ref(self, path, ref):
        revision = self.revision(ref)
        entry = self.tree_entry(path, revision)
        if entry is None:
            raise DesignError(f"{path} no existe en {ref}")
        _, oid = entry
        if int(git(self.directory, "cat-file", "-s", oid)) > MAX_DESIGN:
            raise DesignError("El documento de Git excede el límite de 64 MiB")
        return git(self.directory, "cat-file", "blob", oid), revision

    def inventory(self, query=""):
        names = git(self.directory, "ls-files", "-z", "--", *[row["ruta"] for row in self.roots])
        tracked = sorted(set(os.fsdecode(names).split("\0")) - {""})
        results = []
        for value in tracked:
            if not value.endswith(".figcraft") or CATALOG["normalize"](query) not in CATALOG["normalize"](value):
                continue
            row = next((root for root in self.roots
                        if normal_path(value).is_relative_to(normal_path(root["ruta"]))), None)
            if row is None:
                continue
            try:
                path = self.file(value)
            except DesignError:
                continue
            document = PurePosixPath(value)
            png_root = (document.parent / "png").as_posix() + "/"
            siblings = [item for item in tracked if item in {
                document.with_name("README.md").as_posix(), document.with_name("figcraft.connect.json").as_posix(),
            }]
            results.append({"repo": self.id, "componente": row["componente"], "raiz": row["ruta"], "ruta": value,
                            "disponible": path.is_file(), "documentacion_y_mapeo": siblings,
                            "vistas_png": [item for item in tracked if item.startswith(png_root) and item.endswith(".png")]})
        return results


META_FILES = {"design-system.json", "tokens.json", "design-system.md", "README.md", "figcraft.connect.json"}


class Store:
    def __init__(self, config, state):
        self.config = Path(config).expanduser().resolve()
        self.state = Path(state).expanduser().resolve()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state.stat().st_mode & 0o077:
            raise DesignError("La carpeta de estado debe tener permisos privados (0700)")

    def settings(self):
        try:
            result = json.loads(self.config.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise DesignError(f"No pude leer la configuración local: {self.config}") from error
        if not isinstance(result, dict) or not isinstance(result.get("repositories"), dict):
            raise DesignError("La configuración necesita un objeto repositories")
        return result

    def catalog(self):
        settings = self.settings()
        try:
            return CATALOG["read_catalog"](CATALOG["catalog_path"](settings.get("catalog")))
        except CATALOG["CatalogError"] as error:
            raise DesignError(str(error)) from error

    def targets(self, selector=""):
        settings = self.settings()["repositories"]
        tables = self.catalog()
        roots = tables["Diseños"]
        components = tables["Componentes"]
        selected = {components[key]["repo"] for key in CATALOG["find"](tables, selector)} if selector else set()
        selected.update(repo["id"] for repo in tables["Repositorios"].values()
                        if selector and CATALOG["repo_matches"](selector, repo))
        selected.update(components[r["componente"]]["repo"] for r in roots.values()
                        if selector and CATALOG["normalize"](selector) == CATALOG["normalize"](r["id"]))
        for repo in tables["Repositorios"].values():
            if selector and repo["id"] not in selected:
                continue
            repo_roots = [root for root in roots.values()
                          if components[root["componente"]]["repo"] == repo["id"]
                          and root["estado"] in {"verificado", "documentado"}]
            if not repo_roots and not selector and repo["id"] not in settings:
                continue
            yield repo, settings.get(repo["id"]), repo_roots

    def repository(self, selector, *, write=False):
        if not selector:
            raise DesignError("Indica el ID de repo, componente o dominio")
        choices = list(self.targets(selector))
        exact = [entry for entry in choices if CATALOG["repo_matches"](selector, entry[0])]
        options = exact or choices
        if len(options) != 1:
            raise DesignError("Destino desconocido o ambiguo: " + ", ".join(row[0]["id"] for row in options))
        repo, settings, roots = options[0]
        if not roots:
            raise DesignError(f"{repo['id']} todavía no tiene una carpeta en la tabla Diseños")
        if not isinstance(settings, dict) or not isinstance(settings.get("checkout"), str):
            raise DesignError(f"No hay checkout autorizado para {repo['id']}")
        target = Repository(repo, settings, roots)
        if write and not target.writable:
            raise DesignError(f"El checkout {target.id} está habilitado solo para lectura")
        return target

    @contextmanager
    def lock(self, request_id=None):
        """Sin argumento: candado global (checkouts y Git). Con request_id: solo el borrador de esa solicitud,
        para que varias solicitudes se editen en paralelo."""
        if request_id is None:
            path = self.state / ".lock"
        else:
            self.record(request_id)
            path = self.state / request_id / ".lock"
        with path.open("a") as signal:
            fcntl.flock(signal, fcntl.LOCK_EX)
            yield

    def record(self, key):
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise DesignError("ID de solicitud inválido")
        directory = self.state / key
        try:
            return json.loads((directory / "request.json").read_text()), directory
        except FileNotFoundError as error:
            raise DesignError(f"No existe la solicitud {key}") from error

    def save(self, directory, record):
        record["updated_at"] = stamp()
        atomic(directory / "request.json", json.dumps(record, ensure_ascii=False, indent=2).encode())

    def create(self, repo, path, brief, key=None, source=None):
        key = str(uuid.uuid4()) if key is None else key
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise DesignError("request_id admite de 1 a 80 letras, números, guiones o subrayados")
        if not isinstance(brief, str) or not 1 <= len(brief.strip()) <= 20000:
            raise DesignError("El brief debe tener entre 1 y 20 000 caracteres")
        target = repo.file(path)
        path = target.relative_to(repo.directory).as_posix()
        directory = self.state / key
        if directory.exists():
            previous, _ = self.record(key)
            if (previous["repo"], previous["ruta"], previous["brief"], previous["ref"]) != (repo.id, path, brief, source):
                raise DesignError("El identificador ya se usa para otra solicitud")
            return previous
        original = read_file(target)
        if source is not None:
            content, revision = repo.at_ref(path, source)
        else:
            content, revision = original, repo.revision()
        record = {"id": key, "repo": repo.id, "ruta": path, "brief": brief, "ref": source,
                  "source_revision": revision, "checkout_branch": repo.branch(),
                  "base": digest(content), "created_at": stamp()}
        with tempfile.TemporaryDirectory(prefix=".draft-", dir=self.state) as scratch:
            draft = Path(scratch) / "request"
            draft.mkdir(mode=0o700)
            if content is not None:
                atomic(draft / "design.figcraft", content)
            self.save(draft, record)
            os.replace(draft, directory)
        return record
