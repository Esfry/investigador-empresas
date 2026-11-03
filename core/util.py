"""Utilidades de texto: normalización, limpieza, JSON tolerante y chequeo de citas."""
from __future__ import annotations

import json
import re
import unicodedata

from .schemas import NO_ENCONTRADO


def norm(s) -> str:
    """Minúsculas, sin tildes ni signos; espacios colapsados."""
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9]+", " ", s.lower())
    return s.strip()


_VACIOS = {
    "", "null", "none", "n a", "na", "no aplica", "desconocido",
    "no disponible", "no encontrado", "no especificado", "sin informacion",
}


def clean_value(v) -> str:
    """Convierte vacíos / 'N/A' / null en 'No encontrado'."""
    if v is None:
        return NO_ENCONTRADO
    s = " ".join(str(v).split())
    return NO_ENCONTRADO if norm(s) in _VACIOS else s


def parse_json_block(text: str):
    """Extrae el primer objeto/arreglo JSON de la respuesta de un modelo.

    Tolera ```json ... ``` y texto antes o después. Lanza ValueError si no hay JSON.
    """
    if not text or not text.strip():
        raise ValueError("Respuesta vacía")
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.S)
    if m:
        s = m.group(1).strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    starts = [i for i in (s.find("{"), s.find("[")) if i != -1]
    if not starts:
        raise ValueError("No hay JSON en la respuesta")
    obj, _ = json.JSONDecoder().raw_decode(s[min(starts):])
    return obj


def quote_in_source(cita: str, texto: str, umbral: float = 0.85) -> bool:
    """¿La cita aparece (casi) textual en el texto de la fuente?

    Es el filtro barato anti-alucinación: si el modelo inventó la cita, no estará
    en la página que dice haber leído.
    """
    c, t = norm(cita), norm(texto)
    if not c or c == norm(NO_ENCONTRADO):
        return False
    if c in t:
        return True
    palabras = c.split()
    if len(palabras) < 3:
        return False
    trigramas = [" ".join(palabras[i:i + 3]) for i in range(len(palabras) - 2)]
    aciertos = sum(1 for g in trigramas if g in t)
    return aciertos / len(trigramas) >= umbral
