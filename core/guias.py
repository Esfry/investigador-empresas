"""Guías de investigación: archivos .md en la carpeta guias/ que funcionan como «skills» del agente.

Cada guía se aplica sola cuando corresponde y aporta dos cosas:
  1. Consultas dirigidas a fuentes oficiales (p. ej. `site:smv.gob.pe`), que van PRIMERO en la búsqueda.
  2. Un texto «## Guía» que se le pasa al modelo: dónde está cada dato, formatos de identificación, alcance.

Carpetas:
  guias/investigaciones/<bloque>.md   reglas de cada investigación (perfil, grupo, infra). Siempre se aplica.
  guias/paises/<pais>.md              se aplica si el país de la empresa coincide con `claves`.
  guias/sectores/<sector>.md          se aplica si la industria coincide con `claves`.

Formato de un archivo:

    ---
    claves: peru, perú
    ---
    ## Consultas
    - perfil: "{id}" "{nombre}" RUC
    - propiedad: "{corto}" accionistas site:smv.gob.pe
    - infra@energ: "{nombre}" site:coes.org.pe      ← «@energ»: solo si país o industria contienen «energ»
    ## Guía
    Texto libre para el modelo.

Bloques de consulta: perfil (registro), propiedad (quién es el dueño), matriz (segunda pasada sobre la casa matriz
directa: registros oficiales), grupo, infra.
Variables: {nombre}, {corto} (sin S.A., S.A.C., etc.), {matriz} (casa matriz directa), {pais}, {id}.
Una consulta con una variable vacía se omite. Para cambiar el comportamiento basta con editar los .md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .util import norm

CARPETA = Path(__file__).resolve().parent.parent / "guias"
MAX_CONSULTAS = 2          # consultas de guías por bloque (cada consulta gasta una búsqueda)


@dataclass
class Guia:
    nombre: str
    tipo: str                                           # investigaciones | paises | sectores
    claves: list = field(default_factory=list)
    consultas: list = field(default_factory=list)       # [(bloque, filtro, plantilla)]
    texto: str = ""


def _parsear(ruta: Path, tipo: str) -> Guia:
    contenido = ruta.read_text("utf-8")
    meta, cuerpo = {}, contenido
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", contenido, re.S)
    if m:
        for linea in m.group(1).splitlines():
            if ":" in linea:
                k, v = linea.split(":", 1)
                meta[k.strip().lower()] = v.strip()
        cuerpo = contenido[m.end():]
    secciones, actual = {}, None
    for linea in cuerpo.splitlines():
        t = re.match(r"^##\s+(.+?)\s*$", linea)
        if t:
            actual = norm(t.group(1))
            secciones[actual] = []
        elif actual is not None:
            secciones[actual].append(linea)
    consultas = []
    for linea in secciones.get("consultas", []):
        c = re.match(r"^\s*[-*]\s*([a-z]+)(?:@([^:]+))?\s*:\s*(.+?)\s*$", linea)
        if c:
            consultas.append((c.group(1).lower(), norm(c.group(2) or ""), c.group(3)))
    texto = "\n".join(secciones.get("guia", [])).strip()
    claves = [norm(x) for x in meta.get("claves", "").split(",") if x.strip()]
    return Guia(nombre=meta.get("nombre", ruta.stem), tipo=tipo, claves=claves, consultas=consultas, texto=texto)


@lru_cache(maxsize=4)
def cargar(carpeta: str = str(CARPETA)) -> tuple:
    guias = []
    for tipo in ("investigaciones", "paises", "sectores"):
        for ruta in sorted(Path(carpeta, tipo).glob("*.md")):
            try:
                guias.append(_parsear(ruta, tipo))
            except (OSError, UnicodeDecodeError):
                continue
    return tuple(guias)


def _aplica(g: Guia, pais: str, industria: str) -> bool:
    if g.tipo == "paises":
        return any(c and c in pais for c in g.claves)
    if g.tipo == "sectores":
        return any(c and c in industria for c in g.claves)
    return False


def aplicables(e, carpeta: str = str(CARPETA)) -> list[Guia]:
    """Guías de país y sector que corresponden a la empresa (las de investigación se piden aparte)."""
    pais, ind = norm(getattr(e, "pais", "")), norm(getattr(e, "industria", ""))
    return [g for g in cargar(carpeta) if _aplica(g, pais, ind)]


def investigacion(bloque: str, carpeta: str = str(CARPETA)) -> str:
    """Texto de la guía de una investigación (perfil, grupo, infra)."""
    for g in cargar(carpeta):
        if g.tipo == "investigaciones" and g.nombre == bloque:
            return g.texto
    return ""


def consultas(bloque: str, e, variables: dict, carpeta: str = str(CARPETA), maximo: int = MAX_CONSULTAS) -> list[str]:
    """Consultas de las guías de país y sector para un bloque, con las variables reemplazadas."""
    contexto = f"{norm(getattr(e, 'pais', ''))} {norm(getattr(e, 'industria', ''))}"
    out = []
    for g in aplicables(e, carpeta):
        for b, filtro, plantilla in g.consultas:
            if b != bloque or (filtro and filtro not in contexto):
                continue
            usadas = re.findall(r"\{(\w+)\}", plantilla)
            if any(not str(variables.get(v) or "").strip() for v in usadas):
                continue
            q = plantilla.format(**{v: str(variables[v]).strip() for v in usadas})
            if q not in out:
                out.append(q)
    return out[:maximo]


def texto_contexto(e, carpeta: str = str(CARPETA)) -> str:
    """Texto de las guías de país y sector, listo para el prompt (vacío si no hay ninguna)."""
    partes = [f"[{g.nombre}]\n{g.texto}" for g in aplicables(e, carpeta) if g.texto]
    if not partes:
        return ""
    return "GUÍA DE PAÍS Y SECTOR (dónde suele estar cada dato; las FUENTES siguen mandando):\n" + "\n\n".join(partes)
