"""Investigación de UN bloque por consulta: perfil | grupo | infra.

- Perfilamiento: la empresa del plan comercial → razón social oficial, identificación, matrícula,
  estado y su casa matriz directa (N+1) y global.
- Grupo empresarial: las FILIALES de la casa matriz directa de la empresa del plan comercial.
- Infraestructura: las instalaciones operativas de la CASA MATRIZ DIRECTA (plantas, centrales, sedes…),
  con los activos críticos y pruebas NDT que sugiere la IA.

Dentro de un bloque:
  1. Extractor: Gemini lee SOLO las fuentes numeradas y devuelve JSON con fuente_id + cita textual.
  2. Verificación: (a) en código, la cita debe aparecer en la fuente; (b) un segundo llamado
     independiente a Gemini audita lo que pasó el filtro.
  Lo no respaldado se descarta; lo dudoso queda «por revisar».

Todo lo verificado se guarda en la caché y todas las llamadas al modelo se cuentan (tokens).
"""
from __future__ import annotations

import csv
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from . import guias
from .fields import ALIAS_NORM
from .llm import LLMError
from .schemas import (BLOQUES, CAMPOS_PERFIL, EXTRA_PERFIL, GRUPO_COLS, INFRA_COLS, LLM_KEYS_EMPRESA,
                      LLM_KEYS_INFRA, LLM_KEYS_PERFIL, NO_ENCONTRADO, PERFIL_COLS)
from .usage import Usage
from .util import clean_value, norm, parse_json_block, quote_in_source

ORDEN = {"confirmado": 0, "dudoso": 1, "no_soportado": 2}
ETIQUETA = {"perfil": "Perfilamiento", "grupo": "Grupo empresarial", "infra": "Infraestructura"}

# Versión del formato de caché. Se sube cuando cambia QUÉ se busca o qué columnas salen, para no
# reutilizar resultados viejos que ya no cubren lo mismo.
CACHE_V = 7
# Versión mínima que sirve de cada bloque. Perfilamiento subió a 5 (oct-2026): antes la búsqueda de la casa
# matriz quedaba por fuera de las fuentes y casi siempre salía «No encontrado»; esas fichas se vuelven a buscar.
# Infraestructura subió a 6 (nov-2026): cambió el alcance (fuera oficinas y puntos de venta; filas «Complejo»).
# Perfilamiento subió a 7 (nov-2026): segunda pasada enfocada en la casa matriz directa; las fichas viejas con la
# casa matriz sin confirmar se vuelven a buscar.
MIN_V = {"perfil": 7, "infra": 6}


def _bogota() -> timezone:
    try:
        from zoneinfo import ZoneInfo

        return ZoneInfo("America/Bogota")  # type: ignore[return-value]
    except Exception:  # noqa: BLE001
        return timezone(timedelta(hours=-5))


def fecha_de(ts: datetime | str | None = None) -> str:
    """Fecha de validación en formato dd/mm/aaaa, hora de Colombia."""
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts)
    ts = ts or datetime.now(timezone.utc)
    return ts.astimezone(_bogota()).strftime("%d/%m/%Y")


# --------------------------------------------------------------------------
# Datos de entrada / salida
# --------------------------------------------------------------------------
@dataclass
class Empresa:
    nombre: str
    id_num: str = ""
    id_tipo: str = ""
    pais: str = ""
    matriz: str = ""                      # casa matriz DIRECTA (N+1)
    pais_matriz: str = ""
    id_tipo_matriz: str = ""
    id_matriz: str = ""
    industria: str = ""
    matriz_global: str = ""               # casa matriz principal (global)
    pais_matriz_global: str = ""
    id_tipo_matriz_global: str = ""
    id_matriz_global: str = ""

    @property
    def matriz_efectiva(self) -> str:
        return self.matriz or self.nombre


@dataclass
class Resultado:
    empresa: Empresa
    bloque: str
    filas: list = field(default_factory=list)
    descartadas: list = field(default_factory=list)
    origen: str = ""                                # "busqueda" | "cache"
    avisos: list = field(default_factory=list)      # problemas (advertencia)
    notas: list = field(default_factory=list)       # información
    uso: Usage = field(default_factory=Usage)
    duracion_s: float = 0.0


def columnas_de(bloque: str):
    return {"perfil": PERFIL_COLS, "grupo": GRUPO_COLS, "infra": INFRA_COLS}[bloque]


def nombre_fila(r: dict) -> str:
    """Cómo se llama una fila (para mostrarla): instalación, filial o empresa."""
    return r.get("nombre_infra") or r.get("nombre") or r.get("razon_social") or "(sin nombre)"


# --------------------------------------------------------------------------
# Entrada por tabla pegada desde Excel
# --------------------------------------------------------------------------
_A_EMPRESA = {"nombre": "nombre", "pais": "pais", "tipo_id": "id_tipo", "numero_id": "id_num",
              "matriz": "matriz", "pais_matriz": "pais_matriz", "tipo_id_matriz": "id_tipo_matriz",
              "id_matriz": "id_matriz", "industria": "industria", "matriz_global": "matriz_global",
              "pais_matriz_global": "pais_matriz_global", "tipo_id_matriz_global": "id_tipo_matriz_global",
              "id_matriz_global": "id_matriz_global"}
_NOMBRE_COL = {"pais": "País", "matriz": "NOMBRE CASA MATRIZ", "numero_id": "Numero de Identificación"}
# Columnas que conviene traer según el bloque (solo para avisar; nunca bloquea).
_UTILES = {"perfil": ["pais"], "grupo": ["matriz", "pais"], "infra": ["pais"]}


def parse_pasted_table(text: str, bloque: str | None = None) -> tuple[list[Empresa], list[str]]:
    """Convierte filas pegadas desde cualquiera de las hojas (con encabezados) en empresas.

    Para Infraestructura, si las filas traen casa matriz, se investiga la casa matriz (sin repetirla).
    """
    text = (text or "").strip("\r\n ")
    if not text:
        return [], ["La tabla está vacía."]
    primera = text.splitlines()[0]
    delim = "\t" if "\t" in primera else (";" if ";" in primera else ",")
    filas = list(csv.reader(io.StringIO(text), delimiter=delim))
    cabecera = [norm(h).replace(" ", "") for h in filas[0]]
    idx: dict[str, int] = {}
    for campo, alias in ALIAS_NORM.items():
        for a in alias:
            if a in cabecera:
                idx[campo] = cabecera.index(a)
                break
    if "nombre" not in idx and not (bloque == "infra" and "matriz" in idx):
        return [], ["No encontré la columna del nombre de la empresa. Copia también la fila de encabezados."]

    def celda(fila, campo):
        i = idx.get(campo)
        return fila[i].strip() if i is not None and i < len(fila) else ""

    empresas, avisos, vistos = [], [], set()
    for fila in filas[1:]:
        datos = {_A_EMPRESA[c]: celda(fila, c) for c in idx}
        if bloque == "infra" and datos.get("matriz"):
            # Infraestructura se investiga sobre la casa matriz directa.
            datos = {"nombre": datos["matriz"], "pais": datos.get("pais_matriz") or datos.get("pais", ""),
                     "id_num": datos.get("id_matriz", ""), "id_tipo": datos.get("id_tipo_matriz", ""),
                     "industria": datos.get("industria", "")}
        if not datos.get("nombre"):
            continue
        clave = (norm(datos["nombre"]), norm(datos.get("id_num", "")))
        if clave in vistos:
            continue
        vistos.add(clave)
        empresas.append(Empresa(**datos))
    faltan = [c for c in ("pais", "matriz") if c in _UTILES.get(bloque or "", ["pais"]) and c not in idx]
    if faltan:
        avisos.append("No vi estas columnas en la tabla: " + ", ".join(_NOMBRE_COL[c] for c in faltan)
                      + ". Se investigará con lo disponible.")
    if not empresas:
        avisos.append("No hay filas con nombre de empresa.")
    return empresas, avisos


# --------------------------------------------------------------------------
# Consultas de búsqueda
# --------------------------------------------------------------------------
# Las pistas por país y sector (registros, reguladores, consultas «site:») están en guias/paises y
# guias/sectores: se editan sin tocar el código. Ver core/guias.py.
def _variables(e: Empresa) -> dict:
    return {"nombre": e.nombre, "corto": nombre_corto(e.nombre), "matriz": e.matriz_efectiva,
            "pais": e.pais, "id": e.id_num}


