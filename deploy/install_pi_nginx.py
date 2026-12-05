#!/usr/bin/env python3
"""Attach the FigCraft namespace to the existing ANCLA virtual host."""
from datetime import datetime, timezone
from ipaddress import IPv4Address
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from time import monotonic, sleep


HOST = "ancla.irf.rocks"
PREFIX = "/figcraft"
SITE = Path("/etc/nginx/sites-available/ancla")
ENABLED = Path("/etc/nginx/sites-enabled/ancla")
SNIPPET = Path("/etc/nginx/snippets/frai-figcraft-mcp.conf")
INSTALL_LINE = f"    include {SNIPPET};"
ANCHOR = re.compile(r"(?m)^ +server_name[ \t]+ancla\.irf\.rocks[ \t]*;[ \t]*$")
PROTECTED = "/.well-known/oauth-protected-resource/figcraft/mcp"
METADATA = "/.well-known/oauth-authorization-server/figcraft"


def run(*command):
    return subprocess.run(command, check=True, text=True, capture_output=True, timeout=25).stdout


def render_site(text):
    if INSTALL_LINE in text.splitlines():
        return text
    anchors = list(ANCHOR.finditer(text))
    if len(anchors) != 1:
        raise ValueError("Se esperaba exactamente un bloque existente de ancla.irf.rocks.")
    where = anchors[0].end()
    return text[:where] + "\n" + INSTALL_LINE + text[where:]


def render_snippet(upstream):
    options = f"""        proxy_pass http://{upstream};
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Authorization $http_authorization;
        proxy_set_header Cookie "";
        proxy_buffering off;
        proxy_connect_timeout 5s;
        proxy_read_timeout 150s;
        client_max_body_size 2m;
        access_log off;"""
    locations = [f"^~ {PREFIX}/", f"= {PROTECTED}", f"= {METADATA}"]
    return "# Publicación Frai FigCraft. Administrado por frai_remote_ai_designer.\n" + "\n\n".join(
        f"    location {location} {{\n{options}\n    }}" for location in locations
    ) + "\n"


def replace(path, content, mode=0o644):
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".frai-figcraft-",
                                     delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(content)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
            os.replace(pending, path)
        finally:
            pending.unlink(missing_ok=True)


def upstream_preflight(upstream):
    result = run("curl", "--noproxy", "*", "--silent", "--show-error", "--fail", "--max-time", "8",
                 "-H", f"Host: {HOST}", f"http://{upstream}{PREFIX}/healthz")
    if json.loads(result).get("service") != "frai-figcraft":
        raise ValueError("El upstream no es Frai FigCraft.")


def proxy_smoke():
    command = ("curl", "--noproxy", "*", "--silent", "--show-error", "--max-time", "4",
               "--resolve", f"{HOST}:443:127.0.0.1")
    base = f"https://{HOST}"
    metadata = json.loads(run(*command, "--fail", base + PROTECTED))
    if metadata.get("resource") != base + PREFIX + "/mcp":
        raise ValueError("El vhost devuelve metadata de otro recurso.")
    authorizer = json.loads(run(*command, "--fail", base + METADATA))
    if authorizer.get("issuer") != base + PREFIX:
        raise ValueError("El issuer publicado no corresponde a FigCraft.")
    headers = run(*command, "-D", "-", "-o", "/dev/null", base + PREFIX + "/mcp")
    if not re.search(r"(?m)^HTTP/\S+ 401\b", headers) or base + PROTECTED not in headers:
        raise ValueError("El MCP no pidió OAuth en el vhost de la Pi.")
    ancla = json.loads(run(*command, "--fail", base + "/.well-known/oauth-protected-resource/busqueda/mcp"))
    if ancla.get("resource") != base + "/busqueda/mcp":
        raise ValueError("La ruta ANCLA Búsqueda cambió durante la instalación.")


def wait_for_proxy(timeout=12):
    until = monotonic() + timeout
    while True:
        try:
            proxy_smoke()
            return
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as failure:
            if monotonic() >= until:
                detail = (getattr(failure, "stderr", None) or str(failure)).strip()
                raise ValueError(f"El nginx de la Pi no pasó la comprobación: {detail}") from failure
            sleep(0.35)


def deploy(upstream):
    if os.geteuid() != 0:
        raise SystemExit("El cambio de nginx necesita sudo.")
    if os.uname().nodename != "irf-webserver" or ENABLED.resolve() != SITE:
        raise SystemExit("Ejecuta en irf-webserver con el vhost ANCLA existente.")
    upstream_preflight(upstream)
    run("nginx", "-t")
    original = SITE.read_text()
    previous = SNIPPET.read_text() if SNIPPET.exists() else None
    destination = render_site(original)
    snippet = render_snippet(upstream)
    if destination == original and previous == snippet:
        wait_for_proxy()
        return
    if previous is not None and not previous.startswith("# Publicación Frai FigCraft. Administrado"):
        raise SystemExit("Existe un snippet con el mismo nombre y distinto propietario. Revísalo primero.")
    backup = Path("/var/backups") / ("nginx-frai-figcraft-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S-%fZ"))
    backup.mkdir(mode=0o700)
    shutil.copy2(SITE, backup / "ancla")
    if previous is not None:
        shutil.copy2(SNIPPET, backup / SNIPPET.name)
    try:
        replace(SNIPPET, snippet)
        replace(SITE, destination)
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
        wait_for_proxy()
    except BaseException:
        replace(SITE, original)
        if previous is None:
            SNIPPET.unlink(missing_ok=True)
        else:
            replace(SNIPPET, previous)
        run("nginx", "-t")
        run("systemctl", "reload", "nginx")
        raise
    print(f"Respaldo privado: {backup}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fry_ipv4", type=IPv4Address)
    parser.add_argument("--port", type=int, default=18777)
    args = parser.parse_args()
    if not args.fry_ipv4.is_private or not 1 <= args.port <= 65535:
        parser.error("Indica la IPv4 privada y el puerto autorizado del upstream de fry.")
    try:
        deploy(f"{args.fry_ipv4}:{args.port}")
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr.strip() or str(error)) from error
    print("FigCraft y ANCLA Búsqueda verificados por HTTPS en la Raspberry Pi.")
