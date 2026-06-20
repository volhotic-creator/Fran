import os
import sys
import re
import time
import random
import asyncio
import logging
import urllib.parse
import requests
import pandas as pd
from glob import glob
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

# =====================================================================
# CONFIGURACION
# =====================================================================
BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DIR_INPUT  = os.path.join(BASE_DIR, "inputs")
DIR_OUTPUT = r"D:\Volhotic\Reportes"
DIR_FOTOS  = r"D:\Volhotic\Imagenes"

for d in [DIR_INPUT, DIR_OUTPUT, DIR_FOTOS]:
    os.makedirs(d, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.StreamHandler(stream=open(sys.stdout.fileno(), mode='w', encoding='utf-8', closefd=False))]
)

USUARIO_WINDOWS    = os.getlogin()
RUTA_CHROME_PERFIL     = rf"C:\Users\{USUARIO_WINDOWS}\AppData\Local\Google\Chrome\User Data"
CHROME_PROFILE_DIR     = "Profile 11"  # Vol hotic — volhotic@gmail.com

MAX_FOTOS_POR_SKU = 6
DELAY_ENTRE_SKUS  = (4, 8)
CLOUDFLARE_WAIT   = 20   # segundos maximos esperando CF

# Patron URL de producto: https://www.autodoc.es/marca/123456
PROD_URL_RE = re.compile(r"https://www\.autodoc\.es/[a-z0-9\-]+/(\d+)")


# =====================================================================
# CARGA DEL EXCEL
# =====================================================================
def cargar_excel(ruta=None, marca_filtro=None):
    if ruta:
        archivos = [ruta]
    else:
        archivos = glob(os.path.join(DIR_INPUT, "*.xlsx")) + glob(os.path.join(DIR_INPUT, "*.csv"))

    if not archivos:
        logging.error(f"No hay archivos en '{DIR_INPUT}'.")
        sys.exit(1)

    path = archivos[0]
    logging.info(f"Archivo: {os.path.basename(path)}")

    # Primer pass para detectar la columna SKU
    df_tmp = pd.read_csv(path) if path.endswith(".csv") else pd.read_excel(path)
    SKU_KEYWORDS  = ["sku", "parte", "codigo", "part", "referencia", "fabricante", "n°", "numero"]
    EAN_KEYWORDS  = ["ean", "oem", "original", "n° original"]

    col_sku = next(
        (c for c in df_tmp.columns if any(k in str(c).lower() for k in SKU_KEYWORDS)),
        None
    )
    if not col_sku:
        logging.critical("No se encontro columna SKU.")
        sys.exit(1)

    # Segundo pass forzando la columna SKU como string para preservar ceros y decimales
    dtype_map = {col_sku: str}
    df = pd.read_csv(path, dtype=dtype_map) if path.endswith(".csv") else pd.read_excel(path, dtype=dtype_map)

    col_marca = next((c for c in df.columns if "marca" in str(c).lower()), None)
    col_ean   = next((c for c in df.columns if any(k in str(c).lower() for k in EAN_KEYWORDS) and c != col_sku), None)

    # Filtrar por marca si se especifica
    if marca_filtro and col_marca:
        df[col_marca] = df[col_marca].astype(str).str.strip()
        mascara = df[col_marca].str.lower().str.contains(marca_filtro.lower(), na=False)
        df = df[mascara].copy()
        df[col_marca] = marca_filtro  # normaliza el nombre de marca
        logging.info(f"Filtro marca '{marca_filtro}': {len(df)} filas")
        if len(df) == 0:
            logging.critical(f"No se encontraron filas con marca '{marca_filtro}'.")
            sys.exit(1)

    logging.info(f"Columna SKU: '{col_sku}' | Marca: '{col_marca}' | EAN/OEM: '{col_ean}'")
    return df, col_sku, col_marca, col_ean


