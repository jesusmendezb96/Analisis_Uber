"""Run date ranges, Gmail status and suggested start date. Isolated temp DB."""
import sqlite3
from unittest import mock

import pytest

import services.database as db
from services import gmail_service, pipeline


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'data' / 'test.db')
    monkeypatch.chdir(tmp_path)
    db.init_db()
    return tmp_path


def _finished_run(date_from, date_to, gmail_ok, error=None):
    run_id = db.start_pipeline_run(date_from, date_to)
    db.finish_pipeline_run(run_id, {'gmail_ok': gmail_ok}, error=error)
    return run_id


def test_init_db_adds_columns_to_old_schema_without_losing_rows(tmp_path, monkeypatch):
    path = tmp_path / 'old.db'
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE trips (id INTEGER PRIMARY KEY, filename TEXT, service TEXT, date TEXT,
            origin TEXT, destination TEXT, amount REAL, currency TEXT, category TEXT,
            auto_categorized INTEGER, needs_review INTEGER, created_at TEXT, updated_at TEXT);
        CREATE TABLE pipeline_runs (id INTEGER PRIMARY KEY, started_at TEXT, finished_at TEXT,
            status TEXT, emails_downloaded INTEGER, trips_parsed INTEGER, duplicates_skipped INTEGER,
            trips_categorized INTEGER, pdfs_generated INTEGER, error_message TEXT);
        INSERT INTO trips (id, filename, service, date, amount) VALUES (1, 'a.eml', 'Uber', '2026-01-01', 10);
    """)
    conn.close()
    monkeypatch.setattr(db, 'DB_PATH', path)
    db.init_db()
    db.init_db()
    trip = db.get_trip_by_id(1)
    assert trip['filename'] == 'a.eml'
    assert trip['pdf_path'] is None
    assert db.is_pdf_history_ready() is False  # existing trips need the migration


def test_new_database_does_not_need_migration(temp_db):
    assert db.is_pdf_history_ready() is True


def test_run_stores_its_range(temp_db):
    _finished_run('2026-09-22', '2026-11-15', True)
    run = db.get_last_pipeline_run()
    assert (run['date_from'], run['date_to'], run['gmail_ok']) == ('2026-09-22', '2026-11-15', 1)


def test_suggested_date_only_advances_with_successful_gmail(temp_db):
    assert db.get_suggested_after_date() is None
    _finished_run('2026-01-01', '2026-03-10', True)
    _finished_run('2026-03-10', '2026-04-10', False)
    _finished_run('2026-03-10', '2026-05-10', True, error='boom')
    db.start_pipeline_run('2026-03-10', '2026-06-10')
    assert db.get_suggested_after_date() == '2026-03-10'


def _run_pipeline(gmail=None, configured=True, **kwargs):
    with mock.patch.object(gmail_service, 'is_configured', return_value=configured), \
         mock.patch.object(gmail_service, 'validate_credentials', return_value=(True, None)), \
         mock.patch.object(gmail_service, 'download_new_receipts', **(gmail or {})), \
         mock.patch('main.parse_all_receipts', return_value=None), \
         mock.patch('main.generate_summary'), \
         mock.patch('services.categorizer.categorize_all_trips',
                    return_value={'categorized': 0, 'work': 0, 'personal': 0, 'needs_review': 0}):
        return pipeline.run_full_pipeline(after_date='2026-01-05', **kwargs)


def test_pipeline_marks_gmail_ok(temp_db):
    stats = _run_pipeline({'return_value': {'downloaded': 2, 'errors': 0}}, download_gmail=True)
    run = db.get_last_pipeline_run()
    assert run['gmail_ok'] == 1
    assert run['date_from'] == '2026-01-05'
    assert run['pdf_folder'] is None
    assert not stats.get('gmail_warning')


@pytest.mark.parametrize('gmail,configured', [
    ({'side_effect': RuntimeError('sin red')}, True),
    ({'return_value': {'downloaded': 1, 'errors': 1}}, True),
    ({'return_value': {'downloaded': 0, 'errors': 0}}, False),
])
def test_pipeline_gmail_failure_is_visible_and_does_not_advance(temp_db, gmail, configured):
    stats = _run_pipeline(gmail, configured, download_gmail=True)
    assert stats['gmail_warning']
    assert db.get_suggested_after_date() is None


def test_pipeline_without_gmail_does_not_advance(temp_db):
    stats = _run_pipeline(download_gmail=False)
    assert not stats.get('gmail_warning')
    assert db.get_suggested_after_date() is None


def test_expired_token_does_not_start_browser_login(temp_db):
    with mock.patch.object(gmail_service, 'is_configured', return_value=True), \
         mock.patch.object(gmail_service, 'validate_credentials', return_value=(False, 'token vencido')), \
         mock.patch.object(gmail_service, 'download_new_receipts') as download:
        ok, downloaded, warning = pipeline._download_from_gmail('2026-01-05')
    download.assert_not_called()
    assert (ok, downloaded) == (False, 0)
    assert 'token vencido' in warning


def test_gmail_query_starts_one_day_earlier():
    """Gmail reads after: as midnight PST, 4-5h later than midnight in Argentina."""
    service = mock.MagicMock()
    listing = service.users.return_value.messages.return_value.list
    listing.return_value.execute.return_value = {}
    with mock.patch.object(gmail_service, 'get_gmail_service', return_value=service), \
         mock.patch.object(gmail_service, '_load_gmail_config', return_value={}):
        gmail_service.search_receipts('2026-03-01')
    assert listing.call_args.kwargs['q'].endswith(' after:2026-02-28')
