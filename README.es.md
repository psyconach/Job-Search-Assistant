# jobsearch

[English](README.md) · **Español**

Asistente local de búsqueda de trabajo escrito en Python. Obtiene ofertas desde fuentes con API o feed público, las filtra por stack, sueldo y modalidad, calcula el porcentaje de match contra un CV maestro y muestra los resultados en un panel local.

> Estado: desarrollo inicial. Ya están el almacenamiento de ofertas (SQLite), la lectura del CV maestro, el CV a medida en PDF, los conectores de Get on Board, Remote OK y We Work Remotely, los filtros de sueldo, modalidad y stack, y el porcentaje de match; siguen el conector de alertas por correo y el panel.

## Principios

- **La persona decide:** la herramienta nunca envía una postulación. Puede preparar documentos y prellenar formularios, pero el clic final es siempre del usuario.
- **Respeto por las fuentes:** solo APIs oficiales, feeds públicos y correos de alerta a los que el usuario está suscrito. Sin scraping de sitios que lo prohíben, sin evadir CAPTCHA ni detección de bots, y con límites de consulta por fuente.
- **Sin secretos en el código:** las credenciales viven en un archivo `.env` local que nunca se versiona.
- **Los datos personales se quedan en local:** el CV maestro y la base de datos viven fuera del repositorio o en carpetas ignoradas por Git.

## Fuentes previstas

| Fuente | Acceso |
| --- | --- |
| Get on Board | API pública |
| Remote OK | API JSON pública (con atribución) |
| We Work Remotely | Feeds RSS públicos (con atribución) |
| LinkedIn, Laborum | Correos de alerta leídos por IMAP (sin automatizar sus sitios) |

