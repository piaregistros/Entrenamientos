"""Material por ubicación (Aljucer completo / Librilla solo dominadas).

Ojo: esto NO es ``/api/user-equipment`` (familias no disponibles del
gimnasio, en ``substitutions.py``, contrato intacto). Las ubicaciones
viven en ``/api/locations`` y su perfil Aljucer se siembra con el
perfil completo MENOS lo marcado ``unavailable`` en ``user_equipment``
(ver ``database.ensure_locations``).
"""
from __future__ import annotations

import re
import unicodedata

from fastapi import HTTPException

from .database import ensure_locations


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).strip().lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def equipment_options(equipment: str | None) -> list[str]:
    """'Mancuernas o peso corporal' -> ['mancuernas', 'peso corporal']."""
    if not equipment:
        return []
    parts = re.split(r"\s+o\s+|[,/]", str(equipment))
    return [_norm(p) for p in parts if p.strip()]


def equipment_available(equipment: str | None, available: list[str]) -> bool:
    """True si alguna opción del ejercicio está en la ubicación.

    Sin equipo declarado se considera realizable (no bloquear por dato
    ausente); con equipo declarado, debe existir en el perfil.
    """
    options = equipment_options(equipment)
    if not options:
        return True
    have = {_norm(item) for item in available}
    return any(option in have for option in options)


def location_equipment(conn, location_id: str) -> list[str]:
    return [
        row["equipment"]
        for row in conn.execute(
            "SELECT equipment FROM location_equipment "
            "WHERE location_id = ? ORDER BY equipment",
            (location_id,),
        ).fetchall()
    ]


def serialize_location(conn, row) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "slug": row["slug"],
        "is_active": bool(row["is_active"]),
        "equipment": location_equipment(conn, row["id"]),
    }


def list_locations(conn, user_id: str) -> list[dict]:
    ensure_locations(conn, user_id)
    rows = conn.execute(
        "SELECT * FROM locations WHERE user_id = ? ORDER BY name", (user_id,)
    ).fetchall()
    return [serialize_location(conn, row) for row in rows]


def resolve_location(conn, user_id: str, ref: str | None = None):
    """Ubicación por id o slug; sin ref, la activa del usuario."""
    ensure_locations(conn, user_id)
    if ref:
        return conn.execute(
            "SELECT * FROM locations WHERE user_id = ? AND (id = ? OR slug = ?)",
            (user_id, ref, _norm(ref)),
        ).fetchone()
    return conn.execute(
        "SELECT * FROM locations WHERE user_id = ? AND is_active = 1",
        (user_id,),
    ).fetchone()


def set_active_location(conn, user_id: str, location_id: str) -> None:
    conn.execute(
        "UPDATE locations SET is_active = 0 WHERE user_id = ?", (user_id,)
    )
    conn.execute(
        "UPDATE locations SET is_active = 1, updated_at = CURRENT_TIMESTAMP "
        "WHERE user_id = ? AND id = ?",
        (user_id, location_id),
    )


def location_for(conn, user_id, location=None, location_id=None,
                 plan_id=None, workout_id=None):
    """Ubicación efectiva: plan/entreno > parámetro > ubicación activa.

    Devuelve (fila_ubicación | None, filtrar: bool). Solo se filtra por
    material en ubicaciones restrictivas (Librilla): Aljucer es el perfil
    completo y no filtra nada, para no cambiar el contrato histórico de
    sustituciones (que marca el equipo no disponible en vez de ocultarlo)
    ni esconder ejercicios cuyo equipo entró en el catálogo después de
    sembrar el perfil.
    """
    ref = location_id or location
    if plan_id:
        row = conn.execute(
            "SELECT location_id FROM workout_plans WHERE id = ? AND user_id = ?",
            (plan_id, user_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Plan no encontrado")
        if row["location_id"]:
            ref = row["location_id"]
    if workout_id:
        row = conn.execute(
            "SELECT location_id, plan_id FROM workout_logs "
            "WHERE id = ? AND user_id = ?",
            (workout_id, user_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "Entrenamiento no encontrado")
        if row["location_id"]:
            ref = row["location_id"]
        elif row["plan_id"]:
            plan = conn.execute(
                "SELECT location_id FROM workout_plans WHERE id = ?",
                (row["plan_id"],),
            ).fetchone()
            if plan and plan["location_id"]:
                ref = plan["location_id"]
    location_row = resolve_location(conn, user_id, ref)
    if ref and location_row is None:
        raise HTTPException(404, "Ubicación no encontrada")
    filtrar = location_row is not None and location_row["slug"] != "aljucer"
    return location_row, filtrar
