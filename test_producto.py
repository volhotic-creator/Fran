"""
Scraping exhaustivo de un producto en autodoc.es — genera tabla RAW para reprocesamiento.
Uso: python test_producto.py "SKU" "Marca"
"""
import os, sys, re, json, asyncio, logging, urllib.parse, requests
import pandas as pd
from playwright.async_api import async_playwright

BASE_DIR    = os.path.dirname(os.path.abspath(__file__))
DIR_OUTPUT  = os.path.join(BASE_DIR, "outputs")
DIR_FOTOS   = r"D:\Volhotic\Imagenes"
RUTA_PERFIL = rf"C:\Users\{os.getlogin()}\AppData\Local\Google\Chrome\User Data\Profile 11"
PROD_URL_RE = re.compile(r"https://www\.autodoc\.es/[a-z0-9\-]+/(\d+)")
os.makedirs(DIR_OUTPUT, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.StreamHandler(stream=open(sys.stdout.fileno(), mode='w', encoding='utf-8', closefd=False))]
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def slugs_de_marca(marca: str) -> list:
    m = marca.lower().strip()
    mapeo = {
        "bilstein":["bilstein"], "victor reinz":["reinz","victor-reinz"],
        "febi bilstein":["febi-bilstein","febi"], "febi":["febi-bilstein","febi"],
        "elring":["elring"], "kolbenschmidt":["kolbenschmidt","ks"], "luk":["luk"],
        "fte":["fte"], "textar":["textar"], "pierburg":["pierburg"], "trw":["trw"],
        "gates":["gates"], "dayco":["dayco"], "valeo":["valeo"], "hella":["hella"],
        "sachs":["sachs"], "bosch":["bosch"], "ngk":["ngk"], "skf":["skf"],
        "ina":["ina"], "meyle":["meyle"], "mahle":["mahle"],
        "continental":["continental","contitech"],
    }
    for nombre, slugs in mapeo.items():
        if nombre in m or m in nombre:
            return slugs
    return [m.replace(" ", "-")]


def verificar_sku(sku, titulo, url):
    def limpiar(s):
        return s.upper().replace("-","").replace(".","").replace(" ","").replace("_","")
    return limpiar(sku) in limpiar(titulo) or limpiar(sku) in limpiar(url)


async def esperar_pagina(page, segundos=20):
    for _ in range(segundos):
        await asyncio.sleep(1)
        title = await page.title()
        if title and not any(k in title.lower() for k in ["momento","verificaci","loading","un moment"]):
            return True
    return False


