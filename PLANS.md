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
- `GET /api/user-equipment`, `PUT /api/user-equipment/{slug|id}`,
  `POST /api/user-equipment/active` (`{"location":"librilla"}`).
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

- La autenticación sigue siendo la sesión propia de la app; el header
  de agente **nunca autentica** (sin sesión, 401).
- `X-Agent: muse|entrenador` (o `X-Created-By`, o `created_by`/`origin`
  en el cuerpo) solo se honra si el servicio declara estar detrás de un
  proxy que sobrescribe ese header y no es alcanzable saltándoselo:
  `ENTRENOS_TRUST_AGENT_HEADER=1`. Es el caso del proxy del Hub Cainca,
  que valida el token del agente y reenvía con la sesión de Pablo.
- Sin esa variable, el header se ignora y el actor sale de la sesión
  (Pablo en su navegador no puede suplantar a un agente, ni al revés).
- Como el resto de POST, con cookie de sesión hace falta el header
  `X-CSRF-Token` (cookie `entrenamiento_csrf`).

Despliegue (cuando Pablo/Grok lo aprueben, no hecho en esta rama):
poner `ENTRENOS_TRUST_AGENT_HEADER=1` en CT105 solo si el Hub es la
única vía de entrada de agentes y sobrescribe `X-Agent`; la migración
corre sola al arrancar (`init_db`) o en el primer uso de estos
endpoints.

## Lesiones a respetar al planificar

- Flexor de cadera izquierdo: **sin sentadilla profunda** (la API lo
  rechaza con 422 si un ejercicio se llama así).
- SLAP grado 2, hombro derecho: seguir las contraindicaciones ya
  sembradas en los ejercicios de empuje/hombro (agarre neutro, rango
  cómodo, sin forzar amplitud). No se han creado planes semilla.
