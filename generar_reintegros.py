#!/usr/bin/env python3
"""
Generador de Reintegros - Uber/Didi
Extrae recibos HTML y genera CSV con datos listos para el formulario de reintegros.
Supports both CSV and SQLite database modes.
"""
import re
import pandas as pd
from pathlib import Path
from parser import _extract_html_from_eml
from datetime import datetime


def _ensure_playwright():
    """Check if Playwright is available, try to install if not."""
    try:
        from playwright.sync_api import sync_playwright
        return True
    except ImportError:
        print("\n[!] Playwright no esta instalado.")
        print("    Instalando playwright...")
        try:
            import subprocess
            import sys
            subprocess.run([sys.executable, '-m', 'pip', 'install', 'playwright'],
                         check=True, capture_output=True)
            subprocess.run([sys.executable, '-m', 'playwright', 'install', 'chromium'],
                         check=True)
            print("    [OK] Instalado. Ejecuta el script de nuevo.")
        except Exception as e:
            print(f"    [X] Error instalando: {e}")
            print("    Ejecuta manualmente:")
            print("      python -m pip install playwright")
            print("      python -m playwright install chromium")
        return False


# Sanity thresholds for a "real" rendered PDF. A receipt with proper font
# rendering produces at least a few hundred characters of extractable text;
# a blank/font-broken PDF produces zero. Size alone is unreliable — we've
# seen 96KB PDFs with zero text content. See CLAUDE.md section 6.
MIN_PDF_BYTES = 30_000
MIN_PDF_TEXT_CHARS = 200


def _extract_pdf_text(pdf_path):
    """Return extractable text length, or None if pypdf unavailable / read fails."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(str(pdf_path))
        return sum(len(page.extract_text() or '') for page in reader.pages)
    except Exception:
        return None


def _is_suspect_pdf(pdf_path):
    """A PDF is suspect if it's tiny OR has no extractable text (font failure)."""
    if not pdf_path.exists():
        return True, 'no se creo'
    size = pdf_path.stat().st_size
    if size < MIN_PDF_BYTES:
        return True, f'{size} bytes < {MIN_PDF_BYTES}'
    text_len = _extract_pdf_text(pdf_path)
    if text_len is not None and text_len < MIN_PDF_TEXT_CHARS:
        return True, f'{text_len} chars de texto (< {MIN_PDF_TEXT_CHARS}); fuentes no embebidas'
    return False, None


def _prepare_html_for_pdf(html_content):
    """
    Inject safety CSS so Uber/Didi receipts render reliably in PDFs.

    Uber emails ship two things that break headless PDF generation:
    1. @font-face from external CDNs — with wait_until='domcontentloaded'
       Playwright doesn't wait for the font download, so text falls back
       to missing glyphs and the PDF looks empty.
    2. @media (prefers-color-scheme: dark) with white text on black bg —
       in headless the bg sometimes doesn't paint, leaving white-on-white.

    We can't switch to wait_until='load' because some emails embed slow
    tracking pixels that never resolve. Instead we neutralize both root
    causes via CSS: force a system font (no CDN dependency) and override
    dark-mode colors. color_scheme='light' on the page is a belt-and-
    suspenders second defense for #2.
    """
    safety_css = """<style>
* { font-family: Arial, Helvetica, sans-serif !important; }
@media (prefers-color-scheme: dark) {
  * { background-color: transparent !important; color: #000 !important; }
}
</style>"""
    if '</head>' in html_content:
        return html_content.replace('</head>', safety_css + '</head>', 1)
    if '</HEAD>' in html_content:
        return html_content.replace('</HEAD>', safety_css + '</HEAD>', 1)
    return safety_css + html_content


