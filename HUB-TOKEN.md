# ENTRENOS_HUB_TOKEN — acceso interno de Hub Cainca

Variables opcionales del servicio `entrenamiento-backend` (las que ya use el servicio; ver `systemctl cat entrenamiento-backend`):

- `ENTRENOS_HUB_TOKEN`: token Bearer (mínimo 24 caracteres). Vacío = función desactivada.
- `ENTRENOS_HUB_USER_ID`: usuario con el que actúa el hub. Vacío = primer usuario con rol `admin`; si no hay admin, el primer usuario por fecha de creación.

Reglas:

- Solo cabecera `Authorization: Bearer <token>`, comparación en tiempo constante.
- Solo desde 127.0.0.0/8, ::1, 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12 y 100.64.0.0/10 (Tailscale). Otra IP: 403.
- Sin cookie CSRF para el token. Las sesiones de navegador siguen exigiendo cookie + `X-CSRF-Token`.
- Cerradas para el token (403): `/api/auth/*`, `/api/admin/*`, `/api/webauthn/*`, `/api/users`.

Nota: en `prod/2026-11-12` no existen POST/PUT/DELETE de rutinas ni PUT/DELETE de ejercicios (llegaron en la fase 7). Si `deploy/2026-11-12` del CT 105 las incluye, el token también sirve para ellas.

## Autoría de agente (planes)

Con el token válido, el Hub puede mandar `X-Agent-Id: muse|entrenador`
(alias socrates→muse, grok→entrenador) y Entrenos lo usa como
`created_by`/`updated_by` en planes, workouts y progress-notes.
Sin token hub la cabecera se ignora: una sesión normal no puede
suplantar a un agente. Ver PLANS.md.
