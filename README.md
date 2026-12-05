# Frai Remote AI Designer

Servidor MCP de FigCraft para pedir, revisar, editar, sincronizar y entregar diseños guardados en los repositorios de los servicios de Frai. Reutiliza el catálogo Markdown de `notes_frai` para resolver el componente, el repo canónico y la carpeta FigCraft.

Studio conserva su estructura `studio/diseno/`, con el editable `frai-studio.figcraft`, las vistas en `png/` y su `README.md`. Los demás servicios se habilitan registrando su carpeta real y autorizando un checkout local. El MCP trabaja con FigCraft nativo sin ventana. El editor de escritorio puede abrir el archivo de trabajo que devuelve la solicitud.

El [MCP HTTPS de Frai](https://ancla.irf.rocks/figcraft/mcp) atiende ChatGPT y Open WebUI. Selecciona **Frai FigCraft** en el cliente y autoriza con la misma llave de acceso que usas en ANCLA. Para una primera prueba, pide el índice de `studio-web` o una vista de `studio/diseno/frai-studio.figcraft`.

## Usar desde Codex

| Necesidad | Herramienta |
| --- | --- |
| Encontrar los diseños de Studio | `design_index` con `repo: "studio.irf.rocks"`. Devuelve el editable, el README y las vistas PNG versionadas. |
| Leer el sistema de diseño | `design_system` con `repo` (y opcionalmente `path`) devuelve, por cada diseño versionado, las secciones de reglas visuales del README de su carpeta, los archivos de tokens que haya (`design-system.json`, `tokens.json`, `design-system.md`) y las variables, estilos y componentes nativos del `.figcraft`. Va antes de proponer. |
| Alinear con el código | `design_tokens` con `repo`, `path`, las hojas CSS (`sources`) y los archivos de interfaz (`code`) lee las variables CSS reales y devuelve la colección (mismos nombres que `--var`, modos claro/oscuro, `codeSyntax` `var(--x)`), los estilos de texto con la familia que fry dibuja de cada pila, las fuentes que faltan y los componentes candidatos (clases con caja que usa el código). Con `request_id` y `apply: true` importa las variables y estilos al editable de la solicitud y guarda `design-system.json` junto al diseño, para que la siguiente vez baste `repo` y `path`. Repetirlo actualiza sin duplicar. |
| Auditar la alineación | `design_audit` con `request_id` (o `repo` y `path`) compara el editable con el código: pinturas ligadas a variables del código, literales que tienen variable única (y la corrección `variable.bind`), colores fuera del sistema, fuentes fuera de las pilas, componentes sin instancias y modos de cada frame. Con `apply: true` aplica las correcciones seguras. Un diseño se entrega con `alineado: true` o con las excepciones explicadas. |
| Refrescar el índice | `design_refresh` trae `origin` y avanza con fast-forward cada checkout configurado. Un timer de usuario en fry lo corre cada 15 minutos junto con el índice de recientes de FigCraft, así un diseño aceptado aparece en todos los clientes y en la app. |
| Mocks y diseño real | Los mocks se bocetan como SVG en la conversación del cliente y se iteran ahí; no se importan. Al aprobarlos, el diseño real se construye nativo con `design_request` y `design_edit`, fiel a los mocks, y se revisa con `design_preview`. |
| Pedir un diseño | `design_request` con repo o alias, ruta relativa y brief. Si la ruta existe, crea una copia de trabajo. Una ruta nueva abre una solicitud lista para editar. |
| Revisar o editar | `design_context` devuelve capas y propiedades, `design_preview` devuelve un PNG inline y `design_edit` aplica un lote de comandos nativos. `design_commands` muestra el esquema de los comandos. |
| Guardar vista para revisar en Git | `design_export_preview` escribe en el `png/` junto al diseño con `apply: true`. Para reemplazar un PNG diferente se confirma su hash. |
| Traer o enviar el editable | `design_sync` muestra primero la dirección y las huellas. Con `apply: true` trae del checkout o entrega al checkout. Los cambios de ambos lados se muestran como conflicto. |
| Versionar y enviar una revisión | `design_stage` agrega el archivo al índice normal de Git. `design_publish` usa una rama de revisión con un solo archivo y deja intactos la rama de trabajo y el staging. Con `apply: true, push: true` la envía a `origin` cuando ese checkout autoriza publicación. |
| Aceptar un diseño | `design_accept` con `request_id` (o `repo` y `branch`) integra la rama de revisión `figcraft/*` en la rama de edición del catálogo. Sin `apply` muestra el plan: `fast-forward`, `merge` o `ya integrada`. Con `apply: true, push: true` lo envía a `origin`, si el checkout tiene `accept`, y borra la rama de revisión. |
| Traer una revisión remota concreta | `design_fetch` actualiza las referencias sin cambiar el checkout. Usa `design_request` con una `ref`, por ejemplo `origin/master` o un SHA, para abrir ese editable. |
| Vincular diseño y componentes de código | `design_code_connect` importa o exporta el `figcraft.connect.json` con el motor de FigCraft. El archivo se mantiene junto al editable por omisión. |
| Retomar solicitudes | `design_requests` y `design_status` muestran el brief, archivo de trabajo y estado. |

Desde una terminal de fry, `./frai-figcraft-tool <herramienta> '<JSON>'` (o `@archivo.json`) llama la misma herramienta con la misma validación que un cliente MCP; las imágenes de `design_preview` se guardan como PNG (`--png-dir`). Sirve para agentes que no tienen el MCP conectado.

Los lotes de `design_edit` admiten también `codeConnect.*`, `annotation.*` y `edit.*` (por ejemplo `edit.duplicate`). Un paso con `"as": "x"` se referencia después con `{"$ref": "x"}`. Para borrar una vista obsoleta, bórrala del `png/` del checkout: la siguiente publicación la quita del repo y `design_accept` lo integra.

Ejemplo de solicitud desde Codex:

```json
{
  "repo": "studio-web",
  "path": "studio/diseno/frai-studio.figcraft",
  "brief": "Proponer un estado vacío para Library. Mantener los componentes y tokens existentes.",
  "request_id": "studio-library-empty"
}
```

El ID permite reintentar o retomar la misma solicitud. Antes de entregar, revisa un PNG y los hashes de `design_status`. Si ambos archivos cambiaron, conserva los dos, abre una solicitud desde la revisión que quieras tomar como base y reaplica los cambios deseados. Un `.figcraft` se sincroniza como archivo binario completo. El lote de edición acepta comandos como `node.create` y `node.set` y puede referenciar el resultado de un paso por `as`.

`design_accept` cierra el ciclo. La rama de revisión debe tener un solo commit que cambie un solo `.figcraft`. Si la rama de edición no avanzó, la acepta con fast-forward. Si avanzó con otros archivos, crea un merge que conserva esos cambios y solo reemplaza el diseño. Si el diseño también cambió en la rama de edición, la rechaza: abre otra solicitud desde esa revisión y reaplica. El push no fuerza nada, así que una carrera con otro push falla sin perder datos. Después del push el checkout local avanza con fast-forward (si tiene cambios propios que difieren de origin, no se toca y la respuesta lo dice). La solicitud guarda el commit aceptado en `design_status`.

## Sistema de diseño compartido con el código

Cada carpeta de diseño puede tener un `design-system.json` (`version`, `collection`, `sources`, `code`) que apunta a las hojas CSS y archivos de interfaz del servicio. Reglas:

- La colección de variables se llama como el servicio y cada variable como su `--var` del CSS, con `codeSyntax.WEB = var(--var)`. Los modos salen de `:root`, `[data-theme=…]`, `.dark`/`.light` y `prefers-color-scheme`.
- Las fuentes son la primera familia de la pila del código que fry tiene instalada (o su equivalente métrico). `design_tokens` lista las que faltan; se instalan en fry, no se sustituyen a mano. Las fuentes de glifos (Noto Music, emoji, símbolos) se permiten como respaldo.
- Los componentes se nombran como la clase del código (`.btn`, `.chip`, `.tab`…) y las pantallas usan instancias, no copias.
- Antes de publicar, `design_audit` debe dar `alineado: true` o las excepciones deben quedar en el README de la carpeta.

`design_publish` usa como padre la rama de edición de `origin`. Si esa rama cambió el archivo desde la revisión usada al abrir el diseño, devuelve un conflicto. Las ramas de revisión se llaman `figcraft/<id-de-solicitud>-<hash>`. Cada variante de contenido tiene su rama. La publicación incluye el editable y las vistas PNG de su carpeta png/ que difieran de origin (las que deja design_export_preview); el mapa de código se versiona desde el checkout. Así el diseño aprobado termina completo en el repo del servicio, sin depender de dónde esté el checkout local.

## Instalar

Requiere Linux, Python 3.10+, Git y `figcraft-cli`. En fry se verificó con FigCraft 0.19.0. Para otro host, clona el repo del MCP, el vault y los repos que quieras habilitar. Copia [el ejemplo](examples/figcraft-mcp.config.json) a `~/.config/frai-figcraft/config.json` y pon las rutas absolutas. Guarda el archivo con permisos 0600.

```sh
codex mcp add frai-figcraft -- "$PWD/frai-figcraft-mcp" \
  --config "$HOME/.config/frai-figcraft/config.json"
codex mcp get frai-figcraft
```

Abre una sesión nueva de Codex y prueba `design_index`. El servidor usa stdio. Otro cliente puede ejecutarlo en fry por un SSH autenticado que preserve stdin/stdout, con el proceso corriendo como el usuario propietario de los checkouts. No necesita un puerto de FigCraft ni un contenedor.

| Configuración | Efecto |
| --- | --- |
| `catalog` | Ruta a la nota del vault. También admite el mecanismo de descubrimiento de la CLI. |
| `figcraft_cli` | Binario de FigCraft instalado. |
| `repositories` | Mapa con los IDs del catálogo y las rutas locales de los checkouts. Se coteja `origin` con el remoto canónico. |
| `writable` | Permite entregar archivos, exportar vistas y preparar ramas en el checkout. |
| `publish` | Habilita push al remoto con la confirmación explícita del argumento `push`. |
| `accept` | Habilita que `design_accept` envíe a la rama de edición de `origin` (por ejemplo `master`). Va aparte de `publish`. |
| `git_transport` | `origin` usa el transporte del repo. `github-https` usa el acceso autenticado de `gh` cuando el remoto es GitHub. |

Los borradores y briefs se guardan con permisos privados en `~/.local/state/frai-figcraft/`. Se puede fijar otra ruta mediante `--state`. FigCraft abre una sesión headless confinada para cada operación. La configuración local y los archivos de trabajo quedan fuera del repo.

## Incorporar otra carpeta de diseño

En `notes_frai`, añade una fila a la tabla `Diseños` del catálogo con un ID, el componente Git dueño, la carpeta relativa exacta, el estado y la evidencia. En la configuración del MCP agrega el checkout real para ese repo. Valida con `frai-catalog validate --checkout ID=/ruta/al/repo`. `design_index` lee los archivos `.figcraft` del índice Git dentro de esas carpetas, con sus vistas y documentación vecinas. Para un archivo nuevo, la operación de entrega lo escribe y `design_stage` permite que el índice lo descubra antes del commit.

La [guía de frai-catalog](docs/catalogo.md) describe sus consultas de contratos, impacto y datos.

## Verificar

```sh
python3 -m unittest discover -s tests -v
```

Las pruebas de integración con FigCraft crean archivos de verdad, abren contexto, renderizan PNG, verifican conflictos y publican una rama a un remoto de prueba. Se omiten automáticamente en entornos que carecen del binario. El catálogo y el protocolo MCP tienen pruebas sin esa dependencia.

Instala [las dependencias HTTP](requirements-http.txt) para incluir las pruebas de metadata, OAuth y nginx de la Pi. CI usa ese entorno y un catálogo sintético.

## Publicación HTTPS en la Raspberry Pi

La misma implementación de herramientas también corre con Streamable HTTP y OAuth 2.1. El patrón es el de ANCLA Búsqueda: nginx en `irf-webserver` publica, y el servicio con su motor nativo corre en fry. La [guía de despliegue](docs/publicacion-pi.md) cubre la ruta, instalación, verificación y cambio de clientes.
