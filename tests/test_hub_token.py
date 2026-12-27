"""ENTRENOS_HUB_TOKEN: acceso interno de Hub Cainca (Bearer, solo red privada)."""
import pytest
from fastapi.testclient import TestClient

from app.main import app

TOKEN = "hub-entrenos-token-0123456789abcdef"
LAN = ("192.168.1.111", 40000)
PUBLICA = ("8.8.8.8", 40000)


def bearer(tok=TOKEN):
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def con_token(monkeypatch):
    monkeypatch.setenv("ENTRENOS_HUB_TOKEN", TOKEN)
    monkeypatch.delenv("ENTRENOS_HUB_USER_ID", raising=False)


@pytest.fixture
def lan(test_db):
    with TestClient(app, client=LAN) as c:
        yield c


def test_sin_token_configurado_bearer_no_sirve(test_db, monkeypatch):
    monkeypatch.delenv("ENTRENOS_HUB_TOKEN", raising=False)
    with TestClient(app, client=LAN) as c:
        assert c.get("/api/routines", headers=bearer()).status_code == 401


def test_token_corto_se_ignora(test_db, monkeypatch):
    monkeypatch.setenv("ENTRENOS_HUB_TOKEN", "corto")
    with TestClient(app, client=LAN) as c:
        assert c.get("/api/routines", headers=bearer("corto")).status_code == 401


def test_sin_cabecera_401(con_token, lan):
    assert lan.get("/api/routines").status_code == 401


def test_token_invalido_401(con_token, lan):
    assert lan.get("/api/routines", headers=bearer("otro-token-0123456789abcdefghijk")).status_code == 401
    assert lan.get("/api/routines", headers={"Authorization": "Basic abc"}).status_code == 401


@pytest.mark.parametrize("ruta", ["/api/routines", "/api/workouts", "/api/progress/home", "/api/exercises"])
def test_lectura_con_token_desde_lan(con_token, lan, ruta):
    from tests.conftest import PABLO_ID
    if ruta == "/api/progress/home":
        ruta = f"{ruta}?user_id={PABLO_ID}"
    r = lan.get(ruta, headers=bearer())
    assert r.status_code == 200, (ruta, r.status_code, r.text)


@pytest.mark.parametrize("ip", ["100.100.5.7", "10.0.0.9", "172.16.3.4", "127.0.0.1"])
def test_lectura_desde_redes_privadas(con_token, test_db, ip):
    with TestClient(app, client=(ip, 40000)) as c:
        assert c.get("/api/routines", headers=bearer()).status_code == 200


def test_escritura_sin_csrf_con_token(con_token, lan):
    from tests.conftest import PABLO_ID
    r = lan.post("/api/exercises", headers=bearer(), json={"name": "Remo hub prueba", "target_muscle": "Espalda"})
    assert r.status_code in (200, 201), r.text
    w = lan.post("/api/workouts", headers=bearer(), json={"user_id": PABLO_ID, "routine_id": None, "notes": "hub"})
    assert w.status_code in (200, 201), w.text
    wid = w.json().get("id") or w.json().get("workout_id")
    assert wid, w.json()
    u = lan.put(f"/api/workouts/{wid}?user_id={PABLO_ID}", headers=bearer(), json={"status": "completed", "notes": "hub editado"})
    assert u.status_code == 200, u.text
    d = lan.delete(f"/api/workouts/{wid}", headers=bearer())
    assert d.status_code == 200, d.text


def test_token_desde_ip_publica_403(con_token, test_db):
    with TestClient(app, client=PUBLICA) as c:
        assert c.get("/api/routines", headers=bearer()).status_code == 403
        r = c.post("/api/exercises", headers=bearer(), json={"name": "No debe crearse"})
        assert r.status_code == 403


def test_token_desde_cliente_no_ip_403(con_token, test_db):
    with TestClient(app) as c:  # host "testclient"
        assert c.get("/api/routines", headers=bearer()).status_code == 403


@pytest.mark.parametrize("metodo,ruta", [
    ("get", "/api/auth/me"),
    ("post", "/api/auth/logout"),
    ("post", "/api/auth/change-password"),
    ("get", "/api/auth/admin/users"),
    ("post", "/api/auth/admin/users"),
    ("get", "/api/auth/webauthn/users"),
    ("post", "/api/auth/webauthn/register/options"),
    ("get", "/api/users"),
])
def test_rutas_de_cuenta_bloqueadas_para_token(con_token, lan, metodo, ruta):
    r = getattr(lan, metodo)(ruta, headers=bearer())
    assert r.status_code == 403, (ruta, r.status_code, r.text)


def test_usuario_configurado(con_token, lan, monkeypatch):
    from tests.conftest import ESTEFI_ID
    monkeypatch.setenv("ENTRENOS_HUB_USER_ID", ESTEFI_ID)
    r = lan.get("/api/routines", headers=bearer())
    assert r.status_code == 200
    assert all(x["user_id"] == ESTEFI_ID for x in r.json())


def test_sesion_cookie_sin_csrf_sigue_rechazada(con_token, client_pablo):
    client_pablo.headers.pop("X-CSRF-Token", None)
    r = client_pablo.post("/api/workouts", json={"routine_id": None, "notes": "sin csrf"})
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF validation failed"


def test_sesion_cookie_con_bearer_falso_sin_csrf_sigue_rechazada(con_token, client_pablo):
    client_pablo.headers.pop("X-CSRF-Token", None)
    r = client_pablo.post("/api/workouts", headers=bearer("falso-0123456789abcdefghijklmn"),
                          json={"routine_id": None, "notes": "sin csrf"})
    assert r.status_code == 403
    assert r.json()["detail"] == "CSRF validation failed"


def test_sesion_cookie_con_csrf_sigue_funcionando(con_token, client_pablo):
    from tests.conftest import PABLO_ID
    csrf = client_pablo.cookies.get("entrenamiento_csrf")
    r = client_pablo.post("/api/workouts", headers={"X-CSRF-Token": csrf},
                          json={"user_id": PABLO_ID, "routine_id": None, "notes": "con csrf"})
    assert r.status_code in (200, 201), r.text
