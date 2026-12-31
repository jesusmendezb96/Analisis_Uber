#!/usr/bin/env python3
"""
SQLite database service for Uber/Didi Expense Tracker.
Replaces CSV as the source of truth with proper deduplication and querying.
"""
import sqlite3
from pathlib import Path
from datetime import datetime
from contextlib import contextmanager

DB_PATH = Path(__file__).parent.parent / 'data' / 'expense_tracker.db'


def get_db_path():
    """Return the database file path, ensuring parent directory exists."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    return str(DB_PATH)


@contextmanager
def get_connection():
    """Context manager for database connections."""
    conn = sqlite3.connect(get_db_path())
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# Columns added after the first release. CREATE TABLE IF NOT EXISTS does not
# touch existing tables, so init_db() adds whichever are missing.
_ADDED_COLUMNS = {
    'trips': {
        'pdf_path': 'TEXT',
        'pdf_generated_at': 'TEXT',
    },
    'pipeline_runs': {
        'date_from': 'TEXT',
        'date_to': 'TEXT',
        'gmail_ok': 'INTEGER',
        'pdf_folder': 'TEXT',
    },
}

# PRAGMA user_version once trips.pdf_path can be trusted (see is_pdf_history_ready).
PDF_HISTORY_VERSION = 1


def _add_missing_columns(conn):
    for table, columns in _ADDED_COLUMNS.items():
        existing = {row['name'] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, sql_type in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")


def is_pdf_history_ready():
    """
    False when the DB has trips from before PDFs were tracked per trip and
    migrate_pdf_history.py has not run: every trip would look like it has no PDF.
    """
    with get_connection() as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0] >= PDF_HISTORY_VERSION


def init_db():
    """Initialize database schema. Safe to call multiple times."""
    with get_connection() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS trips (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                service TEXT NOT NULL,
                date TEXT NOT NULL,
                origin TEXT,
                destination TEXT,
                amount REAL NOT NULL,
                currency TEXT DEFAULT 'ARS',
                category TEXT DEFAULT '',
                auto_categorized INTEGER DEFAULT 0,
                needs_review INTEGER DEFAULT 0,
                created_at TEXT DEFAULT (datetime('now')),
                updated_at TEXT DEFAULT (datetime('now')),
                UNIQUE(date, service, amount, origin, destination)
            );

            CREATE TABLE IF NOT EXISTS downloaded_emails (
                message_id TEXT PRIMARY KEY,
                subject TEXT,
                sender TEXT,
                filename TEXT,
                downloaded_at TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS pipeline_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                started_at TEXT DEFAULT (datetime('now')),
                finished_at TEXT,
                status TEXT DEFAULT 'running',
                emails_downloaded INTEGER DEFAULT 0,
                trips_parsed INTEGER DEFAULT 0,
                duplicates_skipped INTEGER DEFAULT 0,
                trips_categorized INTEGER DEFAULT 0,
                pdfs_generated INTEGER DEFAULT 0,
                error_message TEXT
            );

            CREATE TABLE IF NOT EXISTS activity_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT DEFAULT (datetime('now', 'localtime')),
                action_type TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT DEFAULT 'success',
                details TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_trips_date ON trips(date);
            CREATE INDEX IF NOT EXISTS idx_trips_category ON trips(category);
            CREATE INDEX IF NOT EXISTS idx_trips_service ON trips(service);
            CREATE INDEX IF NOT EXISTS idx_activity_log_timestamp ON activity_log(timestamp DESC);
        """)
        _add_missing_columns(conn)
        has_trips = conn.execute("SELECT 1 FROM trips LIMIT 1").fetchone()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if not has_trips and version < PDF_HISTORY_VERSION:
            conn.execute(f"PRAGMA user_version = {PDF_HISTORY_VERSION}")