# =====================================================================
# ESPERAR QUE CLOUDFLARE RESUELVA
# =====================================================================
async def esperar_pagina(page, segundos=CLOUDFLARE_WAIT):
    for _ in range(segundos):
        await asyncio.sleep(1)
        title = await page.title()
        if title and not any(k in title.lower() for k in ["momento", "verificaci", "loading", "un moment"]):
            return True
    return False


# =====================================================================
# DESCARGA HTTP DE IMAGEN (intenta resolucion alta primero)
# =====================================================================
async def descargar_foto_hq_via_intercept(page, url_thumb: str, ruta_destino: str) -> bool:
    """
    Navega a la URL del thumb y espera que el servidor responda con la imagen.
    Luego intercepta la respuesta de red para capturar cualquier imagen HQ que
    autodoc cargue (main? o thumb?).
    Retorna True si se guardó una imagen > 20KB (sin marca de agua).
    """
    url_main = url_thumb.replace("cdn.autodoc.de/thumb?", "cdn.autodoc.de/main?")
    captura = {"body": None, "url": None}

    async def on_response(response):
        url = response.url
        if "cdn.autodoc.de" in url and captura["body"] is None:
            try:
                ct = response.headers.get("content-type", "")
                if "image" in ct:
                    body = await response.body()
                    if len(body) > captura.get("size", 0):
                        captura["body"] = body
                        captura["url"]  = url
                        captura["size"] = len(body)
            except Exception:
                pass

    page.on("response", on_response)
    try:
        # Navega directo a la imagen main? — el browser la carga sin restriccion CORS
        await page.goto(url_main, wait_until="commit", timeout=20000)
        await asyncio.sleep(0.5)
    except Exception:
        # Si main? falla, navega a thumb?
        try:
            await page.goto(url_thumb, wait_until="commit", timeout=15000)
            await asyncio.sleep(0.5)
        except Exception:
            pass
    finally:
        page.remove_listener("response", on_response)

    if captura["body"] and len(captura["body"]) > 20000:
        with open(ruta_destino, "wb") as f:
            f.write(captura["body"])
        logging.debug(f"HQ intercept ({len(captura['body'])} bytes): {captura['url'][:80]}")
        return True
    return False


async def descargar_foto(url_img: str, ruta_destino: str, context=None, page=None) -> bool:
    """
    Descarga imagen con el mejor método disponible:
    1. Intercept via page (captura la respuesta de red - el browser puede acceder a main?)
    2. context.request (tiene cookies de sesión)
    3. requests directo (fallback sin cookies - descarga thumb con watermark)
    """
    # 1) Mejor método: interceptar la respuesta del browser
    #    El browser puede cargar main? como recurso de imagen (sin CORS), JS fetch no puede.
    if page is not None:
        ok = await descargar_foto_hq_via_intercept(page, url_img, ruta_destino)
        if ok:
            return True

    url_main = url_img.replace("cdn.autodoc.de/thumb?", "cdn.autodoc.de/main?")

    # 2) Intentar con context.request (tiene cookies, sin navegar)
    if context is not None:
        for url in [url_main, url_img]:
            try:
                resp = await context.request.get(
                    url,
                    headers={"Referer": "https://www.autodoc.es/",
                             "Accept":  "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"},
                    timeout=20000,
                )
                if resp.status == 200:
                    body = await resp.body()
                    if "image" in resp.headers.get("content-type", "") and len(body) > 1024:
                        with open(ruta_destino, "wb") as f:
                            f.write(body)
                        logging.debug(f"OK via context.request ({len(body)} bytes)")
                        return True
            except Exception as e:
                logging.debug(f"context.request fallo: {e}")

    # 3) Fallback: requests sin cookies (thumb directo — puede tener watermark)
    headers = {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
        "Referer": "https://www.autodoc.es/",
        "Accept":  "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    try:
        r = requests.get(url_img, headers=headers, stream=True, timeout=15)
        if r.status_code == 200 and "image" in r.headers.get("Content-Type", "").lower():
            with open(ruta_destino, "wb") as f:
                for chunk in r.iter_content(8192):
                    f.write(chunk)
            if os.path.getsize(ruta_destino) > 1024:
                return True
            os.remove(ruta_destino)
    except Exception as e:
        logging.debug(f"requests fallo: {e}")
    return False


# =====================================================================
# SCRAPEO DE UN SKU
# =====================================================================
def slugs_de_marca(marca: str) -> list[str]:
    """Devuelve los posibles slugs que usa autodoc.es para una marca dada."""
    m = marca.lower().strip()
    # Mapeo de nombres conocidos a sus slugs en autodoc.es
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
        "contitech":     ["contitech", "continental"],
        "fte":           ["fte"],
        "textar":        ["textar"],
        "pierburg":      ["pierburg"],
        "trw":           ["trw"],
        "bilstein":      ["bilstein"],
        "hella":         ["hella"],
        "ina":           ["ina"],
        "skf":           ["skf"],
        "meyle":         ["meyle"],
        "nakata":        ["nakata"],
        "dolz":          ["dolz"],
    }
    for nombre, slugs in mapeo.items():
        if nombre in m or m in nombre:
            return slugs
    # Fallback: slug genérico
    return [m.replace(" ", "-")]


