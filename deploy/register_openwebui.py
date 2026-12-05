"""Register the MCP with a self-managed Open WebUI instance from inside its container."""
import argparse
import asyncio
import logging
from types import SimpleNamespace

from open_webui.env import ENABLE_TOOL_SERVERS
from open_webui.models.config import Config
from open_webui.utils.oauth import encrypt_data, get_oauth_client_info_with_dynamic_client_registration


ID = "frai-figcraft"


async def register(endpoint, webui_url, replace_endpoint=None):
    if not ENABLE_TOOL_SERVERS:
        raise SystemExit("Los servidores de herramientas están deshabilitados en Open WebUI.")
    key = "tool_server.connections"
    webui = (await Config.get("webui.url") or webui_url).rstrip("/")
    if webui != webui_url.rstrip("/"):
        raise SystemExit("La URL configurada en Open WebUI difiere de la URI de callback permitida.")
    connections = await Config.get(key, []) or []
    positions = [index for index, entry in enumerate(connections) if (entry.get("info") or {}).get("id") == ID]
    if len(positions) > 1:
        raise SystemExit("Open WebUI tiene más de una conexión con el ID de FigCraft.")
    position = positions[0] if positions else len(connections)
    previous = connections[position] if positions else None
    if previous:
        if previous.get("url") == endpoint and previous.get("auth_type") == "oauth_2.1":
            print("Frai FigCraft ya está configurado para esta URL.")
            return
        if previous.get("url") != replace_endpoint or previous.get("auth_type") != "oauth_2.1":
            raise SystemExit("La URL existente no coincide con --replace-endpoint. Conservé la conexión.")
    registered = await get_oauth_client_info_with_dynamic_client_registration(
        SimpleNamespace(base_url=webui), f"mcp:{ID}", endpoint, oauth_scope="figcraft",
    )
    entry = {
        "url": endpoint, "path": "", "type": "mcp", "auth_type": "oauth_2.1",
        "key": "", "forward_cookies": False, "headers": None,
        "config": (previous or {}).get("config") or {"enable": True, "access_grants": []},
        "info": {
            "id": ID, "name": "Frai FigCraft", "description": "Diseños de los repositorios de Frai.",
            "oauth_scope": "figcraft", "oauth_client_info": encrypt_data(registered.model_dump(mode="json")),
        },
    }
    if (await Config.get(key, []) or []) != connections:
        raise SystemExit("La configuración de otra conexión cambió. Vuelve a ejecutar para conservarla.")
    updated = list(connections)
    if previous:
        updated[position] = entry
    else:
        updated.append(entry)
    await Config.upsert({key: updated})
    stored = await Config.get(key, [])
    if stored != updated:
        raise SystemExit("La verificación de la conexión falló.")
    print(f"Frai FigCraft configurado con OAuth. Otras conexiones conservadas: {len(stored) - 1}.")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("endpoint")
    args.add_argument("webui_url")
    args.add_argument("--replace-endpoint")
    parsed = args.parse_args()
    logging.disable(logging.INFO)
    asyncio.run(register(parsed.endpoint, parsed.webui_url, parsed.replace_endpoint))
