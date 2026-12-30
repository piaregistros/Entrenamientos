"""Planes por agente, material por ubicación y autoría (created_by).

Adaptado a la línea prod: la autoría de agente llega del Hub Cainca
(Bearer ENTRENOS_HUB_TOKEN + X-Agent-Id), sin ENTRENOS_TRUST_AGENT_HEADER
y sin tocar el contrato de /api/user-equipment (ubicaciones en
/api/locations).
"""
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app
from tests.conftest import EXERCISES, PABLO_ID, ROUTINE_A_ID

DAY = "2026-12-30"
LEG_PRESS = EXERCISES["leg_press"][0]
BULGARIAN = EXERCISES["bulgarian"][0]
TOKEN = "hub-entrenos-token-0123456789abcdef"
LAN = ("192.168.1.111", 40000)


@pytest.fixture
def hub(test_db, monkeypatch):
    """Cliente Hub: Bearer válido desde LAN, sin sesión ni CSRF."""
    monkeypatch.setenv("ENTRENOS_HUB_TOKEN", TOKEN)
    monkeypatch.delenv("ENTRENOS_HUB_USER_ID", raising=False)
    with TestClient(app, client=LAN) as c:
        yield c


def hub_headers(agent=None, **extra):
    headers = {"Authorization": f"Bearer {TOKEN}"}
    if agent:
        headers["X-Agent-Id"] = agent
    headers.update(extra)
    return headers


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


def _db():
    return database.get_connection()


# --------------------------------------------------------------- planes

def test_today_null_si_no_hay_plan(client, hub):
    assert client.get("/api/plans/today", params={"date": DAY}).json() is None
    r = hub.get("/api/plans/today", params={"date": DAY}, headers=hub_headers("entrenador"))
    assert r.status_code == 200 and r.json() is None


def test_segundo_agente_no_duplica_plan_del_dia(hub):
    first = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse"))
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

    second = hub.post(
        "/api/plans",
        json=_plan_body(title="Otro plan"),
        headers=hub_headers("entrenador"),
    )
    assert second.status_code == 409, second.text
    detail = second.json()["detail"]
    assert detail["existing_plan"]["id"] == plan["id"]
    assert detail["existing_plan"]["created_by"] == "muse"

    today = hub.get("/api/plans/today", params={"date": DAY}, headers=hub_headers())
    assert today.status_code == 200
    assert today.json()["id"] == plan["id"]


def test_hub_token_funciona_en_rutas_nuevas_sin_csrf(hub):
    # Sin cookie de sesión ni X-CSRF-Token: solo Bearer + X-Agent-Id.
    assert hub.get("/api/locations", headers=hub_headers("muse")).status_code == 200
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse"))
    assert plan.status_code == 201, plan.text
    started = hub.post(
        f"/api/plans/{plan.json()['id']}/start", headers=hub_headers("muse")
    )
    assert started.status_code == 200, started.text
    edited = hub.put(
        "/api/locations/librilla/equipment",
        json={"equipment": ["Barra dominadas"]},
        headers=hub_headers("entrenador"),
    )
    assert edited.status_code == 200, edited.text
    active = hub.post(
        "/api/locations/active",
        json={"location": "librilla"},
        headers=hub_headers("entrenador"),
    )
    assert active.status_code == 200, active.text
    note = hub.post(
        "/api/progress-notes",
        json={"user_id": PABLO_ID, "date": DAY, "notes": "desde el hub"},
        headers=hub_headers("entrenador"),
    )
    assert note.status_code == 200, note.text
    assert note.json()["created_by"] == "entrenador"
    # Token inválido: 401 también en rutas nuevas.
    bad = hub.get(
        "/api/plans/today",
        headers={"Authorization": "Bearer otro-token-0123456789abcdefghij"},
    )
    assert bad.status_code == 401


