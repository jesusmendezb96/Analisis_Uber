"""
Regression tests for receipt amount parsing and receipt filtering.

Bugs these guard against (found in the Nov 2026 Gmail audit):
  1. Didi switched to Argentine number format in Nov 2026 ("$26.500",
     "$48.079,25"). The old regex read the dot as a decimal point and stored
     ARS 26.5 instead of ARS 26,500. Because parse_all_receipts skips filenames
     already in the DB, a wrong amount never self-corrects: it must be right
     on first insert.
  2. Uber receipts in BRL (trip in Brazil) produced amount=None, which hit the
     NOT NULL constraint and was silently counted as a "duplicate".
  3. The anti-promo filter matched substrings ("off" inside any word).

Usage:
    python -m pytest tests/test_receipt_amounts.py
    python -m tests.test_receipt_amounts
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from bs4 import BeautifulSoup

from parser import parse_amount, _parse_didi, _parse_uber
from services.gmail_service import is_promo_subject


# --- parse_amount -----------------------------------------------------------

AMOUNT_CASES = [
    # Didi, old format (comma thousands, dot decimal / no separator)
    ('20,688.34', 20688.34),
    ('34900', 34900.0),
    ('20688.34', 20688.34),
    # Didi, Argentine format since Nov 2026 (dot thousands, comma decimal)
    ('25.300', 25300.0),
    ('26.500', 26500.0),
    ('48.079,25', 48079.25),
    # Uber
    ('3,516.00', 3516.0),
    ('22886.00', 22886.0),
    ('5,938', 5938.0),
    # BRL style
    ('45,90', 45.90),
    ('1.234,56', 1234.56),
    ('1.234.567', 1234567.0),
    # Trailing punctuation from surrounding text
    ('25.300.', 25300.0),
]


def test_parse_amount_formats():
    for raw, expected in AMOUNT_CASES:
        got = parse_amount(raw)
        assert got == expected, f"parse_amount({raw!r}) = {got}, expected {expected}"


def test_parse_amount_rejects_garbage():
    assert parse_amount('') is None
    assert parse_amount('...') is None
    assert parse_amount(None) is None


# --- Didi end-to-end --------------------------------------------------------

def _didi_soup(total_line):
    html = f"""<html><body>
      <p>dom, 1 nov, 2026</p>
      <p>Total</p>
      <p>{total_line}</p>
    </body></html>"""
    return BeautifulSoup(html, 'html.parser')


def test_didi_argentine_format_amounts():
    for line, expected in [('$25.300', 25300.0), ('$26.500', 26500.0),
                           ('$48.079,25', 48079.25), ('$ 20,688.34', 20688.34)]:
        data = _parse_didi(Path('x.eml'), _didi_soup(line), None)
        assert data['amount'] == expected, f"{line} -> {data['amount']}"


# --- Uber end-to-end --------------------------------------------------------

def _uber_soup(total_text):
    html = f'<html><body><td data-testid="total_fare_amount">{total_text}</td></body></html>'
    return BeautifulSoup(html, 'html.parser')


def test_uber_currencies():
    cases = [
        ('ARS 3,516.00', 'ARS', 3516.0),
        ('ARS\xa05,938.00', 'ARS', 5938.0),
        ('USD 12.50', 'USD', 12.5),
        ('BRL 45,90', 'BRL', 45.90),
        ('R$ 45,90', 'BRL', 45.90),
        ('R$1.234,56', 'BRL', 1234.56),
    ]
    for text, currency, amount in cases:
        data = _parse_uber(Path('x.eml'), _uber_soup(text), None)
        assert (data['currency'], data['amount']) == (currency, amount), \
            f"{text!r} -> {data['currency']} {data['amount']}"


def test_uber_date_comes_from_payment_not_email_header():
    # Real case: trip on Fri 13/11, receipt emailed 2 days late (Sun 15/11
    # 21:48 AR). The email Date header gave the wrong day.
    import email as email_lib
    msg = email_lib.message_from_string("Date: Mon, 16 Nov 2026 00:48:14 +0000\n\nx")
    html = ('<html><body>'
            '<td data-testid="header_date">12/11/2026</td>'   # reservation time, not the trip
            '<td data-testid="payments_0_date_time">13/11/26 12:18 p.m.</td>'
            '<td data-testid="total_fare_amount">BRL 158.68</td>'
            '</body></html>')
    data = _parse_uber(Path('x.eml'), BeautifulSoup(html, 'html.parser'), msg)
    assert data['date'] == '2026-11-13', data['date']


def test_uber_date_falls_back_to_email_header_in_ar_time():
    import email as email_lib
    # 02:30 UTC on the 16th is 23:30 AR on the 15th
    msg = email_lib.message_from_string("Date: Mon, 16 Nov 2026 02:30:00 +0000\n\nx")
    data = _parse_uber(Path('x.eml'), _uber_soup('ARS 1,000.00'), msg)
    assert data['date'] == '2026-11-15', data['date']


# --- Anti-promo filter ------------------------------------------------------

def test_promo_filter_blocks_promos():
    for subject in ['Tu viaje de la mañana cuesta menos',
                    '50% OFF en tu próximo viaje',
                    'Tu viaje con descuento',
                    'Promoción: tu viaje gratis',
                    'Un regalo para tu viaje']:
        assert is_promo_subject(subject), subject


def test_promo_filter_keeps_real_receipts():
    for subject in ['Tu viaje del domingo por la noche con Uber',
                    'Tu viaje Uber del viernes por la tarde',
                    'Tu viaje Express del domingo en la noche',
                    'Tu viaje Poné Tu Precio del viernes en la tarde',
                    'Tu viaje a Offenbach con Uber',      # "off" inside a word
                    'Tu viaje al aeropuerto Takeoff']:
        assert not is_promo_subject(subject), subject


# --- parse_all_receipts: missing amount must fail loudly --------------------

def test_receipt_without_amount_is_reported_not_swallowed():
    import main
    from services import database

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        original_db = database.DB_PATH
        database.DB_PATH = tmp / 'test.db'
        try:
            receipts = tmp / 'receipts'
            receipts.mkdir()
            # Uber receipt whose total is in a currency/format we can't read
            (receipts / 'Tu viaje Uber sin monto.html').write_text(
                '<html><body><td data-testid="total_fare_amount">MXN 100</td>'
                '<p>2026-10-01</p></body></html>', encoding='utf-8')

            result = main.parse_all_receipts(
                receipts_dir=receipts, output_dir=tmp / 'out', use_db=True)

            assert result is not None, "must return stats even when nothing parsed"
            assert 'Tu viaje Uber sin monto.html' in result['failed']
            assert result['inserted'] == 0
            assert result['duplicates'] == 0, "a missing amount is not a duplicate"
        finally:
            database.DB_PATH = original_db


if __name__ == '__main__':
    tests = [v for k, v in dict(globals()).items() if k.startswith('test_')]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"[OK]   {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"[FAIL] {t.__name__}: {e}")
    sys.exit(1 if failures else 0)
