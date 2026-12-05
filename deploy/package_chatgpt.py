"""Package a private ChatGPT plugin that connects to the deployed MCP."""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zipfile import ZIP_DEFLATED, ZipFile


def package(endpoint, archive, version):
    uri = urlsplit(endpoint)
    if uri.scheme != "https" or not uri.hostname or uri.username or uri.password or uri.query or uri.fragment:
        raise ValueError("Se requiere un endpoint HTTPS sin credenciales.")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Indica una versión mayor.menor.parche.")
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "frai-figcraft",
        "version": version,
        "description": "Pide, revisa, edita y sincroniza los diseños FigCraft de los repos de Frai.",
        "author": {"name": "IrfDev"},
        "extensions": {"com.openai": {"interface": {
            "displayName": "Frai FigCraft", "shortDescription": "Diseños FigCraft de Frai",
            "longDescription": "Localiza el diseño de un servicio, pide una revisión, previsualiza capas y sincroniza el documento con su repositorio.",
            "developerName": "IrfDev", "category": "Productivity", "capabilities": ["Interactive"],
            "defaultPrompt": "Busca el diseño de Frai Studio y muéstrame una vista previa.",
        }}},
    }
    mcp = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": {"frai-figcraft": {"type": "streamable-http", "url": endpoint,
                                       "extensions": {"com.openai": {"auth": {
                                           "type": "oauth", "client": {"mode": "dcr"}, "defaultScopes": ["figcraft"],
                                       }}}}},
    }
    with ZipFile(archive, "w", compression=ZIP_DEFLATED) as handler:
        for filename, data in {"plugin.json": manifest, "mcp.json": mcp}.items():
            handler.writestr(filename, json.dumps(data, ensure_ascii=False, indent=2))
    with ZipFile(archive) as handler:
        assert sorted(handler.namelist()) == ["mcp.json", "plugin.json"]
        assert json.loads(handler.read("mcp.json")) == mcp


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    package(args.endpoint, args.archive, args.version)
