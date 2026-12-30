"""Planes por agente, material por ubicación y autoría (created_by)."""
import sqlite3

import pytest

from app import database
from tests.conftest import EXERCISES, PABLO_ID, ROUTINE_A_ID

DAY = "2026-12-30"
LEG_PRESS = EXERCISES["leg_press"][0]
BULGARIAN = EXERCISES["bulgarian"][0]


@pytest.fixture
def trusted_proxy(monkeypatch):
    monkeypatch.setenv("ENTRENOS_TRUST_AGENT_HEADER", "1")


def _plan_body(**overrides):
    body = {
        "date": DAY,
        "location": "librilla",
        "title": "Dominadas y core",
        "notes": "Sin sentadilla profunda (flexor cadera izq.)",
        "exercises": [
            {"name": "Dominadas", "sets": 4, "reps": "5-8", "rpe": 8},
            {"exercise_id": EXERCISES["plank"][0], "sets": 3, "reps": "40s"},
        ],
    }
    body.update(overrides)
    return body


def test_segundo_agente_no_duplica_plan_del_dia(client, trusted_proxy):
    first = client.post(
        "/api/plans", json=_plan_body(), headers={"X-Agent": "muse"}
    )
    assert first.status_code == 201, first.text
    plan = first.json()
    assert plan["status"] == "planned"
    assert plan["created_by"] == "muse"
    assert plan["origin"] == "muse"
    assert plan["location"]["slug"] == "librilla"
    assert plan["exercises"][0]["rep_min"] == 5
    assert plan["exercises"][0]["rep_max"] == 8
    # Plancha = peso corporal: no hay ese material en Librilla (solo barra).
    assert plan["exercises"][1]["equipment_available"] is False

    second = client.post(
        "/api/plans",
        json=_plan_body(title="Otro plan"),
        headers={"X-Agent": "entrenador"},
    )
    assert second.status_code == 409, second.text
    detail = second.json()["detail"]
    assert detail["existing_plan"]["id"] == plan["id"]
    assert detail["existing_plan"]["created_by"] == "muse"

    today = client.get("/api/plans/today", params={"date": DAY})
    assert today.status_code == 200
    assert today.json()["id"] == plan["id"]


def test_header_agente_no_se_cree_sin_proxy_de_confianza(client, monkeypatch):
    monkeypatch.delenv("ENTRENOS_TRUST_AGENT_HEADER", raising=False)
    response = client.post(
        "/api/plans",
        json=_plan_body(created_by="entrenador"),
        headers={"X-Agent": "entrenador"},
    )
    assert response.status_code == 201, response.text
    # Sin proxy que sobrescriba el header, manda la sesión: Pablo.
    assert response.json()["created_by"] == "pablo"


def test_iniciar_un_toque_y_completar_enlazado(client, trusted_proxy):
    plan = client.post(
        "/api/plans",
        json=_plan_body(location="aljucer", routine_id=ROUTINE_A_ID),
        headers={"X-Agent": "muse"},
    ).json()

    started = client.post(f"/api/plans/{plan['id']}/start")
    assert started.status_code == 200, started.text
    workout_id = started.json()["workout_id"]
    assert started.json()["plan"]["status"] == "in_progress"

    # Segundo toque: mismo workout, no duplica.
    again = client.post(f"/api/plans/{plan['id']}/start")
    assert again.json()["workout_id"] == workout_id
    assert again.json()["existing"] is True

    workout = client.get(
        f"/api/workouts/{workout_id}", params={"user_id": PABLO_ID}
    ).json()
    assert workout["plan_id"] == plan["id"]
    assert workout["location"]["slug"] == "aljucer"
    assert workout["created_by"] == "pablo"

    done = client.put(
        f"/api/workouts/{workout_id}",
        params={"user_id": PABLO_ID},
        json={"status": "completed", "duration_minutes": 45},
    )
    assert done.status_code == 200, done.text
    assert done.json()["updated_by"] == "pablo"

    today = client.get("/api/plans/today", params={"date": DAY}).json()
    assert today["status"] == "completed"
    assert today["workout_log_id"] == workout_id