def convert_htmls_to_pdfs(html_pdf_pairs, task_id=None):
    """
    Convert multiple HTMLs to PDFs using a single browser instance.

    Args:
        html_pdf_pairs: list of (html_content, pdf_path) tuples
        task_id: optional task_id for progress reporting

    Returns:
        dict with keys: success_count, suspect_paths (created but failed validation)
        and ok_paths (created and validated)
    """
    if not _ensure_playwright():
        return {'success_count': 0, 'suspect_paths': [], 'ok_paths': []}

    from playwright.sync_api import sync_playwright

    success_count = 0
    suspect_paths = []
    ok_paths = []
    total = len(html_pdf_pairs)

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            # color_scheme='light' prevents Uber's prefers-color-scheme:dark
            # rules from activating. Without this, white text on a black bg
            # can render as blank in PDF.
            page = browser.new_page(color_scheme='light')

            for i, (html_content, pdf_path) in enumerate(html_pdf_pairs):
                abs_pdf_path = Path(pdf_path).absolute()
                try:
                    pdf_html = _prepare_html_for_pdf(html_content)
                    page.set_content(pdf_html, wait_until='domcontentloaded', timeout=20000)
                    page.pdf(
                        path=str(abs_pdf_path),
                        format='A4',
                        margin={'top': '1cm', 'right': '1cm', 'bottom': '1cm', 'left': '1cm'},
                        print_background=True,
                    )

                    is_suspect, reason = _is_suspect_pdf(abs_pdf_path)
                    if is_suspect:
                        print(f"  [!] PDF sospechoso ({reason}): {abs_pdf_path.name}")
                        print(f"      Probable causa: fuentes externas o dark-mode CSS. Ver CLAUDE.md seccion 6.")
                        suspect_paths.append(abs_pdf_path)
                    else:
                        ok_paths.append(abs_pdf_path)
                    success_count += 1
                except Exception as e:
                    print(f"  [X] Error generando PDF {abs_pdf_path.name}: {e}")

                if task_id:
                    from services import task_runner
                    progress = int((i + 1) / total * 100)
                    task_runner.update_progress(task_id, progress, f"PDF {i+1}/{total}")

            browser.close()

    except Exception as e:
        print(f"[X] Error con Playwright: {e}")

    return {'success_count': success_count, 'suspect_paths': suspect_paths, 'ok_paths': ok_paths}


def _parse_date_flexible(date_str):
    """Parse date from various formats into a datetime object."""
    if not date_str or str(date_str) == 'nan':
        return None

    date_str = str(date_str).strip()

    for fmt in ('%d/%m/%Y', '%Y-%m-%d', '%d-%m-%Y'):
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    try:
        return pd.to_datetime(date_str)
    except Exception:
        return None


def totals_by_currency(rows, amount_key='amount', currency_key='currency'):
    """Sum amounts per currency. Adding BRL to an ARS total misstates the claim."""
    totals = {}
    for row in rows:
        currency = row.get(currency_key) or 'ARS'
        totals[currency] = totals.get(currency, 0.0) + float(row[amount_key])
    return totals


def format_totals(totals):
    """{'ARS': 1000.0, 'BRL': 294.42} -> 'ARS 1,000.00 + BRL 294.42' (ARS first)."""
    order = sorted(totals, key=lambda c: (c != 'ARS', c))
    return ' + '.join(f"{c} {totals[c]:,.2f}" for c in order) or 'ARS 0.00'


def _pdf_suffix(trip):
    """File name without its sequence number: '20260320_Uber_ARS_22014.pdf'."""
    date_obj = _parse_date_flexible(trip['date'])
    date_str = date_obj.strftime('%Y%m%d') if date_obj else 'FECHA'
    return f"{date_str}_{trip['service']}_{trip.get('currency', 'ARS')}_{float(trip['amount']):.0f}.pdf"


def _assign_pdf_names(trips, folder):
    """
    Map trip id -> PDF file name inside folder.

    A trip keeps the name it already has there (regeneration) or takes over an
    unclaimed file with the same data (retry of a suspect PDF), so no stale copy
    is left behind. The rest continue the folder's numbering; numbers come from
    disk and DB because the folder may have been moved after submitting it.
    """
    from services.database import get_trips_with_pdf_in

    recorded = {t['id']: Path(t['pdf_path']).name for t in get_trips_with_pdf_in(folder)}
    claimed = set(recorded.values())
    on_disk = {p.name for p in folder.glob('*.pdf')}
    numbers = [int(m.group(1)) for m in (re.match(r'(\d+)_', n) for n in claimed | on_disk) if m]
    next_number = max(numbers, default=0) + 1

    names = {}
    for trip in trips:
        name = recorded.get(trip['id'])
        if name is None:
            suffix = _pdf_suffix(trip)
            name = next((n for n in sorted(on_disk - claimed) if n.split('_', 1)[-1] == suffix), None)
        if name is None:
            name = f"{next_number:02d}_{suffix}"
            next_number += 1
        claimed.add(name)
        names[trip['id']] = name
    return names


