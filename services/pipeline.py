#!/usr/bin/env python3
"""
Unified pipeline orchestrator.
Runs the full flow: Gmail download -> Parse -> Deduplicate -> Categorize -> Summary -> PDFs
"""
from datetime import datetime
from pathlib import Path


def _pipeline_output_dir(exec_date, after_date=None):
    """
    Build the dated PDF folder for a pipeline run, under reintegros/.

    Args:
        exec_date: 'YYYY-MM-DD' date the pipeline ran (also the end of the range).
        after_date: optional 'YYYY-MM-DD' start of the selected email range.

    Examples:
        _pipeline_output_dir('2026-05-30', '2026-03-01')
            -> reintegros/2026-05-30_Pipeline_2026-03-01_a_2026-05-30
        _pipeline_output_dir('2026-05-30')          # sin rango seleccionado
            -> reintegros/2026-05-30_Pipeline
    """
    name = f'{exec_date}_Pipeline'
    if after_date:
        name += f'_{after_date}_a_{exec_date}'
    return Path('reintegros') / name


def _download_from_gmail(after_date):
    """
    Download receipts without ever blocking on the OAuth browser login.

    Returns:
        (ok, downloaded, warning). ok is True only if every email was fetched;
        otherwise warning explains why the range may be incomplete.
    """
    from services import gmail_service

    if not gmail_service.is_configured():
        return False, 0, "Gmail no configurado (ver README.md, seccion Gmail API)"
    try:
        # get_gmail_service() opens a browser and waits when the token is revoked,
        # which would leave a background run hanging. Validate first.
        valid, error = gmail_service.validate_credentials()
        if not valid:
            return False, 0, error
        result = gmail_service.download_new_receipts(after_date=after_date)
    except Exception as e:
        return False, 0, f"Error en descarga Gmail: {e}"

    downloaded = result.get('downloaded', 0)
    if result.get('errors', 0):
        return False, downloaded, f"{result['errors']} emails no se pudieron descargar"
    return True, downloaded, None


