#!/usr/bin/env python3
"""
One-off migration: recover the date range of past pipeline runs and the PDF
already issued for each trip, so the new per-trip tracking does not regenerate
the whole history.

Usage (with the web server stopped):
    python migrate_pdf_history.py            # simulacion, no escribe nada
    python migrate_pdf_history.py --apply    # copia de seguridad + escritura
"""
import argparse
import re
import sqlite3
import sys
from contextlib import closing
from datetime import datetime
from pathlib import Path

from generar_reintegros import _is_suspect_pdf, _pdf_suffix
from services import database

_LOGGED_RANGE = re.compile(r'PDFs en (.*_Pipeline_(\d{4}-\d{2}-\d{2})_a_(\d{4}-\d{2}-\d{2}))$')
# The activity entry is written right after the run is marked as finished.
_MAX_LOG_DELAY_SECONDS = 5


def find_run_ranges(conn):
    """Match logged folder names to runs. Returns [(run_id, date_from, date_to, folder)]."""
    runs = [(r['id'], datetime.fromisoformat(r['finished_at'])) for r in conn.execute(
        "SELECT id, finished_at FROM pipeline_runs WHERE finished_at IS NOT NULL")]
    ranges = []
    for entry in conn.execute("SELECT timestamp, description FROM activity_log WHERE action_type = 'pipeline'"):
        match = _LOGGED_RANGE.search(entry['description'])
        if not match or not runs:
            continue
        logged_at = datetime.fromisoformat(entry['timestamp'])
        run_id, finished_at = min(runs, key=lambda run: abs(logged_at - run[1]))
        if abs((logged_at - finished_at).total_seconds()) <= _MAX_LOG_DELAY_SECONDS:
            ranges.append((run_id, match.group(2), match.group(3), match.group(1).replace('\\', '/')))
    return ranges


def find_issued_pdfs(conn, root):
    """
    Match PDFs on disk to trips by date, service, currency and amount.

    Returns:
        (matches, unmatched): matches is {trip_id: newest pdf Path};
        unmatched is [(pdf Path, reason)].
    """
    trips_by_suffix = {}
    for trip in conn.execute("SELECT id, date, service, currency, amount FROM trips"):
        trips_by_suffix.setdefault(_pdf_suffix(dict(trip)), []).append(trip['id'])

    matches, unmatched = {}, []
    # Oldest first, so the newest copy of a repeated PDF wins
    for pdf in sorted((root / 'reintegros').rglob('*.pdf'), key=lambda p: p.stat().st_mtime):
        trip_ids = trips_by_suffix.get(pdf.name.split('_', 1)[-1], [])
        if len(trip_ids) != 1:
            unmatched.append((pdf, f'{len(trip_ids)} viajes posibles'))
            continue
        is_suspect, reason = _is_suspect_pdf(pdf)
        if is_suspect:
            unmatched.append((pdf, f'sospechoso: {reason}'))
            continue
        matches[trip_ids[0]] = pdf
    return matches, unmatched


def _backup(db_path):
    """Consistent copy, including changes still in the WAL file."""
    target = db_path.with_name(f"{db_path.stem}.backup-{datetime.now():%Y%m%d-%H%M%S-%f}.db")
    with closing(sqlite3.connect(db_path)) as source, closing(sqlite3.connect(target)) as copy:
        source.backup(copy)
    return target


def _apply(root, ranges, matches):
    database.init_db()
    with database.get_connection() as conn:
        for run_id, date_from, date_to, folder in ranges:
            conn.execute("""UPDATE pipeline_runs SET date_from = ?, date_to = ?, pdf_folder = ?,
                                gmail_ok = (emails_downloaded > 0)
                            WHERE id = ? AND date_to IS NULL""", (date_from, date_to, folder, run_id))
        for trip_id, pdf in matches.items():
            issued_at = datetime.fromtimestamp(pdf.stat().st_mtime).strftime('%Y-%m-%d %H:%M:%S')
            conn.execute("UPDATE trips SET pdf_path = ?, pdf_generated_at = ? WHERE id = ? AND pdf_path IS NULL",
                         (pdf.relative_to(root).as_posix(), issued_at, trip_id))
        conn.execute(f"PRAGMA user_version = {database.PDF_HISTORY_VERSION}")


def main(argv=None):
    parser = argparse.ArgumentParser(description='Recupera rangos y PDFs ya emitidos')
    parser.add_argument('--apply', action='store_true', help='Escribir cambios (por defecto solo simula)')
    parser.add_argument('--root', type=Path, default=Path(__file__).parent, help='Carpeta del proyecto')
    args = parser.parse_args(argv)

    root = args.root.resolve()
    db_path = root / 'data' / 'expense_tracker.db'
    if not db_path.exists():
        print(f"[FAIL] No existe la base de datos: {db_path}")
        return 1

    with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        ranges = find_run_ranges(conn)
        matches, unmatched = find_issued_pdfs(conn, root)
        laburo_ids = {r['id'] for r in conn.execute("SELECT id FROM trips WHERE category = 'Laburo'")}

    print(f"[OK] Corridas con rango recuperado: {len(ranges)}")
    for run_id, date_from, date_to, _folder in ranges:
        print(f"     #{run_id}: {date_from} a {date_to}")
    print(f"[OK] Viajes con PDF identificado: {len(matches)}")
    print(f"[--] Viajes de Laburo sin PDF: {len(laburo_ids - matches.keys())}")
    for pdf, reason in unmatched:
        print(f"[WARN] Sin registrar ({reason}): {pdf.relative_to(root).as_posix()}")

    if not args.apply:
        print("\nSimulacion: no se modifico nada. Para aplicar: python migrate_pdf_history.py --apply")
        return 0

    database.DB_PATH = db_path
    print(f"[OK] Copia de seguridad: {_backup(db_path)}")
    _apply(root, ranges, matches)
    print("[OK] Migracion aplicada")
    return 0


if __name__ == '__main__':
    sys.exit(main())
