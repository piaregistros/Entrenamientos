"""Material por ubicación (Aljucer completo / Librilla solo dominadas)."""
from __future__ import annotations

import re
import unicodedata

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
        row = conn.execute(
            "SELECT * FROM locations WHERE user_id = ? AND (id = ? OR slug = ?)",
            (user_id, ref, _norm(ref)),
        ).fetchone()
        return row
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