def run_full_pipeline(download_gmail=False, after_date=None, task_id=None, force_pdfs=False):
    """
    Run the full automated pipeline.

    Args:
        download_gmail: Whether to download from Gmail first (requires credentials)
        after_date: Only download emails after this date (YYYY-MM-DD)
        task_id: Optional task_id for progress reporting
        force_pdfs: Regenerate PDFs in the range even if the trips already have one

    Returns:
        dict with full execution stats
    """
    from services.database import (
        init_db, start_pipeline_run, finish_pipeline_run, count_laburo_without_pdf
    )

    init_db()
    # Fixed once: a run crossing midnight must not store one range and use another.
    run_date = datetime.now().strftime('%Y-%m-%d')
    run_id = start_pipeline_run(after_date, run_date)

    stats = {
        'emails_downloaded': 0,
        'trips_parsed': 0,
        'duplicates_skipped': 0,
        'trips_categorized': 0,
        'pdfs_generated': 0,
        'gmail_ok': False,
        'gmail_warning': None,
        'pdf_output_dir': None,
    }

    try:
        print("="*70)
        print("PIPELINE AUTOMATIZADO - Uber/Didi Expense Analyzer")
        print("="*70)

        # Step 1: Download from Gmail (optional)
        if download_gmail:
            print("\n--- PASO 1: Descarga de Gmail ---")
            ok, downloaded, warning = _download_from_gmail(after_date)
            stats['gmail_ok'] = ok
            stats['emails_downloaded'] = downloaded
            stats['gmail_warning'] = warning
            if warning:
                print(f"[!] {warning}")
                print("    Continuando con recibos existentes...")
        else:
            print("\n--- PASO 1: Descarga de Gmail (saltado) ---")

        # Step 2: Parse .eml files
        print("\n--- PASO 2: Parseo de recibos ---")
        from main import parse_all_receipts
        result = parse_all_receipts(use_db=True)
        if result:
            stats['trips_parsed'] = result.get('inserted', 0)
            stats['duplicates_skipped'] = result.get('duplicates', 0)

        # Step 3: Auto-categorize
        print("\n--- PASO 3: Auto-categorizacion ---")
        from services.categorizer import categorize_all_trips
        cat_stats = categorize_all_trips()
        stats['trips_categorized'] = cat_stats['categorized']
        print(f"[OK] Categorizados: {cat_stats['categorized']} viajes")
        print(f"     - Laburo: {cat_stats['work']}")
        print(f"     - Personal: {cat_stats['personal']}")
        if cat_stats['needs_review'] > 0:
            print(f"[!] Necesitan revision manual: {cat_stats['needs_review']}")

        # Step 4: Generate summary
        print("\n--- PASO 4: Generacion de reporte ---")
        from main import generate_summary
        generate_summary(use_db=True)

        # Step 5: Generate PDFs into a dated folder so each run's PDFs stay
        # grouped (reintegros/YYYY-MM-DD_Pipeline[_<rango>]) instead of piling
        # up together. The folder also encodes the selected email date range.
        print("\n--- PASO 5: Generacion de PDFs ---")
        from generar_reintegros import generate_reintegros
        pdf_output_dir = _pipeline_output_dir(run_date, after_date)
        # Only PDFs within the selected range land in the dated folder. Without
        # this, generate_reintegros would emit a PDF for every historical Laburo
        # trip in the DB, not just the ones from this run's range. The upper bound
        # is the run date (range = after_date .. today), mirroring the folder name.
        date_to = run_date if after_date else None
        pdf_result = generate_reintegros(
            use_db=True, task_id=task_id, output_dir=pdf_output_dir,
            date_from=after_date, date_to=date_to, force=force_pdfs,
        )
        stats['pdfs_generated'] = pdf_result.get('pdfs_generated', 0)
        stats['pdfs_skipped'] = pdf_result.get('pdfs_skipped', 0)
        stats['suspect_pdfs'] = pdf_result.get('suspect_pdfs', [])
        stats['pdfs_failed'] = pdf_result.get('pdfs_failed', 0)
        stats['pdf_output_dir'] = pdf_result.get('output_dir')
        stats['pending_pdfs'] = count_laburo_without_pdf()

        # Final summary
        print("\n" + "="*70)
        print("PIPELINE COMPLETADO")
        print("="*70)
        print(f"  Emails descargados: {stats['emails_downloaded']}")
        print(f"  Viajes parseados: {stats['trips_parsed']}")
        print(f"  Duplicados ignorados: {stats['duplicates_skipped']}")
        print(f"  Viajes categorizados: {stats['trips_categorized']}")
        print(f"  PDFs generados: {stats['pdfs_generated']}")
        if stats.get('pdfs_skipped', 0) > 0:
            print(f"  PDFs ya existentes (omitidos): {stats['pdfs_skipped']}")
        if stats.get('pdf_output_dir'):
            print(f"  Carpeta de PDFs: {stats['pdf_output_dir']}")
        if stats['pdfs_failed']:
            print(f"  [!] PDFs que no se pudieron generar: {stats['pdfs_failed']}")
        if stats['pending_pdfs']:
            print(f"  [!] Viajes de Laburo sin PDF: {stats['pending_pdfs']}")
        print("="*70)

        finish_pipeline_run(run_id, stats)

        from services.database import log_activity
        folder = stats['pdf_output_dir']
        message = (f'Pipeline completado: {stats["trips_parsed"]} viajes, '
                   f'{stats["pdfs_generated"]} PDFs' + (f' en {folder}' if folder else ''))
        if stats['gmail_warning']:
            message += f'. Gmail: {stats["gmail_warning"]}'
        log_activity('pipeline', message,
                     status='warning' if stats['gmail_warning'] else 'success')

    except Exception as e:
        print(f"\n[X] Error en pipeline: {e}")
        finish_pipeline_run(run_id, stats, error=str(e))

        from services.database import log_activity
        log_activity('pipeline', f'Error en pipeline: {e}', status='error')

        raise

    return stats
