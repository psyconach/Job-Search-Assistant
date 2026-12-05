# jobsearch

[English](README.md) · **Español**

Asistente local de búsqueda de trabajo escrito en Python. Obtiene ofertas desde fuentes con API o feed público, las filtra por stack, sueldo y modalidad, calcula el porcentaje de match contra un CV maestro y muestra los resultados en un panel local.

> Estado: desarrollo inicial. Ya están el almacenamiento de ofertas (SQLite) y la lectura del CV maestro; siguen los conectores, el match y el panel.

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

## CV maestro

El CV maestro es un archivo Markdown que vive fuera del repositorio; su ruta absoluta va en `CV_MASTER_PATH` (`.env`). Para comprobar que se lee bien (variantes, bullets por ID, habilidades):

```powershell
python -m jobsearch.core.cv_master
```

El comando solo muestra IDs y conteos. Los sinónimos de habilidades adicionales van en `skills.synonyms` de `config.yaml`; solo amplían cómo se reconocen las habilidades existentes y nunca agregan nuevas.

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