def _de_guias(bloque: str, e: Empresa) -> list[str]:
    """Consultas dirigidas de las guías (van primero: suelen apuntar a fuentes oficiales)."""
    return guias.consultas(bloque, e, _variables(e))


_SUFIJO_LEGAL = re.compile(r"[\s,.-]*\b(s\.?\s?a\.?\s?(a|c|s)?\.?|s\.?\s?r\.?\s?l\.?|e\.?\s?i\.?\s?r\.?\s?l\.?|"
                           r"ltda\.?|spa|s\.?\s?a\.?\s?s\.?|e\.?\s?s\.?\s?p\.?|sociedad an[oó]nima( abierta| cerrada)?)\s*$",
                           re.I)


def nombre_corto(nombre: str) -> str:
    """El nombre sin la forma societaria («Electro Dunas S.A.A.» → «Electro Dunas»): así lo nombran las
    noticias y las páginas corporativas, que es donde aparece quién es el dueño."""
    corto = _SUFIJO_LEGAL.sub("", nombre or "").strip(" ,.-")
    return corto if len(corto) >= 4 else (nombre or "").strip()


def queries_perfil(e: Empresa) -> list[str]:
    """Búsquedas del registro: razón social, identificación, matrícula y estado."""
    q = [f'"{e.nombre}" {e.pais} razón social RUC NIT RUT matrícula estado',
         f'"{e.nombre}" {e.pais} empresa constitución fundada']
    if e.id_num:
        q.insert(0, f'"{e.id_num}" "{e.nombre}"')
    return _unicas(_de_guias("perfil", e) + q)


def queries_propiedad(e: Empresa) -> list[str]:
    """Búsquedas de quién es el dueño (casa matriz). Esto no sale en los registros de RUC/NIT: sale en noticias
    de compras, páginas corporativas («quiénes somos»), memorias anuales y reguladores."""
    n = nombre_corto(e.nombre)
    return _unicas(_de_guias("propiedad", e) + [
        f'"{n}" subsidiaria de',
        f'"{n}" accionista mayoritario {e.pais}',
        f'"{n}" adquirió adquisición acciones {e.pais}',
        f'"{n}" pertenece al grupo',
        f'"{n}" memoria anual accionistas'])


# Directorios de RUC/NIT: sirven para el registro pero nunca dicen quién es el dueño.
_DIRECTORIOS = ("ruc.pe", "rucperu", "datosperu", "compuempresa", "perudalia", "tramitesperu", "universidadperu",
                "peruempresas", "empresite", "informacolombia", "einforma", "dateas", "boletinoficial", "genealog",
                "infoisinfo", "cybo.com", "paginasamarillas")


def queries_grupo(e: Empresa) -> list[str]:
    m = e.matriz_efectiva
    return _unicas(_de_guias("grupo", e) + [
        f'"{m}" filiales subsidiarias grupo empresarial',
        f'"{m}" estructura societaria accionistas subsidiarias',
        f'"{m}" empresas del grupo razón social',
        f'"{m}" memoria anual estados financieros subsidiarias'])


def queries_infra(e: Empresa) -> list[str]:
    q = [f'"{e.nombre}" plantas centrales instalaciones {e.pais}',
         f'"{e.nombre}" centro de distribución almacenes puerto terminal {e.pais}',
         f'"{e.nombre}" operaciones ubicación reporte de sostenibilidad {e.pais}']
    return _unicas(_de_guias("infra", e) + q)


def _unicas(qs: list[str]) -> list[str]:
    out = []
    for q in qs:
        if q not in out:
            out.append(q)
    return out


QUERIES = {"perfil": queries_perfil, "grupo": queries_grupo, "infra": queries_infra}


# --------------------------------------------------------------------------
# Recolección de fuentes
# --------------------------------------------------------------------------
# Palabras que delatan la parte útil de una página larga (o de un PDF de 100 páginas) para cada bloque.
CLAVES = {
    "perfil": ["ruc", "nit", "rut", "razon social", "matricula", "constitu", "fundad", "inscrit", "registro",
               "accionista", "casa matriz", "matriz", "controlad", "subsidiaria", "filial", "propiedad de",
               "estado", "activa", "vigente"],
    "grupo": ["filial", "subsidiari", "controlad", "participacion", "grupo", "holding", "empresas del grupo",
              "accion", "sociedad", "s a", "s a c", "ltda", "inversion", "consolidad", "vinculad"],
    "infra": ["planta", "central", "subestacion", "sede", "oficina", "almacen", "bodega", "puerto", "terminal",
              "refineria", "mina", "unidad", "ubicad", "direccion", "km", "mw", "capacidad", "instalacion",
              "operacion", "distrito", "provincia", "departamento"],
}
_GENERICAS = {"empresa", "empresas", "sociedad", "anonima", "compania", "grupo", "corporacion", "limitada",
              "cerrada", "abierta", "del", "las", "los", "and", "the", "holding", "s", "a", "c", "sa", "sac", "saa"}


def claves_para(bloque: str, e: Empresa) -> tuple[list[str], list[str]]:
    """(palabras del nombre investigado, palabras del tema) para escoger los trozos útiles de una página."""
    objetivo = e.matriz_efectiva if bloque == "grupo" else e.nombre
    nombre = [w for w in norm(objetivo).split() if len(w) >= 4 and w not in _GENERICAS]
    return nombre, CLAVES.get(bloque, [])


