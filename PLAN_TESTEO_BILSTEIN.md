# Plan de Testeo — Scraping Exhaustivo autodoc.es
## Referencia operativa para pipeline a escala masiva
### SKU de referencia: 19.158945 | Marca: Bilstein

---

## Paso 1 — Búsqueda y verificación del producto

El script busca `{Marca} {SKU}` en autodoc.es usando el selector `a.listing-item__name` (primer resultado del grid de búsqueda) y verifica que el producto encontrado sea exactamente ese SKU.

**Cómo validar:**
- Abrir manualmente autodoc.es y buscar `19.158945 Bilstein`
- Confirmar que la URL contiene `/bilstein/` y el número de artículo correcto
- ✅ Válido si el título del producto contiene el SKU como identificador principal
- ❌ Inválido si el SKU aparece solo como "Producto para el lado opuesto" o referencia cruzada

---

## Paso 2 — Extracción de datos y precio completo

El script extrae todos los campos del bloque de precio y la ficha del producto usando selectores exactos de autodoc.

**Campos extraídos:**

| Campo | Selector / Fuente | Ejemplo |
|-------|-------------------|---------|
| Precio unitario | `.product-block__price-new` | `63,49€` |
| Precio por 2 | `.product-block__price-dynamic` | `126,98 €` |
| PVPR | `.product-retail-price` | `162,14 €` |
| Descuento % | `.product-retail-price` (regex) | `-60%` |
| IVA | Body text regex | `21%` |
| Envío | Body text | `Gastos de envío no incluidos` |
| Stock | Selectores de disponibilidad | `En almacén` / `Listo para el envío` |
| EAN | Body text regex | `4025258629007` |
| N° Autodoc | Body text regex | `19-158945` |
| N° Fabricante | Body text regex | `BNE-F894` |
| Categoría | Breadcrumb nav | `Recambios > Amortiguación > Amortiguadores` |
| Valoraciones | Body text regex | `15` |

**Cómo validar:**
- Precio: comparar con el visible en la página (fluctúa diariamente — diferencia normal)
- EAN: debe tener 13 dígitos
- PVPR y descuento deben existir si hay badge naranja en la página
- ✅ Válido si precio, EAN y stock tienen valor
- ❌ Inválido si el precio es de otro producto (ej: < 5€ para un amortiguador)

---

## Paso 3 — Descarga de imágenes

El script descarga hasta 6 imágenes desde `cdn.autodoc.de`. Intenta primero `main?` (sin watermark), fallback a `thumb?`.

