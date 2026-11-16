"""
Regression test: reimbursement totals must be split by currency.

Before Nov 2026 every amount was summed as ARS, so a BRL 158.68 trip added
"ARS 158.68" to the claim total.

Usage:
    python -m pytest tests/test_reintegro_totals.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from generar_reintegros import totals_by_currency, format_totals


def test_totals_split_by_currency():
    trips = [
        {'amount': 22886.0, 'currency': 'ARS'},
        {'amount': 158.68, 'currency': 'BRL'},
        {'amount': 135.74, 'currency': 'BRL'},
        {'amount': 48079.25, 'currency': 'ARS'},
    ]
    totals = totals_by_currency(trips)
    assert round(totals['ARS'], 2) == 70965.25
    assert round(totals['BRL'], 2) == 294.42
    assert format_totals(totals) == 'ARS 70,965.25 + BRL 294.42'


def test_csv_rows_use_string_amounts_and_missing_currency_defaults_to_ars():
    rows = [{'Monto': '100.50', 'Moneda': 'ARS'}, {'Monto': '10.00', 'Moneda': ''}]
    assert format_totals(totals_by_currency(rows, 'Monto', 'Moneda')) == 'ARS 110.50'


def test_empty():
    assert format_totals({}) == 'ARS 0.00'
