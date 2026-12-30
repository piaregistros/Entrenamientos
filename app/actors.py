"""Atribución de autoría (created_by / updated_by) por agente.

Actores conocidos: ``pablo`` (la persona), ``muse`` (Sócrates, entrenador
principal) y ``entrenador`` (agente de respaldo, p. ej. Grok).

Cómo llega el actor
-------------------
El Hub Cainca valida el token de cada agente y reenvía la petición a
Entrenos con ``Authorization: Bearer <ENTRENOS_HUB_TOKEN>`` y la cabecera
``X-Agent-Id`` con el agente que actúa. Por eso la cabecera de agente
SOLO se honra cuando la petición es una petición hub válida
(``hub_token.peticion_hub(request)``: token correcto y red privada).
No existe ninguna variable tipo ENTRENOS_TRUST_AGENT_HEADER: sin token
hub, una sesión normal de navegador no puede suplantar a un agente
poniendo la cabecera, y el ``created_by``/``origin`` del cuerpo JSON se
ignora siempre.

Orden de cabeceras en petición hub: ``X-Agent-Id`` primero; si falta o
no es un actor conocido, ``X-Agent`` y luego ``X-Created-By`` (compat).
Alias: socrates/sócrates -> muse, grok -> entrenador.

Sin cabecera de agente válida, el actor sale del usuario autenticado
(Pablo en su navegador; el usuario hub por defecto también es Pablo).
"""
from __future__ import annotations

import unicodedata

from . import hub_token

ACTORS = ("pablo", "muse", "entrenador")
_ALIASES = {"socrates": "muse", "grok": "entrenador"}
_AGENT_HEADERS = ("x-agent-id", "x-agent", "x-created-by")


def normalize_actor(value: str | None) -> str | None:
    if not value:
        return None
    text = unicodedata.normalize("NFKD", str(value).strip().lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _ALIASES.get(text, text)
    return text if text in ACTORS else None


def resolve_actor(request, current_user) -> str:
    """Actor efectivo para created_by/updated_by de esta petición.

    La cabecera de agente solo cuenta si ``hub_token.peticion_hub``
    confirma el Bearer del Hub (puede lanzar 403 si el token es válido
    pero viene de una red no permitida o a una ruta bloqueada).
    """
    if request is not None and hub_token.peticion_hub(request):
        for header in _AGENT_HEADERS:
            actor = normalize_actor(request.headers.get(header))
            if actor:
                return actor
    # Sesión normal (o hub sin agente): manda el usuario autenticado.
    # Pablo es el dueño; otro usuario se atribuye a sí mismo.
    name = ""
    try:
        name = (current_user["name"] or "").strip().lower()
    except Exception:
        pass
    return normalize_actor(name) or name or "pablo"
