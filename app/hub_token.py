"""Acceso interno de Hub Cainca a Entrenos mediante ENTRENOS_HUB_TOKEN (opcional).

- Solo por cabecera `Authorization: Bearer <token>`, comparado en tiempo constante.
- Solo desde IPs privadas (loopback, LAN, Tailscale). Desde otra IP: 403.
- El token actúa como el usuario ENTRENOS_HUB_USER_ID (por defecto, el primer usuario con rol admin;
  si no hay admin, el primer usuario por fecha de creación).
- Las rutas de cuenta, sesión, administración y WebAuthn quedan cerradas para el token (403).
- Si ENTRENOS_HUB_TOKEN no está definido o tiene menos de 24 caracteres, nada cambia.
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import sqlite3

from fastapi import HTTPException, Request, status

log = logging.getLogger("entrenamiento.hub")

LONGITUD_MINIMA = 24

REDES_PERMITIDAS = tuple(
    ipaddress.ip_network(r)
    for r in ("127.0.0.0/8", "::1/128", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12", "100.64.0.0/10")
)

PREFIJOS_BLOQUEADOS = ("/api/auth", "/api/admin", "/api/webauthn", "/api/users")


def token_configurado() -> str:
    token = (os.environ.get("ENTRENOS_HUB_TOKEN") or "").strip()
    if token and len(token) < LONGITUD_MINIMA:
        return ""
    return token


def _bearer(request: Request) -> str:
    cabecera = request.headers.get("authorization", "")
    if cabecera[:7].lower() != "bearer ":
        return ""
    return cabecera[7:].strip()


def ip_privada_permitida(ip: str | None) -> bool:
    if not ip:
        return False
    try:
        direccion = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(direccion, ipaddress.IPv6Address) and direccion.ipv4_mapped:
        direccion = direccion.ipv4_mapped
    return any(direccion in red for red in REDES_PERMITIDAS)


def ruta_bloqueada(path: str) -> bool:
    p = path.rstrip("/") or "/"
    return any(p == pre or p.startswith(pre + "/") for pre in PREFIJOS_BLOQUEADOS)


def peticion_hub(request: Request) -> bool:
    """True si la petición trae un ENTRENOS_HUB_TOKEN válido. Lanza 403 si viene de una IP no permitida."""
    configurado = token_configurado()
    if not configurado:
        return False
    recibido = _bearer(request)
    if not recibido or not hmac.compare_digest(recibido.encode("utf-8"), configurado.encode("utf-8")):
        return False
    ip = request.client.host if request.client else None
    if not ip_privada_permitida(ip):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Hub token not allowed from this network")
    if ruta_bloqueada(request.url.path):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Route not available for hub token")
    return True


def usuario_hub(conn: sqlite3.Connection) -> sqlite3.Row:
    columnas = "id, name, email, role, created_at"
    pedido = (os.environ.get("ENTRENOS_HUB_USER_ID") or "").strip()
    fila = None
    if pedido:
        fila = conn.execute(f"SELECT {columnas} FROM users WHERE id = ?", (pedido,)).fetchone()
        if fila is None:
            log.warning("ENTRENOS_HUB_USER_ID no existe; se usa el usuario por defecto")
    if fila is None:
        fila = conn.execute(
            f"SELECT {columnas} FROM users ORDER BY (role = 'admin') DESC, created_at ASC, id ASC LIMIT 1"
        ).fetchone()
    if fila is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Authentication required")
    return fila
