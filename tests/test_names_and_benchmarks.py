from __future__ import annotations

from fastapi.testclient import TestClient

from lmu_agent import db
from lmu_agent.api import app
from lmu_agent.recorder import _text


def test_game_names_decode_as_windows_1252_and_keep_utf8():
    assert _text("Autódromo José Carlos Pace".encode("cp1252") + b"\x00junk") == "Autódromo José Carlos Pace"
    assert _text("Autódromo".encode("utf-8")) == "Autódromo"


def test_a_clean_name_repairs_one_saved_with_broken_accents():
    with db.connection() as conn:
        track_id = db.upsert_track(conn, "aut_dromo_test", "Aut\ufffddromo Test", 4300.0)
        assert db.upsert_track(conn, "aut_dromo_test", "Autódromo Test", 4300.0) == track_id
        db.upsert_track(conn, "aut_dromo_test", "Aut\ufffddromo Test", 4300.0)
        assert conn.execute("SELECT name FROM track WHERE id = ?", (track_id,)).fetchone()["name"] == "Autódromo Test"


def test_picking_a_reference_is_exclusive_within_the_class():
    with db.connection() as conn:
        ids = {r["track"]: r["id"] for r in conn.execute("SELECT id, track FROM pace_reference WHERE track LIKE 'Bahrain%'")}
    client = TestClient(app)
    assert client.patch(f"/api/benchmarks/references/{ids['Bahrain (outer)']}", json={"game_track": "Bahrain Test"}).status_code == 204
    assert client.patch(f"/api/benchmarks/references/{ids['Bahrain (wec)']}", json={"game_track": "Bahrain Test"}).status_code == 204
    refs = {r["track"]: r["game_track"] for r in client.get("/api/benchmarks").json()["references"]}
    assert refs["Bahrain (wec)"] == "Bahrain Test"
    assert refs["Bahrain (outer)"] is None
    assert client.patch("/api/benchmarks/references/999999", json={"game_track": "x"}).status_code == 404


def test_game_and_sheet_class_names_share_one_label():
    from lmu_agent.benchmarks import class_label

    assert class_label("Hyper") == class_label("LMH") == "Hypercar"
    assert class_label("LMP2_ELMS") == class_label("LMP2 ELMS") == "LMP2 ELMS"
    assert class_label("LMP2") == class_label("LMP2 WEC") == "LMP2"
    assert class_label("Innovative") == "Innovative"


def test_bundled_references_cover_every_class_on_every_circuit():
    from lmu_agent import benchmarks

    rows = benchmarks.read_csv(benchmarks.BUNDLED_REFERENCES)
    by_class: dict[str, set[str]] = {}
    for r in rows:
        by_class.setdefault(r["car_class"], set()).add(r["track"])
    assert set(by_class) == {"GT3", "Hypercar", "LMP2", "LMP2 ELMS", "LMP3"}
    assert len({frozenset(t) for t in by_class.values()}) == 1
    assert {"Indianapolis", "Watkins Glen", "Watkins Glen (short)"} <= by_class["GT3"]


def test_a_new_reference_edition_refreshes_times_and_keeps_names_chosen_by_hand():
    from lmu_agent import benchmarks

    with db.connection() as conn:
        conn.execute("UPDATE pace_reference SET alien_ms = 1, game_track = 'Chosen' WHERE car_class = 'GT3' AND track = 'Bahrain (wec)'")
        conn.execute("DELETE FROM pace_reference WHERE car_class = 'LMP3' AND track = 'Spa'")
        conn.execute("UPDATE app_meta SET value = 'older' WHERE key = 'references_edition'")
        benchmarks.seed(conn)
        bahrain = conn.execute("SELECT * FROM pace_reference WHERE car_class = 'GT3' AND track = 'Bahrain (wec)'").fetchone()
        spa = conn.execute("SELECT game_track FROM pace_reference WHERE car_class = 'LMP3' AND track = 'Spa'").fetchone()
        conn.execute("UPDATE pace_reference SET game_track = NULL WHERE id = ?", (bahrain["id"],))
    assert bahrain["alien_ms"] > 60_000
    assert bahrain["game_track"] == "Chosen"
    assert spa["game_track"] == "Circuit de Spa-Francorchamps"


def test_a_hypercar_session_is_placed_against_the_hypercar_reference():
    from lmu_agent.benchmarks import _match

    refs = [
        {"id": 1, "car_class": "GT3", "track": "Imola", "game_track": "Autodromo Enzo e Dino Ferrari", "alien_ms": 102_290},
        {"id": 2, "car_class": "Hypercar", "track": "Imola", "game_track": "Autodromo Enzo e Dino Ferrari", "alien_ms": 89_630},
    ]
    track = {"name": "Autodromo Enzo e Dino Ferrari", "slug": "autodromo_enzo_e_dino_ferrari"}
    assert _match(refs, track, "Hypercar", 101_000)["id"] == 2