async def launch_chrome(p):
    for intento in range(3):
        try:
            ctx = await p.chromium.launch_persistent_context(
                user_data_dir=RUTA_PERFIL, headless=False, channel="chrome",
                viewport={"width": 1366, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            return ctx
        except Exception as e:
            logging.warning(f"Chrome intento {intento+1}/3: {e}. Esperando 8s...")
            await asyncio.sleep(8)
    return None


# ── Buscador ──────────────────────────────────────────────────────────────────

async def buscar_producto(page, query, marca):
    slugs = slugs_de_marca(marca)
    def es_de_marca(url): return any(f"/{s}/" in url.lower() for s in slugs)

    await page.goto(f"https://www.autodoc.es/search?keyword={urllib.parse.quote(query)}",
                    wait_until="domcontentloaded", timeout=45000)
    await esperar_pagina(page)
    await asyncio.sleep(1)

    url = page.url
    # Redirección directa a producto
    if PROD_URL_RE.match(url):
        if not es_de_marca(url): return None, None
        return url, PROD_URL_RE.match(url).group(1)

    # Página de resultados — usar selector exacto de autodoc: a.listing-item__name
    # Es el link del nombre del producto dentro de cada card de resultado
    link = None
    for card_sel in [
        "a.listing-item__name",           # selector exacto de autodoc.es
        ".listing-item__name",
        ".listing-item a[href]",
        ".listing-list a[href]",
        "[class*='listing-item'] a[href]",
        "article a[href]",
    ]:
        try:
            els = await page.locator(card_sel).all()
            for el in els:
                href = await el.get_attribute("href") or ""
                if PROD_URL_RE.match(href) and "#" not in href and es_de_marca(href):
                    link = href
                    break
            if link:
                break
        except Exception:
            pass

    # Fallback: primer link de marca en toda la página
    if not link:
        hrefs = [await el.get_attribute("href") or "" for el in await page.locator("a[href]").all()]
        link  = next((h for h in hrefs if PROD_URL_RE.match(h) and "#" not in h and es_de_marca(h)), None)

    if not link: return None, None

    await page.goto(link, wait_until="domcontentloaded", timeout=45000)
    await esperar_pagina(page)
    url = page.url
    m   = PROD_URL_RE.match(url)
    return url, (m.group(1) if m else None)


# ── Extractor de precio con hover tooltip ────────────────────────────────────

async def extraer_precio_completo(page) -> dict:
    """
    Extrae TODO el bloque de precio:
    - Precio unitario
    - PVPR + descuento % (tooltip hover)
    - Precio por 2 unidades
    - IVA
    - Info de envío
    - Estado de stock
    """
    datos = {}

    # ── Precio PLUS (con sesión Vol hotic) — selector exacto de autodoc ─────────
    try:
        txt = await page.locator(".product-block__price-new").first.inner_text(timeout=4000)
        m = re.search(r'([\d][\d\s]*[,\.]\s*\d{2})\s*€', txt.strip())
        if m:
            datos["Precio_PLUS"] = re.sub(r'\s+', '', m.group(0))
    except Exception as e:
        logging.debug(f"price-new PLUS: {e}")

    # ── Precio Base (sin cuenta) — página anónima en contexto limpio ──────────
    # Abrimos una nueva página incógnita dentro del mismo browser para obtener
    # el precio que ve un usuario sin sesión (sin autodoc PLUS)
    try:
        url_actual = page.url
        # Obtener el browser desde el contexto para crear una nueva ventana incógnita
        browser = page.context.browser
        if browser:
            incognito = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                locale="es-ES",
            )
            try:
                p_anon = await incognito.new_page()
                await p_anon.goto(url_actual, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(2)
                txt_base = await p_anon.locator(".product-block__price-new").first.inner_text(timeout=5000)
                m_base = re.search(r'([\d][\d\s]*[,\.]\s*\d{2})\s*€', txt_base.strip())
                if m_base:
                    datos["Precio_Base"] = re.sub(r'\s+', '', m_base.group(0))
            finally:
                await incognito.close()
        else:
            logging.debug("precio_base: contexto persistente sin .browser — no se puede crear incógnito")
    except Exception as e:
        logging.debug(f"precio_base incognito: {e}")

    # Precio_Unitario = Base si disponible, PLUS como fallback
    datos["Precio_Unitario"] = datos.get("Precio_Base") or datos.get("Precio_PLUS", "")

    # ── Precio por 2: .product-block__price-dynamic ───────────────────────────
    try:
        txt = await page.locator(".product-block__price-dynamic").first.inner_text(timeout=3000)
        m = re.search(r'([\d,\.]+\s*€)\s*/\s*precio por 2', txt, re.IGNORECASE)
        if m:
            datos["Precio_x2"] = m.group(1).strip()
    except Exception:
        pass

    # ── PVPR y descuento: .product-retail-price ───────────────────────────────
    try:
        txt = await page.locator(".product-retail-price").first.inner_text(timeout=3000)
        logging.debug(f"retail-price: {repr(txt)}")
        m_desc = re.search(r'-\s*(\d+)\s*%', txt)
        if m_desc:
            datos["Descuento_pct"] = f"-{m_desc.group(1)}%"
        m_pvpr = re.search(r'PVPR\s*([\d,\.]+\s*€)', txt, re.IGNORECASE)
        if m_pvpr:
            datos["PVPR"] = m_pvpr.group(1).strip()
        else:
            # Buscar cualquier precio en el bloque retail
            m_pvpr2 = re.search(r'([\d,\.]+)\s*€', txt)
            if m_pvpr2:
                datos["PVPR"] = f"{m_pvpr2.group(1)} €"
    except Exception:
        pass

    # ── IVA y envío — en la barra sticky/header o en body ────────────────────
    try:
        body = await page.inner_text("body")
        m_iva = re.search(r'Precio\s*\((\d+)\s*%\s*de IVA', body, re.IGNORECASE)
        if m_iva:
            datos["IVA_pct"] = f"{m_iva.group(1)}%"
        if "gastos de envío no incluidos" in body.lower():
            datos["Envio"] = "Gastos de envío no incluidos"
        elif "envío gratuito" in body.lower():
            datos["Envio"] = "Envío gratuito"
    except Exception:
        pass

    # 5) IVA — aparece en la barra fija superior o en el bloque de precio
    if not datos.get("IVA_pct"):
        try:
            # Barra sticky superior: "Precio (21 % de IVA incl.)"
            for sel in ["[class*='sticky']", "[class*='header-price']", "[class*='top-bar']", "header"]:
                try:
                    txt = await page.locator(sel).first.inner_text(timeout=1500)
                    m   = re.search(r'(\d+)\s*%\s*de IVA', txt, re.IGNORECASE)
                    if m:
                        datos["IVA_pct"] = f"{m.group(1)}%"
                        break
                except Exception:
                    pass
            # Fallback: buscar en toda la página
            if not datos.get("IVA_pct"):
                body = await page.inner_text("body")
                m = re.search(r'Precio\s*\((\d+)\s*%\s*de IVA', body, re.IGNORECASE)
                if m:
                    datos["IVA_pct"] = f"{m.group(1)}%"
        except Exception:
            pass

    # 6) Precio x2 — puede requerir cambiar la cantidad a 2
    if not datos.get("Precio_x2"):
        try:
            body = await page.inner_text("body")
            m = re.search(r'([\d,\.]+\s*€)\s*/\s*precio por 2', body, re.IGNORECASE)
            if m:
                datos["Precio_x2"] = m.group(1).strip()
        except Exception:
            pass

    # 7) PayPal cuotas
    try:
        for sel in ["[class*='paypal']", "[class*='installment']", "[class*='pay-later']"]:
            try:
                txt = (await page.locator(sel).first.inner_text(timeout=1500)).strip()
                if txt and "plaz" in txt.lower():
                    datos["PayPal_Cuotas"] = txt.replace("\n"," ").strip()
                    break
            except Exception:
                pass
        if not datos.get("PayPal_Cuotas"):
            body = await page.inner_text("body")
            m = re.search(r'(Paga en \d+ plazos[^\n]{0,80})', body, re.IGNORECASE)
            if m:
                datos["PayPal_Cuotas"] = m.group(1).strip()
    except Exception:
        pass

    # 8) Vendido por
    try:
        body = await page.inner_text("body")
        m = re.search(r'Vendido por\s+([A-Za-z0-9\s]+)', body, re.IGNORECASE)
        if m:
            datos["Vendido_Por"] = m.group(1).strip()
    except Exception:
        pass

    # 9) Stock / disponibilidad
    try:
        for sel in [
            "[class*='availability']", "[class*='delivery-info']",
            "[class*='stock']", "[class*='shipping-info']",
            "[class*='product-availability']",
        ]:
            try:
                txt = (await page.locator(sel).first.inner_text(timeout=1500)).strip()
                if txt and len(txt) < 150:
                    datos["Stock"] = txt.replace("\n", " ").strip()
                    break
            except Exception:
                pass

        if not datos.get("Stock"):
            body_txt = await page.inner_text("body")
            for patron, valor in [
                ("listo para el envío", "Listo para el envío"),
                ("en almacén",          "En almacén"),
                ("agotado",             "Agotado"),
                ("disponible",          "Disponible"),
                ("en stock",            "En stock"),
            ]:
                if patron in body_txt.lower():
                    datos["Stock"] = valor
                    break
    except Exception:
        pass

    return datos


# ── Extractor de identificadores del producto ────────────────────────────────

async def extraer_identificadores(page) -> dict:
    """EAN, número autodoc, número fabricante, referencias OEM."""
    ids = {}
    try:
        body_txt = await page.inner_text("body")

        # EAN (8-13 dígitos)
        m = re.search(r'EAN[:\s]+(\d{8,13})', body_txt)
        if m: ids["EAN"] = m.group(1)

        # Número de artículo autodoc
        m = re.search(r'N[úu]mero de art[íi]culo[:\s]+([A-Z0-9\-\.]+)', body_txt, re.IGNORECASE)
        if m: ids["Numero_Autodoc"] = m.group(1).strip()

        # Número del fabricante
        m = re.search(r'N[úu]mero de art[íi]culo del fabricante[:\s]+([A-Z0-9\-\.]+)', body_txt, re.IGNORECASE)
        if m: ids["Numero_Fabricante"] = m.group(1).strip()

        # Referencias OEM (puede haber varias)
        m = re.search(r'N[úu]mero[s]?\s+de\s+pieza\s+OE[:\s]+(.+?)(?:\n|$)', body_txt, re.IGNORECASE)
        if m: ids["Referencias_OEM"] = m.group(1).strip()

        # Categoría / tipo de pieza (breadcrumb)
        try:
            bc = await page.locator(
                "nav[aria-label*='read'], .breadcrumb, [class*='breadcrumb'], [class*='bread-crumb']"
            ).first.inner_text(timeout=3000)
            ids["Categoria"] = " > ".join([x.strip() for x in bc.split("\n") if x.strip()])
        except Exception:
            pass

        # Subtítulo (bajo el H1 — ej: "Eje delantero, Presión de gas, Bitubular")
        try:
            for sel in ["[class*='product-subtitle']","[class*='sub-title']","h1 + p","h1 ~ p","[class*='product-header'] p"]:
                try:
                    txt = (await page.locator(sel).first.inner_text(timeout=1500)).strip()
                    if txt and len(txt) < 200:
                        ids["Subtitulo"] = txt
                        break
                except Exception:
                    pass
        except Exception:
            pass

        # Rating (estrellas) y número de valoraciones
        try:
            rating_val = await page.evaluate("""() => {
                const el = document.querySelector('[itemprop="ratingValue"], [class*="rating-value"], [class*="stars-value"]');
                return el ? el.textContent.trim() : null;
            }""")
            if rating_val:
                ids["Rating"] = rating_val
            else:
                # Contar estrellas llenas
                stars = await page.locator("[class*='star--full'], [class*='star-full'], [class*='rating__star--active']").all()
                if stars:
                    ids["Rating"] = f"{len(stars)}/5"
        except Exception:
            pass

        try:
            for sel in ["[class*='review-count']","[class*='reviews-count']","[itemprop='reviewCount']",
                        "a:has-text('Valoraciones')", "a:has-text('valoraciones')"]:
                try:
                    txt = (await page.locator(sel).first.inner_text(timeout=1500)).strip()
                    if txt:
                        ids["Num_Resenas"] = txt
                        break
                except Exception:
                    pass
            if not ids.get("Num_Resenas"):
                body = await page.inner_text("body")
                m = re.search(r'Valoraciones\s*[-–]\s*(\d+)', body, re.IGNORECASE)
                if m:
                    ids["Num_Resenas"] = m.group(1)
        except Exception:
            pass

        # Descripción del producto
        try:
            desc = await page.locator(
                "[class*='product-description'], [class*='description__text'], [itemprop='description']"
            ).first.inner_text(timeout=3000)
            ids["Descripcion"] = desc.strip()[:1000]
        except Exception:
            pass

    except Exception as e:
        logging.debug(f"extraer_identificadores: {e}")

    return ids


# ── Extractor de especificaciones técnicas ────────────────────────────────────

async def extraer_specs(page) -> dict:
    specs = {}

    # Estrategia 1: tabla clásica tr/td
    try:
        filas = await page.locator(
            "table tr, .product-properties tr, [class*='property'] tr, [class*='spec'] tr"
        ).all()
        for fila in filas:
            celdas = await fila.locator("td, th").all()
            if len(celdas) >= 2:
                k = (await celdas[0].inner_text()).strip().rstrip(":")
                v = (await celdas[1].inner_text()).strip()
                if k and v and k.lower() not in specs:
                    specs[k] = v
    except Exception:
        pass

    # Estrategia 2: definition list dt/dd
    if not specs:
        try:
            items = await page.locator("dl dt, dl dd").all()
            last_key = None
            for item in items:
                tag = await item.evaluate("el => el.tagName.toLowerCase()")
                txt = (await item.inner_text()).strip()
                if tag == "dt":
                    last_key = txt.rstrip(":")
                elif tag == "dd" and last_key:
                    specs[last_key] = txt
                    last_key = None
        except Exception:
            pass

    # Estrategia 3: listas li con ":"
    if not specs:
        try:
            items = await page.locator(
                "[class*='product-properties'] li, [class*='attribute-list'] li, [class*='tech-spec'] li"
            ).all()
            for item in items:
                txt = (await item.inner_text()).strip()
                if ":" in txt:
                    k, _, v = txt.partition(":")
                    specs[k.strip()] = v.strip()
        except Exception:
            pass

    return specs


# ── Extractor de vehículos compatibles ───────────────────────────────────────

async def extraer_vehiculos(page) -> list:
    vehiculos = []

    # Scroll completo para activar lazy load
    for _ in range(3):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(1.5)

    # Intentar click en tab de vehículos si existe
    for sel in [
        "a:has-text('Vehículos')", "button:has-text('Vehículos')",
        "[class*='tab']:has-text('vehículo')", "[class*='car-list'] button",
        "a[href*='#vehicle'], a[href*='#vehicul']",
    ]:
        try:
            el = page.locator(sel).first
            if await el.is_visible(timeout=1500):
                await el.click()
                await asyncio.sleep(2)
                break
        except Exception:
            pass

    # Scroll de vuelta al principio y de nuevo para refrescar
    await page.evaluate("window.scrollTo(0, 0)")
    await asyncio.sleep(0.5)

    # Extraer tablas de vehículos
    try:
        filas = await page.locator(
            "table tbody tr, [class*='car-list'] tr, [class*='vehicle-list'] tr, [class*='compatibility'] tr"
        ).all()
        for fila in filas:
            celdas = await fila.locator("td").all()
            if len(celdas) >= 2:
                textos = [(await c.inner_text()).strip() for c in celdas]
                if any(textos):
                    vehiculos.append(textos)
    except Exception:
        pass

    # Fallback: items de lista
    if not vehiculos:
        try:
            items = await page.locator(
                "[class*='car-list__item'], [class*='vehicle-item'], [class*='compatibility-item']"
            ).all()
            for item in items:
                txt = (await item.inner_text()).strip()
                if txt:
                    vehiculos.append([txt])
        except Exception:
            pass

    return vehiculos


# ── Descarga de imágenes ──────────────────────────────────────────────────────

async def descargar_imagen(url_img: str, dest: str, context) -> tuple[bool, int]:
    """Retorna (ok, bytes). Intenta main? (sin watermark) antes que thumb?."""
    url_main = url_img.replace("cdn.autodoc.de/thumb?", "cdn.autodoc.de/main?")

    for url in [url_main, url_img]:
        try:
            resp = await context.request.get(
                url,
                headers={"Referer": "https://www.autodoc.es/", "Accept": "image/*"},
                timeout=20000,
            )
            if resp.status == 200:
                body = await resp.body()
                if "image" in resp.headers.get("content-type","") and len(body) > 10000:
                    with open(dest, "wb") as f:
                        f.write(body)
                    return True, len(body)
        except Exception:
            pass

    # Fallback requests sin sesión
    try:
        r = requests.get(url_img, headers={"Referer":"https://www.autodoc.es/"}, timeout=15)
        if r.status_code == 200 and len(r.content) > 10000:
            with open(dest, "wb") as f:
                f.write(r.content)
            return True, len(r.content)
    except Exception:
        pass

    return False, 0


# ── Validaciones de negocio ───────────────────────────────────────────────────

# Precios mínimos razonables por categoría para detectar productos incorrectos
PRECIO_MINIMO_RAZONABLE = 0.50  # euros — descarta tornillos/arandelas como producto principal

def validar_negocio(raw: dict) -> tuple[bool, list[str]]:
    """
    Aplica criterios de negocio sobre el RAW extraído.
    Retorna (es_valido, lista_de_advertencias).
    No bloquea el guardado — solo marca y registra para revisión.
    """
    warns = []

    precio_str = raw.get("Precio_Unitario", "")
    if precio_str:
        try:
            precio_num = float(re.sub(r'[^\d,\.]', '', precio_str).replace(',', '.'))
            if precio_num < PRECIO_MINIMO_RAZONABLE:
                warns.append(f"PRECIO_SOSPECHOSO: {precio_str} — puede ser un accesorio, no el producto principal")
        except Exception:
            pass

    ean = raw.get("EAN", "")
    if ean and len(ean) not in (8, 13):
        warns.append(f"EAN_INVALIDO: '{ean}' no tiene 8 ni 13 dígitos")

    fotos = raw.get("Fotos_Count", 0)
    if raw.get("P1_Status") == "OK" and fotos == 0:
        warns.append("SIN_FOTOS: producto encontrado pero sin imágenes en autodoc")

    titulo = raw.get("Titulo", "")
    sku_input = raw.get("SKU_Input", "")
    def limpiar(s): return s.upper().replace("-","").replace(".","").replace(" ","")
    if titulo and sku_input and limpiar(sku_input) not in limpiar(titulo):
        warns.append(f"SKU_EN_TITULO: el SKU '{sku_input}' no aparece en el título '{titulo[:60]}'")

    es_valido = len(warns) == 0
    return es_valido, warns


# ── Orquestador principal — scrape_sku ───────────────────────────────────────

async def scrape_sku(sku: str, marca: str, ean: str = None, page=None, context=None):
    """
    Módulo atómico e idempotente de scraping para un SKU.

    Args:
        sku:     Número de fabricante (ej: "19.158945")
        marca:   Nombre de la marca (ej: "Bilstein")
        ean:     EAN/OEM como fallback si el SKU no se encuentra (opcional)
        page:    Página de Playwright reutilizable (si ya hay una sesión abierta)
        context: Contexto de Playwright reutilizable

    Returns:
        dict RAW con todos los campos extraídos

    Idempotencia:
        Si ya existe RAW_{sku}_{marca}.json en outputs/, lo devuelve directamente
        sin volver a scrapear. Para forzar re-scraping, borrar el archivo.
    """
    logging.info(f"{'='*55}")
    logging.info(f"scrape_sku | SKU: {sku} | Marca: {marca} | EAN: {ean or 'N/A'}")
    logging.info(f"{'='*55}")

    # ── Idempotencia: si ya existe el RAW, devolverlo sin scrapear ───────────
    sku_safe  = sku.replace(".", "_").replace(" ","_").replace("/","_")
    json_path = os.path.join(DIR_OUTPUT, f"RAW_{sku_safe}_{marca}.json")
    xlsx_path = os.path.join(DIR_OUTPUT, f"RAW_{sku_safe}_{marca}.xlsx")

    if os.path.exists(json_path):
        logging.info(f"   [SKIP] Ya existe RAW — cargando desde {json_path}")
        with open(json_path, encoding="utf-8") as f:
            return json.load(f)

    # ── Estructura RAW ────────────────────────────────────────────────────────
    raw = {
        "SKU_Input":          sku,
        "Marca_Input":        marca,
        "EAN_Input":          ean or "",
        "Timestamp":          pd.Timestamp.now().isoformat(),
        "Busqueda_Usada":     "",   # qué query encontró el producto
        # Paso 1
        "P1_Status":          "FALLO",
        "URL_Producto":       "",
        "Prod_ID_Autodoc":    "",
        # Paso 2 — precio
        "P2_Status":          "FALLO",
        "Precio_Base":        "",   # precio sin cuenta / usuario anónimo
        "Precio_PLUS":        "",   # precio con cuenta autodoc PLUS (Vol hotic)
        "Precio_Unitario":    "",   # = Precio_Base cuando disponible
        "Precio_x2":          "",
        "PVPR":               "",
        "Descuento_pct":      "",
        "IVA_pct":            "",
        "Envio":              "",
        "Stock":              "",
        "PayPal_Cuotas":      "",
        "Vendido_Por":        "",
        # Paso 2 — identificadores
        "Titulo":             "",
        "Subtitulo":          "",
        "EAN":                "",
        "Numero_Autodoc":     "",
        "Numero_Fabricante":  "",
        "Referencias_OEM":    "",
        "Categoria":          "",
        "Rating":             "",
        "Num_Resenas":        "",
        "Descripcion":        "",
        # Paso 3
        "P3_Status":          "FALLO",
        "Fotos_Count":        0,
        "Fotos_Rutas":        "",
        "Fotos_Bytes_Total":  0,
        # Paso 4
        "P4_Status":          "FALLO",
        "Specs_Count":        0,
        # Paso 5
        "P5_Status":          "FALLO",
        "Vehiculos_Count":    0,
        "Vehiculos_JSON":     "",
        # Validación de negocio
        "Negocio_OK":         "",
        "Negocio_Warns":      "",
    }

    # ── Gestión de sesión Chrome ──────────────────────────────────────────────
    session_propia = (context is None)
    playwright_ctx = None

    if session_propia:
        from playwright.async_api import async_playwright as _ap
        playwright_ctx = await _ap().__aenter__()
        context = await launch_chrome(playwright_ctx)
        if not context:
            logging.critical("No se pudo abrir Chrome.")
            return raw

    try:
        page_propia = (page is None)
        if page_propia:
            page = await context.new_page()

        # ── PASO 1: Búsqueda con fallback SKU → EAN ───────────────────────
        logging.info("\n--- PASO 1: Búsqueda y verificación ---")
        url_prod = prod_id = None

        queries = [
            (f"{marca} {sku}",   "SKU+Marca"),
            (sku,                "SKU solo"),
        ]
        if ean:
            queries.append((ean, "EAN fallback"))

        for query, label in queries:
            url_prod, prod_id = await buscar_producto(page, query, marca)
            if url_prod:
                titulo_tmp = (await page.title()).replace(" | AUTODOC precio y opiniones","").strip()
                if verificar_sku(sku, titulo_tmp, url_prod):
                    raw["P1_Status"]       = "OK"
                    raw["URL_Producto"]    = url_prod
                    raw["Prod_ID_Autodoc"] = prod_id or ""
                    raw["Titulo"]          = titulo_tmp
                    raw["Busqueda_Usada"]  = f"{label}: {query}"
                    logging.info(f"   [OK] [{label}] {titulo_tmp[:65]}")
                    logging.info(f"   URL: {url_prod}")
                    break
                else:
                    logging.warning(f"   [{label}] SKU no verificado en: {titulo_tmp[:55]}")
                    url_prod = None

        if raw["P1_Status"] != "OK":
            logging.warning("   [FALLO] Producto no encontrado con ninguna query")
            _guardar_raw(raw, json_path, xlsx_path)
            if page_propia: await page.close()
            return raw

        # ── PASO 2: Precio + identificadores ──────────────────────────────
        logging.info("\n--- PASO 2: Precio + identificadores ---")
        try:
            precio = await extraer_precio_completo(page)
            ids    = await extraer_identificadores(page)
            raw.update({
                "Precio_Base":       precio.get("Precio_Base",""),
                "Precio_PLUS":       precio.get("Precio_PLUS",""),
                "Precio_Unitario":   precio.get("Precio_Unitario",""),
                "Precio_x2":         precio.get("Precio_x2",""),
                "PVPR":              precio.get("PVPR",""),
                "Descuento_pct":     precio.get("Descuento_pct",""),
                "IVA_pct":           precio.get("IVA_pct",""),
                "Envio":             precio.get("Envio",""),
                "Stock":             precio.get("Stock",""),
                "PayPal_Cuotas":     precio.get("PayPal_Cuotas",""),
                "Vendido_Por":       precio.get("Vendido_Por",""),
                "Subtitulo":         ids.get("Subtitulo",""),
                "EAN":               ids.get("EAN",""),
                "Numero_Autodoc":    ids.get("Numero_Autodoc",""),
                "Numero_Fabricante": ids.get("Numero_Fabricante",""),
                "Referencias_OEM":   ids.get("Referencias_OEM",""),
                "Categoria":         ids.get("Categoria",""),
                "Rating":            ids.get("Rating",""),
                "Num_Resenas":       ids.get("Num_Resenas",""),
                "Descripcion":       ids.get("Descripcion",""),
            })
            raw["P2_Status"] = "OK" if any([raw["Precio_Unitario"], raw["EAN"]]) else "PARCIAL"
            logging.info(f"   Precio_Base: {raw['Precio_Base']} | Precio_PLUS: {raw['Precio_PLUS']} | PVPR: {raw['PVPR']} | Desc: {raw['Descuento_pct']} | IVA: {raw['IVA_pct']}")
            logging.info(f"   x2: {raw['Precio_x2']} | Stock: {raw['Stock']} | EAN: {raw['EAN']}")
            logging.info(f"   [{raw['P2_Status']}]")
        except Exception as e:
            logging.error(f"   [FALLO] {e}")

        # ── PASO 3: Imágenes ───────────────────────────────────────────────
        logging.info("\n--- PASO 3: Imágenes ---")
        try:
            urls_imgs = []
            for el in await page.locator("img[src]").all():
                src = await el.get_attribute("src") or ""
                if "cdn.autodoc.de/thumb" in src and f"id={prod_id}" in src and src not in urls_imgs:
                    urls_imgs.append(src)
            logging.info(f"   {len(urls_imgs)} imágenes en CDN")

            carpeta = os.path.join(DIR_FOTOS, marca, sku_safe)
            os.makedirs(carpeta, exist_ok=True)
            rutas, bytes_total = [], 0
            for i, url_img in enumerate(urls_imgs[:6], 1):
                dest = os.path.join(carpeta, f"{sku_safe}_{i}.jpg")
                ok, nbytes = await descargar_imagen(url_img, dest, context)
                if ok:
                    rutas.append(dest)
                    bytes_total += nbytes
                    logging.info(f"   Foto {i}: {nbytes/1024:.1f} KB")
                else:
                    logging.warning(f"   Foto {i}: fallo descarga")

            open(os.path.join(carpeta, ".done"), "w").close()
            raw.update({
                "Fotos_Count":      len(rutas),
                "Fotos_Rutas":      " | ".join(rutas),
                "Fotos_Bytes_Total": bytes_total,
                "P3_Status":        "OK" if rutas else "SIN FOTOS",
            })
            logging.info(f"   [{raw['P3_Status']}] {len(rutas)} fotos")
        except Exception as e:
            logging.error(f"   [FALLO] {e}")

        # ── PASO 4: Specs ──────────────────────────────────────────────────
        logging.info("\n--- PASO 4: Specs ---")
        try:
            specs = await extraer_specs(page)
            raw["Specs_Count"] = len(specs)
            raw["P4_Status"]   = "OK" if specs else "SIN DATOS"
            for k, v in specs.items():
                col = "Spec_" + re.sub(r'[^A-Za-z0-9_]', '_', k)[:40]
                raw[col] = v
            logging.info(f"   [{raw['P4_Status']}] {len(specs)} specs")
            for k, v in list(specs.items())[:5]:
                logging.info(f"      {k}: {v[:70]}")
        except Exception as e:
            logging.error(f"   [FALLO] {e}")

        # ── PASO 5: Vehículos ──────────────────────────────────────────────
        logging.info("\n--- PASO 5: Vehículos compatibles ---")
        try:
            vehiculos = await extraer_vehiculos(page)
            raw["Vehiculos_Count"] = len(vehiculos)
            raw["Vehiculos_JSON"]  = json.dumps(vehiculos, ensure_ascii=False)
            raw["P5_Status"]       = "OK" if vehiculos else "SIN DATOS"
            logging.info(f"   [{raw['P5_Status']}] {len(vehiculos)} vehículos")
        except Exception as e:
            logging.error(f"   [FALLO] {e}")

        if page_propia:
            await page.close()

    finally:
        if session_propia and context:
            await context.close()
        if playwright_ctx:
            await playwright_ctx.__aexit__(None, None, None)

    # ── Validación de negocio ─────────────────────────────────────────────────
    negocio_ok, warns = validar_negocio(raw)
    raw["Negocio_OK"]    = "SI" if negocio_ok else "NO"
    raw["Negocio_Warns"] = " | ".join(warns) if warns else ""
    if warns:
        for w in warns:
            logging.warning(f"   [NEGOCIO] {w}")

    # ── Guardar RAW ───────────────────────────────────────────────────────────
    _guardar_raw(raw, json_path, xlsx_path)

    # ── Resumen ───────────────────────────────────────────────────────────────
    logging.info(f"\n{'='*55}")
    logging.info("RESUMEN")
    logging.info(f"{'='*55}")
    logging.info(f"  Búsqueda usada: {raw['Busqueda_Usada']}")
    for paso, label in [
        ("P1_Status","Búsqueda"), ("P2_Status","Precio+IDs"),
        ("P3_Status","Imágenes"), ("P4_Status","Specs"), ("P5_Status","Vehículos"),
    ]:
        logging.info(f"  {'[OK]' if raw[paso]=='OK' else '[!!]'} {label}: {raw[paso]}")
    logging.info(f"  Negocio: {raw['Negocio_OK']}" + (f" — {raw['Negocio_Warns']}" if warns else ""))
    logging.info(f"\nRAW JSON:  {json_path}")
    logging.info(f"RAW Excel: {xlsx_path}")
    logging.info(f"Columnas:  {len(raw)}")
    return raw


def _guardar_raw(raw: dict, json_path: str, xlsx_path: str):
    """Persiste el RAW en JSON y Excel."""
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=2)

    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        df = pd.DataFrame([raw]).drop(columns=["Vehiculos_JSON"], errors="ignore")
        df.to_excel(writer, sheet_name="RAW", index=False)
        if raw.get("Vehiculos_JSON"):
            try:
                vehs = json.loads(raw["Vehiculos_JSON"])
                if vehs:
                    pd.DataFrame(vehs).to_excel(writer, sheet_name="Vehiculos", index=False, header=False)
            except Exception:
                pass

if __name__ == "__main__":
    # Uso: python test_producto.py SKU Marca [EAN]
    sku   = sys.argv[1] if len(sys.argv) > 1 else "19.158945"
    marca = sys.argv[2] if len(sys.argv) > 2 else "Bilstein"
    ean   = sys.argv[3] if len(sys.argv) > 3 else None
    asyncio.run(scrape_sku(sku, marca, ean))