def extracto(texto: str, claves: tuple[list[str], list[str]] | None, limite: int) -> str:
    """Si la página es más larga que `limite`, se queda con el principio y los trozos que más hablan del
    nombre investigado y del tema (en vez de cortar a ciegas en los primeros caracteres)."""
    if len(texto) <= limite or not claves:
        return texto[:limite]
    nombre, tema = claves
    tam = 700
    trozos, i = [], 0
    while i < len(texto):
        fin = min(len(texto), i + tam)
        if fin < len(texto):                       # cortar en un espacio para no partir palabras
            esp = texto.rfind(" ", i + tam // 2, fin)
            fin = esp if esp > i else fin
        trozos.append((i, texto[i:fin].strip()))
        i = fin
    def puntaje(t: str) -> float:
        n = f" {norm(t)} "
        return 3 * sum(n.count(f" {w}") for w in nombre) + sum(n.count(f" {w}") for w in tema)
    elegidos = {0}
    usado = len(trozos[0][1])
    for idx in sorted(range(1, len(trozos)), key=lambda k: -puntaje(trozos[k][1])):
        if puntaje(trozos[idx][1]) <= 0 or usado + len(trozos[idx][1]) + 3 > limite:
            continue
        elegidos.add(idx)
        usado += len(trozos[idx][1]) + 3
    return " … ".join(trozos[k][1] for k in sorted(elegidos))[:limite]


def _buscar_lote(consultas, search, n):
    """Resultados de cada consulta (en el orden de las consultas), buscándolas a la vez: eran el 40-50 % del tiempo."""
    def una(q):
        try:
            return search(q, n) or []
        except Exception:  # noqa: BLE001  (un buscador caído no debe tumbar la investigación)
            return []

    if len(consultas) <= 1:
        return [una(q) for q in consultas]
    with ThreadPoolExecutor(max_workers=len(consultas)) as pool:
        return list(pool.map(una, consultas))


LOTE_CONSULTAS = 3          # consultas que se lanzan a la vez; si ya alcanzan las fuentes, no se piden más


def gather_sources(queries, search, fetch, settings, claves=None, grupos=None, *, excluir_urls=(),
                   inicio_id: int = 0) -> list[dict]:
    """Busca, lee y numera las fuentes.

    `grupos` permite repartir el cupo de fuentes entre búsquedas distintas: [(consultas, cupo, excluir)].
    Así una búsqueda que devuelve muchos resultados (p. ej. los directorios de RUC) no deja sin espacio a
    la otra (quién es el dueño). Sin `grupos`, todas las consultas comparten `settings.max_sources`.

    Las consultas salen en lotes en paralelo y las páginas se leen a la vez con un tope de tiempo
    (`settings.lectura_max_s`): una página lenta ya no frena a las demás, se queda con su resumen del buscador.
    `excluir_urls` e `inicio_id` permiten una segunda ronda que no repita páginas y siga la numeración (S9, S10…).
    """
    grupos = grupos or [(queries, settings.max_sources, ())]
    hits, vistos, por_dominio = [], set(excluir_urls), {}
    for consultas, cupo, excluir in grupos:
        tomados = 0
        for ini in range(0, len(consultas), LOTE_CONSULTAS):
            lote = consultas[ini:ini + LOTE_CONSULTAS]
            for resultados in _buscar_lote(lote, search, settings.results_per_query):
                for h in resultados:
                    url = (h.get("url") or "").strip()
                    if not url or url in vistos or tomados >= cupo:
                        continue
                    dom = urlparse(url).netloc.lower()
                    if por_dominio.get(dom, 0) >= 2 or any(x in dom for x in excluir):
                        continue
                    vistos.add(url)
                    por_dominio[dom] = por_dominio.get(dom, 0) + 1
                    hits.append(h)
                    tomados += 1
            if tomados >= cupo:
                break

    def leer(h):
        return fetch(h["url"]) or h.get("snippet", "")

    pool = ThreadPoolExecutor(max_workers=6)
    futuros = [pool.submit(leer, h) for h in hits]
    listos, _ = wait(futuros, timeout=getattr(settings, "lectura_max_s", 30))
    pool.shutdown(wait=False, cancel_futures=True)       # los hilos que siguen leyendo terminan solos, sin frenarnos
    textos = []
    for h, f in zip(hits, futuros):
        try:
            textos.append(f.result() if f in listos else h.get("snippet", ""))
        except Exception:  # noqa: BLE001
            textos.append(h.get("snippet", ""))
    fuentes = []
    for n, (h, t) in enumerate(zip(hits, textos), start=inicio_id + 1):
        t = extracto((t or "").strip(), claves, settings.page_chars)
        if t:
            fuentes.append({"id": f"S{n}", "url": h["url"], "title": h.get("title", ""), "text": t})
    return fuentes


def _bloque_fuentes(fuentes: list[dict]) -> str:
    return "\n\n".join(f"[{f['id']}] {f['title']} — {f['url']}\n{f['text']}" for f in fuentes)


# --------------------------------------------------------------------------
# Prompts
# --------------------------------------------------------------------------
def _guia(bloque: str, e: Empresa) -> str:
    """Guía de la investigación + guía de país y sector (carpeta guias/)."""
    partes = [guias.investigacion(bloque), guias.texto_contexto(e)]
    return "\n\n".join(p for p in partes if p)


def _ficha(e: Empresa) -> str:
    return (f"- Empresa del plan comercial: {e.nombre} (identificación: {e.id_num or 'n/d'}, país: {e.pais or 'n/d'})\n"
            f"- Casa matriz directa (N+1): {e.matriz_efectiva} (país: {e.pais_matriz or 'n/d'}, "
            f"identificación: {e.id_matriz or 'n/d'})\n"
            f"- Casa matriz global: {e.matriz_global or 'n/d'}\n"
            f"- Industria: {e.industria or 'n/d'}")


_REGLAS = """REGLAS ESTRICTAS:
- Usa SOLO información que aparezca en las FUENTES. No uses conocimiento previo.
- Cada elemento debe llevar "fuente_id" (por ejemplo "S3") y "cita": un fragmento corto
  (máx. 25 palabras) copiado TEXTUALMENTE de esa fuente que respalde el elemento.
- Si un dato no aparece en las fuentes escribe exactamente "No encontrado". Nunca inventes ni asumas.
- No incluyas empresas, plantas o instalaciones de otra compañía con nombre parecido.
- Responde SOLO con un JSON válido, sin texto adicional ni comentarios."""


def prompt_grupo(e: Empresa, fuentes: list[dict]) -> str:
    extra = ""
    if not e.matriz_global:
        extra = (',\n "matriz_global": {"nombre": "", "pais": "", "fuente_id": "", "cita": ""}')
    pedir_global = ("" if e.matriz_global else
                    "\nSi las fuentes dicen quién es la casa matriz GLOBAL (la controlante final del grupo), "
                    "inclúyela en \"matriz_global\"; si la directa es la última, repite la directa.")
    return f"""TAREA: GRUPO_EMPRESARIAL
Eres un analista de Business Intelligence especializado en investigación corporativa.
Identifica las FILIALES de la casa matriz directa indicada: empresas con razón social propia que
pertenecen a su grupo. NO incluyas plantas, centrales, sedes ni oficinas (eso va en otra tarea).{pedir_global}

DATOS BASE YA CONFIRMADOS (no los busques de nuevo):
{_ficha(e)}

{_guia("grupo", e)}

{_REGLAS}

FORMATO:
{{"empresas": [{{"razon_social": "", "pais": "", "tipo_id": "", "numero_id": "", "anio_inicio": "",
  "direccion": "", "departamento": "", "ciudad": "", "estado": "", "fuente_id": "", "cita": ""}}]{extra}}}

FUENTES:
{_bloque_fuentes(fuentes)}"""


def prompt_infra(e: Empresa, fuentes: list[dict]) -> str:
    return f"""TAREA: INFRAESTRUCTURA
Eres un analista de Business Intelligence de una empresa de inspección industrial (ensayos no destructivos,
inspección basada en riesgo e izaje). Identifica la infraestructura operativa de la empresa indicada.
NO incluyas empresas con razón social propia (filiales): eso va en otra tarea.

EMPRESA INVESTIGADA (casa matriz directa): {e.nombre} (identificación: {e.id_num or 'n/d'}, país: {e.pais or 'n/d'},
industria: {e.industria or 'n/d'})

{_guia("infra", e)}

Campos de cada instalación:
- "tipo": qué es (Planta, Central hidroeléctrica, Subestación, Línea de transmisión, Almacén, Puerto, Complejo, etc.).
- "nombre", "descripcion" (qué hace, capacidad si aparece), "industrias" (industrias o nichos que abastece),
  "anio_inicio", "direccion", "provincia" (departamento o provincia), "ciudad" (ciudad o distrito).
- "fuente_id" y "cita": como dicen las reglas.
- "activos_criticos" y "pruebas_ndt": ESTOS DOS NO SALEN DE LAS FUENTES. Sugiérelos con criterio técnico
  general según el tipo de instalación: activos aptos para izaje, RBI y NDT (p. ej. recipientes a presión,
  calderas, tuberías de proceso, tanques, puentes grúa, turbinas, transformadores, estructuras metálicas) y
  pruebas aplicables (UT, PAUT, TOFD, MT, PT, RT, VT, ET, medición de espesores). Breve, separado por comas.
  Si el tipo de instalación no tiene activos de ese tipo, deja "".

{_REGLAS}
(Excepción a las reglas: "activos_criticos" y "pruebas_ndt" son sugerencias técnicas, no datos de las fuentes.)

FORMATO:
{{"infraestructura": [{{"tipo": "", "nombre": "", "descripcion": "", "industrias": "", "anio_inicio": "",
  "direccion": "", "provincia": "", "ciudad": "", "activos_criticos": "", "pruebas_ndt": "",
  "fuente_id": "", "cita": ""}}]}}

FUENTES:
{_bloque_fuentes(fuentes)}"""


def prompt_perfil(e: Empresa, fuentes: list[dict], pedidos: list[str], enfoque: str = "") -> str:
    lista = "\n".join(f"- {c}: {d}" for c, d in CAMPOS_PERFIL if c in pedidos)
    conocidos = "".join(f"\n- {k}: {v}" for k, v in _conocidos(e).items())
    ejemplo = ", ".join(f'"{c}": {{"valor": "", "fuente_id": "", "cita": ""}}' for c in pedidos[:2])
    return f"""TAREA: PERFIL
Eres un analista de Business Intelligence especializado en investigación corporativa.
Completa la ficha de perfilamiento de la empresa indicada.

EMPRESA (como aparece en el plan comercial):
- Nombre: {e.nombre}
- País: {e.pais or 'n/d'}{conocidos}

CAMPOS A COMPLETAR (solo estos):
{lista}
{enfoque}
REGLAS ESTRICTAS:
- Usa SOLO información que aparezca en las FUENTES. No uses conocimiento previo.
- Cada campo debe llevar "fuente_id" (por ejemplo "S3") y "cita": un fragmento corto (máx. 25 palabras)
  copiado TEXTUALMENTE de esa fuente que respalde ese valor.
- Si un campo no aparece, devuelve "valor": "No encontrado" con "fuente_id" y "cita" vacíos. Nunca inventes.
- Si hay empresas con nombre parecido o en otro país, usa solo la del país indicado.
- Los números de identificación tributaria solo se aceptan si aparecen junto al nombre de la empresa.
- Responde SOLO con un JSON válido, sin texto adicional.

{_guia("perfil", e)}

FORMATO:
{{"campos": {{{ejemplo}, ...}}}}

FUENTES:
{_bloque_fuentes(fuentes)}"""


PROMPTS = {"grupo": prompt_grupo, "infra": prompt_infra}


def prompt_verificacion(e: Empresa, items: list[dict], fuentes: dict, tipo: str = "filas") -> str:
    usadas = {it["fuente_id"] for it in items}
    texto = "\n\n".join(f"[{i}] {fuentes[i]['url']}\n{fuentes[i]['text']}" for i in sorted(usadas) if i in fuentes)
    if tipo == "campos":
        criterio = ("Para cada campo decide si la fuente citada respalda realmente que ese valor corresponde "
                    "a LA EMPRESA indicada (y no a otra con nombre parecido o de otro país).")
    else:
        criterio = ("Para cada uno decide si la fuente citada respalda realmente que (a) existe, (b) pertenece "
                    "al grupo/empresa indicado y no a otra con nombre parecido, y (c) los datos de dirección y "
                    "ciudad mostrados.")
    return f"""TAREA: VERIFICACION
Eres un auditor independiente. Otro analista extrajo los elementos de abajo a partir de las
fuentes. {criterio} Sé estricto: ante la duda, "dudoso".

Grupo / empresa: {e.matriz_efectiva} / {e.nombre} ({e.pais or 'n/d'})

Veredictos posibles: "confirmado", "dudoso", "no_soportado".
Responde SOLO con JSON: {{"veredictos": [{{"i": 0, "veredicto": "confirmado", "motivo": "breve"}}]}}

ELEMENTOS:
{json.dumps(items, ensure_ascii=False, indent=1)}

FUENTES:
{texto}"""


# --------------------------------------------------------------------------
# Construcción de filas (grupo e infraestructura)
# --------------------------------------------------------------------------
def _pick(item: dict, *names) -> str:
    for n in names:
        if item.get(n) not in (None, ""):
            return clean_value(item[n])
    return NO_ENCONTRADO


def _sugerido(item: dict, name: str) -> str:
    v = clean_value(item.get(name))
    return "" if v == NO_ENCONTRADO else v


def _norm_src(item: dict) -> str:
    return str(item.get("fuente_id", "")).strip().strip("[]").upper()


def _meta(item: dict, fuentes: dict, bloque: str, llm_keys: list, row: dict) -> dict:
    fid = _norm_src(item)
    row["_fid"] = fid
    row["_cita"] = str(item.get("cita", "")).strip()
    row["_fuente"] = fuentes[fid]["url"] if fid in fuentes else ""
    row["_verificacion"] = "confirmado"
    row["_motivo"] = ""
    row["_bloque"] = bloque
    row["_nne"] = sum(1 for k in llm_keys if row.get(k) == NO_ENCONTRADO)
    return row


def _row_empresa(e: Empresa, it: dict, fuentes: dict) -> dict | None:
    row = {c.key: "" for c in GRUPO_COLS}
    row.update(fecha=fecha_de(), pais=_pick(it, "pais"), tipo_id=_pick(it, "tipo_id"),
               numero_id=_pick(it, "numero_id"), nombre=_pick(it, "razon_social", "nombre"),
               anio=_pick(it, "anio_inicio", "anio"), direccion=_pick(it, "direccion"),
               departamento=_pick(it, "departamento"), ciudad=_pick(it, "ciudad"),
               estado=_pick(it, "estado"))
    if row["nombre"] == NO_ENCONTRADO:
        return None
    return _meta(it, fuentes, "Empresa", LLM_KEYS_EMPRESA, row)


def _row_infra(e: Empresa, it: dict, fuentes: dict) -> dict | None:
    row = {c.key: "" for c in INFRA_COLS}
    row.update(fecha=fecha_de(), tipo_infra=_pick(it, "tipo"), nombre_infra=_pick(it, "nombre"),
               descripcion=_pick(it, "descripcion"), industrias=_pick(it, "industrias"),
               anio=_pick(it, "anio_inicio", "anio"), direccion=_pick(it, "direccion"),
               provincia=_pick(it, "provincia"), ciudad=_pick(it, "ciudad"),
               activos=_sugerido(it, "activos_criticos"), ndt=_sugerido(it, "pruebas_ndt"))
    if row["nombre_infra"] == NO_ENCONTRADO:
        return None
    row = _meta(it, fuentes, "Infraestructura", LLM_KEYS_INFRA, row)
    row["fuentes"] = row["_fuente"]
    return row


def estampar(bloque: str, row: dict, e: Empresa) -> dict:
    """Llena las columnas que salen de lo que escribió el usuario (no del modelo) y las derivadas."""
    if bloque == "grupo":
        if e.matriz:          # casa matriz directa conocida
            directa = {"pais_matriz": e.pais_matriz, "tipo_id_matriz": e.id_tipo_matriz,
                       "id_matriz": e.id_matriz, "matriz": e.matriz}
        else:                 # sin matriz: la empresa es su propia matriz
            directa = {"pais_matriz": e.pais, "tipo_id_matriz": e.id_tipo, "id_matriz": e.id_num, "matriz": e.nombre}
        row.update(pais_emp=e.pais, tipo_id_emp=e.id_tipo, id_emp=e.id_num, nombre_emp=e.nombre,
                   pais_global=e.pais_matriz_global or ("" if e.matriz_global else NO_ENCONTRADO),
                   matriz_global=e.matriz_global or NO_ENCONTRADO,
                   tipo_id_global=e.id_tipo_matriz_global, id_global=e.id_matriz_global, **directa)
        row["verificado"] = "SI" if row.get("_verificacion") == "confirmado" else "POR REVISAR"
    elif bloque == "infra":
        row.update(numero_id=e.id_num, razon_social=e.nombre)
        row["fuentes"] = row.get("_fuente", "")
    return row


def _dedup(rows: list[dict]) -> list[dict]:
    vistos, out = set(), []
    for r in rows:
        k = (norm(nombre_fila(r)), norm(r.get("ciudad")))
        if k not in vistos:
            vistos.add(k)
            out.append(r)
    return out


def _finalizar_obs(row: dict) -> None:
    obs = f"{row.get('_nne', 0)} campos '{NO_ENCONTRADO}'"
    if row["_verificacion"] == "dudoso":
        obs += f" [REVISAR: {row['_motivo']}]"
    row["_obs"] = obs


# --------------------------------------------------------------------------
# Perfil: una fila, verificada campo por campo
# --------------------------------------------------------------------------
_CAMPOS_NUM = {"numero_id", "id_matriz", "anio_matricula", "anio_matriz"}


def _conocidos(e: Empresa) -> dict:
    """Campos del perfil que el usuario ya escribió (no se buscan)."""
    d = {}
    if e.id_tipo:
        d["tipo_id"] = e.id_tipo
    if e.id_num:
        d["numero_id"] = e.id_num
    if e.matriz:
        d["matriz"] = e.matriz
        if e.pais_matriz:
            d["pais_matriz"] = e.pais_matriz
    if e.id_matriz:
        d["id_matriz"] = e.id_matriz
    if e.id_tipo_matriz:
        d["tipo_id_matriz"] = e.id_tipo_matriz
    if e.matriz_global:
        d["matriz_global"] = e.matriz_global
        if e.pais_matriz_global:
            d["pais_matriz_global"] = e.pais_matriz_global
    return d


def _digitos(s) -> str:
    return re.sub(r"\D", "", str(s or ""))


def _valor_respaldado(campo: str, valor: str, cita: str, src: dict) -> bool:
    """El valor que dice el modelo debe verse realmente en la cita."""
    if campo in _CAMPOS_NUM:
        d = _digitos(valor)
        return bool(d) and d in _digitos(cita)
    return True


def _row_perfil(e: Empresa, campos: dict, fuentes: dict, pedidos: list[str]) -> dict:
    row = {c.key: "" for c in PERFIL_COLS}
    row.update(fecha=fecha_de(), pais=e.pais, nombre=e.nombre)
    row.update({k: v for k, v in _conocidos(e).items() if k not in EXTRA_PERFIL})
    detalle: dict[str, dict] = {}
    for c in pedidos:
        d = campos.get(c) if isinstance(campos, dict) else None
        d = d if isinstance(d, dict) else {}
        valor = clean_value(d.get("valor"))
        if c in ("matriz", "matriz_global") and valor != NO_ENCONTRADO and not nombre_empresa_valido(valor):
            valor = NO_ENCONTRADO       # «accionistas nacionales», «varios»… no son una casa matriz
        if valor == NO_ENCONTRADO:
            if c not in EXTRA_PERFIL:
                row[c] = NO_ENCONTRADO
            continue
        fid = _norm_src(d)
        detalle[c] = {"valor": valor, "fuente_id": fid, "cita": str(d.get("cita", "")).strip(),
                      "url": fuentes[fid]["url"] if fid in fuentes else "",
                      "veredicto": "confirmado", "motivo": ""}
        if c not in EXTRA_PERFIL:
            row[c] = valor
    row["_campos_detalle"] = detalle
    row["_bloque"] = "Perfil"
    row["_pedidos"] = list(pedidos)
    return row


def verificar_campos(ask, e: Empresa, row: dict, fuentes: dict, model_verify, say=lambda m: None):
    """Verifica cada campo del perfil. Devuelve (descartados, avisos, completa)."""
    det = row["_campos_detalle"]
    avisos: list[str] = []
    for c, d in det.items():  # (a) filtro en código
        src = fuentes.get(d["fuente_id"])
        if src is None:
            d["veredicto"], d["motivo"] = "no_soportado", "la fuente citada no existe"
        elif not quote_in_source(d["cita"], src["text"]):
            d["veredicto"], d["motivo"] = "dudoso", "la cita no aparece en la fuente"
        elif not _valor_respaldado(c, d["valor"], d["cita"], src):
            d["veredicto"], d["motivo"] = "dudoso", "el valor no aparece en la cita"

    pend = [c for c, d in det.items() if d["veredicto"] == "confirmado"]
    completa = True
    if pend:  # (b) auditor independiente
        say(f"Verificando {len(pend)} campos con un segundo paso independiente…")
        veredictos: dict[int, dict] = {}
        items = [{"i": i, "campo": c, "valor": det[c]["valor"], "fuente_id": det[c]["fuente_id"],
                  "cita": det[c]["cita"]} for i, c in enumerate(pend)]
        try:
            kwargs = {"model": model_verify} if model_verify else {}
            data = parse_json_block(ask(prompt_verificacion(e, items, fuentes, "campos"), **kwargs))
            veredictos = {int(v["i"]): v for v in data.get("veredictos", []) if "i" in v}
        except ValueError:
            completa = False
            avisos.append("El verificador no devolvió un formato válido; campos marcados por revisar.")
        for i, c in enumerate(pend):
            v = veredictos.get(i)
            if v is None:
                det[c]["veredicto"], det[c]["motivo"] = "dudoso", "el verificador no emitió veredicto"
                completa = False
                continue
            ver = str(v.get("veredicto", "")).strip().lower()
            ver = ver if ver in ORDEN else "dudoso"
            det[c]["veredicto"] = ver
            if ver != "confirmado":
                det[c]["motivo"] = str(v.get("motivo", "")).strip() or "sin motivo"

    descartados = []
    for c, d in list(det.items()):
        if d["veredicto"] == "no_soportado":
            descartados.append({"nombre": f"{c} = {d['valor']}", "_motivo": d["motivo"], "_bloque": "Perfil"})
            if c not in EXTRA_PERFIL:
                row[c] = NO_ENCONTRADO
            del det[c]
    return descartados, avisos, completa


# --------------------------------------------------------------------------
# Casa matriz directa: validación, segunda pasada enfocada y regla de «matriz propia»
# --------------------------------------------------------------------------
# La casa matriz directa deriva el grupo empresarial y la infraestructura: si falla, fallan los tres. Por eso, si la primera
# pasada no la deja CONFIRMADA (o falta su identificación), hay una segunda con fuentes distintas: registros oficiales
# (leídos con Firecrawl, ver core/search.py) y la web de la propia empresa.
CAMPOS_MATRIZ = ("matriz", "pais_matriz", "tipo_id_matriz", "id_matriz", "anio_matriz",
                 "matriz_global", "pais_matriz_global")
_NO_ES_EMPRESA = {"accionista", "accionistas", "nacional", "nacionales", "extranjero", "extranjeros", "socio", "socios",
                  "inversionista", "inversionistas", "privado", "privados", "persona", "personas", "natural", "naturales",
                  "juridica", "juridicas", "varios", "varias", "otros", "otras", "mayoritario", "mayoritarios",
                  "minoritario", "minoritarios", "publico", "accionario", "acciones", "accion", "de", "del", "la", "los",
                  "las", "y", "e", "no", "aplica", "ninguno", "ninguna", "desconocido", "controlante", "controladora",
                  "matriz", "casa", "grupo", "holding", "empresa", "empresas", "compania", "companias", "sociedad",
                  "n", "a", "nd"}


def nombre_empresa_valido(valor) -> bool:
    """¿Parece el nombre de una empresa y no una frase genérica («accionistas nacionales», «varios»)?"""
    t = set(norm(valor).split())
    return bool(t) and not t <= _NO_ES_EMPRESA and any(ch.isalpha() for ch in str(valor))


def _sin_resolver(row: dict, campo: str) -> bool:
    d = row.get("_campos_detalle", {}).get(campo)
    valor = d.get("valor") if (d and campo in EXTRA_PERFIL) else row.get(campo)
    return not (d and d["veredicto"] == "confirmado" and valor not in ("", NO_ENCONTRADO, None))


def necesita_refuerzo(e: Empresa, row: dict) -> bool:
    """La casa matriz directa o su identificación quedaron sin confirmar (y no las escribió el usuario)."""
    conocidos = _conocidos(e)
    return any(c not in conocidos and _sin_resolver(row, c) for c in ("matriz", "id_matriz"))


def queries_matriz(e: Empresa, row: dict) -> list[str]:
    """Consultas de la segunda pasada: registros oficiales (guías de país), la web de la empresa y, si ya se sabe
    quién es la casa matriz, su identificación."""
    n = nombre_corto(e.nombre)
    q = _de_guias("matriz", e)
    if not _sin_resolver(row, "matriz"):
        m = row["matriz"]
        q += [f'"{m}" número identificación tributaria RUC NIT RUT {row.get("pais_matriz") or ""}'.strip(),
              f'"{m}" razón social registro {e.pais}'.strip()]
    else:
        if e.id_num:
            q.insert(0, f'"{e.id_num}" accionistas "{n}"')
        q += [f'"{n}" casa matriz controladora grupo empresarial {e.pais}'.strip(),
              f'"{n}" quiénes somos historia pertenece al grupo',
              f'"{n}" socios accionistas composición accionaria {e.pais}'.strip()]
    return _unicas(q)


_ENFOQUE_MATRIZ = """
ENFOQUE DE ESTA SEGUNDA PASADA: ya se buscó con otras fuentes y la casa matriz directa no quedó confirmada. Busca quién
es el dueño inmediato de la empresa (accionista mayoritario, controlante, «subsidiaria de»). Da su razón social, país e
identificación tributaria solo si aparecen junto a su nombre. Si las fuentes muestran que los accionistas son solo personas
naturales o que no hay una empresa controlante, escribe "No encontrado". Nunca uses nombres genéricos como «accionistas
nacionales» o «varios».
"""


_PROPIEDAD = re.compile(r"accionist|socios?\b|propietari|controlante|casa matriz|subsidiaria|filial de|pertenece a|"
                        r"holding|participaci[oó]n accionaria|dueñ|adquiri|grupo empresarial", re.I)


def habla_de_propiedad(texto: str) -> bool:
    """¿El texto menciona quién es dueño o controla? Si ninguna fuente nueva lo hace, no vale la pena gastar dos llamadas
    al modelo en una segunda pasada que no tiene de dónde sacar la casa matriz."""
    return bool(_PROPIEDAD.search(texto or ""))


def refuerzo_matriz(e: Empresa, row: dict, fmap: dict, *, search, fetch, ask, model_verify, settings,
                    say=lambda m: None) -> tuple[list[dict], list[str], bool]:
    """Segunda pasada enfocada en la casa matriz directa. Modifica `row` y `fmap`.

    Devuelve (descartados, avisos, completa). Si Gemini falla aquí no se pierde la primera pasada: queda con lo que tenía.
    """
    conocidos = _conocidos(e)
    pedidos = [c for c in CAMPOS_MATRIZ if c not in conocidos and _sin_resolver(row, c)]
    if not pedidos:
        return [], [], True
    say("Casa matriz directa: segunda pasada con registros oficiales y la web de la empresa…")
    qs = queries_matriz(e, row)
    # Los directorios de RUC no dicen quién es el dueño (se excluyen) pero sí sirven para hallar un número de identificación.
    excluir = _DIRECTORIOS if _sin_resolver(row, "matriz") else ()
    cupo = max(4, settings.max_sources // 2)
    buscar = getattr(search, "profundo", search)
    nuevas = gather_sources(qs, buscar, fetch, settings, claves_para("perfil", e), [(qs, cupo, excluir)],
                            excluir_urls={f["url"] for f in fmap.values()}, inicio_id=len(fmap))
    if not nuevas:
        return [], [], True
    nuevas = [f for f in nuevas if habla_de_propiedad(f["text"])]
    if not nuevas:
        return [], [], True
    fmap.update({f["id"]: f for f in nuevas})
    say(f"Casa matriz directa: el modelo lee {len(nuevas)} fuentes nuevas…")
    avisos: list[str] = []
    try:
        data = _ask_json(ask, prompt_perfil(e, nuevas, pedidos, _ENFOQUE_MATRIZ))
        fila2 = _row_perfil(e, (data if isinstance(data, dict) else {}).get("campos", {}), fmap, pedidos)
        descartados, av2, completa = verificar_campos(ask, e, fila2, fmap, model_verify, say)
    except ValueError:
        return [], ["Casa matriz: la segunda pasada no devolvió JSON válido."], False
    except LLMError as exc:
        return [], [f"Casa matriz: la segunda pasada no se pudo completar ({exc})"], False
    avisos += av2
    det = row["_campos_detalle"]
    for c in pedidos:
        nuevo = fila2["_campos_detalle"].get(c)
        if nuevo is None:
            continue
        previo = det.get(c)
        if nuevo["veredicto"] == "confirmado" or previo is None:
            det[c] = nuevo
            if c not in EXTRA_PERFIL:
                row[c] = nuevo["valor"]
    return descartados, avisos, completa


def aplicar_matriz_propia(e: Empresa, row: dict) -> bool:
    """Si tras las dos pasadas no hay una controlante distinta, la casa matriz es la propia empresa (así lo hace el
    equipo en su Excel). Queda marcado «por revisar» para que no pase como dato confirmado."""
    if "matriz" in _conocidos(e) or row.get("matriz") not in ("", NO_ENCONTRADO, None):
        return False
    razon = row.get("razon_social")
    razon = e.nombre if razon in ("", NO_ENCONTRADO, None) else razon
    row["matriz"] = razon
    for campo, valor in (("pais_matriz", e.pais), ("tipo_id_matriz", row.get("tipo_id")),
                         ("id_matriz", row.get("numero_id"))):
        if row.get(campo) in ("", NO_ENCONTRADO, None) and valor not in ("", NO_ENCONTRADO, None):
            row[campo] = valor
    row["_campos_detalle"]["matriz"] = {
        "valor": razon, "fuente_id": "", "cita": "", "url": "", "veredicto": "dudoso", "propia": True,
        "motivo": "no se halló una controlante; se asume la propia empresa. Verificar la nómina de accionistas en EMIS o en la Superintendencia de Compañías"}
    return True


def matriz_por_confirmar(row: dict) -> bool:
    """¿La casa matriz de esta fila es la propia empresa asumida por la herramienta y nadie la ha confirmado?"""
    return bool(row.get("_campos_detalle", {}).get("matriz", {}).get("propia"))


def matriz_de_persona(row: dict) -> bool:
    """¿La casa matriz de esta fila la confirmó o la escribió una persona (EMIS, Superintendencia)?"""
    return row.get("_campos_detalle", {}).get("matriz", {}).get("origen") == "persona"


def confirmar_matriz_persona(row: dict, *, usuario: str, propia: bool, matriz: str = "", pais: str = "",
                             id_tipo: str = "", id_num: str = "") -> None:
    """Una persona confirma que la casa matriz es la propia empresa o escribe la real. Queda como dato confirmado
    (origen «persona») y la fila se recalcula: sale de «por revisar» y se puede exportar."""
    det = row["_campos_detalle"]
    if propia:
        razon = row.get("razon_social")
        valor = row.get("nombre") if razon in ("", NO_ENCONTRADO, None) else razon
        valor = valor or row.get("nombre", "")
    else:
        valor = " ".join(str(matriz or "").split())
        if not valor:
            raise ValueError("Falta el nombre de la casa matriz.")
        row["pais_matriz"] = " ".join(str(pais or "").split()) or NO_ENCONTRADO
        row["tipo_id_matriz"] = " ".join(str(id_tipo or "").split()) or NO_ENCONTRADO
        row["id_matriz"] = " ".join(str(id_num or "").split()) or NO_ENCONTRADO
        for c in ("pais_matriz", "tipo_id_matriz", "id_matriz"):
            det.pop(c, None)                     # lo que dejó la búsqueda ya no vale: manda la persona
    row["matriz"] = valor
    det["matriz"] = {"valor": valor, "fuente_id": "", "cita": "", "url": "", "veredicto": "confirmado", "motivo": "",
                     "origen": "persona", "confirmado_por": usuario, "propia_confirmada": bool(propia)}
    _finalizar_perfil(row)


def _finalizar_perfil(row: dict) -> None:
    det = row["_campos_detalle"]
    pedidos = row.get("_pedidos", [])
    nne = sum(1 for c in LLM_KEYS_PERFIL if c in pedidos and row.get(c) == NO_ENCONTRADO)
    revisar = [c for c, d in det.items() if d["veredicto"] == "dudoso"]
    partes = [f"{nne} campos '{NO_ENCONTRADO}'"]
    if "matriz_global" in det:
        g = det["matriz_global"]["valor"]
        pais_g = det.get("pais_matriz_global", {}).get("valor")
        partes.append(f"Casa matriz global: {g}" + (f" ({pais_g})" if pais_g else ""))
    if revisar:
        partes.append("[REVISAR: " + "; ".join(f"{c} ({det[c]['motivo']})" for c in revisar) + "]")
    row["observaciones"] = " | ".join(partes)
    row["perfilamiento"] = "Completo" if nne == 0 and not revisar else "Incompleto"
    row["_nne"] = nne
    row["_verificacion"] = "dudoso" if revisar else "confirmado"
    row["_motivo"] = "; ".join(f"{c}: {det[c]['motivo']}" for c in revisar)
    urls: list[str] = []
    for d in det.values():
        if d["url"] and d["url"] not in urls:
            urls.append(d["url"])
    row["_fuente"] = row["fuentes"] = " | ".join(urls)


def matriz_confirmada(row: dict) -> dict:
    """Casa matriz directa y global CONFIRMADAS en una fila de perfil (para reusarlas en Grupo)."""
    det = row.get("_campos_detalle", {})

    def ok(c):
        valor = det.get(c, {}).get("valor") if c in EXTRA_PERFIL else row.get(c)
        return det.get(c, {}).get("veredicto") == "confirmado" and valor not in ("", NO_ENCONTRADO, None)

    out: dict = {}
    if ok("matriz"):
        out["matriz"] = row["matriz"]
        for c, campo in (("pais_matriz", "pais_matriz"), ("id_matriz", "id_matriz"),
                         ("tipo_id_matriz", "id_tipo_matriz")):
            if ok(c):
                out[campo] = row[c]
    if ok("matriz_global"):
        out["matriz_global"] = det["matriz_global"]["valor"]
        if ok("pais_matriz_global"):
            out["pais_matriz_global"] = det["pais_matriz_global"]["valor"]
    return out


def _restamp_perfil(rows: list[dict], e: Empresa) -> list[dict]:
    out = []
    for r in rows:
        r = dict(r)
        r.update(pais=e.pais, nombre=e.nombre)
        r.update({k: v for k, v in _conocidos(e).items() if k not in EXTRA_PERFIL})
        out.append(r)
    return out


# --------------------------------------------------------------------------
# Verificación de filas (grupo e infraestructura)
# --------------------------------------------------------------------------
def _ask_json(ask, prompt: str):
    try:
        return parse_json_block(ask(prompt))
    except ValueError:
        return parse_json_block(ask(prompt + "\n\nTu respuesta anterior no fue JSON válido. "
                                             "Responde SOLO con el JSON, sin texto extra."))


def _peor(a: str, b: str) -> str:
    return a if ORDEN[a] >= ORDEN[b] else b


def verificar_filas(llm, e: Empresa, rows: list[dict], fuentes: dict, model_verify: str | None,
                    say=lambda m: None) -> tuple[list[dict], list[dict], list[str], bool]:
    """Devuelve (conservadas, descartadas, avisos, verificacion_completa)."""
    avisos: list[str] = []
    for r in rows:  # (a) filtro en código
        src = fuentes.get(r["_fid"])
        if src is None:
            r["_verificacion"], r["_motivo"] = "no_soportado", "la fuente citada no existe"
        elif not quote_in_source(r["_cita"], src["text"]):
            r["_verificacion"], r["_motivo"] = "dudoso", "la cita no aparece en la fuente"

    pendientes = [r for r in rows if r["_verificacion"] == "confirmado"]
    completa = True
    if pendientes:  # (b) auditor independiente
        say(f"Verificando {len(pendientes)} filas con un segundo paso independiente…")
        for ini in range(0, len(pendientes), 25):
            lote = pendientes[ini:ini + 25]
            items = [{"i": i, "nombre": nombre_fila(r), "categoria": r.get("tipo_infra") or r["_bloque"],
                      "direccion": r.get("direccion"), "ciudad": r.get("ciudad"),
                      "fuente_id": r["_fid"], "cita": r["_cita"]} for i, r in enumerate(lote)]
            try:
                kwargs = {"model": model_verify} if model_verify else {}
                data = parse_json_block(llm(prompt_verificacion(e, items, fuentes), **kwargs))
                veredictos = {int(v["i"]): v for v in data.get("veredictos", []) if "i" in v}
            except ValueError:
                veredictos, completa = {}, False
                avisos.append("El verificador no devolvió un formato válido; filas marcadas por revisar.")
            for i, r in enumerate(lote):
                v = veredictos.get(i)
                if v is None:
                    r["_verificacion"], r["_motivo"] = "dudoso", "el verificador no emitió veredicto"
                    completa = False
                    continue
                ver = str(v.get("veredicto", "")).strip().lower()
                ver = ver if ver in ORDEN else "dudoso"
                r["_verificacion"] = _peor(r["_verificacion"], ver)
                if ver != "confirmado":
                    r["_motivo"] = str(v.get("motivo", "")).strip() or "sin motivo"

    conservadas = [r for r in rows if r["_verificacion"] != "no_soportado"]
    descartadas = [r for r in rows if r["_verificacion"] == "no_soportado"]
    for r in conservadas:
        _finalizar_obs(r)
    return conservadas, descartadas, avisos, completa


# --------------------------------------------------------------------------
# Caché
# --------------------------------------------------------------------------
def clave_cache(bloque: str, e: Empresa) -> str:
    if bloque == "grupo":                      # se comparte entre empresas del mismo grupo
        return norm(e.id_matriz) or norm(e.matriz_efectiva)
    if bloque == "infra":                      # e ES la casa matriz directa
        return norm(e.id_num) or norm(e.nombre)
    return norm(e.id_num) or f"{norm(e.nombre)}|{norm(e.pais)}"


def _util(entrada: dict | None) -> dict | None:
    """Un resultado vacío no sirve como caché: «no encontré nada» merece otro intento la próxima vez."""
    if not entrada or not entrada.get("rows"):
        return None
    if all(r.get("_bloque") == "Perfil" and not r.get("_campos_detalle") for r in entrada["rows"]):
        return None
    return entrada


def leer_cache(db, bloque: str, key: str, days: int):
    """Lee la caché del bloque (ignorando resultados vacíos y formatos que ya no sirven)."""
    return _util(_leer_cache(db, bloque, key, days))


def _con_fecha(rows: list[dict], ts: str) -> list[dict]:
    """Las filas de versiones anteriores no traían fecha: se usa la de cuando se verificaron."""
    out = []
    for r in rows:
        r = dict(r)
        if not r.get("fecha"):
            r["fecha"] = fecha_de(ts)
        out.append(r)
    return out


def _leer_cache(db, bloque: str, key: str, days: int):
    c = db.cache_get(bloque, key, days)
    if c:
        p = c["payload"]
        if "rows" in p:
            # Perfil e Infraestructura cambiaron de columnas: lo anterior a CACHE_V no sirve.
            if bloque in MIN_V and p.get("v", 0) < MIN_V[bloque]:
                return None
            return {"ts": c["ts"], "rows": _con_fecha(p["rows"], c["ts"]), "descartadas": p.get("descartadas", [])}
        if bloque in ("perfil", "infra"):
            return None
    if bloque == "grupo":                      # las filiales viejas siguen sirviendo (mismas columnas de filial)
        for scope, campo in (("grupo", "empresas"), ("filiales", "rows")):
            vieja = db.cache_get(scope, key, days)
            if vieja and campo in vieja["payload"]:
                p = vieja["payload"]
                desc = [d for d in p.get("descartadas", []) if d.get("_bloque") in (None, "Empresa")]
                return {"ts": vieja["ts"], "rows": _con_fecha(p[campo], vieja["ts"]), "descartadas": desc}
    return None


def guardar_cache(db, bloque: str, key: str, rows: list, descartadas: list, etiqueta: str) -> None:
    db.cache_put(bloque, key, {"v": CACHE_V, "rows": rows, "descartadas": descartadas}, etiqueta=etiqueta)


# --------------------------------------------------------------------------
# Orquestación
# --------------------------------------------------------------------------
def make_ask(llm, meter: Usage, model: str | None, usados: set | None = None):
    """Envuelve el modelo: aplica el modelo elegido, suma los tokens y anota qué modelo respondió."""
    def ask(prompt: str, **kw) -> str:
        kw.setdefault("model", model)
        texto = llm(prompt, **kw)
        usado = getattr(llm, "last_usage", None)
        if usado is not None:
            meter.add(usado)
        if usados is not None:
            usados.add(getattr(llm, "last_model", None) or kw.get("model") or model)
        return texto
    return ask


@contextmanager
def _guard(db, e: Empresa, bloque: str, usuario: str, modelo: str, meter: Usage, t0: float):
    """Si algo falla, deja constancia en el log (con los tokens ya gastados) y propaga el error."""
    try:
        yield
    except Exception as exc:
        db.log(usuario=usuario, empresa=e.nombre, identificacion=e.id_num, pais=e.pais,
               origen="error", bloque=bloque, modelo=modelo, duracion_s=time.time() - t0,
               detalle=str(exc)[:500], llamadas=meter.calls, tokens_in=meter.prompt_tokens,
               tokens_out=meter.output_tokens)
        raise


def _matriz_desde_perfil(db, e: Empresa, res: Resultado, settings) -> Empresa:
    """Lo que falte de la casa matriz (directa y global) se toma de un Perfilamiento ya guardado."""
    if e.matriz and e.matriz_global:
        return e
    c = db.cache_get("perfil", clave_cache("perfil", e), settings.cache_days)
    filas = (c or {}).get("payload", {}).get("rows") or []
    datos = matriz_confirmada(filas[0]) if filas else {}
    if e.matriz:                                  # la directa la escribió el usuario: solo se completa la global
        datos = {k: v for k, v in datos.items() if k.startswith("matriz_global") or k == "pais_matriz_global"}
    if e.matriz_global:
        datos = {k: v for k, v in datos.items() if k not in ("matriz_global", "pais_matriz_global")}
    if not datos:
        return e
    partes = []
    if "matriz" in datos:
        partes.append(f"casa matriz directa: {datos['matriz']}")
    if "matriz_global" in datos:
        partes.append(f"casa matriz global: {datos['matriz_global']}")
    res.notas.append("Tomado del Perfilamiento guardado — " + "; ".join(partes) + ".")
    return replace(e, **datos)


def _global_del_grupo(e: Empresa, data: dict, fmap: dict, res: Resultado) -> Empresa:
    """Si el usuario no dio la casa matriz global y las fuentes la nombran (con cita real), se usa."""
    g = data.get("matriz_global") if isinstance(data, dict) else None
    if e.matriz_global or not isinstance(g, dict):
        return e
    nombre = clean_value(g.get("nombre"))
    src = fmap.get(_norm_src(g))
    if nombre == NO_ENCONTRADO or src is None or not quote_in_source(str(g.get("cita", "")), src["text"]):
        return e
    pais = clean_value(g.get("pais"))
    res.notas.append(f"Casa matriz global según {urlparse(src['url']).netloc}: {nombre}. Revísala: se comprobó la "
                     "cita, pero no pasó por el auditor.")
    return replace(e, matriz_global=nombre, pais_matriz_global="" if pais == NO_ENCONTRADO else pais)


def research_empresa(e: Empresa, *, bloque: str, llm, search, fetch, db, usuario: str, settings,
                     force: bool = False, progress=None) -> Resultado:
    """Investiga UN bloque ('perfil' | 'grupo' | 'infra') de una empresa.

    Para 'infra', `e` es la casa matriz directa (la que se investiga).
    Si falla una llamada al modelo, la excepción LLMError trae en `.partial` lo ya terminado.
    """
    if bloque not in BLOQUES:
        raise ValueError(f"Bloque desconocido: {bloque!r}. Debe ser uno de {BLOQUES}.")
    say = progress or (lambda m: None)
    t0, meter = time.time(), Usage()
    res = Resultado(empresa=e, bloque=bloque, uso=meter)
    modelo_log = settings.model
    mv = settings.model_verify if settings.model_verify and settings.model_verify != settings.model else None
    if mv:
        modelo_log = f"{settings.model} / {mv}"
    usados: set = set()
    ask = make_ask(llm, meter, settings.model, usados)
    etiqueta = ETIQUETA[bloque]
    # Una investigación gasta como mucho `firecrawl_por_bloque` créditos de Firecrawl (el tope mensual es de todo el equipo).
    lector = fetch.limitado(settings.firecrawl_por_bloque) if hasattr(fetch, "limitado") else fetch

    try:
        with _guard(db, e, bloque, usuario, modelo_log, meter, t0):
            if bloque == "grupo":
                e = _matriz_desde_perfil(db, e, res, settings)
            key = clave_cache(bloque, e)

            cache = None if force else leer_cache(db, bloque, key, settings.cache_days)
            if cache:
                say(f"{etiqueta}: datos ya verificados el {fecha_de(cache['ts'])} (sin gastar cuota).")
                res.filas = _restamp_perfil(cache["rows"], e) if bloque == "perfil" else cache["rows"]
                res.descartadas = cache["descartadas"]
                res.origen = "cache"
            else:
                res.origen = "busqueda"
                completa, json_ok = False, True     # sin fuentes no hay nada que guardar en caché
                objetivo = f" de la casa matriz {e.nombre}" if bloque == "infra" else ""
                say(f"{etiqueta}{objetivo}: buscando fuentes en la web…")
                grupos = None
                if bloque == "perfil":
                    pedidos_matriz = any(c in ("matriz", "matriz_global") for c, _ in CAMPOS_PERFIL
                                         if c not in _conocidos(e))
                    registro = max(3, settings.max_sources // 3)
                    grupos = [(queries_perfil(e), registro, ())]
                    if pedidos_matriz:          # cupo propio para encontrar al dueño
                        grupos.append((queries_propiedad(e), max(3, settings.max_sources - registro + 1), _DIRECTORIOS))
                fuentes = gather_sources(QUERIES[bloque](e), search, lector, settings, claves_para(bloque, e), grupos)
                pedidos = [c for c, _ in CAMPOS_PERFIL if c not in _conocidos(e)] if bloque == "perfil" else []
                if not fuentes:
                    res.avisos.append(f"{etiqueta}: la búsqueda web no devolvió fuentes legibles.")
                    if bloque == "perfil":
                        fila = _row_perfil(e, {}, {}, pedidos)
                        _finalizar_perfil(fila)
                        res.filas = [fila]
                else:
                    fmap = {f["id"]: f for f in fuentes}
                    say(f"{etiqueta}: el modelo lee {len(fuentes)} fuentes…")
                    try:
                        prompt = (prompt_perfil(e, fuentes, pedidos) if bloque == "perfil"
                                  else PROMPTS[bloque](e, fuentes))
                        data = _ask_json(ask, prompt)
                    except ValueError:
                        data, json_ok = {}, False
                        res.avisos.append(f"{etiqueta}: el modelo no devolvió JSON válido.")
                    data = data if isinstance(data, dict) else {}

                    if bloque == "perfil":
                        fila = _row_perfil(e, data.get("campos", {}), fmap, pedidos)
                        res.descartadas, avisos, completa = verificar_campos(ask, e, fila, fmap, mv, say)
                        res.avisos += avisos
                        if getattr(settings, "matriz_refuerzo", True) and necesita_refuerzo(e, fila):
                            extra, av2, ok2 = refuerzo_matriz(e, fila, fmap, search=search, fetch=lector, ask=ask,
                                                              model_verify=mv, settings=settings, say=say)
                            res.descartadas += extra
                            res.avisos += av2
                            completa = completa and ok2
                        if getattr(settings, "matriz_propia", True) and aplicar_matriz_propia(e, fila):
                            res.notas.append("Casa matriz: no se halló una controlante distinta; se anotó la propia "
                                             "empresa (por revisar en EMIS o la Superintendencia de Compañías).")
                        _finalizar_perfil(fila)
                        res.filas = [fila]
                    else:
                        if bloque == "grupo":
                            e = _global_del_grupo(e, data, fmap, res)
                            crudas = [_row_empresa(e, it, fmap) for it in data.get("empresas") or []]
                        else:
                            crudas = [_row_infra(e, it, fmap) for it in data.get("infraestructura") or []]
                        filas = _dedup([r for r in crudas if r])
                        res.filas, res.descartadas, avisos, completa = verificar_filas(
                            ask, e, filas, fmap, mv, say)
                        res.avisos += avisos
                    if completa and json_ok and _util({"rows": res.filas}):
                        guardar_cache(db, bloque, key, res.filas, res.descartadas,
                                      e.matriz_efectiva if bloque == "grupo" else e.nombre)
            if bloque != "perfil":
                res.filas = [estampar(bloque, dict(r), e) for r in res.filas]
            res.empresa = e
            res.duracion_s = time.time() - t0
            gastados = lector.firecrawl_gastados() if hasattr(lector, "firecrawl_gastados") else 0
            if gastados:
                res.notas.append(f"Firecrawl: {gastados} crédito{'s' if gastados != 1 else ''} en esta investigación "
                                 "(sitios oficiales y páginas difíciles).")
            respaldo = sorted(m for m in usados if m and m not in (settings.model, mv))
            if respaldo:
                res.notas.append(f"Respondió el modelo de respaldo ({', '.join(respaldo)}): el elegido estaba saturado o ya no existe. Si se repite, elige otro en Ajustes.")
                modelo_log += f" (+respaldo {', '.join(respaldo)})"
            conteos = {"grupo": {"n_empresas": len(res.filas)}, "infra": {"n_infra": len(res.filas)}}.get(bloque, {})
            db.log(usuario=usuario, empresa=e.nombre, identificacion=e.id_num, pais=e.pais,
                   origen=res.origen, bloque=bloque, modelo=modelo_log if meter.calls else "",
                   duracion_s=res.duracion_s, detalle=" | ".join(res.avisos)[:500],
                   n_no_encontrado=sum(r.get("_nne", 0) for r in res.filas),
                   n_por_revisar=sum(1 for r in res.filas if r.get("_verificacion") == "dudoso"),
                   n_descartadas=len(res.descartadas), llamadas=meter.calls,
                   tokens_in=meter.prompt_tokens, tokens_out=meter.output_tokens, **conteos)
    except LLMError as exc:
        res.duracion_s = time.time() - t0
        exc.partial = res
        raise
    return res
