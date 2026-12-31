"""A trip gets one PDF even when date ranges overlap. Temp DB, no browser."""
import csv
import shutil
from pathlib import Path

import pytest

import generar_reintegros as gr
import services.database as db

FOLDER_A = 'reintegros/2026-03-31_Pipeline_2026-03-01_a_2026-03-31'
FOLDER_B = 'reintegros/2026-04-30_Pipeline_2026-03-15_a_2026-04-30'


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'data' / 'test.db')
    monkeypatch.chdir(tmp_path)
    db.init_db()
    Path('receipts').mkdir()
    state = {'suspect': False, 'fail': False}

    def convert(pairs, task_id=None):
        ok, suspect = [], []
        for _html, path in pairs:
            if state['fail']:
                continue
            Path(path).write_bytes(b'%PDF fake')
            (suspect if state['suspect'] else ok).append(Path(path).absolute())
        return {'success_count': len(ok) + len(suspect), 'suspect_paths': suspect, 'ok_paths': ok}

    monkeypatch.setattr(gr, 'convert_htmls_to_pdfs', convert)
    monkeypatch.setattr(gr, '_extract_html_from_eml', lambda p: ('<html></html>', None))
    return state


def _trip(name, date, amount=100, category='Laburo', eml=True):
    db.upsert_trip_with_category({'filename': name, 'service': 'Uber', 'date': date, 'origin': name,
                                  'destination': 'x', 'amount': amount, 'category': category})
    if eml:
        (Path('receipts') / name).write_text('x')
    return next(t['id'] for t in db.get_all_trips() if t['filename'] == name)


def _run(folder, date_from=None, date_to=None, force=False):
    return gr.generate_reintegros(use_db=True, output_dir=folder, date_from=date_from,
                                  date_to=date_to, force=force)


def _pdfs(folder):
    return sorted(p.name for p in Path(folder).glob('*.pdf'))


def _csv_files(folder):
    with open(Path(folder) / 'reintegro_data.csv', encoding='utf-8-sig') as f:
        return [r['Archivo_PDF'] for r in csv.DictReader(f, delimiter=';')]


def test_overlapping_ranges_generate_only_new_trips(env):
    _trip('a.eml', '2026-03-20', 100)
    _run(FOLDER_A, '2026-03-01', '2026-03-31')
    _trip('b.eml', '2026-04-10', 200)
    result = _run(FOLDER_B, '2026-03-15', '2026-04-30')
    assert (result['pdfs_generated'], result['pdfs_skipped']) == (1, 1)
    assert _pdfs(FOLDER_B) == ['01_20260410_Uber_ARS_200.pdf']


def test_nothing_new_creates_no_folder(env):
    _trip('a.eml', '2026-03-20')
    _run(FOLDER_A)
    result = _run(FOLDER_B)
    assert result['output_dir'] is None
    assert (result['pdfs_generated'], result['pdfs_skipped']) == (0, 1)
    assert not Path(FOLDER_B).exists()


def test_deleted_folder_does_not_trigger_regeneration(env):
    _trip('a.eml', '2026-03-20')
    _run(FOLDER_A)
    shutil.rmtree(FOLDER_A)
    assert _run(FOLDER_A)['pdfs_generated'] == 0


def test_second_run_in_same_folder_continues_numbering_and_csv(env):
    _trip('b.eml', '2026-03-20', 200)
    _run(FOLDER_A)
    _trip('a.eml', '2026-03-05', 100)  # reclassified later, earlier date
    _run(FOLDER_A)
    names = ['01_20260320_Uber_ARS_200.pdf', '02_20260305_Uber_ARS_100.pdf']
    assert _pdfs(FOLDER_A) == names
    assert _csv_files(FOLDER_A) == names


@pytest.mark.parametrize('failure', ['suspect', 'fail'])
def test_bad_pdf_stays_pending_and_retry_reuses_its_name(env, failure):
    trip_id = _trip('a.eml', '2026-03-20')
    env[failure] = True
    first = _run(FOLDER_A)
    assert first['pdfs_failed'] == (1 if failure == 'fail' else 0)
    assert db.get_trip_by_id(trip_id)['pdf_path'] is None
    assert db.count_laburo_without_pdf() == 1
    env[failure] = False
    _run(FOLDER_A)
    assert _pdfs(FOLDER_A) == ['01_20260320_Uber_ARS_100.pdf']
    assert db.get_trip_by_id(trip_id)['pdf_path'] == f'{FOLDER_A}/01_20260320_Uber_ARS_100.pdf'


def test_force_overwrites_in_place(env):
    _trip('a.eml', '2026-03-20')
    _trip('b.eml', '2026-03-21')
    _run(FOLDER_A)
    before = _pdfs(FOLDER_A)
    assert _run(FOLDER_A, force=True)['pdfs_generated'] == 2
    assert _pdfs(FOLDER_A) == before


def test_identical_trips_get_separate_pdfs(env):
    _trip('a.eml', '2026-03-20')
    _run(FOLDER_A)
    _trip('b.eml', '2026-03-20')
    _run(FOLDER_A)
    assert len(_pdfs(FOLDER_A)) == 2


def test_missing_receipt_is_reported_and_stays_pending(env):
    _trip('a.eml', '2026-03-20', eml=False)
    result = _run(FOLDER_A)
    assert (result['pdfs_generated'], result['pdfs_failed']) == (0, 1)
    assert db.count_laburo_without_pdf() == 1


def test_refuses_to_run_when_history_was_not_migrated(env):
    _trip('a.eml', '2026-03-20')
    with db.get_connection() as conn:
        conn.execute('PRAGMA user_version = 0')
    Path(FOLDER_A).mkdir(parents=True)
    (Path(FOLDER_A) / '01_20260320_Uber_ARS_100.pdf').write_bytes(b'x')
    with pytest.raises(RuntimeError, match='migrate_pdf_history'):
        _run(FOLDER_B)


def test_instructions_point_to_the_folder_of_this_run(env):
    """A stale reintegros/reintegro_data.csv lists trips that were already claimed."""
    _trip('a.eml', '2026-03-20')
    _run(FOLDER_A)
    text = (Path(FOLDER_A) / 'INSTRUCCIONES.txt').read_text(encoding='utf-8')
    assert f'{FOLDER_A}/reintegro_data.csv' in text
    assert 'reintegros/reintegro_data.csv' not in text