async def buscar_producto(page, query: str, marca: str) -> tuple[str | None, str | None]:
    """Busca en autodoc.es y devuelve (url_producto, prod_id) o (None, None)."""
    slugs = slugs_de_marca(marca)

    def es_de_marca(url: str) -> bool:
        return any(f"/{slug}/" in url.lower() for slug in slugs)

    url_busqueda = f"https://www.autodoc.es/search?keyword={urllib.parse.quote(query)}"
    await page.goto(url_busqueda, wait_until="domcontentloaded", timeout=45000)
    await esperar_pagina(page)
    await asyncio.sleep(1)

    url_actual = page.url

    if PROD_URL_RE.match(url_actual):
        # Redireccion directa a producto — verifica que sea de la marca correcta
        if not es_de_marca(url_actual):
            logging.warning(f"   Redireccion a marca distinta ({url_actual[:70]})")
            return None, None
        match = PROD_URL_RE.match(url_actual)
        return url_actual, match.group(1)

    # Pagina de listado — busca solo links de la marca correcta
    hrefs = [await el.get_attribute("href") or "" for el in await page.locator("a[href]").all()]
    links_prod = [h for h in hrefs if PROD_URL_RE.match(h) and "#" not in h]

    link_marca = next((h for h in links_prod if es_de_marca(h)), None)
    if not link_marca:
        logging.warning(f"   Sin resultados de marca '{marca}' para query '{query}'")
        return None, None

    await page.goto(link_marca, wait_until="domcontentloaded", timeout=45000)
    await esperar_pagina(page)
    await asyncio.sleep(1)

    url_actual = page.url
    match = PROD_URL_RE.match(url_actual)
    return url_actual, match.group(1) if match else None


def verificar_sku_en_producto(sku: str, titulo: str, url: str) -> bool:
    """Retorna True si el SKU buscado aparece en el título o URL del producto."""
    def limpiar(s):
        return s.upper().replace("-", "").replace(".", "").replace(" ", "").replace("_", "")
    sku_l = limpiar(sku)
    return sku_l in limpiar(titulo) or sku_l in limpiar(url)


async def buscar_y_verificar(page, query: str, sku: str, marca: str, label: str) -> tuple[str | None, str | None, str | None]:
    """
    Busca un producto y verifica que el SKU aparezca en el resultado.
    Retorna (url, prod_id, titulo) si verificado, o (None, None, None) si no.
    """
    url_prod, prod_id = await buscar_producto(page, query, marca)
    if not url_prod:
        return None, None, None
    titulo = (await page.title()).replace(" | AUTODOC precio y opiniones", "").strip()
    if verificar_sku_en_producto(sku, titulo, url_prod):
        logging.info(f"   [{label}] SKU verificado en producto: '{titulo[:60]}'")
        return url_prod, prod_id, titulo
    logging.warning(f"   [{label}] Encontrado pero SKU '{sku}' NO aparece en '{titulo[:60]}' — descartado")
    return None, None, None


