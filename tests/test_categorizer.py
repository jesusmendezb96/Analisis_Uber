"""Category rules with generic addresses. Never reads the real settings.json."""
import json

import pytest

from services import categorizer


@pytest.fixture(autouse=True)
def settings(tmp_path, monkeypatch):
    path = tmp_path / 'settings.json'
    path.write_text(json.dumps({
        'work_addresses': ['av. oficina 100'],
        'home_address': 'calle casa 200',
        'personal_addresses': ['av. general amigo 300', ''],
    }), encoding='utf-8')
    monkeypatch.setattr(categorizer, 'CONFIG_PATH', path)


@pytest.mark.parametrize('origin,destination,expected', [
    ('Avenida General Amigo 300, CABA', 'Otra 999', 'Personal'),
    ('Otra 999', 'Av. Gral. Amigo 300', 'Personal'),
    ('Av. General Amigo 300', 'Av. Oficina 100', 'Laburo'),
    ('Av. Oficina 100', 'Calle Casa 200', 'Laburo'),
    ('Calle Casa 200', 'Otra 999', 'Personal'),
    ('Otra 999', 'Otra 888', None),
    (None, None, None),
])
def test_categorize_trip(origin, destination, expected):
    assert categorizer.categorize_trip(origin, destination) == expected


def test_settings_without_personal_addresses(settings):
    categorizer.CONFIG_PATH.write_text('{"work_addresses": ["oficina 100"]}', encoding='utf-8')
    assert categorizer.categorize_trip('Otra 999', 'Otra 888') is None


def test_auto_categorizing_clears_the_review_flag(tmp_path, monkeypatch):
    from services import database
    monkeypatch.setattr(database, 'DB_PATH', tmp_path / 'test.db')
    database.init_db()
    database.upsert_trip({'filename': 'a.eml', 'service': 'Uber', 'date': '2026-01-01',
                          'origin': 'Av. General Amigo 300', 'destination': 'Otra 999', 'amount': 1})
    with database.get_connection() as conn:
        conn.execute('UPDATE trips SET needs_review = 1')
    categorizer.categorize_all_trips()
    trip = database.get_all_trips()[0]
    assert (trip['category'], trip['needs_review']) == ('Personal', 0)
