# AutodocScrapper

Pipeline modular e idempotente de scraping para autodoc.es.
Extrae precios, imágenes, especificaciones técnicas y vehículos compatibles de repuestos de auto por SKU de fabricante.

---

## Requisitos

- Python 3.11+
- Google Chrome instalado
- Perfil de Chrome `Profile 11` (cuenta `volhotic@gmail.com`) — necesario para evitar Cloudflare

```bash
pip install -r requirements.txt
playwright install chromium
```

---

## Estructura del proyecto

```
AutodocScrapper/
  main.py                      # scraper masivo por marca (imágenes + precio)
  test_producto.py             # scrape_sku() — módulo atómico exhaustivo
  run_batch.py                 # runner batch: lee Excel → scrape_sku() por fila
  PLAN_TESTEO_BILSTEIN.md      # referencia operativa: validaciones, errores, RAW
  requirements.txt
  outputs/                     # generado automáticamente (gitignored)
  inputs/                      # Excel de entrada (gitignored)
```

---

## Uso rápido

### Un SKU individual

```bash
python test_producto.py "22-183705" "Bilstein"

# Con EAN como fallback si el SKU no se encuentra:
python test_producto.py "H259027.7.1" "FTE" "4028977174019"
```

### Batch desde Excel

El Excel de entrada debe tener columnas: `Descripcion`, `SKU`, `Marca`, `EAN`

```bash
python run_batch.py ruta\al\archivo.xlsx
```

### Scraping masivo de imágenes por marca (inventario completo)

```bash
python main.py "C:\Users\matia\Mi unidad\Volhotic\00_Origin_Data\Inventario 221.xlsx" "Febi"
python main.py "C:\Users\matia\Mi unidad\Volhotic\00_Origin_Data\Inventario 221.xlsx" "Textar"
```

---

## Outputs

### Por SKU (`test_producto.py` / `run_batch.py`)

```
outputs/
  RAW_{SKU}_{Marca}.json     # 48 campos en JSON — fuente de verdad para reproceso
  RAW_{SKU}_{Marca}.xlsx     # hoja RAW + hoja Vehiculos expandida
  BATCH_resultado.xlsx       # consolidado de todos los SKUs del batch
```

### Imágenes

```
D:\Volhotic\Imagenes\
  {Marca}\
    {SKU_safe}\
      {SKU_safe}_1.jpg
      .done              # marcador de idempotencia — no se reprocesa
```

---

## Campos del RAW (48 columnas)

| Grupo | Campos clave |
|-------|--------|
| Identificación | `SKU_Input`, `Marca_Input`, `EAN_Input`, `Timestamp`, `Busqueda_Usada` |
| Paso 1 — Búsqueda | `P1_Status`, `URL_Producto`, `Prod_ID_Autodoc` |
| Precio | `Precio_Base`, `Precio_PLUS`, `Precio_Unitario`, `Precio_x2`, `PVPR`, `Descuento_pct`, `IVA_pct`, `Envio`, `Stock`, `PayPal_Cuotas`, `Vendido_Por` |
| Ficha del producto | `Titulo`, `Subtitulo`, `EAN`, `Numero_Autodoc`, `Numero_Fabricante`, `Referencias_OEM`, `Categoria`, `Rating`, `Num_Resenas`, `Descripcion` |
| Imágenes | `P3_Status`, `Fotos_Count`, `Fotos_Rutas`, `Fotos_Bytes_Total` |
| Specs técnicas | `P4_Status`, `Specs_Count`, `Spec_*` (una columna por atributo) |
| Vehículos | `P5_Status`, `Vehiculos_Count`, `Vehiculos_JSON` |
| Validación de negocio | `Negocio_OK`, `Negocio_Warns` |

---

## Idempotencia

`scrape_sku()` y `run_batch.py` son idempotentes:
si `outputs/RAW_{SKU}_{Marca}.json` ya existe, se devuelve sin volver a scrapear.

Para forzar re-scraping:
```bash
del outputs\RAW_{SKU}_{Marca}.json
del outputs\RAW_{SKU}_{Marca}.xlsx
```

---

## Marcas soportadas en autodoc.es

`Bilstein`, `Victor Reinz`, `Elring`, `Kolbenschmidt`, `LUK`, `FTE`, `Febi`,
`Textar`, `Pierburg`, `TRW`, `Gates`, `Dayco`, `Valeo`, `Hella`, `SKF`, `INA`,
`Meyle`, `Bosch`, `NGK`, `Sachs`, `Mahle`, `Continental / Contitech`, `Nakata`, `Dolz`

Para agregar una nueva marca: añadir su slug en `slugs_de_marca()` en `test_producto.py` y `main.py`.

---

## Setup en una PC nueva (para nuevos integrantes)

### 1. Clonar el repo y dependencias

```bash
git clone <url-del-repo> AutodocScrapper
cd AutodocScrapper
pip install -r requirements.txt
playwright install chromium
```

### 2. Configurar el perfil de Chrome

El scraper necesita el perfil `Profile 11` (cuenta `volhotic@gmail.com`) para evitar Cloudflare.

**Opción A — Copiar el perfil existente:**
Desde la PC de Matias, copiar la carpeta:
```
C:\Users\matia\AppData\Local\Google\Chrome\User Data\Profile 11\
```
y pegarla en la misma ruta en la PC nueva.

**Opción B — Ingresar manualmente:**
1. Abrir Chrome y crear un perfil nuevo
2. Iniciar sesión con `volhotic@gmail.com`
3. Navegar a `autodoc.es` y hacer login — las cookies quedan guardadas
4. Actualizar `CHROME_PROFILE_DIR` en `test_producto.py` con el nombre del nuevo perfil

### 3. Verificar configuración

```bash
python test_producto.py "22-183705" "Bilstein"
```

Resultado esperado: `5/5 pasos OK`, precio ~57€, 5 fotos descargadas.

---

## Errores comunes y soluciones

| Error | Causa | Solución |
|-------|-------|---------|
| `P1_Status = FALLO` | SKU no encontrado en autodoc | Proveer EAN como 3er argumento |
| Precio muy bajo (< 1€) | Selector capturó producto relacionado | Ya resuelto con `.product-block__price-new` |
| Chrome no abre | Perfil en uso por otra sesión | Cerrar Chrome; el scraper hace retry automático x3 |
| `SIN FOTOS` | Producto sin imágenes en autodoc | Normal ~15% de SKUs — registrado en RAW |
| Timeout | Conexión lenta | SKU marcado en RAW, pipeline continúa con el siguiente |
| `Precio_Base = Precio_PLUS` | autodoc no diferencia precio por sesión en `product-block__price-new` | Comportamiento esperado — precios son dinámicos |

---

## Notas de arquitectura

- **Precios dinámicos**: autodoc actualiza precios frecuentemente. El `Timestamp` registra cuándo se capturó cada precio. Diferencias entre ejecuciones son normales.
- **Retry automático**: Chrome hace 3 intentos con 8s de espera si el perfil está bloqueado.
- **Selector clave de resultados**: `a.listing-item__name` — apunta al primer resultado del grid, no a links del DOM completo (evita capturar productos relacionados).
- **Selector clave de precio**: `.product-block__price-new` — precio principal del producto, no de grids laterales.
- **Vehículos compatibles**: se cargan por lazy-load; el scraper hace scroll 3 veces antes de extraer.