## Primeros pasos (Windows, PowerShell)

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
pre-commit install
copy .env.example .env
copy config.example.yaml config.yaml
pytest
```

## Obtener ofertas

Las ofertas vienen de APIs públicas (sin key). Los términos de búsqueda y los límites van en `sources` dentro de `config.yaml`:

```powershell
python -m jobsearch.sources getonboard
python -m jobsearch.sources getonboard --query python --query django --max-pages 1
python -m jobsearch.sources remoteok
python -m jobsearch.sources remoteok --query python --query django
python -m jobsearch.sources weworkremotely
python -m jobsearch.sources weworkremotely --category remote-back-end-programming-jobs --query python
python -m jobsearch.sources remotive
python -m jobsearch.sources himalayas --query python --max-pages 2
python -m jobsearch.sources jobicy
```

Las ofertas se guardan en la base local con deduplicación (misma oferta, republicaciones idénticas y posibles duplicados entre fuentes). Cada conector espera entre consultas, se detiene cuando la API lo pide, se identifica con un User-Agent honesto y conserva el enlace a la oferta original, así que la postulación siempre se hace en el sitio de la fuente:

- **Get on Board:** una búsqueda por término, con páginas; la fuente se muestra como «Get on Board», como piden sus [términos](https://www.getonbrd.com/about/tos#public-api-use).
- **Remote OK:** un único feed con las ~100 ofertas más nuevas (sin búsqueda ni páginas), que se pide una vez por corrida y se filtra localmente con `sources.remoteok.keywords`. Como piden los términos de la API, cada oferta enlaza a su página en [Remote OK](https://remoteok.com) y Remote OK aparece como fuente; no se usa su logo.
- **We Work Remotely:** un feed RSS público por categoría (sin búsqueda ni páginas), una consulta por cada categoría de `sources.weworkremotely.categories`, filtrado localmente con `sources.weworkremotely.keywords` (`--category` y `--query` los reemplazan). Los feeds se renuevan cada hora, así que correrlo más seguido no aporta. Como piden los [términos de los feeds](https://weworkremotely.com/remote-job-rss-feed), cada oferta enlaza a su página en We Work Remotely, donde se postula; su nombre y logo no se usan para identificar esta herramienta. Como sus términos de API prohíben almacenar sus datos, de cada oferta solo se guardan título, empresa, enlace y fecha (sin descripción, ubicación ni skills).
- **Remotive, Himalayas y Jobicy:** APIs públicas sin clave. Cada oferta guarda su fuente y el enlace a la oferta en ese sitio, nada se reenvía a otros sitios y cada respuesta se guarda en caché en `cache/` junto a la base el tiempo que pide cada fuente (Remotive 6 h, porque permite 4 consultas al día y publica con 24 h de retraso; Himalayas y Jobicy 1 h). Las ofertas vencidas no se guardan y el panel oculta las guardadas cuando vencen. Estas APIs no traen tags de skills, así que sus ofertas aún no tienen match de stack.

## Filtrar ofertas

Los filtros descartan las ofertas guardadas que claramente no calzan, según `salary`, `modality` y `stack` en `config.yaml`. Un dato faltante nunca descarta una oferta: se mantiene con una marca (sin sueldo, modalidad desconocida, sin ciudad, sin skills). Los años de experiencia no se revisan, y pedir inglés avanzado solo agrega una marca.

- **Sueldo:** el tope del rango publicado, mensual, convertido a CLP con la tasa fija `usd_to_clp` y llevado a líquido estimado con `net_ratio` (los sueldos publicados son brutos), debe alcanzar `min_clp_net`.
- **Modalidad:** las remotas pasan; las híbridas y presenciales deben nombrar una de las ciudades aceptadas, y se descartan cuando su ubicación es conocida y está en otro lugar.
- **Stack:** al menos `min_match` por ciento de las skills de la oferta (sus tags más las skills del CV maestro que aparecen en su texto) deben estar en el CV maestro. Las skills faltantes sobre ese porcentaje no la descartan. Un tag que nombra una plataforma completa del CV maestro (`AWS`, `Azure`, `Power Platform`) cuenta, porque el CV lista sus servicios; un tag más largo como `AWS Glue`, no. Una oferta sin tags de skills tiene un porcentaje desconocido: su texto muestra qué skills del CV menciona, nunca cuáles faltan.

Para ver cómo quedan las ofertas guardadas (no se escribe nada en la base):

```powershell
python -m jobsearch.core.filters
python -m jobsearch.core.filters --show discarded --source remoteok --limit 50
```

El resumen muestra motivos de descarte, marcas y los tags faltantes más comunes; los tags que no son skills se pueden agregar a `stack.ignore_tags`.

## Match de ofertas

Cada oferta recibe un porcentaje de match de 0 a 100 y una variante sugerida del CV maestro (A–E):

- **Porcentaje:** `skills_weight` (0,7) por el porcentaje de stack de arriba, más el resto por el calce de rol: 100 si el título nombra un término de la columna «Úsala en ofertas de…» de alguna variante del CV maestro (por ejemplo «Backend», «AI Engineer», «Full Stack»), 50 si no. Una oferta se sugiere cuando pasa los filtros y alcanza `match.threshold` (65). Las ofertas con stack desconocido (sin tags de skills, como las de We Work Remotely) quedan sin porcentaje.
- **Variante:** la que tiene más términos de «Úsala en ofertas de…» en el título; en empate, la que muestra más skills de la oferta (sus categorías de habilidades, titular, perfil y bullets), y luego la primera de la tabla.

```powershell
python -m jobsearch.core.matcher --dry-run
python -m jobsearch.core.matcher --show kept --source getonboard --limit 50
```

Sin `--dry-run`, los resultados se guardan en la tabla `matches` (una fila por oferta, reemplazada en cada corrida) para el panel. Cada fila guarda el desglose: porcentaje de stack, calce de rol, variante y motivo, skills que calzan y que faltan, y las skills del CV que la variante no muestra.

## Panel

Una página local con las ofertas guardadas ordenadas por match, que se abre en tu navegador. Corre solo en este computador (`127.0.0.1`) y no envía estadísticas de uso.

```powershell
python -m jobsearch.panel
python -m jobsearch.panel --port 8502 --no-browser
```

El % de match es el de la última corrida de `python -m jobsearch.core.matcher`; los filtros se aplican con tu `config.yaml` actual y las ofertas que no los pasan se ocultan salvo que pidas verlas. Las ofertas postuladas o descartadas (y sus republicaciones idénticas) se ocultan. Elige una fila para ver el desglose del match (variante de CV, skills que calzan y que faltan) y márcala con **Descartar** o **Postulé**: ese estado es lo único que el panel escribe. Se detiene con Ctrl+C.

## CV maestro

El CV maestro es un archivo Markdown que vive fuera del repositorio; su ruta absoluta va en `CV_MASTER_PATH` (`.env`). Para comprobar que se lee bien (variantes, bullets por ID, habilidades):

```powershell
python -m jobsearch.core.cv_master
```

El comando solo muestra IDs y conteos. Los sinónimos de habilidades adicionales van en `skills.synonyms` de `config.yaml`; solo amplían cómo se reconocen las habilidades existentes y nunca agregan nuevas.

## CV a medida (PDF)

Arma un PDF de una página apto para ATS para una oferta, con la plantilla ATS del CV maestro: una columna, texto seleccionable, sin foto, tamaño carta, márgenes de 2 cm, Calibri 11 pt (Carlito si falta Calibri; Helvetica con aviso si no hay ninguna) y las secciones PERFIL, EXPERIENCIA, PROYECTOS, EDUCACIÓN, HABILIDADES e IDIOMAS (CERTIFICACIONES solo si hay alguna). Usa solo piezas del CV maestro: titular, perfil y bullets de la variante tal como están escritos, la línea de ciudad y modalidad de su encabezado, los proyectos fijos más hasta dos proyectos propios publicados que mejor calcen con la oferta, y hasta cinco líneas de habilidades en el orden de la variante (nombres cortos, primero las que pide la oferta; la línea opcional de Consultoría solo si la oferta pide trato con clientes). No reescribe ni inventa nada, y deja fuera los proyectos que aún no tienen enlace. Si el CV no cabe en una página, recorta en el orden de la plantilla (línea de Consultoría, práctica a una línea, categorías de habilidades que la oferta no pide, el bullet técnico que menos calza) e informa qué recortó; nunca achica letra, márgenes ni espaciado. Guarda la descripción de la oferta en un archivo de texto y ejecuta:

```powershell
python -m jobsearch.cv oferta.txt --company "Acme"
python -m jobsearch.cv oferta.txt --variant A --lang en
python -m jobsearch.cv --posting-id 29
```

`--posting-id` arma el CV para una oferta guardada (el matcher muestra los IDs), con su título, tags y empresa. Sin `--variant`, sugiere la variante con la regla del match, así que una oferta guardada recibe la misma variante que en su match; sin `--lang`, usa el idioma de la oferta. Los datos de contacto salen de las variables `CV_*` del `.env` (`CV_LOCATION_ES`/`CV_LOCATION_EN` solo si el CV maestro no tiene sección de encabezado), y el PDF se guarda en `CV_OUTPUT_DIR` (por defecto `~/.jobsearch/cv`).

## Desarrollo

```powershell
ruff check .                 # lint (incluye reglas de seguridad)
ruff format .                # formato
pytest                       # pruebas
pip-audit --skip-editable    # vulnerabilidades conocidas en dependencias
pre-commit run --all-files
```

Los mensajes de commit siguen [Conventional Commits](https://www.conventionalcommits.org/), en inglés. Ver [CONTRIBUTING.md](CONTRIBUTING.md).

## Seguridad

Ver [SECURITY.md](SECURITY.md).
