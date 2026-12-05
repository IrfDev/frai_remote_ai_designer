# Publicación del MCP por la Raspberry Pi

El destino de Frai FigCraft es `https://ancla.irf.rocks/figcraft/mcp`, con nginx en la Pi y el proceso de FigCraft en fry. La ruta usa el dominio, el HTTPS y el nginx que ya atienden ANCLA Búsqueda. OAuth de FigCraft tiene su propio issuer bajo `/figcraft`, sus propios tokens y su propio estado privado. En los clientes se selecciona MCP Streamable HTTP con OAuth y registro dinámico.

```mermaid
flowchart LR
    ChatGPT[ChatGPT] -->|HTTPS y OAuth| Pi[nginx en irf-webserver]
    WebUI[Open WebUI] -->|HTTPS y OAuth| Pi
    Pi -->|Upstream LAN| Fry[MCP de FigCraft en fry]
    Codex[Codex en fry] -->|stdio| Fig[FigCraft headless]
    Fry --> Fig
    Fig --> Git[Checkouts de diseño]
    Fig --> Vault[Catálogo Markdown de Frai]
```

## Servicio de fry

Prepara el entorno virtual y conserva en `~/.config/frai-figcraft/config.json` las rutas a los repos y al catálogo validados. En una instalación de Frai, provisiona en `~/.config/frai-figcraft/remote-login.key` la llave de acceso que usa el API activo de ANCLA. Usa una transferencia privada y permisos 0600. Guarda el valor exclusivamente en el archivo de credenciales del servicio. OAuth usa esa llave para el consentimiento y emite tokens destinados al recurso FigCraft.

```sh
python3 -m venv "$HOME/.local/share/frai-figcraft-http/venv"
"$HOME/.local/share/frai-figcraft-http/venv/bin/python" -m pip install -r requirements-http.txt
install -d -m 0700 "$HOME/.config/frai-figcraft"
install -d "$HOME/.config/systemd/user"
install -m 0644 deploy/frai-figcraft-pi.service "$HOME/.config/systemd/user/"
```

Configura `~/.config/frai-figcraft/pi-http.env` con las direcciones LAN comprobadas del servidor y la Pi. Ajusta `WorkingDirectory` en la unidad si el checkout vive en otra carpeta.

```dotenv
FRAI_FIGCRAFT_ISSUER=https://ancla.irf.rocks/figcraft
FRAI_FIGCRAFT_BIND=IPv4_LAN_DE_FRY
FRAI_FIGCRAFT_PORT=18777
FRAI_FIGCRAFT_PROXY_IP=IPv4_LAN_DE_LA_PI
FRAI_FIGCRAFT_WEBUI_CALLBACK=https://frai.irf.rocks/oauth/clients/mcp:frai-figcraft/callback
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now frai-figcraft-pi.service
systemctl --user status frai-figcraft-pi.service
```

El proceso aplica máscara 0077 y desactiva el registro de acceso HTTP. El origen acepta la IP de la Pi y conserva la protección OAuth para `/figcraft/mcp`. La aplicación comparte con el MCP stdio el catálogo y los borradores, y conserva un estado OAuth independiente.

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

```sh
curl -fsS https://ancla.irf.rocks/figcraft/healthz
curl -fsS https://ancla.irf.rocks/.well-known/oauth-protected-resource/figcraft/mcp
python3 deploy/smoke_http.py https://ancla.irf.rocks/figcraft \
  --callback 'https://frai.irf.rocks/oauth/clients/mcp:frai-figcraft/callback' \
  --key-file "$HOME/.config/frai-figcraft/remote-login.key"
```

- **Codex.** El registro existente usa stdio en fry. El cliente remoto puede agregar el mismo endpoint como MCP HTTP con `codex mcp add frai-figcraft --url https://ancla.irf.rocks/figcraft/mcp` y autorizarlo en su sesión.
- **ChatGPT.** Actualiza la release del plugin privado existente usando el archivo generado con `deploy/package_chatgpt.py`. El paquete contiene el endpoint, el transporte y OAuth con DCR. La persona autoriza su cuenta desde el plugin.
- **Open WebUI.** Reemplaza la URL de la conexión existente. `deploy/register_openwebui.py` se ejecuta dentro del contenedor, registra el cliente con DCR y preserva las otras conexiones y los permisos del registro existente. `--replace-endpoint` exige la URL de origen exacta. Recarga el proceso para incorporar el registro y verifica desde el navegador con la cuenta administradora. La autorización es por usuario.

Al cambiar el issuer o la URL del MCP, vuelve a autorizar el cliente. Retira el endpoint de pruebas cuando los dos conectores apunten al nuevo destino.

## Operación y recuperación

| Síntoma o cambio | Comprobación |
| --- | --- |
| El endpoint responde 401 al abrirse directamente | Es el desafío OAuth esperado. Comprueba que `WWW-Authenticate` apunta a la metadata de FigCraft y conecta desde un cliente MCP. |
| FigCraft da 502 o se agota el tiempo | Comprueba `journalctl --user -u frai-figcraft-pi.service` en fry y el acceso al upstream desde la Pi. Verifica las IPv4 configuradas si cambió la red. |
| La conexión abre otro issuer o falla el callback | Coteja el endpoint y la URL de retorno registrados en el cliente. Al cambiar de dominio o prefijo, registra y autoriza el cliente en la URL nueva. |
| Se rota la llave de ANCLA | Actualiza la copia privada en fry con permisos 0600 y reinicia `frai-figcraft-pi.service`. Ejecuta el smoke OAuth con la credencial activa. |
| Hace falta recuperar borradores | Restaura `~/.local/state/frai-figcraft/` y la revisión del catálogo correspondiente. Coteja las huellas con los checkouts antes de sincronizar. |

Respalda la configuración y el estado en un destino privado. El estado de borradores puede contener briefs y diseños. `pi-oauth/oauth.sqlite` conserva registros de clientes y hashes de tokens. Usa una copia consistente de SQLite para el estado de OAuth. Si recuperas un servicio con otro issuer, los usuarios deben autorizarlo de nuevo.
