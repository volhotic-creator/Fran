# AutodocScrapper — Contexto del proyecto

## ¿Qué hace este proyecto?

Descarga imágenes y precios de productos de autopartes desde **autodoc.es**, leyendo los SKUs desde un archivo Excel de inventario.

- Organiza las imágenes en carpetas por marca y SKU
- Genera reportes Excel con precio, estado y cantidad de fotos por SKU
- Incluye modo auditoría (sin scrapear) para revisar el estado actual

## Archivo fuente

`Inventario 221 (1).xlsx` — ubicado en `C:\Users\{usuario}\Downloads\` o donde el usuario lo tenga.

Columnas clave:
- `N° Fabricante` → SKU del producto
- `Marca` → nombre de la marca (Elring, Victor Reinz, LUK, Kolbenschmidt, etc.)
- `N° Original` → EAN/OEM como fallback de búsqueda

## Cómo correr

```bash
# Instalar dependencias (solo la primera vez)
pip install -r requirements.txt
playwright install chromium

# Scrapear una marca
python main.py "C:\ruta\al\inventario.xlsx" "Victor Reinz"
python main.py "C:\ruta\al\inventario.xlsx" "Elring"
python main.py "C:\ruta\al\inventario.xlsx" "LUK"
python main.py "C:\ruta\al\inventario.xlsx" "Kolbenschmidt"

# Solo generar reporte (sin scrapear, lee carpetas existentes)
python main.py "C:\ruta\al\inventario.xlsx" "Victor Reinz" --reporte
```

## Outputs

```
outputs/
  imagenes/
    Victor Reinz/
      14-32383-01/          ← carpeta por SKU normalizado
        14-32383-01_1.jpg
        14-32383-01_2.jpg
        .done               ← marcador: ya fue procesado (no se reprocesa)
    Elring/
      819_850/
        819_850_1.jpg
        .done
    LUK/
      623_3155_00/
        623_3155_00_1.jpg
        .done
    Kolbenschmidt/
      50006381/
        50006381_1.jpg
        .done
  REPORTE_AUTODOC_{timestamp}.xlsx    ← SKU, precio, estado, fotos
  AUDITORIA_{Marca}_{timestamp}.xlsx  ← resumen sin scrapear
```

## Regla crítica de marca

**NUNCA aceptar resultados de una marca distinta a la buscada.**

Si buscamos "Victor Reinz 14-32383-01" y autodoc devuelve un producto de Elring → se descarta.

El filtro se aplica por el slug de la URL del producto:
- Victor Reinz → URL contiene `/reinz/` o `/victor-reinz/`
- Elring → URL contiene `/elring/`
- LUK → URL contiene `/luk/`
- Kolbenschmidt → URL contiene `/kolbenschmidt/` o `/ks/`

## Normalización de SKUs por marca

Cada marca tiene su propio formato de SKU:

| Marca | Formato en Excel | Formato normalizado | Carpeta (`sku_safe`) |
|-------|-----------------|--------------------|-----------------------|
| Elring | `819850` (6 dígitos) | `819.850` | `819_850` |
| Victor Reinz | `14.32383.01` | `14-32383-01` | `14-32383-01` |
| LUK | `623 3155 00` (con espacios) | `623 3155 00` (sin cambio) | `623_3155_00` |
| Kolbenschmidt | `50006381` (numérico) | `50006381` (sin cambio) | `50006381` |

**Siempre usar `sku.replace(".", "_").replace(" ", "_")` para los nombres de carpeta.**

## Sistema de resume

El scraper es resistente a interrupciones. Si se corta (browser crash, Cloudflare, etc.) se puede volver a correr el mismo comando — saltea automáticamente los SKUs que ya tienen carpeta con `.done` o con fotos.

## Cloudflare / Browser

- El scraper intenta usar el perfil real de Chrome del usuario (evita Cloudflare Turnstile)
- Si Chrome está abierto, usa Chromium con flags anti-bot como fallback
- Si aparece un captcha Cloudflare, **resolverlo manualmente** — el scraper espera hasta 20 segundos

## Imágenes — estado conocido

### CDN de autodoc
- URL formato: `https://cdn.autodoc.de/thumb?id={prod_id}&m=0&n={0,1,2}&lng=es`
- `m=0` = resolución máxima disponible en thumb
- `m=1` = pequeña, `m=2` = ícono
- El endpoint `main?` (sin marca de agua) existe pero **siempre timeout** — no está disponible públicamente

### Por marca
- **Victor Reinz**: imágenes ~54KB, ~600×275px — sin marca de agua (autodoc tiene imágenes HQ para esta marca)
- **Elring**: imágenes medianas, sin problemas
- **LUK**: imágenes sin problemas
- **Kolbenschmidt**: imágenes ~16KB, 375×375px — **con marca de agua de autodoc.es**
  - Es lo máximo disponible en autodoc para esta marca
  - El endpoint `main?` no es accesible ni con sesión de browser ni con cookies
  - No hay forma conocida de obtenerlas sin marca de agua desde autodoc.es

## Marcas procesadas (estado a junio 2025)

| Marca | SKUs | Con fotos | Sin foto en autodoc | Pendientes |
|-------|------|-----------|--------------------:|-----------|
| Elring | 21 | 21 | 0 | 0 ✅ |
| Victor Reinz | 349 | 334 | 15 | 0 ✅ |
| LUK | 53 | 49 | 4 | 0 ✅ |
| Kolbenschmidt | 275 | en proceso | — | — 🔄 |

## Marcas pendientes (del inventario, aún no procesadas)

Del archivo `Inventario 221 (1).xlsx` quedan por trabajar:
- Febi Bilstein
- Mahle
- Sachs
- ATE
- Bosch
- NGK
- Valeo
- Gates
- Dayco
- Continental / Contitech
- Ajusa

Para agregar una nueva marca, asegurarse de que su slug esté en `slugs_de_marca()` en `main.py`.

## Slugs de marca en autodoc.es

```python
mapeo = {
    "victor reinz": ["reinz", "victor-reinz"],
    "febi bilstein": ["febi-bilstein", "febi"],
    "elring":        ["elring"],
    "ajusa":         ["ajusa"],
    "mahle":         ["mahle"],
    "kolbenschmidt": ["kolbenschmidt", "ks"],
    "luk":           ["luk"],
    "sachs":         ["sachs"],
    "ate":           ["ate"],
    "bosch":         ["bosch"],
    "ngk":           ["ngk"],
    "valeo":         ["valeo"],
    "gates":         ["gates"],
    "dayco":         ["dayco"],
    "continental":   ["continental", "contitech"],
}
```

## Columnas del reporte Excel de salida

`SKU | Estado | Precio | SKU_Verificado | Fotos_Guardadas | Titulo | URL_Producto | Busqueda_Usada`

- `SKU_Verificado`: "SI" si el SKU buscado aparece en la URL/título del producto encontrado, "NO - revisar" si no
- `Busqueda_Usada`: qué query encontró el producto (Marca+SKU, SKU solo, o EAN)

## Dependencias

```
playwright>=1.44.0
pandas>=2.0.0
openpyxl>=3.1.0
requests>=2.31.0
```

Instalar browsers de Playwright: `playwright install chromium`

## Estructura de archivos

```
C:/AutodocScrapper/
  main.py           ← scraper principal
  requirements.txt
  CLAUDE.md         ← este archivo
  inputs/           ← poner aquí el Excel de inventario (opcional)
  outputs/
    imagenes/       ← imágenes organizadas por marca/SKU
    REPORTE_*.xlsx
    AUDITORIA_*.xlsx
```
