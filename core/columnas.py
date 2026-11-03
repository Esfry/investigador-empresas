"""Columnas de cada hoja tal como las dejó el administrador: cuáles salen, en qué orden y con qué encabezado.

Por defecto son las de `schemas.py` (el Excel maestro). El administrador puede quitar una columna que ya
no usen, cambiarle el encabezado, moverla o agregar columnas vacías (para que el pegado siga cuadrando si
en la hoja hay una columna que se llena a mano). Afecta la tabla en pantalla, el copiado, el Excel y el CSV.
La investigación sigue buscando lo mismo: solo cambia lo que se muestra y se exporta.
"""
from __future__ import annotations

import json

from .pipeline import columnas_de
from .schemas import Col

PREFIJO_VACIA = "vacia_"
MAX_COLUMNAS = 60


def _clave(bloque: str) -> str:
    return f"columnas:{bloque}"


def por_defecto(bloque: str) -> list[dict]:
    return [{"key": c.key, "label": c.label, "activa": True} for c in columnas_de(bloque)]


def configuracion(db, bloque: str) -> list[dict]:
    """Todas las columnas de la hoja (también las quitadas), en el orden guardado.

    Si la app trae una columna nueva que no estaba en lo guardado, aparece al final y activa.
    """
    originales = {c.key: c.label for c in columnas_de(bloque)}
    try:
        guardado = json.loads(db.get_setting(_clave(bloque)) or "[]")
    except ValueError:
        guardado = []
    out, vistos = [], set()
    for c in guardado if isinstance(guardado, list) else []:
        key = str(c.get("key", ""))
        if key in vistos or not (key in originales or key.startswith(PREFIJO_VACIA)):
            continue
        vistos.add(key)
        out.append({"key": key, "label": str(c.get("label") or originales.get(key) or "")[:120],
                    "activa": bool(c.get("activa", True))})
    out += [{"key": k, "label": lbl, "activa": True} for k, lbl in originales.items() if k not in vistos]
    for c in out:
        c["original"] = originales.get(c["key"], "")
        c["vacia"] = c["key"].startswith(PREFIJO_VACIA)
    return out


def guardar(db, bloque: str, columnas: list[dict]) -> list[dict]:
    originales = {c.key for c in columnas_de(bloque)}
    limpio, vistos = [], set()
    for c in columnas[:MAX_COLUMNAS]:
        key = str(c.get("key", "")).strip()
        if not key or key in vistos or not (key in originales or key.startswith(PREFIJO_VACIA)):
            continue
        vistos.add(key)
        label = " ".join(str(c.get("label", "")).split())[:120]
        limpio.append({"key": key, "label": label, "activa": bool(c.get("activa", True))})
    if not any(c["activa"] for c in limpio):
        raise ValueError("Deja al menos una columna activa.")
    db.set_setting(_clave(bloque), json.dumps(limpio, ensure_ascii=False))
    return configuracion(db, bloque)


def restaurar(db, bloque: str) -> list[dict]:
    db.set_setting(_clave(bloque), "[]")
    return configuracion(db, bloque)


def efectivas(db, bloque: str) -> list[Col]:
    """Las columnas que salen, en orden, con su encabezado."""
    return [Col(c["key"], c["label"] or c["original"]) for c in configuracion(db, bloque) if c["activa"]]