**Cómo validar:**
- Abrir `D:\Volhotic\Imagenes\Bilstein\19_158945\` y revisar visualmente
- Cada imagen debe mostrar el producto correcto (amortiguador Bilstein), no un ícono ni placeholder
- Tamaño mínimo: **10 KB** (archivos menores son descartados automáticamente)
- ✅ Válido si las imágenes muestran el producto correcto y son nítidas
- ❌ Inválido si las imágenes muestran otra pieza o tienen watermark que tapa el producto

---

## Paso 4 — Especificaciones técnicas

El script extrae la tabla de atributos del producto con 3 estrategias en cascada: `table tr` → `dl dt/dd` → `li` con ":".

**Cómo validar:**
- Comparar con la sección "Descripción" visible en autodoc.es
- Verificar que no haya duplicados ni valores cortados
- ✅ Válido si los atributos coinciden con la página y están completos
- ❌ Inválido si faltan specs clave o los valores están truncados

---

## Paso 5 — Vehículos compatibles

El script hace scroll completo (3 veces) para activar el lazy-load de la tabla de vehículos e intenta hacer click en el tab correspondiente.

**Cómo validar:**
- Comparar el conteo de vehículos con la sección "Vehículos compatibles" en autodoc
- Verificar al menos 3 filas al azar (marca de auto, modelo, año)
- ✅ Válido si el conteo coincide (±2 por paginación) y los datos son correctos
- ❌ Inválido si faltan más del 10% de vehículos o los datos no coinciden

---

## Resultado RAW — Tabla de 42 columnas

Cada ejecución genera `RAW_{SKU}_{Marca}.json` y `RAW_{SKU}_{Marca}.xlsx` con estructura plana para reprocesamiento.

**Grupos de columnas:**

| Grupo | Columnas | Propósito |
|-------|----------|-----------|
| Identificación | `SKU_Input`, `Marca_Input`, `Timestamp` | Trazabilidad del registro |
| Paso 1 | `P1_Status`, `URL_Producto`, `Prod_ID_Autodoc` | Qué producto se encontró |
| Precio | `Precio_Unitario`, `Precio_x2`, `PVPR`, `Descuento_pct`, `IVA_pct`, `Envio`, `Stock`, `PayPal_Cuotas`, `Vendido_Por` | Todos los datos comerciales |
| Ficha | `Titulo`, `Subtitulo`, `EAN`, `Numero_Autodoc`, `Numero_Fabricante`, `Referencias_OEM`, `Categoria`, `Rating`, `Num_Resenas`, `Descripcion` | Identidad del producto |
| Imágenes | `P3_Status`, `Fotos_Count`, `Fotos_Rutas`, `Fotos_Bytes_Total` | Estado de fotos descargadas |
| Specs | `P4_Status`, `Specs_Count`, `Spec_*` (dinámico) | Una columna por atributo técnico |
| Vehículos | `P5_Status`, `Vehiculos_Count`, `Vehiculos_JSON` | JSON string para expansión posterior |

**Flujo de reprocesamiento:**
1. RAW se genera siempre, incluso si hay errores parciales
2. Campos vacíos = dato no disponible en ese momento (no error fatal)
3. Reprocesamiento posterior puede rellenar campos faltantes sin re-scrapear todo

---

## Errores posibles y soluciones

### Paso 1 — Búsqueda

| Error | Causa | Solución implementada |
|-------|-------|-----------------------|
| Producto incorrecto encontrado | Scraper tomaba el primer link de marca en el DOM completo (sidebar, relacionados) | Selector exacto `a.listing-item__name` apunta solo a las tarjetas del grid de resultados |
| SKU como "producto lado opuesto" | El SKU aparece como referencia cruzada en ficha de otro producto | Verificación estricta: el SKU debe estar en el título como identificador principal |
| Chrome bloqueado / perfil en uso | Playwright no puede abrir Chrome si hay otra sesión con el mismo perfil | Retry automático 3 veces con 8s de espera entre intentos |
| Cloudflare Turnstile (captcha) | Bot detection activo | Perfil real Chrome Vol hotic (Profile 11) con cookies reales — evita captcha automáticamente |
| SKU no encontrado en ninguna query | Producto inexistente en autodoc o SKU muy específico | `P1_Status = FALLO`, registro guardado en RAW para revisión manual |

### Paso 2 — Precio

| Error | Causa | Solución implementada |
|-------|-------|-----------------------|
| Precio incorrecto (ej: 16,99€ para amortiguador) | `[class*='product-price']` capturaba elemento de producto relacionado en el grid inferior (`product-card-grid__product-price-wrap`) | Selector exacto `.product-block__price-new` — específico del bloque principal del producto |
| PVPR / descuento vacíos | Están en elemento separado `.product-retail-price`, no dentro del bloque principal | Selector directo con regex para separar el valor numérico y el porcentaje |
| IVA vacío | Aparece solo en texto corrido ("Precio (21% de IVA incl.)"), no en elemento propio | Regex sobre `page.inner_text("body")` con patrón `Precio\s*\(\d+\s*%\s*de IVA` |
| Precio x2 vacío | Elemento `.product-block__price-dynamic` puede no existir si el producto está agotado | Campo queda vacío en RAW — se completa en reproceso si el stock se recupera |

### Paso 3 — Imágenes

| Error | Causa | Solución implementada |
|-------|-------|-----------------------|
| Imagen < 10KB descargada | CDN devuelve ícono/placeholder cuando no hay foto HQ | Validación de tamaño: archivos < 10KB se descartan y no se guardan |
| Imágenes de otro producto | `prod_id` incorrecto porque el Paso 1 encontró el producto equivocado | Resuelto con el fix del Paso 1 — producto correcto → imágenes correctas |
| 0 imágenes descargadas | Producto sin fotos en autodoc (marcas con poco contenido) | `P3_Status = SIN FOTOS`, carpeta `.done` creada para no reprocesar |

### Paso 4 — Specs

| Error | Causa | Solución implementada |
|-------|-------|-----------------------|
| 0 especificaciones extraídas | Autodoc usa 3 estructuras HTML distintas según la marca (`table`, `dl`, `li`) | 3 estrategias en cascada: primero `table tr`, luego `dl dt/dd`, luego `li` con ":" |
| Specs y vehículos mezclados | La tabla de compatibilidad tiene estructura similar a la de specs | Los extractores de specs y vehículos son independientes — specs se extraen antes del scroll |

### Paso 5 — Vehículos

| Error | Causa | Solución implementada |
|-------|-------|-----------------------|
| 0 vehículos (tabla vacía) | Tabla de vehículos carga por lazy-load — no está en el DOM sin scroll | Scroll completo 3 veces + click en tab de vehículos antes de extraer |
| Menos vehículos de lo esperado | Paginación — autodoc solo muestra los primeros N sin interacción | `Vehiculos_Count` refleja lo disponible sin paginación; se puede ampliar en reproceso |

### Errores generales a escala

| Error | Probabilidad | Solución |
|-------|-------------|----------|
| Timeout de página (>45s) | Baja — red lenta o servidor sobrecargado | `PlaywrightTimeout` capturado; SKU marcado en RAW y continúa el siguiente |
| Encoding error en logs (UTF-8 vs cp1252) | Windows — solo afecta logs, no datos | Logger con `encoding='utf-8'` explícito en el StreamHandler |
| Chrome memoria alta en sesiones largas | 100+ SKUs sin reinicio | Cada marca abre y cierra su propio contexto de Chrome — memoria liberada entre marcas |
| Precio fluctuante entre ejecuciones | Autodoc actualiza precios diariamente | Es comportamiento normal — el campo `Timestamp` registra cuándo se capturó |
| Producto descontinuado / sin stock | Precio y stock pueden estar ausentes | Campos vacíos en RAW — no bloquean el pipeline, se gestionan en reproceso |

---

## Comportamiento esperado a escala masiva

- **SKUs sin foto en autodoc:** 10–30% según la marca. Normal. Se marcan `SIN FOTOS` en RAW.
- **SKUs no encontrados:** varía por marca. Marcas locales (Ossca, Nacional) tendrán tasa alta de `FALLO`.
- **Precios fluctuantes:** diferencias de ±5€ entre ejecuciones en días distintos son normales.
- **Campos vacíos:** nunca deben tratarse como error fatal. La RAW se completa iterativamente.
- **Tiempo por SKU:** 15–45 segundos según velocidad de carga de autodoc y cantidad de imágenes.

---

## Archivos generados por ejecución

```
D:\Volhotic\AutodocScrapper\outputs\
  RAW_{SKU}_{Marca}.json     ← estructura completa con 42 campos
  RAW_{SKU}_{Marca}.xlsx     ← hoja RAW + hoja Vehiculos expandida

D:\Volhotic\Imagenes\{Marca}\{SKU_safe}\
  {SKU_safe}_1.jpg
  {SKU_safe}_2.jpg
  ...
  .done                      ← marcador de procesamiento completado
```

**Criterio de aprobación:** Los 5 pasos deben ser ✅ OK para considerar el scraping confiable. Campos individuales vacíos son aceptables siempre que el precio, EAN e imágenes sean correctos.
