# Frai Catalog

Índice de repositorios, contratos y clientes para cambiar servicios de Frai desde Codex. La fuente editable es la nota `03. Servicios/Catalogo-de-repositorios-y-clientes.md` del vault privado `notes_frai`. La CLI lee Markdown y funciona localmente con Python 3.10 o superior. Git solo es necesario para contrastar checkouts.

## Instalar y comprobar

Desde la carpeta donde quieras colocar los repositorios, si todavía no los tienes:

```sh
git clone git@github.com:IrfDev/frai_remote_ai_designer.git
git clone git@github.com:IrfDev/notes_frai.git
cd frai_remote_ai_designer
./frai-catalog validate
```

Desde el checkout de la CLI puedes instalar el comando para tu usuario:

```sh
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/frai-catalog" "$HOME/.local/bin/frai-catalog"
"$HOME/.local/bin/frai-catalog" validate
```

Si te conviene invocarlo por nombre, incluye `$HOME/.local/bin` en `PATH`. Para desinstalar, elimina ese enlace simbólico. El catálogo se busca en el directorio actual y sus padres, junto al checkout de la CLI (repos hermanos `frai` o `notes_frai`) y en `~/notes/frai`. Usa `--catalog /ruta/a/la/nota.md` antes del subcomando, o la variable `FRAI_CATALOG`, para fijar un checkout concreto. `validate` imprime la ruta que efectivamente leyó.

## Consultar antes de editar

```sh
frai-catalog find studio.irf.rocks
frai-catalog find 'https://studio.irf.rocks/api/projects/demo/edit'
frai-catalog find finance_period
frai-catalog impact sports-overlay --contract garmin-readers
frai-catalog impact sports-overlay --contract garmin-readers --transitive
frai-catalog impact --repo IrfDev/ai-home-services --path studio/web/
frai-catalog impact --contract finance-period --transitive --format json
frai-catalog coverage
```

- `find` devuelve los IDs que coinciden, su lugar de edición, contratos, despliegues, datos y fuentes. Reconoce alias, rutas concretas para endpoints parametrizados y remotos GitHub.
- `impact` devuelve los contratos seleccionados y las relaciones concretas que hay que revisar, incluida una prueba por consumidor. `--transitive` sigue únicamente las propagaciones registradas y marca el resultado indirecto. Una misma app puede aparecer en varias relaciones si el cambio alcanza varios contratos.
- `--path` selecciona una carpeta y los componentes dentro de ella. Para un archivo o subcarpeta muestra primero el ámbito más específico del checkout. Combínalo con `--repo` cuando distintos repos usen la misma carpeta.
- `coverage` también lista `interfaces_sin_diseno`: componentes `frontend`, `app` o `app de reloj` sin fila en «Diseños» (cuenta como cubierto si una fila lo nombra o su carpeta vive bajo la ruta del componente en el mismo repo). Al agregar una UI nueva, agrega su carpeta de diseño y el refresco de FigCraft la indexa.
- `coverage` explica qué quedó sin rastrear. Un consumo `pendiente` se presenta como hipótesis y uno `retirado` como evidencia histórica. Una consulta con cobertura parcial puede omitir clientes desconocidos.
- En JSON, `objetivos` incluye repositorio, componente, contratos, despliegues y datos. `impact` agrega `consumidores`, `propagaciones` y `cobertura`. `fuentes` contiene las referencias efectivamente citadas.

## Mantener las fichas

Edita las tablas desde Obsidian o el editor. Conserva los encabezados, usa `—` en campos opcionales y `<br>` para valores múltiples. Escribe un separador vertical literal como `\|`. La versión del formato está en el comentario `frai-catalog:v1`.

| Tabla | Qué registra |
| --- | --- |
| Fuentes | Fecha, referencia y alcance de lo observado. |
| Repositorios | Remoto, rama de edición, checkout conocido y responsable. |
| Componentes | Ubicación Git o configuración administrada. Una ficha por ámbito de edición. |
| Contratos | Proveedor, entrada, alias, superficie de lectura/escritura, referencia al código y recurso MCP si aplica. |
| Consumos | Una fila por par cliente–contrato, lugar de uso y comprobación. |
| Propagaciones | Una fila por par de contratos cuando un cambio puede alcanzar al segundo. |
| Despliegues | Entorno, unidad, manifiesto y revisión observada con fecha. |
| Datos | Dueño, rol, escritores, lectores y comprobación de respaldo y recuperación. |
| Cobertura | Huecos, motivo y siguiente comprobación. |

Usa IDs estables en minúsculas y evidencia fechada. Un checkout conocido puede quedar sin remoto si no hay evidencia de cuál es el canónico. Para una herramienta MCP registra su recurso en la ficha. El impacto transitivo incluye los clientes del recurso y la cobertura indica si su uso concreto fue observado. Para un cambio incompatible, valida primero el contrato y los consumidores con datos de prueba. Cuando corresponda, publica compatibilidad con ambas versiones, mueve los consumidores, verifica y registra la nueva revisión con fecha antes de retirar la anterior.

## Validar y generar vistas

```sh
frai-catalog validate
frai-catalog validate \
  --checkout notes-frai=../notes_frai \
  --checkout ai-home-services=../ai-home-services \
  --checkout sports-overlay=../sports_overlay
frai-catalog export --format markdown > /tmp/frai-catalog.md
frai-catalog export --format json > /tmp/frai-catalog.json
python3 -m unittest discover -s tests -v
```

`validate` revisa esquema, fechas, estados, IDs, pares duplicados y referencias cruzadas. Con `--checkout` contrasta `origin` y rutas de componentes y manifiestos en el `HEAD` de cada checkout. La revisión operativa se verifica de forma independiente en la unidad o el pod. La CLI devuelve 0 en éxito, 1 si no hay coincidencias y 2 si hay un problema de argumentos, catálogo o checkout.

Las vistas exportadas contienen el mismo inventario interno. Consérvalas dentro del alcance del vault. CI corre pruebas con un catálogo sintético en este repo, y la comprobación con datos de Frai se hace desde el checkout privado. Los estados de recuperación en la nota requieren su propia prueba de restauración.
