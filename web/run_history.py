"""Pipeline history shared by the Dashboard and Reports pages."""
from datetime import date

from services.database import (
    count_laburo_without_pdf, get_last_pipeline_run, get_pipeline_runs, get_suggested_after_date
)


def format_date(value):
    """'2026-11-15 21:53:35' -> '15/11/2026 21:53'; '2026-11-15' -> '15/11/2026'."""
    if not value:
        return '-'
    day, _, time = str(value).partition(' ')
    formatted = '/'.join(reversed(day.split('-')))
    return f"{formatted} {time[:5]}" if time else formatted


def format_run_range(run):
    """Range covered by a run. Runs from before ranges were stored have no date_to."""
    if not run['date_to']:
        return 'sin dato'
    if not run['date_from']:
        return f"todo hasta {format_date(run['date_to'])}"
    return f"{format_date(run['date_from'])} a {format_date(run['date_to'])}"


def run_history_context(limit):
    """Template variables for _last_run.html, _runs_table.html and the pipeline form."""
    return {
        'last_run': get_last_pipeline_run(),
        'recent_runs': get_pipeline_runs(limit=limit),
        'suggested_after_date': get_suggested_after_date() or f"{date.today().year}-01-01",
        'pending_pdfs': count_laburo_without_pdf(),
    }
