"""
Regression test: pipeline PDFs must land in a dated subfolder.

Requirement: when the pipeline runs, generated PDFs go to
`reintegros/YYYY-MM-DD_Pipeline/` (date of execution) instead of piling up
flat in `reintegros/`. This guards `generate_reintegros(output_dir=...)`:
if someone drops the param or stops honoring it, the PDFs/CSV/HTMLs would
land in the flat folder again and this test fails.

Runs fully isolated: chdir into a temp dir (so receipts/, output/, reintegros/
all live in temp) and CSV mode (use_db=False) so the production SQLite DB is
never touched. Playwright and HTML extraction are mocked — no browser needed.

Usage:
    python -m tests.test_pipeline_output_dir

Exits 0 on success, non-zero otherwise.
"""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import generar_reintegros
import services.database as db
from services.database import get_all_trips, upsert_trip_with_category, init_db
from services.pipeline import _pipeline_output_dir


def _check_date_filter():
    """get_all_trips must honor the [date_from, date_to] range (inclusive)."""
    trips = [
        {'filename': 'a.eml', 'service': 'Uber', 'date': '2026-02-15', 'amount': 100, 'category': 'Laburo'},
        {'filename': 'b.eml', 'service': 'Uber', 'date': '2026-03-01', 'amount': 200, 'category': 'Laburo'},
        {'filename': 'c.eml', 'service': 'Uber', 'date': '2026-04-20', 'amount': 300, 'category': 'Laburo'},
        {'filename': 'd.eml', 'service': 'Uber', 'date': '2026-05-30', 'amount': 400, 'category': 'Laburo'},
        {'filename': 'e.eml', 'service': 'Uber', 'date': '2026-06-10', 'amount': 500, 'category': 'Laburo'},
    ]
    with tempfile.TemporaryDirectory() as tmp:
        with mock.patch.object(db, 'DB_PATH', Path(tmp) / 'test.db'):
            init_db()
            for t in trips:
                upsert_trip_with_category(t)

            got = get_all_trips(category_filter='Laburo',
                                date_from='2026-03-01', date_to='2026-05-30')
            got_dates = sorted(r['date'] for r in got)

    want = ['2026-03-01', '2026-04-20', '2026-05-30']  # inclusive bounds, excludes Feb & Jun
    if got_dates != want:
        print(f"[FAIL] Filtro de rango: obtenido {got_dates}, esperado {want}")
        return False
    print(f"[OK] Filtro de rango: {got_dates}")
    return True


def _check_folder_naming():
    """The dated folder encodes exec date + selected email range."""
    failures = []

    got = str(_pipeline_output_dir('2026-05-30', '2026-03-01'))
    want = str(Path('reintegros') / '2026-05-30_Pipeline_2026-03-01_a_2026-05-30')
    if got != want:
        failures.append(f"con rango: {got!r}, esperado {want!r}")

    got_no_range = str(_pipeline_output_dir('2026-05-30'))
    want_no_range = str(Path('reintegros') / '2026-05-30_Pipeline')
    if got_no_range != want_no_range:
        failures.append(f"sin rango: {got_no_range!r}, esperado {want_no_range!r}")

    if failures:
        print("[FAIL] Nombre de carpeta incorrecto:")
        for f in failures:
            print(f"  - {f}")
        return False
    print(f"[OK] Naming: {want}")
    print(f"[OK] Naming sin rango: {want_no_range}")
    return True


def _fake_convert(html_pdf_pairs, task_id=None):
    """Stand in for Playwright: just create each target PDF file."""
    for _html, pdf_path in html_pdf_pairs:
        Path(pdf_path).parent.mkdir(parents=True, exist_ok=True)
        Path(pdf_path).write_bytes(b'%PDF-1.4 fake')
    return {'success_count': len(html_pdf_pairs), 'suspect_paths': []}


def _write_csv(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "filename,service,date,origin,destination,amount,currency,Category\n"
        "fake.eml,Uber,2026-05-30,Origen 123,Destino 456,1500,ARS,Laburo\n",
        encoding='utf-8',
    )


def main():
    if not _check_folder_naming():
        return 1

    if not _check_date_filter():
        return 1

    orig_cwd = os.getcwd()
    with tempfile.TemporaryDirectory() as tmp:
        try:
            os.chdir(tmp)

            # Inputs the function expects (relative to cwd)
            Path('receipts').mkdir()
            (Path('receipts') / 'fake.eml').write_text('dummy', encoding='utf-8')
            _write_csv(Path('output/uber_trips.csv'))

            dated_dir = Path('reintegros') / '2026-05-30_Pipeline'

            with mock.patch.object(
                generar_reintegros, '_extract_html_from_eml',
                return_value=('<html><head></head><body>recibo</body></html>', None),
            ), mock.patch.object(
                generar_reintegros, 'convert_htmls_to_pdfs', side_effect=_fake_convert,
            ):
                result = generar_reintegros.generate_reintegros(
                    use_db=False, output_dir=dated_dir,
                )

            failures = []

            if result.get('output_dir') != str(dated_dir):
                failures.append(f"output_dir devuelto = {result.get('output_dir')!r}, esperado {str(dated_dir)!r}")

            pdfs_in_dated = list(dated_dir.glob('*.pdf'))
            if not pdfs_in_dated:
                failures.append(f"no se generaron PDFs en {dated_dir}/")

            if not (dated_dir / 'reintegro_data.csv').exists():
                failures.append(f"reintegro_data.csv no esta en {dated_dir}/")

            if not (dated_dir / 'recibos_html').exists():
                failures.append(f"recibos_html/ no esta en {dated_dir}/")

            # The crux: nothing should land flat in reintegros/ root
            flat_pdfs = list(Path('reintegros').glob('*.pdf'))
            if flat_pdfs:
                failures.append(f"PDFs cayeron en reintegros/ plano: {[p.name for p in flat_pdfs]}")

            if failures:
                print("[FAIL] El pipeline no escribio en la carpeta fechada:")
                for f in failures:
                    print(f"  - {f}")
                return 1

            print(f"[OK] {len(pdfs_in_dated)} PDF(s) + CSV + recibos_html/ en {dated_dir}/")
            print("[OK] Nada cayo en reintegros/ plano")
            return 0
        finally:
            os.chdir(orig_cwd)


if __name__ == '__main__':
    sys.exit(main())
