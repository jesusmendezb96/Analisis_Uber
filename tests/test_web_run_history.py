"""Dashboard and Reports show run ranges and prefill the next one. Temp DB."""
from pathlib import Path
from unittest import mock

import pytest

import services.database as db
from services import gmail_service, task_runner


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'DB_PATH', tmp_path / 'data' / 'test.db')
    monkeypatch.chdir(tmp_path)
    from web import create_app
    return create_app().test_client()


def _run(**stats):
    run_id = db.start_pipeline_run('2026-09-22', '2026-11-15')
    db.finish_pipeline_run(run_id, {'gmail_ok': True, 'pdfs_generated': 10, **stats})


@pytest.mark.parametrize('url', ['/', '/reports/'])
def test_pages_work_without_runs(client, url):
    assert client.get(url).status_code == 200


@pytest.mark.parametrize('url', ['/', '/reports/'])
def test_pages_show_range_suggestion_and_pending(client, url):
    _run()
    db.upsert_trip_with_category({'filename': 'a.eml', 'service': 'Uber', 'date': '2026-09-01',
                                  'amount': 1, 'category': 'Laburo'})
    html = client.get(url).get_data(as_text=True)
    assert '22/09/2026 a 15/11/2026' in html
    assert 'name="after_date" class="form-control form-control-sm" value="2026-11-15"' in html
    assert '1 viaje de Laburo sin PDF' in html
    assert 'name="force_pdfs"' in html


def test_unknown_range_is_labelled(client):
    with db.get_connection() as conn:
        conn.execute("INSERT INTO pipeline_runs (started_at, status) VALUES ('2026-03-01 10:00:00', 'completed')")
    assert 'sin dato' in client.get('/reports/').get_data(as_text=True)


def test_pipeline_route_rejects_expired_token(client):
    with mock.patch.object(gmail_service, 'is_configured', return_value=True), \
         mock.patch.object(gmail_service, 'validate_credentials', return_value=(False, 'token vencido')), \
         mock.patch.object(task_runner, 'submit') as submit:
        html = client.post('/reports/run-pipeline', data={'include_gmail': '1'}).get_data(as_text=True)
    submit.assert_not_called()
    assert 'token vencido' in html


def test_pipeline_route_passes_force(client):
    with mock.patch.object(task_runner, 'submit', return_value='x') as submit:
        client.post('/reports/run-pipeline', data={'after_date': '2026-11-15', 'force_pdfs': '1'})
    assert submit.call_args.kwargs['force_pdfs'] is True
    assert submit.call_args.kwargs['after_date'] == '2026-11-15'


def test_generate_pdfs_uses_a_dated_folder(client):
    with mock.patch.object(task_runner, 'submit', return_value='x') as submit:
        client.post('/reports/generate-pdfs')
    folder = submit.call_args.kwargs['output_dir']
    assert folder.parent == Path('reintegros')
    assert folder.name.endswith('_PDFs')


def test_status_reports_nothing_new_failures_and_gmail_warning(client):
    status = {'status': 'completed', 'description': 'Pipeline completo',
              'result': {'pdfs_generated': 0, 'pdfs_skipped': 7, 'pdfs_failed': 2,
                         'gmail_warning': 'token vencido'}}
    with mock.patch.object(task_runner, 'get_status', return_value=status):
        html = client.get('/reports/task-status/t1').get_data(as_text=True)
    for text in ('0 PDFs nuevos', '7 ya tenian PDF', '2 PDFs no se pudieron generar',
                 'token vencido', 'alert-warning'):
        assert text in html
