# Publicación del MCP por la Raspberry Pi

El destino de Frai FigCraft es `https://ancla.irf.rocks/figcraft/mcp`, con nginx en la Pi y el proceso de FigCraft en fry. La ruta usa el dominio, el HTTPS y el nginx que ya atienden ANCLA Búsqueda. OAuth de FigCraft tiene su propio issuer bajo `/figcraft`, sus propios tokens y su propio estado privado. En los clientes se selecciona MCP Streamable HTTP con OAuth y registro dinámico.

## Servicio de fry

Instala las dependencias en un entorno virtual con `python3 -m pip install -r requirements-http.txt`. Genera una llave aleatoria de acceso en `~/.config/frai-figcraft/remote-login.key` con permisos 0600. Conserva en `~/.config/frai-figcraft/config.json` las rutas a los repos y al catálogo validados.

Ejemplo de invocación para el par de equipos comprobado el 5-dic-2026:

```sh
python3 -m figcraft_mcp.http \
  --issuer https://ancla.irf.rocks/figcraft \
  --bind 192.168.1.83 --port 18777 --trusted-peer 192.168.1.81 \
  --oauth-state "$HOME/.local/state/frai-figcraft/pi-oauth" \
  --callback https://frai.irf.rocks/oauth/clients/mcp:frai-figcraft/callback
```

Mantén el proceso con systemd de usuario, máscara 0077 y registro de acceso HTTP desactivado. El bind es la dirección LAN comprobada de fry. El origen acepta la IP de la Pi y conserva la protección OAuth para `/figcraft/mcp`. La aplicación comparte con el MCP stdio el catálogo y los borradores de diseño, y conserva un estado OAuth independiente.

## Instalar en la Pi

Copia `deploy/install_pi_nginx.py` a un directorio privado de la cuenta de despliegue. Ejecuta con sudo en `irf-webserver`, pasando la IPv4 verificada de fry. El script comprueba que el sitio ANCLA existente apunta al archivo esperado, verifica que fry responde, genera y respalda la entrada de nginx, valida y recarga. Comprueba al final FigCraft y ANCLA Búsqueda por HTTPS con el certificado del origen. Si falla una comprobación, restaura y recarga la configuración anterior.

El include despacha tres rutas al proceso de fry:

| Ruta pública | Uso |
| --- | --- |
| `/figcraft/` | MCP, páginas de consentimiento y endpoints OAuth de FigCraft. |
| `/.well-known/oauth-authorization-server/figcraft` | Descubrimiento del issuer según RFC 8414. |
| `/.well-known/oauth-protected-resource/figcraft/mcp` | Descubrimiento del recurso MCP según RFC 9728. |

La instalación imprime el directorio privado del respaldo. Para una reversión posterior, recupera el sitio ANCLA y el snippet anterior desde ese respaldo o elimina el snippet nuevo si el respaldo solo contiene el sitio. Ejecuta `nginx -t` antes de recargar. Conserva las otras modificaciones del vhost si las hubo después del respaldo.

## Verificar y cambiar los clientes

Comprueba públicamente que FigCraft responde 401 sin credenciales con la metadata de recurso esperada, que el issuer corresponde a `/figcraft` y que Búsqueda sigue funcionando. Con la llave de la máquina y un callback autorizado, `deploy/smoke_http.py` prueba DCR, PKCE, un solo uso del código, descubrimiento, acceso a Studio, refresh y revocación sin imprimir los tokens.

- **Codex.** El registro existente usa stdio en fry. El cliente remoto puede agregar el mismo endpoint como MCP HTTP con `codex mcp add frai-figcraft --url https://ancla.irf.rocks/figcraft/mcp` y autorizarlo en su sesión.
- **ChatGPT.** Actualiza la release del plugin privado existente usando el archivo generado con `deploy/package_chatgpt.py`. El paquete contiene el endpoint, el transporte y OAuth con DCR. La persona autoriza su cuenta desde el plugin.
- **Open WebUI.** Reemplaza la URL de la conexión existente. `deploy/register_openwebui.py` se ejecuta dentro del contenedor, registra el cliente con DCR y preserva las otras conexiones y los permisos del registro existente. `--replace-endpoint` exige la URL de origen exacta. Recarga el proceso para incorporar el registro y verifica desde el navegador con la cuenta administradora. La autorización es por usuario.

Al cambiar el issuer o la URL del MCP, vuelve a autorizar el cliente. Retira el endpoint de pruebas cuando los dos conectores apunten al nuevo destino.