async def scrapear_sku(page, sku: str, ean: str | None, marca: str, carpeta: str, context=None, img_page=None) -> dict:
    meta = {
        "SKU": sku,
        "Estado": "Fallo",
        "Titulo": "N/A",
        "Precio": "N/A",
        "SKU_Verificado": "N/A",
        "URL_Producto": "N/A",
        "Busqueda_Usada": "N/A",
        "Fotos_Guardadas": 0,
    }

    try:
        url_prod = prod_id = titulo = None

        # 1) Busca por MARCA + SKU (más específico)
        query1 = f"{marca} {sku}" if marca and marca != "General" else sku
        logging.info(f"   Buscando: '{query1}'")
        url_prod, prod_id, titulo = await buscar_y_verificar(page, query1, sku, marca, "SKU+marca")
        if url_prod:
            meta["Busqueda_Usada"] = f"SKU+marca: {query1}"

        # 2) Fallback: busca solo por SKU
        if not url_prod:
            logging.info(f"   Fallback SKU: '{sku}'")
            url_prod, prod_id, titulo = await buscar_y_verificar(page, sku, sku, marca, "SKU solo")
            if url_prod:
                meta["Busqueda_Usada"] = f"SKU solo: {sku}"

        # 3) Fallback: busca por EAN/OEM (solo si el EAN contiene el SKU o es el único camino)
        if not url_prod and ean:
            logging.info(f"   Fallback EAN: '{ean}'")
            url_prod, prod_id, titulo = await buscar_y_verificar(page, ean, sku, marca, "EAN")
            if url_prod:
                meta["Busqueda_Usada"] = f"EAN: {ean}"

        if not url_prod:
            meta["Estado"] = "No encontrado (SKU no verificado en ninguna búsqueda)"
            logging.warning(f"   SKU '{sku}' no encontrado con verificación correcta.")
            os.makedirs(carpeta, exist_ok=True)
            open(os.path.join(carpeta, ".done"), "w").close()
            return meta

        meta["URL_Producto"] = url_prod
        meta["Titulo"]       = titulo
        meta["SKU_Verificado"] = "SI"

        # Precio — varios selectores de autodoc.es + fallback JS
        precio_encontrado = False
        for sel in [
            ".product-price__price",
            ".js-product-price",
            "[data-ga-action='product_price']",
            ".product-price",
            ".price__value",
            ".price_box",
            ".actual-price",
            "[class*='product-price']",
            "[class*='price']",
        ]:
            try:
                txt = (await page.locator(sel).first.inner_text(timeout=2000)).strip().replace("\n", " ")
                # Buscar patron de precio con euro: "12,99 €" o "€ 12.99"
                precio_match = re.search(r'[\d]+[,.\d]*\s*€|€\s*[\d]+[,.\d]*', txt)
                if precio_match:
                    meta["Precio"] = precio_match.group(0).strip()
                    precio_encontrado = True
                    break
                elif txt and any(c.isdigit() for c in txt) and len(txt) < 30:
                    meta["Precio"] = txt
                    precio_encontrado = True
                    break
            except Exception:
                pass
        # Fallback JS: buscar cualquier texto con patron de precio en la pagina
        if not precio_encontrado:
            try:
                precio_js = await page.evaluate("""() => {
                    const all = document.querySelectorAll('*');
                    for (const el of all) {
                        if (el.children.length === 0) {
                            const t = el.textContent.trim();
                            if (/\\d+[,.]\\d+\\s*€/.test(t) && t.length < 25)
                                return t;
                        }
                    }
                    return null;
                }""")
                if precio_js:
                    meta["Precio"] = precio_js.strip()
            except Exception:
                pass

        # Extrae URLs de imagenes del producto (filtradas por ID del producto)
        urls_imgs = []
        for el in await page.locator("img[src]").all():
            src = await el.get_attribute("src") or ""
            # Solo imagenes del CDN de autodoc con el ID de este producto
            if "cdn.autodoc.de/thumb" in src:
                if prod_id and f"id={prod_id}" in src:
                    if src not in urls_imgs:
                        urls_imgs.append(src)

        logging.info(f"   -> {len(urls_imgs)} imagenes encontradas para ID {prod_id}")

        # Descarga
        os.makedirs(carpeta, exist_ok=True)
        sku_safe = sku.replace(".", "_").replace(" ", "_")
        exitos = 0
        for i, url_img in enumerate(urls_imgs[:MAX_FOTOS_POR_SKU], 1):
            dest = os.path.join(carpeta, f"{sku_safe}_{i}.jpg")
            ok = await descargar_foto(url_img, dest, context=context, page=img_page)
            if ok:
                tamaño = os.path.getsize(dest) if os.path.exists(dest) else 0
                if tamaño < 10000:  # menos de 10KB = placeholder/ícono, no sirve
                    os.remove(dest)
                    logging.warning(f"      Foto {i}: {tamaño/1024:.1f} KB — descartada (demasiado pequeña)")
                else:
                    logging.info(f"      Foto {i}: {tamaño/1024:.1f} KB {'[HQ]' if tamaño > 20000 else '[thumb]'}")
                    exitos += 1
            await asyncio.sleep(0.3)

        meta["Fotos_Guardadas"] = exitos
        meta["Estado"] = "OK" if exitos > 0 else "Sin fotos descargadas"
        logging.info(f"   -> '{meta['Titulo'][:50]}' | {meta['Precio']} | {exitos} fotos OK")
        # Marcador para el resume — evita reprocesar aunque haya 0 fotos
        os.makedirs(carpeta, exist_ok=True)
        open(os.path.join(carpeta, ".done"), "w").close()

    except PlaywrightTimeout:
        meta["Estado"] = "Timeout"
        logging.warning(f"   Timeout en SKU {sku}")
    except Exception as e:
        meta["Estado"] = f"Error: {str(e)[:80]}"
        logging.error(f"   Error en SKU {sku}: {e}")

    return meta


