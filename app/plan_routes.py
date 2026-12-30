"""Entreno planificado del día + material por ubicación.

Regla de agentes: Sócrates/Muse es el entrenador principal; el agente
"Entrenador" es respaldo y solo planifica si no hay plan del día
(``GET /api/plans/today`` -> null). El índice único parcial garantiza un
solo plan activo por usuario y día: el segundo intento recibe 409 con el
plan existente, nunca un duplicado.

Lesiones de Pablo a respetar al planificar (ver PLANS.md): flexor de
cadera izquierdo (sin sentadilla profunda) y SLAP grado 2 en hombro
derecho (las contraindicaciones de las semillas ya lo cubren).
"""
from __future__ import annotations

import re
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .actors import resolve_actor
from .auth import get_authenticated_user, resolve_target_user
from .database import get_connection, init_db
from .locations import (
    equipment_available,
    list_locations,
    location_equipment,
    resolve_location,
    serialize_location,
    set_active_location,
)

router = APIRouter(tags=["plans"])


def _ensure_schema() -> None:
    # Idempotente; mismo patrón que diet/activity (init perezoso).
    init_db()


# ---------------------------------------------------------------- modelos

class PlanExerciseIn(BaseModel):
    exercise_id: str | None = None
    name: str | None = None
    sets: int | None = Field(default=None, ge=1, le=20)
    reps: int | str | None = None
    rep_min: int | None = Field(default=None, ge=1, le=500)
    rep_max: int | None = Field(default=None, ge=1, le=500)
    weight_kg: float | None = Field(default=None, ge=0)
    rpe: float | None = Field(default=None, ge=1, le=10)
    rir: int | None = Field(default=None, ge=0, le=10)
    rest_seconds: int | None = Field(default=None, ge=0, le=3600)
    notes: str | None = None


class PlanIn(BaseModel):
    user_id: str | None = None
    date: str | None = None
    location_id: str | None = None
    location: str | None = None  # slug: aljucer | librilla
    routine_id: str | None = None
    title: str | None = None
    notes: str | None = None
    exercises: list[PlanExerciseIn] = []
    created_by: str | None = None
    origin: str | None = None


class PlanPatch(BaseModel):
    date: str | None = None
    location_id: str | None = None
    location: str | None = None
    routine_id: str | None = None
    title: str | None = None
    notes: str | None = None
    exercises: list[PlanExerciseIn] | None = None
    created_by: str | None = None
    origin: str | None = None


class EquipmentIn(BaseModel):
    equipment: list[str]


class ActiveLocationIn(BaseModel):
    location_id: str | None = None
    location: str | None = None


# ---------------------------------------------------------------- helpers

def _valid_date(value: str | None) -> str:
    day = value or date.today().isoformat()
    try:
        return date.fromisoformat(day).isoformat()
    except ValueError:
        raise HTTPException(400, "La fecha debe tener formato YYYY-MM-DD")


def _parse_reps(item: PlanExerciseIn) -> tuple[int | None, int | None, str | None]:
    if item.rep_min is not None or item.rep_max is not None:
        lo = item.rep_min if item.rep_min is not None else item.rep_max
        hi = item.rep_max if item.rep_max is not None else item.rep_min
        return lo, hi, None
    if isinstance(item.reps, int):
        return item.reps, item.reps, None
    if isinstance(item.reps, str) and item.reps.strip():
        match = re.fullmatch(r"(\d+)\s*[-–]\s*(\d+)", item.reps.strip())
        if match:
            return int(match.group(1)), int(match.group(2)), None
        if item.reps.strip().isdigit():
            value = int(item.reps.strip())
            return value, value, None
        return None, None, item.reps.strip()  # p. ej. "30s", "al fallo"
    return None, None, None