def test_x_agent_id_primero_y_alias(hub):
    # X-Agent-Id manda sobre X-Agent; alias socrates->muse, grok->entrenador.
    r = hub.post(
        "/api/plans",
        json=_plan_body(date="2026-12-31"),
        headers=hub_headers("socrates", **{"X-Agent": "entrenador"}),
    )
    assert r.status_code == 201, r.text
    assert r.json()["created_by"] == "muse"
    # Sin X-Agent-Id, X-Agent sirve de compatibilidad en petición hub.
    r = hub.post(
        "/api/plans",
        json=_plan_body(date="2027-01-01"),
        headers={"Authorization": f"Bearer {TOKEN}", "X-Agent": "grok"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["created_by"] == "entrenador"
    # Hub sin cabecera de agente: actor = usuario hub (Pablo).
    r = hub.post(
        "/api/plans", json=_plan_body(date="2027-01-02"), headers=hub_headers()
    )
    assert r.json()["created_by"] == "pablo"


def test_sesion_normal_no_puede_suplantar_agente(client, monkeypatch):
    # Ni con cabecera, ni con created_by en el cuerpo, ni con la antigua
    # variable de confianza puesta en el entorno.
    monkeypatch.setenv("ENTRENOS_TRUST_AGENT_HEADER", "1")
    response = client.post(
        "/api/plans",
        json=_plan_body(created_by="entrenador", origin="entrenador"),
        headers={"X-Agent-Id": "entrenador", "X-Agent": "entrenador"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["created_by"] == "pablo"


def test_iniciar_un_toque_y_completar_enlazado(client, hub):
    plan = hub.post(
        "/api/plans",
        json=_plan_body(location="aljucer", routine_id=ROUTINE_A_ID),
        headers=hub_headers("muse"),
    ).json()
    assert plan["exercises"][1]["equipment_available"] is True  # Aljucer completo

    started = client.post(f"/api/plans/{plan['id']}/start")
    assert started.status_code == 200, started.text
    workout_id = started.json()["workout_id"]
    assert started.json()["plan"]["status"] == "in_progress"
    assert started.json()["existing"] is False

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

    # created_by visible en el historial.
    historial = client.get("/api/workouts", params={"user_id": PABLO_ID}).json()
    fila = next(w for w in historial if w["id"] == workout_id)
    assert fila["created_by"] == "pablo"
    assert fila["plan_id"] == plan["id"]


def test_patch_delete_y_cancelar_sincroniza(client, hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    patched = hub.patch(
        f"/api/plans/{plan['id']}",
        json={"title": "Dominadas suaves", "created_by": "pablo"},
        headers=hub_headers("entrenador"),
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Dominadas suaves"
    assert patched.json()["created_by"] == "muse"  # no se reescribe
    assert patched.json()["updated_by"] == "entrenador"

    started = client.post(f"/api/plans/{plan['id']}/start").json()
    cancelled = client.post(f"/api/plans/{plan['id']}/cancel")
    assert cancelled.json()["status"] == "cancelled"
    workout = client.get(
        f"/api/workouts/{started['workout_id']}", params={"user_id": PABLO_ID}
    ).json()
    assert workout["status"] == "cancelled"

    otro = hub.post(
        "/api/plans", json=_plan_body(date="2027-01-03"), headers=hub_headers("muse")
    ).json()
    assert client.delete(f"/api/plans/{otro['id']}").status_code == 200
    assert client.get(f"/api/plans/{otro['id']}").status_code == 404


def test_sentadilla_profunda_rechazada(hub):
    response = hub.post(
        "/api/plans",
        json=_plan_body(
            exercises=[{"name": "Sentadilla profunda", "sets": 3, "reps": 5}]
        ),
        headers=hub_headers("muse"),
    )
    assert response.status_code == 422, response.text


# ------------------------------------------------- expired / conflictos

def _backdate_workout(workout_id, minutes=181):
    conn = _db()
    try:
        old = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(
            timespec="seconds"
        )
        conn.execute("UPDATE workout_logs SET date = ? WHERE id = ?", (old, workout_id))
        conn.commit()
    finally:
        conn.close()


def test_workout_expired_plan_cancelled_y_start_no_devuelve_existente(client, hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    workout_id = client.post(f"/api/plans/{plan['id']}/start").json()["workout_id"]
    _backdate_workout(workout_id)

    workout = client.get(
        f"/api/workouts/{workout_id}", params={"user_id": PABLO_ID}
    ).json()
    assert workout["status"] == "expired"
    plan_now = client.get(f"/api/plans/{plan['id']}").json()
    assert plan_now["status"] == "cancelled"

    again = client.post(f"/api/plans/{plan['id']}/start")
    assert again.status_code == 409, again.text


def test_in_progress_caducado_cancela_plan(client, hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    workout_id = client.post(f"/api/plans/{plan['id']}/start").json()["workout_id"]
    _backdate_workout(workout_id)
    assert client.get("/api/workouts/in-progress").json() is None
    assert client.get(f"/api/plans/{plan['id']}").json()["status"] == "cancelled"


def test_start_no_devuelve_workout_ya_completado(client, hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    workout_id = client.post(f"/api/plans/{plan['id']}/start").json()["workout_id"]
    # Completado por otra vía sin pasar por PUT (plan sigue in_progress).
    conn = _db()
    try:
        conn.execute(
            "UPDATE workout_logs SET status = 'completed' WHERE id = ?",
            (workout_id,),
        )
        conn.commit()
    finally:
        conn.close()
    again = client.post(f"/api/plans/{plan['id']}/start")
    assert again.status_code == 409, again.text
    assert client.get(f"/api/plans/{plan['id']}").json()["status"] == "completed"


def test_post_workouts_con_plan_y_otro_en_curso_409(client, hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    # Entreno suelto en curso primero.
    suelto = client.post("/api/workouts", json={"user_id": PABLO_ID})
    assert suelto.status_code == 200, suelto.text
    # Con plan_id no devuelve el suelto sin enlazar: 409.
    r = client.post(
        "/api/workouts", json={"user_id": PABLO_ID, "plan_id": plan["id"]}
    )
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["existing_workout_id"] == suelto.json()["id"]
    assert client.get(f"/api/plans/{plan['id']}").json()["status"] == "planned"


def test_post_workouts_con_plan_enlaza_e_idempotente(client, hub):
    plan = hub.post(
        "/api/plans",
        json=_plan_body(location="librilla"),
        headers=hub_headers("muse"),
    ).json()
    created = hub.post(
        "/api/workouts",
        json={"user_id": PABLO_ID, "plan_id": plan["id"], "created_by": "pablo"},
        headers=hub_headers("entrenador"),
    )
    assert created.status_code == 200, created.text
    assert created.json()["plan_id"] == plan["id"]
    assert created.json()["location"]["slug"] == "librilla"
    assert created.json()["created_by"] == "entrenador"  # body ignorado
    assert client.get(f"/api/plans/{plan['id']}").json()["status"] == "in_progress"

    again = client.post(
        "/api/workouts", json={"user_id": PABLO_ID, "plan_id": plan["id"]}
    )
    assert again.status_code == 200
    assert again.json()["id"] == created.json()["id"]
    assert again.json()["existing"] is True


def test_start_concurrente_un_solo_workout(hub):
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    with TestClient(app, client=LAN) as c1, TestClient(app, client=LAN) as c2:
        barrier = threading.Barrier(2)
        results = []

        def start(c):
            barrier.wait(timeout=10)
            results.append(
                c.post(f"/api/plans/{plan['id']}/start", headers=hub_headers("muse"))
            )

        threads = [threading.Thread(target=start, args=(c,)) for c in (c1, c2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

    assert [r.status_code for r in results] == [200, 200], [r.text for r in results]
    assert len({r.json()["workout_id"] for r in results}) == 1
    assert sorted(r.json()["existing"] for r in results) == [False, True]
    conn = _db()
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM workout_logs WHERE plan_id = ?", (plan["id"],)
        ).fetchone()[0]
    finally:
        conn.close()
    assert n == 1


# ------------------------------------------------------------ ubicaciones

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
        CREATE TABLE user_equipment (user_id TEXT NOT NULL,
            equipment TEXT NOT NULL, available INTEGER NOT NULL DEFAULT 1,
            updated_at TEXT, PRIMARY KEY (user_id, equipment));
        INSERT INTO users (id, name, role) VALUES ('u1', 'Pablo', 'admin');
        INSERT INTO exercises (id, name, equipment)
            VALUES ('e1', 'Swing', 'Kettlebell');
        INSERT INTO user_equipment (user_id, equipment, available)
            VALUES ('u1', 'mancuernas', 0);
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

        # Perfil actual (incl. catálogo) en Aljucer, MENOS lo unavailable.
        assert "Kettlebell" in equipment("aljucer")
        assert "Máquina" in equipment("aljucer")
        assert "Peso corporal" in equipment("aljucer")
        assert "Mancuernas" not in equipment("aljucer")
        assert "Mancuerna" not in equipment("aljucer")
        assert equipment("librilla") == {"Barra dominadas"}

        workout_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(workout_logs)").fetchall()
        }
        assert {"plan_id", "location_id", "created_by", "updated_by"} <= workout_columns
    finally:
        conn.close()


def test_sustituciones_segun_ubicacion(client, hub):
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

    # Por plan y por entreno enlazado también.
    plan = hub.post("/api/plans", json=_plan_body(), headers=hub_headers("muse")).json()
    por_plan = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID, "plan_id": plan["id"]},
    ).json()
    assert por_plan["location"]["slug"] == "librilla"
    assert por_plan["substitutions"] == []

    workout_id = client.post(f"/api/plans/{plan['id']}/start").json()["workout_id"]
    por_entreno = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID, "workout_id": workout_id},
    ).json()
    assert por_entreno["location"]["slug"] == "librilla"
    assert por_entreno["substitutions"] == []


def test_locations_activa_edicion_y_user_equipment_intacto(client):
    data = client.get("/api/locations").json()
    assert data["active_location"]["slug"] == "aljucer"
    librilla = next(loc for loc in data["locations"] if loc["slug"] == "librilla")
    assert librilla["equipment"] == ["Barra dominadas"]

    active = client.post("/api/locations/active", json={"location": "librilla"})
    assert active.status_code == 200, active.text
    assert active.json()["is_active"] is True

    # Sin parámetro, las sustituciones usan la ubicación activa.
    subs = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID},
    ).json()
    assert subs["location"]["slug"] == "librilla"
    assert subs["substitutions"] == []

    edited = client.put(
        "/api/locations/librilla/equipment",
        json={"equipment": ["Barra dominadas", "Peso corporal"]},
    )
    assert edited.status_code == 200, edited.text
    assert set(edited.json()["equipment"]) == {"Barra dominadas", "Peso corporal"}

    # Contrato histórico de /api/user-equipment, sin tocar.
    ue = client.get("/api/user-equipment", params={"user_id": PABLO_ID})
    assert ue.status_code == 200, ue.text
    assert set(ue.json()) == {"families", "unavailable"}
    r = client.put(
        "/api/user-equipment",
        params={"user_id": PABLO_ID},
        json={"unavailable": ["mancuernas"]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["unavailable"] == ["mancuernas"]


def test_rutina_with_last_performance_segun_ubicacion(client):
    r = client.get(
        f"/api/routines/{ROUTINE_A_ID}/with-last-performance",
        params={"user_id": PABLO_ID, "location": "librilla"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["location"]["slug"] == "librilla"
    leg = next(e for e in r.json()["exercises"] if e["exercise_id"] == LEG_PRESS)
    assert leg["substitutions"] == []

    r = client.get(
        f"/api/routines/{ROUTINE_A_ID}/with-last-performance",
        params={"user_id": PABLO_ID, "location": "aljucer"},
    )
    leg = next(e for e in r.json()["exercises"] if e["exercise_id"] == LEG_PRESS)
    assert {s["exercise_id"] for s in leg["substitutions"]} >= {BULGARIAN}


def test_sustituir_sin_material_en_ubicacion_422(client, hub):
    plan = hub.post(
        "/api/plans",
        json=_plan_body(routine_id=ROUTINE_A_ID),
        headers=hub_headers("muse"),
    ).json()
    workout_id = client.post(f"/api/plans/{plan['id']}/start").json()["workout_id"]
    r = client.post(
        f"/api/workouts/{workout_id}/substitute-exercise",
        params={"user_id": PABLO_ID},
        json={
            "original_exercise_id": LEG_PRESS,
            "substitute_exercise_id": BULGARIAN,
        },
    )
    assert r.status_code == 422, r.text


# --------------------------------------------------------------- autoría

def test_created_by_en_workout_y_progress_note(client, hub):
    workout = hub.post(
        "/api/workouts",
        json={"user_id": PABLO_ID, "location": "librilla", "created_by": "pablo"},
        headers=hub_headers("entrenador"),
    )
    assert workout.status_code == 200, workout.text
    assert workout.json()["created_by"] == "entrenador"
    assert workout.json()["location"]["slug"] == "librilla"

    note = hub.post(
        "/api/progress-notes",
        json={
            "user_id": PABLO_ID,
            "workout_log_id": workout.json()["id"],
            "date": DAY,
            "notes": "Buenas sensaciones",
            "created_by": "pablo",
        },
        headers=hub_headers("muse"),
    )
    assert note.status_code == 200, note.text
    assert note.json()["created_by"] == "muse"

    updated = client.put(
        f"/api/progress-notes/{note.json()['id']}",
        params={"user_id": PABLO_ID},
        json={"date": DAY, "notes": "Editada por Pablo", "created_by": "entrenador"},
        headers={"X-Agent-Id": "entrenador"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["created_by"] == "muse"
    assert updated.json()["updated_by"] == "pablo"


def test_get_no_llama_init_db(client, monkeypatch):
    def boom():
        raise AssertionError("init_db en GET")

    monkeypatch.setattr(database, "init_db", boom)
    assert client.get("/api/plans/today", params={"date": DAY}).status_code == 200
    assert client.get("/api/plans").status_code == 200
    assert client.get("/api/locations").status_code == 200
    r = client.get(
        f"/api/exercises/{LEG_PRESS}/substitutions",
        params={"user_id": PABLO_ID, "location": "librilla"},
    )
    assert r.status_code == 200, r.text
    r = client.get(
        f"/api/routines/{ROUTINE_A_ID}/with-last-performance",
        params={"user_id": PABLO_ID},
    )
    assert r.status_code == 200, r.text


def test_tarjeta_entreno_de_hoy(client):
    page = client.get("/planes-hoy")
    assert page.status_code == 200
    assert "Entreno de hoy" in page.text
    assert "/api/plans/today" in page.text
    assert "/api/locations" in page.text
    # Estilo Cainca y enlace de vuelta a la app.
    for color in ("#171E2E", "#F8F7F4", "#E67A5B"):
        assert color in page.text
    assert 'href="/"' in page.text