# =====================================================================
# ORQUESTADOR PRINCIPAL
# =====================================================================
async def ejecutar(ruta_excel=None, marca_filtro=None):
    df, col_sku, col_marca, col_ean = cargar_excel(ruta_excel, marca_filtro)

    # Detecta la marca dominante del archivo para aplicar normalizacion especifica
    marca_dominante = ""
    if col_marca:
        top = df[col_marca].dropna().astype(str).str.strip().value_counts()
        if not top.empty:
            marca_dominante = top.index[0].lower()

    def normalizar_sku(s):
        s = str(s).strip()
        # Elring: 6 digitos sin punto → XXX.XXX  (ej: 819850 → 819.850)
        if re.match(r'^\d{6}$', s):
            s = f"{s[:3]}.{s[3:]}"
        # Victor Reinz: puntos → guiones (ej: 14.32383.01 → 14-32383-01, 12.266545.01 → 12-266545-01)
        if re.match(r'^\d{2}\.\d{5,6}\.\d{2}$', s) or "reinz" in marca_dominante:
            s = s.replace(".", "-")
        return s

    # Agrega columna normalizada al df para lookup en el loop
    df["SKU_Normalizado"] = df[col_sku].astype(str).apply(normalizar_sku)

    skus_validos = [
        normalizar_sku(s) for s in df[col_sku].dropna().astype(str).unique()
        if s.strip().lower() not in ("nan", "sin sku", "")
    ]
    logging.info(f"SKUs a procesar: {len(skus_validos)}")

    resultados = []

    async with async_playwright() as p:
        perfil_dir = os.path.join(RUTA_CHROME_PERFIL, CHROME_PROFILE_DIR)
        logging.info(f"Abriendo Chrome con perfil: {perfil_dir}")
        # Retry hasta 3 veces si el perfil está bloqueado por una sesión anterior
        context = None
        for intento in range(3):
            try:
                context = await p.chromium.launch_persistent_context(
                    user_data_dir=perfil_dir,
                    headless=False,
                    channel="chrome",
                    viewport={"width": 1366, "height": 768},
                    args=["--disable-blink-features=AutomationControlled"],
                )
                logging.info("Navegador: Chrome real (perfil Vol hotic).")
                break
            except Exception as e:
                logging.warning(f"Intento {intento+1}/3 fallido: {e}. Esperando 8s...")
                await asyncio.sleep(8)
        if context is None:
            logging.critical("No se pudo abrir Chrome. Abortando.")
            return

        page = await context.new_page()
        # Segunda pagina solo para descargar imagenes HQ (mantiene cookies)
        img_page = await context.new_page()

        for idx, sku in enumerate(skus_validos, 1):
            # Resume: saltea SKUs ya procesados (con fotos O con marcador .done)
            sku_safe = sku.replace(".", "_").replace(" ", "_")
            marca_loop = marca_filtro or "General"
            carpeta_check = os.path.join(DIR_FOTOS, marca_loop, sku_safe)
            marcador_done = os.path.join(carpeta_check, ".done")
            if os.path.exists(marcador_done) or (os.path.isdir(carpeta_check) and len(os.listdir(carpeta_check)) > 0):
                logging.info(f"[{idx}/{len(skus_validos)}] SKU: {sku} -> ya procesado, salteando")
                continue

            logging.info(f"[{idx}/{len(skus_validos)}] SKU: {sku}")

            marca = marca_filtro or "General"
            ean   = None
            # Busca la fila por SKU normalizado o por SKU original
            fila = df[df["SKU_Normalizado"] == sku] if "SKU_Normalizado" in df.columns else pd.DataFrame()
            if fila.empty:
                fila = df[df[col_sku].astype(str).str.strip() == sku]
            if not fila.empty:
                if col_marca and not marca_filtro:
                    marca = str(fila.iloc[0][col_marca]).strip().replace("/", "-")
                if col_ean:
                    ean_val = str(fila.iloc[0][col_ean]).strip()
                    ean = ean_val if ean_val.lower() not in ("nan", "") else None

            sku_safe = sku.replace(".", "_").replace(" ", "_")
            carpeta  = os.path.join(DIR_FOTOS, marca, sku_safe)
            meta     = await scrapear_sku(page, sku, ean, marca, carpeta, context=context, img_page=img_page)
            resultados.append(meta)

            if idx < len(skus_validos):
                delay = random.uniform(*DELAY_ENTRE_SKUS)
                logging.info(f"   Esperando {delay:.1f}s...")
                await asyncio.sleep(delay)

        await context.close()

    # Reporte
    out_path = os.path.join(DIR_OUTPUT, f"REPORTE_AUTODOC_{int(time.time())}.xlsx")
    if resultados:
        df_res = pd.DataFrame(resultados)
        # Columnas de interes en orden
        cols_res = ["SKU", "Estado", "Precio", "SKU_Verificado", "Fotos_Guardadas", "Titulo", "URL_Producto", "Busqueda_Usada"]
        df_res = df_res[[c for c in cols_res if c in df_res.columns]]
        if "SKU" in df_res.columns and "SKU_Normalizado" in df.columns:
            df_final = pd.merge(df, df_res, left_on="SKU_Normalizado", right_on="SKU", how="left")
        else:
            df_final = df_res
        df_final.to_excel(out_path, index=False)
    else:
        df.to_excel(out_path, index=False)

    ok  = sum(1 for r in resultados if r["Estado"] == "OK")
    nf  = sum(1 for r in resultados if "Sin" in r["Estado"])
    err = len(resultados) - ok - nf
    logging.info(f"\nFIN. OK:{ok} | Sin fotos:{nf} | Errores:{err}")
    logging.info(f"Reporte: {out_path}")
    logging.info(f"Imagenes: {DIR_FOTOS}")