def upsert_trip(trip_data):
    """
    Insert a trip, ignoring duplicates (same date+service+amount+origin+destination).

    Args:
        trip_data: dict with keys: filename, service, date, origin, destination, amount, currency

    Returns:
        True if inserted, False if duplicate
    """
    with get_connection() as conn:
        try:
            conn.execute("""
                INSERT OR IGNORE INTO trips
                    (filename, service, date, origin, destination, amount, currency)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                trip_data['filename'],
                trip_data['service'],
                trip_data['date'],
                trip_data.get('origin', ''),
                trip_data.get('destination', ''),
                trip_data['amount'],
                trip_data.get('currency', 'ARS'),
            ))
            return conn.total_changes > 0
        except sqlite3.IntegrityError:
            return False


def upsert_trip_with_category(trip_data):
    """
    Insert a trip with an existing category (for migration).
    Ignores duplicates.

    Args:
        trip_data: dict with keys including 'category'
    """
    with get_connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO trips
                (filename, service, date, origin, destination, amount, currency, category)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trip_data['filename'],
            trip_data['service'],
            trip_data['date'],
            trip_data.get('origin', ''),
            trip_data.get('destination', ''),
            trip_data['amount'],
            trip_data.get('currency', 'ARS'),
            trip_data.get('category', ''),
        ))


def get_all_trips(category_filter=None, month_filter=None, needs_review=None,
                  date_from=None, date_to=None):
    """
    Get all trips, optionally filtered.

    Args:
        category_filter: 'Laburo', 'Personal', or '' for uncategorized
        month_filter: 'YYYY-MM' string
        needs_review: True to show only trips needing review
        date_from: 'YYYY-MM-DD' inclusive lower bound on trip date
        date_to: 'YYYY-MM-DD' inclusive upper bound on trip date

    Returns:
        List of dict-like Row objects

    Note: dates are stored as 'YYYY-MM-DD', so lexicographic >= / <=
    comparison is equivalent to chronological comparison.
    """
    with get_connection() as conn:
        query = "SELECT * FROM trips WHERE 1=1"
        params = []

        if category_filter is not None:
            query += " AND category = ?"
            params.append(category_filter)

        if month_filter:
            # Match trips where date contains this year-month
            # Dates stored as YYYY-MM-DD
            query += " AND substr(date, 1, 7) = ?"
            params.append(month_filter)

        if needs_review:
            query += " AND needs_review = 1"

        if date_from:
            query += " AND date >= ?"
            params.append(date_from)

        if date_to:
            query += " AND date <= ?"
            params.append(date_to)

        query += " ORDER BY date ASC"

        rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]


def get_trip_by_id(trip_id):
    """Get a single trip by ID."""
    with get_connection() as conn:
        row = conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()
        return dict(row) if row else None


def update_trip_category(trip_id, category):
    """Update the category of a trip. Marks as manually set (auto_categorized=0)
    so the auto-categorizer will not override it on subsequent pipeline runs."""
    with get_connection() as conn:
        conn.execute("""
            UPDATE trips SET category = ?, needs_review = 0, auto_categorized = 0,
                updated_at = datetime('now')
            WHERE id = ?
        """, (category, trip_id))


def bulk_update_categories(updates):
    """
    Bulk update categories.

    Args:
        updates: list of (trip_id, category) tuples
    """
    with get_connection() as conn:
        conn.executemany("""
            UPDATE trips SET category = ?, auto_categorized = 1, needs_review = 0, updated_at = datetime('now')
            WHERE id = ?
        """, [(cat, tid) for tid, cat in updates])


def record_trip_pdf(trip_id, pdf_path):
    """Remember the PDF issued for a trip, as a POSIX path ('reintegros/<folder>/<file>')."""
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with get_connection() as conn:
        conn.execute("UPDATE trips SET pdf_path = ?, pdf_generated_at = ? WHERE id = ?",
                     (Path(pdf_path).as_posix(), now, trip_id))


def get_trips_with_pdf_in(folder):
    """Trips whose recorded PDF sits directly in folder (subfolders excluded)."""
    folder = Path(folder)
    with get_connection() as conn:
        rows = conn.execute("SELECT * FROM trips WHERE pdf_path IS NOT NULL").fetchall()
    return [dict(row) for row in rows if Path(row['pdf_path']).parent == folder]


def count_laburo_without_pdf():
    """Laburo trips that still have no validated PDF, whatever their date."""
    with get_connection() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM trips WHERE category = 'Laburo' AND pdf_path IS NULL"
        ).fetchone()[0]


def get_summary_stats():
    """
    Get summary statistics for the dashboard.

    Returns:
        dict with total_trips, by_category, by_month, by_service, uncategorized_count
    """
    with get_connection() as conn:
        # Total trips
        total = conn.execute("SELECT COUNT(*) as cnt FROM trips").fetchone()['cnt']

        # By category
        by_category = {}
        rows = conn.execute("""
            SELECT category, COUNT(*) as cnt, SUM(amount) as total
            FROM trips WHERE category != '' GROUP BY category
        """).fetchall()
        for row in rows:
            by_category[row['category']] = {
                'count': row['cnt'],
                'total': row['total'] or 0
            }

        # By month
        by_month = {}
        rows = conn.execute("""
            SELECT substr(date, 1, 7) as month, category,
                   COUNT(*) as cnt, SUM(amount) as total
            FROM trips WHERE category != ''
            GROUP BY month, category ORDER BY month
        """).fetchall()
        for row in rows:
            month = row['month']
            if month not in by_month:
                by_month[month] = {}
            by_month[month][row['category']] = {
                'count': row['cnt'],
                'total': row['total'] or 0
            }

        # By service
        by_service = {}
        rows = conn.execute("""
            SELECT service, COUNT(*) as cnt, SUM(amount) as total
            FROM trips GROUP BY service
        """).fetchall()
        for row in rows:
            by_service[row['service']] = {
                'count': row['cnt'],
                'total': row['total'] or 0
            }

        # Uncategorized count
        uncategorized = conn.execute(
            "SELECT COUNT(*) as cnt FROM trips WHERE category = '' OR category IS NULL"
        ).fetchone()['cnt']

        # Needs review count
        needs_review = conn.execute(
            "SELECT COUNT(*) as cnt FROM trips WHERE needs_review = 1"
        ).fetchone()['cnt']

        return {
            'total_trips': total,
            'by_category': by_category,
            'by_month': by_month,
            'by_service': by_service,
            'uncategorized_count': uncategorized,
            'needs_review_count': needs_review,
        }


def get_available_months():
    """Get list of months that have trips, for filter dropdowns."""
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT DISTINCT substr(date, 1, 7) as month
            FROM trips ORDER BY month DESC
        """).fetchall()
        return [row['month'] for row in rows]


