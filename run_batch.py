"""
Batch runner — lee un Excel con columnas Descripcion/SKU/Marca/EAN
y corre scrape_sku() para cada fila generando RAW individual + resumen consolidado.
Uso: python run_batch.py archivo.xlsx
"""
import os, sys, json, asyncio, logging
import pandas as pd
from playwright.async_api import async_playwright

# Importar todo desde test_producto
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_producto import scrape_sku, launch_chrome, _guardar_raw

BASE_DIR   = os.path.dirname(os.path.abspath(__file__))
DIR_OUTPUT = os.path.join(BASE_DIR, "outputs")
os.makedirs(DIR_OUTPUT, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[logging.StreamHandler(stream=open(sys.stdout.fileno(), mode='w', encoding='utf-8', closefd=False))]
)


async def run_batch(ruta_excel: str):
    df = pd.read_excel(ruta_excel, dtype=str)

    # Detectar columnas flexiblemente
    cols = {c.lower().strip(): c for c in df.columns}
    col_sku  = cols.get("sku")
    col_marca= cols.get("marca")
    col_ean  = cols.get("ean")
    col_desc = cols.get("descripcion") or cols.get("descripción")

    if not col_sku or not col_marca:
        logging.critical("El archivo debe tener columnas 'SKU' y 'Marca'")
        return

    logging.info(f"{'='*60}")
    logging.info(f"BATCH | {len(df)} SKUs desde {os.path.basename(ruta_excel)}")
    logging.info(f"{'='*60}")

    resultados = []

    async with async_playwright() as p:
        context = await launch_chrome(p)
        if not context:
            logging.critical("No se pudo abrir Chrome.")
            return

        page = await context.new_page()

        for idx, row in df.iterrows():
            sku   = str(row[col_sku]).strip()
            marca = str(row[col_marca]).strip()
            ean   = str(row[col_ean]).strip() if col_ean and str(row.get(col_ean,"")).lower() not in ("nan","") else None
            desc  = str(row[col_desc]).strip() if col_desc else ""

            if not sku or sku.lower() in ("nan", ""):
                continue

            logging.info(f"\n[{idx+1}/{len(df)}] {desc or sku} | Marca: {marca} | EAN: {ean or 'N/A'}")

            raw = await scrape_sku(sku, marca, ean, page=page, context=context)
            raw["Descripcion_Input"] = desc
            resultados.append(raw)

        await context.close()

    # ── Consolidado BATCH ─────────────────────────────────────────────────────
    batch_path = os.path.join(DIR_OUTPUT, "BATCH_resultado.xlsx")

    cols_resumen = [
        "Descripcion_Input", "SKU_Input", "Marca_Input", "EAN_Input", "Busqueda_Usada",
        "P1_Status", "P2_Status", "P3_Status", "P4_Status", "P5_Status",
        "Negocio_OK", "Negocio_Warns",
        "Precio_Base", "Precio_PLUS", "Precio_Unitario", "PVPR", "Descuento_pct", "IVA_pct", "Precio_x2",
        "Stock", "Envio", "Vendido_Por",
        "EAN", "Numero_Autodoc", "Numero_Fabricante", "Referencias_OEM",
        "Titulo", "Subtitulo", "Categoria", "Rating", "Num_Resenas",
        "Fotos_Count", "Fotos_Rutas",
        "Specs_Count", "Vehiculos_Count",
        "URL_Producto", "Timestamp",
    ]

    with pd.ExcelWriter(batch_path, engine="openpyxl") as writer:
        df_batch = pd.DataFrame(resultados)
        cols_presentes = [c for c in cols_resumen if c in df_batch.columns]
        df_batch[cols_presentes].to_excel(writer, sheet_name="BATCH", index=False)

        # Hoja de vehículos expandida por SKU
        rows_vehs = []
        for r in resultados:
            if r.get("Vehiculos_JSON"):
                try:
                    for v in json.loads(r["Vehiculos_JSON"]):
                        rows_vehs.append({"SKU": r["SKU_Input"], "Marca": r["Marca_Input"]} |
                                         {f"col_{i}": x for i, x in enumerate(v)})
                except Exception:
                    pass
        if rows_vehs:
            pd.DataFrame(rows_vehs).to_excel(writer, sheet_name="Vehiculos", index=False)

    # ── Resumen en consola ────────────────────────────────────────────────────
    logging.info(f"\n{'='*60}")
    logging.info("RESUMEN BATCH")
    logging.info(f"{'='*60}")
    for r in resultados:
        ok_count = sum(1 for k in ["P1_Status","P2_Status","P3_Status","P4_Status","P5_Status"] if r.get(k)=="OK")
        negocio  = r.get("Negocio_OK","?")
        warns    = f" — {r['Negocio_Warns']}" if r.get("Negocio_Warns") else ""
        logging.info(f"  {r['SKU_Input']:20} | Pasos OK: {ok_count}/5 | Negocio: {negocio}{warns}")
        logging.info(f"  {'':20}   Precio: {r.get('Precio_Unitario','?')} | Fotos: {r.get('Fotos_Count',0)} | Búsqueda: {r.get('Busqueda_Usada','?')}")

    logging.info(f"\nOUTPUTS:")
    logging.info(f"  Consolidado: {batch_path}")
    logging.info(f"  RAW por SKU: {DIR_OUTPUT}\\RAW_*.json / RAW_*.xlsx")
    logging.info(f"  Fotos:       D:\\Volhotic\\Imagenes\\Bilstein\\")


if __name__ == "__main__":
    ruta = sys.argv[1] if len(sys.argv) > 1 else r"C:\Users\matia\Downloads\Test_Bilstein_3SKU.xlsx"
    asyncio.run(run_batch(ruta))