def _reintegro_row(trip, pdf_filename):
    """One line of reintegro_data.csv."""
    def shorten(value):
        text = str(value or '')
        return text[:60] + '...' if len(text) > 60 else text

    date_obj = _parse_date_flexible(trip['date'])
    return {
        'Fecha': date_obj.strftime('%d/%m/%Y') if date_obj else str(trip['date']),
        'Tipo_Gasto': 'Taxi',
        'Servicio': trip['service'],
        'Monto': f"{float(trip['amount']):.2f}",
        'Moneda': trip.get('currency', 'ARS'),
        'Archivo_PDF': pdf_filename,
        'Origen': shorten(trip.get('origin')),
        'Destino': shorten(trip.get('destination')),
    }


def generate_reintegros(use_db=False, task_id=None, force=False, output_dir=None,
                        date_from=None, date_to=None):
    """
    Main function to generate reintegro PDFs and CSV.

    Args:
        use_db: If True, read trips from SQLite database
        task_id: Optional task_id for progress reporting
        force: If True, regenerate PDFs even if they were already issued.
            Otherwise DB mode skips trips with a recorded pdf_path (wherever the
            file is now) and CSV mode skips files that exist in output_dir.
        output_dir: Target directory for PDFs/CSV/HTMLs. Defaults to 'reintegros/'.
            The pipeline passes a dated subfolder (e.g. 'reintegros/2026-05-30_Pipeline')
            so each run's PDFs stay grouped instead of piling up together.
        date_from / date_to: optional inclusive 'YYYY-MM-DD' bounds. When set
            (DB mode only), only trips within the range get a PDF. The pipeline
            passes its selected range so the dated folder holds only those trips,
            not every historical Laburo trip in the DB.
    """
    # Load trips
    if use_db:
        from services.database import get_all_trips, get_trips_with_pdf_in, record_trip_pdf, is_pdf_history_ready
        if not is_pdf_history_ready() and any(Path('reintegros').rglob('*.pdf')):
            raise RuntimeError(
                "Hay PDFs anteriores sin registrar en la base y se generarian de nuevo. "
                "Ejecuta primero: python migrate_pdf_history.py --apply"
            )
        rows = get_all_trips(category_filter='Laburo', date_from=date_from, date_to=date_to)
        if not rows:
            if date_from or date_to:
                print(f"[!] No hay viajes 'Laburo' en el rango {date_from or '...'} a {date_to or '...'}")
            else:
                print("[!] No hay viajes categorizados como 'Laburo' en la base de datos")
            return {'pdfs_generated': 0, 'pdfs_skipped': 0, 'pdfs_failed': 0, 'output_dir': None}

        pending = rows if force else [r for r in rows if not r['pdf_path']]
        already_issued = len(rows) - len(pending)
        if not pending:
            print(f"[OK] Sin viajes nuevos: los {already_issued} de Laburo ya tienen PDF.")
            return {'pdfs_generated': 0, 'pdfs_skipped': already_issued, 'pdfs_failed': 0,
                    'output_dir': None}

        laburo_trips = []
        for row in pending:
            laburo_trips.append({
                'id': row['id'],
                'filename': row['filename'],
                'service': row['service'],
                'date': row['date'],
                'origin': row['origin'],
                'destination': row['destination'],
                'amount': row['amount'],
                'currency': row['currency'],
            })
    else:
        csv_path = Path('output/uber_trips.csv')
        if not csv_path.exists():
            print("[X] Error: output/uber_trips.csv no encontrado")
            print("    Ejecuta primero: python main.py")
            return {'pdfs_generated': 0, 'pdfs_skipped': 0}

        with open(csv_path, 'r', encoding='utf-8-sig') as f:
            first_line = f.readline()
            separator = ';' if ';' in first_line else ','

        df = pd.read_csv(csv_path, sep=separator, encoding='utf-8-sig')
        df_laburo = df[df['Category'] == 'Laburo'].copy()

        if len(df_laburo) == 0:
            print("[!] No hay viajes categorizados como 'Laburo'")
            return {'pdfs_generated': 0, 'pdfs_skipped': 0}

        laburo_trips = df_laburo.to_dict('records')

    # Sort by date (oldest first)
    laburo_trips.sort(key=lambda t: _parse_date_flexible(t['date']) or datetime.min)

    totals = totals_by_currency(laburo_trips)

    print(f"\n{'='*70}")
    print(f"GENERADOR DE REINTEGROS")
    print(f"{'='*70}")
    print(f"\nViajes de Laburo encontrados: {len(laburo_trips)}")
    print(f"Monto total a reintegrar: {format_totals(totals)}\n")

    # Create directories
    reintegros_dir = Path(output_dir) if output_dir else Path('reintegros')
    reintegros_dir.mkdir(parents=True, exist_ok=True)
    htmls_dir = reintegros_dir / 'recibos_html'
    htmls_dir.mkdir(exist_ok=True)

    receipts_dir = Path('receipts')
    reintegro_data = []
    html_pdf_pairs = []
    skipped_count = already_issued if use_db else 0
    pdf_names = _assign_pdf_names(laburo_trips, reintegros_dir) if use_db else {}
    trip_by_pdf = {}

    for counter, trip in enumerate(laburo_trips, start=1):
        filename = trip['filename']
        eml_path = receipts_dir / filename

        if not eml_path.exists():
            print(f"[!] Archivo no encontrado: {filename}")
            continue

        pdf_filename = pdf_names[trip['id']] if use_db else f"{counter:02d}_{_pdf_suffix(trip)}"
        html_filename = f"{Path(pdf_filename).stem}.html"
        html_path = htmls_dir / html_filename
        pdf_path = reintegros_dir / pdf_filename

        # CSV mode has no record of issued PDFs, so it relies on the file existing
        if not use_db and not force and pdf_path.exists():
            print(f"  [SKIP] PDF ya existe: {pdf_filename}")
            reintegro_data.append(_reintegro_row(trip, pdf_filename))
            skipped_count += 1
            continue

        # Extract HTML
        print(f"Procesando: {filename}")
        html_content, _ = _extract_html_from_eml(eml_path)

        if html_content:
            # Save HTML backup
            try:
                with open(html_path, 'w', encoding='utf-8') as f:
                    f.write(html_content)
                print(f"  [OK] HTML guardado: {html_filename}")
            except Exception as e:
                print(f"  [!] Advertencia - no se pudo guardar HTML: {e}")

            # Queue for batch PDF conversion
            html_pdf_pairs.append((html_content, pdf_path))

            trip_by_pdf[pdf_path.absolute()] = trip
            reintegro_data.append(_reintegro_row(trip, pdf_filename))
        else:
            print(f"  [X] No se pudo extraer HTML")

    # Batch convert all HTMLs to PDFs (single browser instance)
    suspect_paths = []
    if html_pdf_pairs:
        print(f"\nGenerando {len(html_pdf_pairs)} PDFs nuevos...")
        if skipped_count > 0 and not use_db:
            print(f"  ({skipped_count} PDFs ya existentes omitidos)")
        result = convert_htmls_to_pdfs(html_pdf_pairs, task_id=task_id)
        pdf_count = result['success_count']
        suspect_paths = result['suspect_paths']
        if use_db:
            for ok_path in result['ok_paths']:
                record_trip_pdf(trip_by_pdf[ok_path]['id'], reintegros_dir / ok_path.name)
        print(f"[OK] {pdf_count} PDFs generados exitosamente")
        if suspect_paths:
            print(f"[!] {len(suspect_paths)} PDFs sospechosos (tamano < {MIN_PDF_BYTES} bytes):")
            for p in suspect_paths:
                print(f"    - {p.name}")
            print(f"    Revisalos manualmente. Si estan en blanco, ver CLAUDE.md seccion 6.")
    else:
        pdf_count = 0
        if skipped_count > 0 and not use_db:
            print(f"\n[OK] Todos los PDFs ya existen ({skipped_count} omitidos). Nada que generar.")

    if use_db:
        # The CSV describes the whole folder, including PDFs from earlier runs.
        # Failed conversions are left out: there is no file to upload.
        created = set(result['ok_paths']) | set(suspect_paths) if html_pdf_pairs else set()
        rows_by_pdf = {Path(t['pdf_path']).name: t for t in get_trips_with_pdf_in(reintegros_dir)
                       if t['category'] == 'Laburo'}
        rows_by_pdf.update({p.name: trip_by_pdf[p] for p in created})
        reintegro_data = [
            _reintegro_row(trip, name)
            for name, trip in sorted(rows_by_pdf.items(), key=lambda item: int(item[0].split('_')[0]))
        ]

    # Generate CSV and instructions
    if reintegro_data:
        reintegro_df = pd.DataFrame(reintegro_data)

        csv_output = reintegros_dir / 'reintegro_data.csv'
        reintegro_df.to_csv(csv_output, index=False, encoding='utf-8-sig', sep=';')

        # Create instructions file
        instructions_file = reintegros_dir / 'INSTRUCCIONES.txt'
        with open(instructions_file, 'w', encoding='utf-8') as f:
            f.write("="*70 + "\n")
            f.write("INSTRUCCIONES PARA CARGAR REINTEGROS\n")
            f.write("="*70 + "\n\n")
            f.write("Los PDFs ya fueron generados automaticamente!\n\n")
            f.write("PASO 1: Revisar PDFs generados\n")
            f.write("-"*70 + "\n")
            f.write("1. Los PDFs estan en la carpeta: reintegros/\n")
            f.write("2. Puedes abrirlos para verificar que se ven bien\n")
            f.write("3. Los HTMLs originales estan en: reintegros/recibos_html/\n\n")
            f.write("PASO 2: Cargar en el sistema de reintegros\n")
            f.write("-"*70 + "\n")
            f.write("1. Abre el archivo: reintegros/reintegro_data.csv\n")
            f.write("2. Para cada fila en el CSV:\n")
            f.write("   - Campo FECHA: copia de la columna 'Fecha'\n")
            f.write("   - Campo TIPO DE GASTO: selecciona 'Taxi'\n")
            f.write("   - Campo MONTO: copia de la columna 'Monto'\n")
            f.write("   - Campo ARCHIVO: sube el PDF correspondiente\n\n")
            f.write(f"RESUMEN:\n")
            f.write(f"  Total de viajes: {len(reintegro_df)}\n")
            f.write(f"  Monto total: {format_totals(totals_by_currency(reintegro_data, 'Monto', 'Moneda'))}\n\n")
            f.write("="*70 + "\n")

        print(f"\n{'='*70}")
        print(f"RESUMEN")
        print(f"{'='*70}")
        print(f"[OK] PDFs generados: {pdf_count}")
        print(f"[OK] HTMLs guardados (backup): {len(reintegro_data)}")
        print(f"[OK] CSV generado: {csv_output}")
        print(f"[OK] Instrucciones: {instructions_file}")
        print(f"\nTotal a reintegrar: {format_totals(totals_by_currency(reintegro_data, 'Monto', 'Moneda'))}")
        print(f"\nArchivos en: {reintegros_dir.absolute()}/")
        print(f"\n{'='*70}")
        print("PROXIMOS PASOS:")
        print("1. Revisa los PDFs generados en: reintegros/")
        print(f"   - Los archivos estan numerados en orden cronologico (01, 02, 03...)")
        print(f"   - Los HTMLs originales estan en: {htmls_dir.absolute()}/")
        print("")
        print("2. Lee el archivo INSTRUCCIONES.txt para mas detalles")
        print("")
        print("3. Usa reintegro_data.csv para copiar/pegar datos al formulario web")
        print(f"{'='*70}")

        # Preview
        print("\n Vista previa de datos para reintegro:")
        print("-" * 70)
        preview_df = reintegro_df[['Fecha', 'Tipo_Gasto', 'Moneda', 'Monto', 'Archivo_PDF']].head(10)
        for _, row in preview_df.iterrows():
            print(f"{row['Fecha']:12} | {row['Tipo_Gasto']:8} | {row['Moneda']} {row['Monto']:>10} | {row['Archivo_PDF']}")
        if len(reintegro_df) > 10:
            print(f"... y {len(reintegro_df) - 10} mas en el CSV")
        print("-" * 70)
    else:
        print("\n[!] No se generaron archivos. Revisa los errores arriba.")

    return {
        'pdfs_generated': pdf_count,
        'pdfs_skipped': skipped_count,
        'pdfs_failed': len(laburo_trips) - pdf_count if use_db else 0,
        'totals_by_currency': totals,
        'suspect_pdfs': [p.name for p in suspect_paths],
        'output_dir': str(reintegros_dir),
    }


if __name__ == '__main__':
    generate_reintegros()
