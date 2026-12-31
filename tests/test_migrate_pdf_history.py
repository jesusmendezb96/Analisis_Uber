"""Backfill of ranges and issued PDFs, on temporary files only."""
import os
from pathlib import Path

import pytest

import migrate_pdf_history as mig
import services.database as db

FOLDER = '2026-11-15_Pipeline_2026-09-22_a_2026-11-15'


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'data' / 'expense_tracker.db')
    db.init_db()
    monkeypatch.setattr(mig, '_is_suspect_pdf', lambda path: (path.stat().st_size == 0, 'vacio'))
    with db.get_connection() as conn:
        conn.execute("""INSERT INTO pipeline_runs (id, started_at, finished_at, status, emails_downloaded)
            VALUES (1, '2026-03-01 10:00:00', '2026-03-01 10:01:00', 'completed', 3),
                   (2, '2026-11-15 21:41:18', '2026-11-15 21:41:41', 'completed', 27),
                   (3, '2026-11-15 21:53:31', '2026-11-15 21:53:35', 'completed', 0)""")
        for stamp in ('2026-11-15 21:41:42', '2026-11-15 21:53:35'):
            conn.execute("INSERT INTO activity_log (timestamp, action_type, description) VALUES (?, 'pipeline', ?)",
                         (stamp, f'Pipeline completado: 1 viajes, 1 PDFs en reintegros\\{FOLDER}'))
        conn.execute('PRAGMA user_version = 0')
    return tmp_path


def _trip(name, date, amount):
    db.upsert_trip_with_category({'filename': name, 'service': 'Uber', 'date': date, 'origin': name,
                                  'amount': amount, 'category': 'Laburo'})


def _pdf(root, relative, mtime, content=b'x'):
    path = root / 'reintegros' / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))


def _paths():
    return {t['filename']: t['pdf_path'] for t in db.get_all_trips()}


def test_dry_run_writes_nothing(root):
    _trip('a.eml', '2026-10-01', 100)
    _pdf(root, '01_20261001_Uber_ARS_100.pdf', 1)
    before = (root / 'data' / 'expense_tracker.db').read_bytes()
    assert mig.main(['--root', str(root)]) == 0
    assert (root / 'data' / 'expense_tracker.db').read_bytes() == before
    assert not list((root / 'data').glob('*backup*'))


def test_apply_restores_ranges_and_latest_pdf(root):
    _trip('a.eml', '2026-10-01', 100)
    _pdf(root, '01_20261001_Uber_ARS_100.pdf', 1)
    _pdf(root, f'{FOLDER}/01_20261001_Uber_ARS_100.pdf', 2)
    assert mig.main(['--root', str(root), '--apply']) == 0
    runs = {r['id']: r for r in db.get_pipeline_runs()}
    assert runs[1]['date_to'] is None
    assert (runs[2]['date_from'], runs[2]['date_to'], runs[2]['gmail_ok']) == ('2026-09-22', '2026-11-15', 1)
    assert (runs[3]['date_to'], runs[3]['gmail_ok']) == ('2026-11-15', 0)
    assert _paths() == {'a.eml': f'reintegros/{FOLDER}/01_20261001_Uber_ARS_100.pdf'}
    assert db.get_suggested_after_date() == '2026-11-15'
    assert db.is_pdf_history_ready()
    assert len(list((root / 'data').glob('*backup*'))) == 1


def test_ambiguous_and_suspect_pdfs_are_not_recorded(root, capsys):
    _trip('a.eml', '2026-10-01', 100)
    _trip('b.eml', '2026-10-01', 100)
    _trip('c.eml', '2026-10-02', 50)
    _pdf(root, '01_20261001_Uber_ARS_100.pdf', 1)
    _pdf(root, '02_20261002_Uber_ARS_50.pdf', 1, content=b'')
    mig.main(['--root', str(root), '--apply'])
    assert set(_paths().values()) == {None}
    assert '01_20261001_Uber_ARS_100.pdf' in capsys.readouterr().out


def test_second_apply_keeps_newer_records(root):
    _trip('a.eml', '2026-10-01', 100)
    _pdf(root, '01_20261001_Uber_ARS_100.pdf', 1)
    mig.main(['--root', str(root), '--apply'])
    db.record_trip_pdf(db.get_all_trips()[0]['id'], 'reintegros/nueva/01.pdf')
    mig.main(['--root', str(root), '--apply'])
    assert _paths() == {'a.eml': 'reintegros/nueva/01.pdf'}


def test_missing_database_fails(tmp_path):
    assert mig.main(['--root', str(tmp_path), '--apply']) == 1
    assert not (tmp_path / 'data').exists()
