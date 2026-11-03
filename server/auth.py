"""Acceso: perfiles sin contraseña y un modo administrador con contraseña.

Cómo funciona:
- Los perfiles son fijos (USUARIOS en .env). Cada persona entra tocando su nombre, sin contraseña.
  El nombre solo sirve para saber quién lanzó cada investigación y cuánto gastó.
- Solo el perfil administrador (ADMIN, por defecto el primero) puede pasar a «modo administrador»,
  y para eso sí pide contraseña: la de CLAVE_ADMIN en .env / en el hosting o, si no hay, la que ese
  perfil tenía guardada de antes.
- Tras 5 intentos fallidos, el modo administrador queda bloqueado 15 minutos.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

INTENTOS_MAX = 5
BLOQUEO = timedelta(minutes=15)
_N, _R, _P = 2 ** 14, 8, 1


def hash_clave(clave: str) -> str:
    sal = secrets.token_bytes(16)
    h = hashlib.scrypt(clave.encode("utf-8"), salt=sal, n=_N, r=_R, p=_P, dklen=32)
    return f"scrypt${_N}${_R}${_P}${sal.hex()}${h.hex()}"


def verificar_clave(clave: str, guardado: str | None) -> bool:
    if not guardado:
        return False
    try:
        _, n, r, p, sal, h = guardado.split("$")
        calc = hashlib.scrypt(clave.encode("utf-8"), salt=bytes.fromhex(sal), n=int(n), r=int(r), p=int(p),
                              dklen=len(bytes.fromhex(h)))
        return hmac.compare_digest(calc.hex(), h)
    except (ValueError, TypeError):
        return False


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


class ErrorAcceso(Exception):
    def __init__(self, mensaje: str, codigo: int = 401):
        super().__init__(mensaje)
        self.mensaje, self.codigo = mensaje, codigo


class Accesos:
    def __init__(self, db, perfiles, admin: str, clave_admin: str = ""):
        self.db = db
        self.perfiles = list(perfiles)
        self.admin = admin
        # La de .env se guarda solo como hash en memoria: nunca se escribe en la base.
        self._hash_env = hash_clave(clave_admin) if clave_admin else ""

    def estado_perfiles(self) -> list[dict]:
        return [{"nombre": n, "admin": n == self.admin} for n in self.perfiles]

    def ingresar(self, nombre: str) -> None:
        if nombre not in self.perfiles:
            raise ErrorAcceso("Ese perfil no existe.", 404)
        self.db.guardar_usuario(nombre, ultimo_ingreso=_ahora().isoformat(timespec="seconds"))

    def admin_configurado(self) -> bool:
        return bool(self._hash_env or (self.db.usuario(self.admin) or {}).get("clave_hash"))

    def entrar_admin(self, nombre: str, clave: str) -> None:
        if nombre != self.admin:
            raise ErrorAcceso("Solo el perfil administrador puede entrar en este modo.", 403)
        u = self.db.usuario(nombre) or {}
        hasta = u.get("bloqueado_hasta")
        if hasta and datetime.fromisoformat(hasta) > _ahora():
            minutos = max(1, int((datetime.fromisoformat(hasta) - _ahora()).total_seconds() // 60) + 1)
            raise ErrorAcceso(f"Demasiados intentos fallidos. Prueba de nuevo en {minutos} min.", 429)
        guardado = self._hash_env or u.get("clave_hash")
        if not guardado:
            raise ErrorAcceso("Todavía no hay contraseña de administrador. Agrégala como CLAVE_ADMIN en el "
                              "archivo .env (o en las variables del hosting) y reinicia la app.", 409)
        if not verificar_clave(clave or "", guardado):
            intentos = int(u.get("intentos") or 0) + 1
            campos = {"intentos": intentos}
            if intentos >= INTENTOS_MAX:
                campos.update(intentos=0, bloqueado_hasta=(_ahora() + BLOQUEO).isoformat(timespec="seconds"))
            self.db.guardar_usuario(nombre, **campos)
            raise ErrorAcceso("Contraseña incorrecta.")
        self.db.guardar_usuario(nombre, intentos=0, bloqueado_hasta=None)


def secreto_persistente(db, clave: str, generar) -> str:
    """Lee un secreto de la base o lo genera y lo guarda (sirve igual en local y en el hosting)."""
    valor = db.get_setting(clave)
    if not valor:
        valor = generar()
        db.set_setting(clave, valor)
    return valor