def export_to_csv(output_path, category_filter=None):
    """
    Export trips to CSV (backward compatible with original format).

    Args:
        output_path: Path for output CSV file
        category_filter: Optional category to filter by
    """
    import csv

    trips = get_all_trips(category_filter=category_filter)

    with open(output_path, 'w', newline='', encoding='utf-8-sig') as f:
        writer = csv.writer(f)
        writer.writerow(['filename', 'service', 'date', 'origin', 'destination',
                         'amount', 'currency', 'Category'])
        for trip in trips:
            writer.writerow([
                trip['filename'], trip['service'], trip['date'],
                trip['origin'], trip['destination'], trip['amount'],
                trip['currency'], trip['category']
            ])


def record_downloaded_email(message_id, subject, sender, filename):
    """Record a downloaded email to avoid re-downloading."""
    with get_connection() as conn:
        conn.execute("""
            INSERT OR IGNORE INTO downloaded_emails (message_id, subject, sender, filename)
            VALUES (?, ?, ?, ?)
        """, (message_id, subject, sender, filename))


def is_email_downloaded(message_id):
    """Check if an email has already been downloaded."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM downloaded_emails WHERE message_id = ?", (message_id,)
        ).fetchone()
        return row is not None


def get_downloaded_emails():
    """Get list of all downloaded emails."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM downloaded_emails ORDER BY downloaded_at DESC"
        ).fetchall()
        return [dict(row) for row in rows]


def start_pipeline_run(date_from=None, date_to=None):
    """
    Record start of a pipeline run. Returns run ID.

    date_from / date_to: inclusive 'YYYY-MM-DD' range the run covers.
    date_from=None means "since the beginning".
    """
    # Use Python local time (AR), not SQLite datetime('now') which is UTC.
    # Consistent with log_activity; see CLAUDE.md notes #13.
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with get_connection() as conn:
        cursor = conn.execute(
            "INSERT INTO pipeline_runs (started_at, status, date_from, date_to) "
            "VALUES (?, 'running', ?, ?)", (now, date_from, date_to)
        )
        return cursor.lastrowid


def finish_pipeline_run(run_id, stats, error=None):
    """Record completion of a pipeline run."""
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with get_connection() as conn:
        conn.execute("""
            UPDATE pipeline_runs SET
                finished_at = ?,
                status = ?,
                emails_downloaded = ?,
                trips_parsed = ?,
                duplicates_skipped = ?,
                trips_categorized = ?,
                pdfs_generated = ?,
                gmail_ok = ?,
                pdf_folder = ?,
                error_message = ?
            WHERE id = ?
        """, (
            now,
            'error' if error else 'completed',
            stats.get('emails_downloaded', 0),
            stats.get('trips_parsed', 0),
            stats.get('duplicates_skipped', 0),
            stats.get('trips_categorized', 0),
            stats.get('pdfs_generated', 0),
            int(bool(stats.get('gmail_ok'))),
            stats.get('pdf_output_dir'),
            error,
            run_id,
        ))


def get_pipeline_runs(limit=10):
    """Get recent pipeline runs."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM pipeline_runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]


def get_suggested_after_date():
    """
    Start date for the next run: the end of the last range fully downloaded from
    Gmail, or None. Runs without a clean Gmail download do not count: advancing
    past them would leave a period that nobody downloaded.
    """
    with get_connection() as conn:
        return conn.execute(
            "SELECT MAX(date_to) FROM pipeline_runs WHERE status = 'completed' AND gmail_ok = 1"
        ).fetchone()[0]


def get_last_pipeline_run(only_completed=False):
    """
    Get the most recent pipeline run, or None if there are none.

    Use to answer "when did the pipeline last run and how many PDFs were
    generated". Returns the full row (started_at, finished_at, status,
    pdfs_generated, ...). Timestamps are in AR local time.

    Args:
        only_completed: If True, ignore failed/running runs and return the
            most recent successfully completed run.
    """
    query = "SELECT * FROM pipeline_runs"
    if only_completed:
        query += " WHERE status = 'completed'"
    query += " ORDER BY started_at DESC, id DESC LIMIT 1"
    with get_connection() as conn:
        row = conn.execute(query).fetchone()
        return dict(row) if row else None


def log_activity(action_type, description, status='success', details=None):
    """
    Log an activity to the activity_log table.

    Args:
        action_type: e.g. 'pipeline', 'gmail_download', 'generate_pdfs', etc.
        description: Human-readable description of what happened
        status: 'success', 'error', or 'warning'
        details: Optional string with extra info
    """
    now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO activity_log (timestamp, action_type, description, status, details) VALUES (?, ?, ?, ?, ?)",
            (now, action_type, description, status, details)
        )


def get_activity_log(limit=15):
    """Get recent activity log entries."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM activity_log ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]