def generar_reporte_desde_carpetas(ruta_excel, marca_filtro):
    """
    Lee el estado actual de las carpetas de imagenes y genera un Excel resumen
    sin necesidad de volver a scrapear. Util para auditoria.
    Uso: python main.py archivo.xlsx Marca --reporte
    """
    df, col_sku, col_marca, col_ean = cargar_excel(ruta_excel, marca_filtro)

    marca_dominante = ""
    if col_marca:
        top = df[col_marca].dropna().astype(str).str.strip().value_counts()
        if not top.empty:
            marca_dominante = top.index[0].lower()

    def normalizar_sku(s):
        s = str(s).strip()
        if re.match(r'^\d{6}$', s):
            s = f"{s[:3]}.{s[3:]}"
        if re.match(r'^\d{2}\.\d{5}\.\d{2}$', s) or "reinz" in marca_dominante:
            s = s.replace(".", "-")
        return s

    marca_carpeta = marca_filtro or "General"
    dir_marca = os.path.join(DIR_FOTOS, marca_carpeta)

    filas = []
    for _, row in df.iterrows():
        sku_raw  = str(row[col_sku]).strip()
        if sku_raw.lower() in ("nan", "", "sin sku"):
            continue
        sku_norm = normalizar_sku(sku_raw)
        sku_safe = sku_norm.replace(".", "_").replace(" ", "_")
        carpeta  = os.path.join(dir_marca, sku_safe)

        if not os.path.isdir(carpeta):
            estado = "Pendiente"
            fotos  = 0
        else:
            jpgs  = [f for f in os.listdir(carpeta) if f.endswith(".jpg")]
            fotos = len(jpgs)
            if fotos > 0:
                estado = "OK"
            elif os.path.exists(os.path.join(carpeta, ".done")):
                estado = "Sin fotos (buscado, no encontrado)"
            else:
                estado = "Pendiente"

        ean_val = str(row[col_ean]).strip() if col_ean and col_ean in row.index else ""
        filas.append({
            "SKU_Excel":       sku_raw,
            "SKU_Normalizado": sku_norm,
            "EAN_OEM":         ean_val if ean_val.lower() not in ("nan", "") else "",
            "Marca":           marca_filtro or str(row.get(col_marca, "")),
            "Estado":          estado,
            "Fotos_Guardadas": fotos,
            "Carpeta":         carpeta if os.path.isdir(carpeta) else "",
        })

    df_reporte = pd.DataFrame(filas)
    out_path = os.path.join(DIR_OUTPUT, f"AUDITORIA_{marca_filtro or 'General'}_{int(time.time())}.xlsx")
    df_reporte.to_excel(out_path, index=False)

    ok  = (df_reporte["Estado"] == "OK").sum()
    nf  = df_reporte["Estado"].str.startswith("Sin fotos").sum()
    pend= (df_reporte["Estado"] == "Pendiente").sum()
    logging.info(f"\nAUDITORIA {marca_filtro}: OK:{ok} | Sin fotos:{nf} | Pendientes:{pend} | Total:{len(df_reporte)}")
    logging.info(f"Reporte: {out_path}")
    return out_path


if __name__ == "__main__":
    # Uso normal:      python main.py archivo.xlsx Marca
    # Solo reporte:    python main.py archivo.xlsx Marca --reporte
    ruta   = sys.argv[1] if len(sys.argv) > 1 else None
    marca  = sys.argv[2] if len(sys.argv) > 2 else None
    modo   = sys.argv[3] if len(sys.argv) > 3 else ""

    if modo == "--reporte":
        generar_reporte_desde_carpetas(ruta, marca)
    else:
        asyncio.run(ejecutar(ruta, marca))