def _serialize_plan(conn, row) -> dict:
    location = None
    available: list[str] = []
    if row["location_id"]:
        loc = conn.execute(
            "SELECT * FROM locations WHERE id = ?", (row["location_id"],)
        ).fetchone()
        if loc:
            location = serialize_location(conn, loc)
            available = location["equipment"]
    exercises = []
    for ex in conn.execute(
        """
        SELECT pe.*, e.name AS catalog_name, e.equipment AS catalog_equipment
        FROM workout_plan_exercises pe
        LEFT JOIN exercises e ON e.id = pe.exercise_id
        WHERE pe.plan_id = ? ORDER BY pe."order"
        """,
        (row["id"],),
    ).fetchall():
        reps = ex["reps_text"]
        if reps is None and ex["rep_min"] is not None:
            reps = (
                ex["rep_min"]
                if ex["rep_min"] == ex["rep_max"]
                else f"{ex['rep_min']}-{ex['rep_max']}"
            )
        exercises.append(
            {
                "id": ex["id"],
                "exercise_id": ex["exercise_id"],
                "name": ex["name"] or ex["catalog_name"],
                "order": ex["order"],
                "sets": ex["sets"],
                "reps": reps,
                "rep_min": ex["rep_min"],
                "rep_max": ex["rep_max"],
                "weight_kg": ex["weight_kg"],
                "rpe": ex["rpe"],
                "rir": ex["rir"],
                "rest_seconds": ex["rest_seconds"],
                "notes": ex["notes"],
                "equipment": ex["catalog_equipment"],
                "equipment_available": equipment_available(
                    ex["catalog_equipment"], available
                )
                if location
                else None,
            }
        )
    routine_name = None
    if row["routine_id"]:
        routine = conn.execute(
            "SELECT name FROM routines WHERE id = ?", (row["routine_id"],)
        ).fetchone()
        routine_name = routine["name"] if routine else None
    return {
        "id": row["id"],
        "user_id": row["user_id"],
        "date": row["date"],
        "status": row["status"],
        "title": row["title"],
        "notes": row["notes"],
        "routine_id": row["routine_id"],
        "routine_name": routine_name,
        "location": location,
        "location_id": row["location_id"],
        "workout_log_id": row["workout_log_id"],
        "exercises": exercises,
        "created_by": row["created_by"],
        "updated_by": row["updated_by"],
        "origin": row["created_by"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _get_plan_row(conn, plan_id: str, user_id: str):
    row = conn.execute(
        "SELECT * FROM workout_plans WHERE id = ? AND user_id = ?",
        (plan_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Plan no encontrado")
    return row


def _resolve_plan_location(conn, user_id, location_id, location_slug):
    ref = location_id or location_slug
    row = resolve_location(conn, user_id, ref)
    if ref and row is None:
        raise HTTPException(404, "Ubicación no encontrada")
    return row


def _validate_exercises(conn, exercises: list[PlanExerciseIn]) -> None:
    for item in exercises:
        if not item.exercise_id and not (item.name or "").strip():
            raise HTTPException(
                422, "Cada ejercicio necesita exercise_id o name"
            )
        name = (item.name or "").strip().lower()
        if item.exercise_id:
            row = conn.execute(
                "SELECT name FROM exercises WHERE id = ? AND is_active = 1",
                (item.exercise_id,),
            ).fetchone()
            if row is None:
                raise HTTPException(404, "Ejercicio no encontrado")
            name = name or row["name"].lower()
        # Flexor de cadera izquierdo: sin sentadilla profunda.
        if "sentadilla profunda" in name:
            raise HTTPException(
                422,
                "Sentadilla profunda no permitida (flexor de cadera izquierdo)",
            )


def _insert_exercises(conn, plan_id: str, exercises: list[PlanExerciseIn]) -> None:
    for index, item in enumerate(exercises, start=1):
        rep_min, rep_max, reps_text = _parse_reps(item)
        conn.execute(
            """
            INSERT INTO workout_plan_exercises
                (id, plan_id, exercise_id, name, "order", sets, rep_min,
                 rep_max, reps_text, weight_kg, rpe, rir, rest_seconds, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                plan_id,
                item.exercise_id,
                (item.name or "").strip() or None,
                index,
                item.sets,
                rep_min,
                rep_max,
                reps_text,
                item.weight_kg,
                item.rpe,
                item.rir,
                item.rest_seconds,
                item.notes,
            ),
        )


def _active_plan(conn, user_id: str, day: str):
    return conn.execute(
        """
        SELECT * FROM workout_plans
        WHERE user_id = ? AND date = ? AND status IN ('planned', 'in_progress')
        ORDER BY created_at DESC LIMIT 1
        """,
        (user_id, day),
    ).fetchone()


# ---------------------------------------------------------------- planes

@router.post("/api/plans", status_code=201)
def create_plan(
    body: PlanIn,
    request: Request,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    user_id = resolve_target_user(current_user, body.user_id)
    day = _valid_date(body.date)
    actor = resolve_actor(request, current_user, body.created_by or body.origin)
    conn = get_connection()
    try:
        location = _resolve_plan_location(
            conn, user_id, body.location_id, body.location
        )
        if body.routine_id:
            routine = conn.execute(
                "SELECT id FROM routines WHERE id = ? AND user_id = ? AND is_active = 1",
                (body.routine_id, user_id),
            ).fetchone()
            if routine is None:
                raise HTTPException(404, "Rutina no encontrada para este usuario")
        _validate_exercises(conn, body.exercises)
        existing = _active_plan(conn, user_id, day)
        if existing is not None:
            raise HTTPException(
                409,
                {
                    "message": "Ya hay un plan activo para ese día",
                    "existing_plan": _serialize_plan(conn, existing),
                },
            )
        plan_id = str(uuid.uuid4())
        try:
            conn.execute(
                """
                INSERT INTO workout_plans
                    (id, user_id, date, location_id, routine_id, title,
                     status, notes, created_by, updated_by)
                VALUES (?, ?, ?, ?, ?, ?, 'planned', ?, ?, ?)
                """,
                (
                    plan_id,
                    user_id,
                    day,
                    location["id"] if location else None,
                    body.routine_id,
                    body.title,
                    body.notes,
                    actor,
                    actor,
                ),
            )
        except sqlite3.IntegrityError:
            conn.rollback()
            existing = _active_plan(conn, user_id, day)
            raise HTTPException(
                409,
                {
                    "message": "Ya hay un plan activo para ese día",
                    "existing_plan": _serialize_plan(conn, existing)
                    if existing
                    else None,
                },
            )
        _insert_exercises(conn, plan_id, body.exercises)
        conn.commit()
        return _serialize_plan(conn, _get_plan_row(conn, plan_id, user_id))
    finally:
        conn.close()


@router.get("/api/plans/today")
def plan_today(
    date: str | None = None,
    user_id: str | None = None,
    current_user=Depends(get_authenticated_user),
):
    """Plan del día o null. Si es null, el respaldo puede planificar."""
    _ensure_schema()
    target = resolve_target_user(current_user, user_id)
    day = _valid_date(date)
    conn = get_connection()
    try:
        row = _active_plan(conn, target, day)
        if row is None:
            # Ya entrenado hoy: se devuelve el completado para que el
            # agente de respaldo no planifique otro encima.
            row = conn.execute(
                """
                SELECT * FROM workout_plans
                WHERE user_id = ? AND date = ? AND status = 'completed'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (target, day),
            ).fetchone()
        return _serialize_plan(conn, row) if row else None
    finally:
        conn.close()


@router.get("/api/plans")
def list_plans(
    date: str | None = None,
    status: str | None = None,
    user_id: str | None = None,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    target = resolve_target_user(current_user, user_id)
    conn = get_connection()
    try:
        query = "SELECT * FROM workout_plans WHERE user_id = ?"
        params: list = [target]
        if date:
            query += " AND date = ?"
            params.append(_valid_date(date))
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY date DESC, created_at DESC"
        rows = conn.execute(query, params).fetchall()
        return [_serialize_plan(conn, row) for row in rows]
    finally:
        conn.close()


@router.get("/api/plans/{plan_id}")
def get_plan(plan_id: str, current_user=Depends(get_authenticated_user)):
    _ensure_schema()
    conn = get_connection()
    try:
        return _serialize_plan(
            conn, _get_plan_row(conn, plan_id, current_user["id"])
            if current_user["role"] != "admin"
            else _get_plan_any(conn, plan_id)
        )
    finally:
        conn.close()


def _get_plan_any(conn, plan_id: str):
    row = conn.execute(
        "SELECT * FROM workout_plans WHERE id = ?", (plan_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Plan no encontrado")
    return row


@router.patch("/api/plans/{plan_id}")
def patch_plan(
    plan_id: str,
    body: PlanPatch,
    request: Request,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    actor = resolve_actor(request, current_user, body.created_by or body.origin)
    conn = get_connection()
    try:
        row = _get_plan_row(conn, plan_id, current_user["id"]) \
            if current_user["role"] != "admin" else _get_plan_any(conn, plan_id)
        if row["status"] != "planned":
            raise HTTPException(409, "Solo se puede editar un plan en estado planned")
        day = _valid_date(body.date) if body.date else row["date"]
        if day != row["date"]:
            existing = _active_plan(conn, row["user_id"], day)
            if existing is not None and existing["id"] != plan_id:
                raise HTTPException(
                    409,
                    {
                        "message": "Ya hay un plan activo para ese día",
                        "existing_plan": _serialize_plan(conn, existing),
                    },
                )
        location_id = row["location_id"]
        if body.location_id or body.location:
            location = _resolve_plan_location(
                conn, row["user_id"], body.location_id, body.location
            )
            location_id = location["id"] if location else None
        if body.exercises is not None:
            _validate_exercises(conn, body.exercises)
        conn.execute(
            """
            UPDATE workout_plans
            SET date = ?, location_id = ?, routine_id = ?, title = ?,
                notes = ?, updated_by = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (
                day,
                location_id,
                body.routine_id if body.routine_id is not None else row["routine_id"],
                body.title if body.title is not None else row["title"],
                body.notes if body.notes is not None else row["notes"],
                actor,
                plan_id,
            ),
        )
        if body.exercises is not None:
            conn.execute(
                "DELETE FROM workout_plan_exercises WHERE plan_id = ?", (plan_id,)
            )
            _insert_exercises(conn, plan_id, body.exercises)
        conn.commit()
        return _serialize_plan(conn, _get_plan_any(conn, plan_id))
    finally:
        conn.close()


@router.delete("/api/plans/{plan_id}")
def delete_plan(
    plan_id: str, current_user=Depends(get_authenticated_user)
):
    _ensure_schema()
    conn = get_connection()
    try:
        row = _get_plan_row(conn, plan_id, current_user["id"]) \
            if current_user["role"] != "admin" else _get_plan_any(conn, plan_id)
        if row["status"] not in ("planned", "cancelled"):
            raise HTTPException(
                409, "Solo se puede borrar un plan planned o cancelled"
            )
        conn.execute("DELETE FROM workout_plans WHERE id = ?", (plan_id,))
        conn.commit()
        return {"ok": True, "id": plan_id}
    finally:
        conn.close()


@router.post("/api/plans/{plan_id}/start")
def start_plan(
    plan_id: str,
    request: Request,
    current_user=Depends(get_authenticated_user),
):
    """Un toque: crea el workout in_progress enlazado al plan (idempotente)."""
    _ensure_schema()
    actor = resolve_actor(request, current_user)
    conn = get_connection()
    try:
        row = _get_plan_row(conn, plan_id, current_user["id"]) \
            if current_user["role"] != "admin" else _get_plan_any(conn, plan_id)
        if row["status"] == "in_progress" and row["workout_log_id"]:
            return {
                "plan": _serialize_plan(conn, row),
                "workout_id": row["workout_log_id"],
                "status": "in_progress",
                "existing": True,
            }
        if row["status"] != "planned":
            raise HTTPException(
                409, f"No se puede iniciar un plan en estado {row['status']}"
            )
        other = conn.execute(
            """
            SELECT id FROM workout_logs
            WHERE user_id = ? AND status = 'in_progress'
            ORDER BY date DESC LIMIT 1
            """,
            (row["user_id"],),
        ).fetchone()
        if other is not None:
            raise HTTPException(
                409,
                {
                    "message": "Ya hay un entrenamiento en curso",
                    "existing_workout_id": other["id"],
                },
            )
        workout_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn.execute(
            """
            INSERT INTO workout_logs
                (id, user_id, routine_id, date, notes, status, plan_id,
                 location_id, created_by, updated_by)
            VALUES (?, ?, ?, ?, ?, 'in_progress', ?, ?, ?, ?)
            """,
            (
                workout_id,
                row["user_id"],
                row["routine_id"],
                now,
                row["notes"],
                plan_id,
                row["location_id"],
                actor,
                actor,
            ),
        )
        conn.execute(
            """
            UPDATE workout_plans
            SET status = 'in_progress', workout_log_id = ?, updated_by = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (workout_id, actor, plan_id),
        )
        conn.commit()
        return {
            "plan": _serialize_plan(conn, _get_plan_any(conn, plan_id)),
            "workout_id": workout_id,
            "status": "in_progress",
            "existing": False,
        }
    finally:
        conn.close()


@router.post("/api/plans/{plan_id}/cancel")
def cancel_plan(
    plan_id: str,
    request: Request,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    actor = resolve_actor(request, current_user)
    conn = get_connection()
    try:
        row = _get_plan_row(conn, plan_id, current_user["id"]) \
            if current_user["role"] != "admin" else _get_plan_any(conn, plan_id)
        if row["status"] not in ("planned", "in_progress"):
            raise HTTPException(
                409, f"No se puede cancelar un plan en estado {row['status']}"
            )
        conn.execute(
            """
            UPDATE workout_plans SET status = 'cancelled', updated_by = ?,
                updated_at = CURRENT_TIMESTAMP WHERE id = ?
            """,
            (actor, plan_id),
        )
        if row["workout_log_id"]:
            conn.execute(
                """
                UPDATE workout_logs SET status = 'cancelled', updated_by = ?
                WHERE id = ? AND status = 'in_progress'
                """,
                (actor, row["workout_log_id"]),
            )
        conn.commit()
        return _serialize_plan(conn, _get_plan_any(conn, plan_id))
    finally:
        conn.close()


@router.post("/api/plans/{plan_id}/complete")
def complete_plan(
    plan_id: str,
    request: Request,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    actor = resolve_actor(request, current_user)
    conn = get_connection()
    try:
        row = _get_plan_row(conn, plan_id, current_user["id"]) \
            if current_user["role"] != "admin" else _get_plan_any(conn, plan_id)
        if row["status"] == "completed":
            return _serialize_plan(conn, row)
        if row["status"] != "in_progress":
            raise HTTPException(
                409, "Solo se completa un plan in_progress (inícialo primero)"
            )
        conn.execute(
            """
            UPDATE workout_plans SET status = 'completed', updated_by = ?,
                updated_at = CURRENT_TIMESTAMP WHERE id = ?
            """,
            (actor, plan_id),
        )
        if row["workout_log_id"]:
            conn.execute(
                """
                UPDATE workout_logs SET status = 'completed', updated_by = ?
                WHERE id = ? AND status = 'in_progress'
                """,
                (actor, row["workout_log_id"]),
            )
        conn.commit()
        return _serialize_plan(conn, _get_plan_any(conn, plan_id))
    finally:
        conn.close()


# ------------------------------------------------------- material/ubicación

@router.get("/api/user-equipment")
def get_user_equipment(
    user_id: str | None = None,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    target = resolve_target_user(current_user, user_id)
    conn = get_connection()
    try:
        locations = list_locations(conn, target)
        conn.commit()
        active = next((loc for loc in locations if loc["is_active"]), None)
        return {"locations": locations, "active_location": active}
    finally:
        conn.close()


@router.put("/api/user-equipment/{location_ref}")
def put_user_equipment(
    location_ref: str,
    body: EquipmentIn,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    conn = get_connection()
    try:
        location = resolve_location(conn, current_user["id"], location_ref)
        if location is None:
            raise HTTPException(404, "Ubicación no encontrada")
        equipment = list(
            dict.fromkeys(item.strip() for item in body.equipment if item.strip())
        )
        conn.execute(
            "DELETE FROM location_equipment WHERE location_id = ?",
            (location["id"],),
        )
        for item in equipment:
            conn.execute(
                "INSERT INTO location_equipment (location_id, equipment) "
                "VALUES (?, ?)",
                (location["id"], item),
            )
        conn.execute(
            "UPDATE locations SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (location["id"],),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM locations WHERE id = ?", (location["id"],)
        ).fetchone()
        return serialize_location(conn, row)
    finally:
        conn.close()


@router.post("/api/user-equipment/active")
def post_active_location(
    body: ActiveLocationIn,
    current_user=Depends(get_authenticated_user),
):
    _ensure_schema()
    conn = get_connection()
    try:
        location = resolve_location(
            conn, current_user["id"], body.location_id or body.location
        )
        if location is None:
            raise HTTPException(404, "Ubicación no encontrada")
        set_active_location(conn, current_user["id"], location["id"])
        conn.commit()
        row = conn.execute(
            "SELECT * FROM locations WHERE id = ?", (location["id"],)
        ).fetchone()
        return serialize_location(conn, row)
    finally:
        conn.close()


# ------------------------------------------------------------------- app

@router.get("/planes-hoy")
def today_page():
    """Tarjeta 'Entreno de hoy' (estilo Cainca), misma sesión de la app."""
    return FileResponse(
        Path(__file__).resolve().parent / "static" / "today.html",
        media_type="text/html",
    )
