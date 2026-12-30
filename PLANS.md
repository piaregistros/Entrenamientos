# Planes de entreno por agente

Sócrates/Muse es el entrenador principal de Pablo. El agente
**Entrenador** es respaldo: solo planifica si no hay plan del día.

## Flujo de un agente

1. `GET /api/plans/today` (opcional `?date=YYYY-MM-DD`).
   - Devuelve el plan activo (`planned`/`in_progress`) o el ya
     `completed` de hoy.
   - Si devuelve `null`, no hay plan: el respaldo puede crear uno.
2. `POST /api/plans` con fecha, ubicación, rutina o ejercicios
   (series/reps —`8`, `"8-10"` o `"40s"`—/peso/RPE/RIR), notas.
   - Un solo plan activo por usuario y día (índice único parcial).
     El segundo intento recibe **409** con `detail.existing_plan`:
     no se duplica nunca, ni en carrera entre agentes.
3. Pablo lo ve en la tarjeta **Entreno de hoy** (`/planes-hoy`) y lo
   inicia con un toque: `POST /api/plans/{id}/start` crea el workout
   `in_progress` enlazado (`workout_logs.plan_id`), idempotente.
   Al completar/cancelar el workout (`PUT /api/workouts/{id}`) el plan
   pasa a `completed`/`cancelled`. También hay
   `POST /api/plans/{id}/complete|cancel`, `PATCH`/`DELETE`
   (solo en `planned`) y `GET /api/plans?date=&status=`.

## Ubicaciones y material

- **Aljucer**: perfil completo (migración: equipo canónico + todo el
  equipo que ya hubiera en el catálogo de ejercicios; queda activa).
- **Librilla**: solo **barra de dominadas** (literal: ni peso corporal;
  editable si Pablo quiere otra cosa).
- `GET /api/locations`, `PUT /api/locations/{slug|id}/equipment`,
  `POST /api/locations/active` (`{"location":"librilla"}`).
  (`/api/user-equipment` es otra cosa: familias no disponibles del
  gimnasio; su contrato no cambia. El perfil Aljucer se siembra con el
  perfil completo menos lo marcado unavailable ahí.)
- Las sustituciones usan la ubicación del plan/entreno, o la activa:
  `GET /api/exercises/{id}/substitutions?user_id=&location=librilla`
  (o `plan_id=` / `workout_id=`), igual en
  `GET /api/routines/{id}/with-last-performance`. Sustituir en un
  entreno en curso un ejercicio sin material en su ubicación → 422.
- En el plan, cada ejercicio de catálogo lleva `equipment_available`
  según la ubicación del plan (avisa, no bloquea: se puede planificar
  por nombre libre, p. ej. "Dominadas").

## Autoría: created_by / updated_by

Valores: `pablo`, `muse` (Sócrates), `entrenador`. Están en planes,
workouts y progress-notes, y se devuelven en la API y en la tarjeta
("Planificado por …"). El plan además expone `origin` = `created_by`.

Mecanismo y confianza (ver `app/actors.py`):

- El Hub Cainca valida el token de cada agente y reenvía con
  `Authorization: Bearer <ENTRENOS_HUB_TOKEN>` (sin CSRF, solo red
  privada; ver HUB-TOKEN.md) y `X-Agent-Id: muse|entrenador`.
- La cabecera de agente SOLO se honra en petición hub válida
  (`hub_token.peticion_hub`): `X-Agent-Id` primero, luego `X-Agent` /
  `X-Created-By` por compatibilidad. Alias: socrates→muse,
  grok→entrenador. No existe ENTRENOS_TRUST_AGENT_HEADER.
- Una sesión normal de navegador no puede suplantar a un agente con la
  cabecera, y el `created_by`/`origin` del cuerpo JSON se ignora
  siempre. Sin cabecera de agente, el actor es el usuario de la sesión
  (Pablo), que sigue necesitando `X-CSRF-Token` en los POST.

## Lesiones a respetar al planificar

- Flexor de cadera izquierdo: **sin sentadilla profunda** (la API lo
  rechaza con 422 si un ejercicio se llama así).
- SLAP grado 2, hombro derecho: seguir las contraindicaciones ya
  sembradas en los ejercicios de empuje/hombro (agarre neutro, rango
  cómodo, sin forzar amplitud). No se han creado planes semilla.