def test_migracion_material_perfil_actual_es_aljucer(tmp_path, monkeypatch):
    db_path = tmp_path / "vieja.db"
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE users (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            email TEXT, role TEXT NOT NULL DEFAULT 'user',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE exercises (id TEXT PRIMARY KEY, name TEXT NOT NULL,
            equipment TEXT);
        CREATE TABLE workout_logs (id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
            routine_id TEXT, date TEXT NOT NULL, duration_minutes INTEGER,
            notes TEXT, status TEXT NOT NULL DEFAULT 'in_progress');
        CREATE TABLE progress_notes (id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
            workout_log_id TEXT, date TEXT NOT NULL, notes TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        INSERT INTO users (id, name, role) VALUES ('u1', 'Pablo', 'admin');
        INSERT INTO exercises (id, name, equipment)
            VALUES ('e1', 'Swing', 'Kettlebell');
        """
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.init_db()
    database.init_db()  # idempotente

    conn = database.get_connection()
    try:
        locations = {
            row["slug"]: row
            for row in conn.execute("SELECT * FROM locations").fetchall()
        }
        assert set(locations) == {"aljucer", "librilla"}
        assert locations["aljucer"]["is_active"] == 1
        assert locations["librilla"]["is_active"] == 0

        def equipment(slug):
            return {
                row["equipment"]
                for row in conn.execute(
                    "SELECT equipment FROM location_equipment "
                    "WHERE location_id = ?",
                    (locations[slug]["id"],),
                ).fetchall()
            }

        # El perfil actual (incl. equipo del catálogo) queda en Aljucer.
        assert "Kettlebell" in equipment("aljucer")
        assert "Máquina" in equipment("aljucer")
        assert equipment("librilla") == {"Barra dominadas"}

        workout_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(workout_logs)").fetchall()
        }
        assert {"plan_id", "location_id", "created_by", "updated_by"} <= workout_columns
    finally:
        conn.close()


def test_sustituciones_segun_ubicacion(client):
    aljucer = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID, "location": "aljucer"},
    )
    assert aljucer.status_code == 200, aljucer.text
    ids = {s["exercise_id"] for s in aljucer.json()["substitutions"]}
    assert BULGARIAN in ids
    assert aljucer.json()["location"]["slug"] == "aljucer"

    # En Librilla solo hay barra de dominadas: ninguna sustitución de
    # prensa (mancuernas/peso corporal) es realizable.
    librilla = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID, "location": "librilla"},
    )
    assert librilla.status_code == 200, librilla.text
    assert librilla.json()["substitutions"] == []
    assert librilla.json()["location"]["slug"] == "librilla"


def test_user_equipment_ubicacion_activa_y_edicion(client):
    data = client.get("/api/user-equipment").json()
    assert data["active_location"]["slug"] == "aljucer"
    librilla = next(
        loc for loc in data["locations"] if loc["slug"] == "librilla"
    )
    assert librilla["equipment"] == ["Barra dominadas"]

    active = client.post(
        "/api/user-equipment/active", json={"location": "librilla"}
    )
    assert active.status_code == 200, active.text
    assert active.json()["is_active"] is True

    # Sin parámetro de ubicación, las sustituciones usan la activa.
    subs = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID},
    ).json()
    assert subs["location"]["slug"] == "librilla"
    assert subs["substitutions"] == []

    edited = client.put(
        "/api/user-equipment/librilla",
        json={"equipment": ["Barra dominadas", "Peso corporal"]},
    )
    assert edited.status_code == 200, edited.text
    assert set(edited.json()["equipment"]) == {
        "Barra dominadas",
        "Peso corporal",
    }


def test_created_by_en_workout_y_progress_note(client, trusted_proxy):
    workout = client.post(
        "/api/workouts",
        json={"user_id": PABLO_ID, "location": "librilla"},
        headers={"X-Agent": "entrenador"},
    )
    assert workout.status_code == 200, workout.text
    assert workout.json()["created_by"] == "entrenador"

    note = client.post(
        "/api/progress-notes",
        json={
            "user_id": PABLO_ID,
            "workout_log_id": workout.json()["id"],
            "date": DAY,
            "notes": "Buenas sensaciones",
        },
        headers={"X-Agent": "muse"},
    )
    assert note.status_code == 200, note.text
    assert note.json()["created_by"] == "muse"

    updated = client.put(
        f"/api/progress-notes/{note.json()['id']}",
        params={"user_id": PABLO_ID},
        json={"date": DAY, "notes": "Editada por Pablo"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["created_by"] == "muse"
    assert updated.json()["updated_by"] == "pablo"


def test_sentadilla_profunda_rechazada(client, trusted_proxy):
    response = client.post(
        "/api/plans",
        json=_plan_body(
            exercises=[{"name": "Sentadilla profunda", "sets": 3, "reps": 5}]
        ),
        headers={"X-Agent": "muse"},
    )
    assert response.status_code == 422, response.text


def test_tarjeta_entreno_de_hoy(client):
    page = client.get("/planes-hoy")
    assert page.status_code == 200
    assert "Entreno de hoy" in page.text
    assert "/api/plans/today" in page.text
