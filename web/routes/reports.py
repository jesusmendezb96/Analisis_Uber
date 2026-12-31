"""Reports route - generate summary and PDFs."""
from flask import Blueprint, render_template, send_file
from datetime import datetime
from pathlib import Path
from services.database import get_summary_stats, log_activity
from services import task_runner
from web.run_history import run_history_context

_logged_tasks = set()  # Avoid duplicate logs from htmx polling

bp = Blueprint('reports', __name__, url_prefix='/reports')


@bp.route('/')
def index():
    """Reports page with generation options."""
    stats = get_summary_stats()

    # Check for existing files
    summary_path = Path('output/summary.md')
    reintegro_dir = Path('reintegros')

    # rglob so PDFs inside dated pipeline subfolders (YYYY-MM-DD_Pipeline) are counted too.
    pdf_files = sorted(reintegro_dir.rglob('*.pdf')) if reintegro_dir.exists() else []

    return render_template('reports.html',
        stats=stats,
        summary_exists=summary_path.exists(),
        pdf_count=len(pdf_files),
        pdf_files=[str(f.relative_to(reintegro_dir)) for f in pdf_files],
        **run_history_context(limit=10),
    )


@bp.route('/generate-summary', methods=['POST'])
def generate_summary():
    """Generate summary report."""
    from main import generate_summary as gen_summary
    gen_summary(use_db=True)
    log_activity('generate_summary', 'Reporte summary.md generado')

    return render_template('_alert.html',
        message='Reporte generado: output/summary.md',
        type='success'
    )


@bp.route('/generate-pdfs', methods=['POST'])
def generate_pdfs():
    """Start PDF generation (runs in background)."""
    from flask import request
    from generar_reintegros import generate_reintegros

    force = request.form.get('force_pdfs') == '1'

    tid = task_runner.submit(
        generate_reintegros,
        use_db=True,
        force=force,
        output_dir=Path('reintegros') / f"{datetime.now():%Y-%m-%d}_PDFs",
        description="Generando PDFs de reintegro"
    )

    return render_template('_task_status.html', task_id=tid, description="Generando PDFs...")


@bp.route('/task-status/<task_id>')
def task_status(task_id):
    """Poll task status (htmx polling endpoint)."""
    status = task_runner.get_status(task_id)
    if not status:
        return '<div class="alert alert-warning">Tarea no encontrada</div>'

    if status['status'] == 'completed':
        result = status.get('result', {})
        if isinstance(result, dict):
            parts = []
            if result.get('emails_downloaded'):
                parts.append(f"{result['emails_downloaded']} emails descargados")
            if result.get('trips_parsed'):
                parts.append(f"{result['trips_parsed']} viajes parseados")
            if result.get('trips_categorized'):
                parts.append(f"{result['trips_categorized']} categorizados")
            if 'pdfs_generated' in result:
                parts.append(f"{result['pdfs_generated']} PDFs nuevos")
            if result.get('pdfs_skipped'):
                parts.append(f"{result['pdfs_skipped']} ya tenian PDF")
            if result.get('pdfs_failed'):
                parts.append(f"[!] {result['pdfs_failed']} PDFs no se pudieron generar")
            if result.get('gmail_warning'):
                parts.append(f"[!] Descarga de Gmail incompleta: {result['gmail_warning']}")
            suspect_pdfs = result.get('suspect_pdfs') or []
            if suspect_pdfs:
                parts.append(f"[!] {len(suspect_pdfs)} PDFs sospechosamente chicos: {', '.join(suspect_pdfs[:3])}{'...' if len(suspect_pdfs) > 3 else ''}")
            has_warnings = bool(suspect_pdfs or result.get('pdfs_failed') or result.get('gmail_warning'))
            message = 'Completado: ' + ', '.join(parts) if parts else 'Completado'
        else:
            message = 'Completado'
            suspect_pdfs = []
            has_warnings = False

        # Log once per task (htmx polls repeatedly)
        if task_id not in _logged_tasks:
            _logged_tasks.add(task_id)
            desc = status.get('description', '')
            if 'PDF' in desc:
                pdfs = result.get('pdfs_generated', 0) if isinstance(result, dict) else 0
                skipped = result.get('pdfs_skipped', 0) if isinstance(result, dict) else 0
                if suspect_pdfs:
                    log_activity('generate_pdfs',
                                 f'{pdfs} PDFs generados, {skipped} omitidos, {len(suspect_pdfs)} sospechosos en blanco',
                                 status='warning')
                else:
                    log_activity('generate_pdfs', f'{pdfs} PDFs generados, {skipped} omitidos',
                                 status='warning' if has_warnings else 'success')
            else:
                log_activity('pipeline', message, status='warning' if has_warnings else 'success')

        return render_template('_alert.html',
            message=message,
            type='warning' if has_warnings else 'success'
        )
    elif status['status'] == 'error':
        if task_id not in _logged_tasks:
            _logged_tasks.add(task_id)
            desc = status.get('description', '')
            action = 'generate_pdfs' if 'PDF' in desc else 'pipeline'
            log_activity(action, f'Error: {status["error"]}', status='error')

        return render_template('_alert.html',
            message=f'Error: {status["error"]}',
            type='danger'
        )
    else:
        progress = status.get('progress', 0)
        msg = status.get('progress_message', '')
        return render_template('_task_status.html',
            task_id=task_id,
            description=f"Generando PDFs... {progress}% {msg}"
        )


@bp.route('/run-pipeline', methods=['POST'])
def run_pipeline():
    """Run the full pipeline in background."""
    from services.pipeline import run_full_pipeline
    from flask import request

    include_gmail = request.form.get('include_gmail') == '1'
    after_date = request.form.get('after_date') or None
    force_pdfs = request.form.get('force_pdfs') == '1'

    if include_gmail:
        # Same pre-flight as /gmail/download: an expired token must be fixed first,
        # otherwise the run would cover a range nobody downloaded.
        from services.gmail_service import validate_credentials
        valid, error = validate_credentials()
        if not valid:
            return render_template('_alert.html', message=error, type='danger')

    tid = task_runner.submit(
        run_full_pipeline,
        download_gmail=include_gmail,
        after_date=after_date,
        force_pdfs=force_pdfs,
        description="Pipeline completo"
    )

    return render_template('_task_status.html', task_id=tid, description="Ejecutando pipeline...")
