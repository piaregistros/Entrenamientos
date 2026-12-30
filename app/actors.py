"""Atribución de autoría (created_by / updated_by) por agente.

Actores conocidos: ``pablo`` (la persona), ``muse`` (Sócrates, entrenador
principal) y ``entrenador`` (agente de respaldo).

Cómo llega el actor
-------------------
1. La autenticación sigue siendo la propia de la app (cookie de sesión).
   El header de agente NUNCA autentica: sin sesión válida, 401 igual que
   siempre. Solo sirve para atribuir quién creó/editó algo cuando la
   petición ya viene autenticada (p. ej. el proxy del Hub Cainca, que
   valida el token del agente y reenvía con la sesión de Pablo).
2. El header ``X-Agent`` (o ``X-Created-By``) solo se honra si el
   despliegue declara que está detrás de un proxy que lo sobrescribe y
   que la app no es alcanzable directamente saltándose ese proxy:
   ``ENTRENOS_TRUST_AGENT_HEADER=1`` en el entorno del servicio.
   Sin esa variable el header se ignora (cualquiera con sesión podría
   suplantar la atribución de otro agente) y el actor se deriva del
   usuario de la sesión.
3. El campo ``created_by``/``origin`` del cuerpo JSON sigue la misma
   regla: solo se honra con el proxy de confianza activado.

Alias aceptados: socrates/sócrates -> muse, grok -> entrenador.
"""
from __future__ import annotations

import os
import unicodedata

ACTORS = ("pablo", "muse", "entrenador")
_ALIASES = {"socrates": "muse", "grok": "entrenador"}


def normalize_actor(value: str | None) -> str | None:
    if not value:
        return None
    text = unicodedata.normalize("NFKD", str(value).strip().lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = _ALIASES.get(text, text)
    return text if text in ACTORS else None


def trust_agent_header() -> bool:
    return os.environ.get("ENTRENOS_TRUST_AGENT_HEADER", "").strip() in {
        "1",
        "true",
        "yes",
    }


def resolve_actor(request, current_user, body_actor: str | None = None) -> str:
    """Actor efectivo para created_by/updated_by de esta petición."""
    if trust_agent_header():
        for header in ("x-agent", "x-created-by"):
            actor = normalize_actor(request.headers.get(header)) if request else None
            if actor:
                return actor
        actor = normalize_actor(body_actor)
        if actor:
            return actor
    # Sin proxy de confianza: manda la sesión. Pablo es el dueño; otro
    # usuario autenticado se atribuye a sí mismo (no se inventa agente).
    name = ""
    try:
        name = (current_user["name"] or "").strip().lower()
    except Exception:
        pass
    return normalize_actor(name) or name or "pablo"
