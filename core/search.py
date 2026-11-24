"""Búsqueda web gratuita + descarga de páginas.

La búsqueda integrada de Gemini no está en la capa gratuita, así que la búsqueda la hace un
buscador aparte y Gemini solo lee y estructura lo encontrado:

- "ddgs":      DuckDuckGo, gratis y sin clave. No es oficial y a veces limita, sobre todo desde
               servidores en la nube.
- "tavily":    API con capa gratuita (TAVILY_API_KEY, 1.000 créditos/mes).
- "exa":       API con capa gratuita mensual (EXA_API_KEY). Índice propio, bueno para empresas.
- "firecrawl": API con capa gratuita (FIRECRAWL_API_KEY, 1.000 créditos/mes; buscar gasta 2 por
               cada 10 resultados). Mejor guardarla para LEER páginas difíciles (ver `make_fetch`).
- "auto":      DuckDuckGo → Tavily → Exa → Firecrawl: pasa al siguiente solo si el anterior no
               devuelve nada (y si hay clave). (Por defecto.)

Lectura de páginas (`make_fetch`), en capas y de la más barata a la más cara:
  1. descarga directa (gratis);
  2. si la página sale vacía o casi vacía (sitios hechos con JavaScript, bloqueos 403): Jina Reader,
     gratis y sin clave (20 páginas por minuto; con JINA_API_KEY, más);
  3. si sigue vacía y hay FIRECRAWL_API_KEY: Firecrawl (1 crédito por página), con un tope mensual.
SITIOS OFICIALES (registros y reguladores: supercias.gob.ec, smv.gob.pe, cmfchile.cl, rues.org.co…): se leen primero con
Firecrawl, que entra con su propia infraestructura y no nos expone a que el sitio bloquee la IP de la app por hacer varias
peticiones seguidas. Sin créditos o sin clave, se leen directo pero con una pausa entre peticiones al mismo dominio.
Cada investigación puede gastar como mucho `firecrawl_por_bloque` créditos (ver `make_fetch(...).limitado(n)`).

Un "hit" es un dict: {"title", "url", "snippet"}.
"""
from __future__ import annotations

import io
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Callable
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .util import norm

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SearchFn = Callable[[str, int], list]
log = logging.getLogger(__name__)


class _Cortacircuito:
    """Si DuckDuckGo falla varias veces seguidas (límite de uso, red), se salta un rato en vez de gastar ~20 s en cada
    consulta reintentando; los demás buscadores de la cadena responden de inmediato."""

    def __init__(self, fallos_max: int = 2, pausa_s: float = 180.0):
        self.fallos_max, self.pausa_s = fallos_max, pausa_s
        self.fallos, self.hasta = 0, 0.0
        self.lock = threading.Lock()

    def abierto(self) -> bool:
        with self.lock:
            return time.time() < self.hasta

    def fallo(self) -> None:
        with self.lock:
            self.fallos += 1
            if self.fallos >= self.fallos_max:
                self.hasta, self.fallos = time.time() + self.pausa_s, 0

    def exito(self) -> None:
        with self.lock:
            self.fallos = 0


def _ddgs() -> SearchFn:
    corte = _Cortacircuito()

    def search(query: str, n: int = 6) -> list:
        if corte.abierto():
            return []
        try:
            from ddgs import DDGS
        except ImportError:  # nombre antiguo del paquete
            from duckduckgo_search import DDGS  # type: ignore

        for intento in range(2):
            try:
                raw = DDGS(timeout=8).text(query, max_results=n) or []
                corte.exito()
                return [{"title": r.get("title", ""), "url": r.get("href", ""),
                         "snippet": r.get("body", "")} for r in raw if r.get("href")]
            except Exception:  # noqa: BLE001  (límite de DuckDuckGo, red, etc.)
                corte.fallo()
                if corte.abierto():
                    break
                time.sleep(1)
        return []

    search.cortacircuito = corte      # type: ignore[attr-defined]
    return search


def _tavily(api_key: str) -> SearchFn:
    def search(query: str, n: int = 6) -> list:
        try:
            r = requests.post(
                "https://api.tavily.com/search",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"query": query, "max_results": n, "search_depth": "basic"},
                timeout=30,
            )
            r.raise_for_status()
            return [{"title": x.get("title", ""), "url": x.get("url", ""),
                     "snippet": x.get("content", "")} for x in r.json().get("results", [])]
        except Exception:  # noqa: BLE001
            return []

    return search


def _exa(api_key: str) -> SearchFn:
    def search(query: str, n: int = 6) -> list:
        try:
            r = requests.post(
                "https://api.exa.ai/search",
                headers={"x-api-key": api_key, "Content-Type": "application/json"},
                json={"query": query, "numResults": n, "type": "auto",
                      "contents": {"highlights": {"numSentences": 3, "highlightsPerUrl": 2}}},
                timeout=30,
            )
            r.raise_for_status()
            out = []
            for x in r.json().get("results", []):
                resumen = " … ".join(x.get("highlights") or []) or (x.get("text") or "")[:600]
                if x.get("url"):
                    out.append({"title": x.get("title") or "", "url": x["url"], "snippet": resumen})
            return out
        except Exception:  # noqa: BLE001
            return []

    return search


FIRECRAWL_API = "https://api.firecrawl.dev/v2"
FIRECRAWL_TOPE_MES = 900          # la capa gratis trae 1.000 créditos al mes: se deja margen


class Presupuesto:
    """Créditos de Firecrawl gastados en el mes (hora de Bogotá), guardados en la base para todo el equipo.

    `leer`/`guardar` son db.get_setting / db.set_setting; sin base, cuenta en memoria.
    """

    def __init__(self, tope: int = FIRECRAWL_TOPE_MES, leer=None, guardar=None):
        self.tope = max(0, int(tope or 0))
        self._mem: dict = {}
        self._leer = leer or (lambda k, d=None: self._mem.get(k, d))
        self._guardar = guardar or (lambda k, v: self._mem.__setitem__(k, v))
        self._lock = threading.Lock()

    @staticmethod
    def _clave() -> str:
        return "firecrawl:" + datetime.now(timezone(timedelta(hours=-5))).strftime("%Y-%m")

    def usados(self) -> int:
        try:
            return int(self._leer(self._clave(), "0") or 0)
        except (TypeError, ValueError):
            return 0

    def reservar(self, n: int) -> bool:
        """Aparta `n` créditos si caben en el tope del mes (0 = Firecrawl apagado)."""
        with self._lock:
            usados = self.usados()
            if not self.tope or usados + n > self.tope:
                return False
            self._guardar(self._clave(), str(usados + n))
            return True

    def estado(self) -> dict:
        return {"usados_mes": self.usados(), "tope_mes": self.tope}


def _firecrawl(api_key: str, presupuesto: Presupuesto) -> SearchFn:
    def search(query: str, n: int = 6) -> list:
        costo = 2 * max(1, -(-n // 10))           # 2 créditos por cada 10 resultados
        if not presupuesto.reservar(costo):
            return []
        try:
            r = requests.post(f"{FIRECRAWL_API}/search",
                              headers={"Authorization": f"Bearer {api_key}"},
                              json={"query": query, "limit": n, "ignoreInvalidURLs": True, "timeout": 30000},
                              timeout=40)
            r.raise_for_status()
            data = r.json().get("data") or {}
            web = data.get("web", []) if isinstance(data, dict) else data
            return [{"title": x.get("title", ""), "url": x.get("url", ""),
                     "snippet": x.get("description") or x.get("snippet") or ""}
                    for x in web if x.get("url")]
        except Exception:  # noqa: BLE001
            return []

    return search


_GENERICAS = {"empresa", "empresas", "sociedad", "anonima", "compania", "grupo", "corporacion", "limitada", "holding",
              "cerrada", "abierta", "the", "and", "del", "las", "los", "s.a.", "s.a", "sac", "saa", "ltda"}


def relevantes(query: str, hits: list) -> list:
    """Quita los resultados que no tienen que ver con la consulta.

    Algunos buscadores (DuckDuckGo desde servidores en la nube, que ahora mezcla Yahoo, Wikipedia y otros)
    devuelven portadas genéricas (YouTube, CNN…) cuando no encuentran nada. Un resultado sirve si nombra lo
    que va entre comillas en la consulta (el nombre de la empresa) y, con «site:», si es de ese sitio.
    """
    citas = re.findall(r'"([^"]+)"', query)
    claves = {w for c in citas for w in re.split(r"[^a-z0-9]+", norm(c))
              if len(w) >= 4 and w not in _GENERICAS and not w.isdigit()}
    digitos = {re.sub(r"\D", "", c) for c in citas if len(re.sub(r"\D", "", c)) >= 8}
    sitios = [x.lower().lstrip(".") for x in re.findall(r"site:([\w.-]+)", query)]
    out = []
    for h in hits:
        url = (h.get("url") or "").lower()
        if sitios and not any(si in urlparse(url).netloc for si in sitios):
            continue
        if claves or digitos:
            texto = norm(f"{h.get('title', '')} {h.get('snippet', '')} {url}")
            if not (any(k in texto for k in claves) or any(d in re.sub(r"\D", "", texto) for d in digitos)):
                continue
        out.append(h)
    return out


def _cadena(buscadores: list) -> SearchFn:
    def buscar(query: str, n: int, profundo: bool) -> list:
        # Una búsqueda restringida a un sitio (site:) que no trae nada suele ser un «no hay» legítimo:
        # no se gasta la cuota de los buscadores de pago repitiéndola. La excepción es la búsqueda «profunda»
        # (refuerzo de la casa matriz): ahí el dato vale la pena y se prueban todos los buscadores.
        candidatos = buscadores[:1] if ("site:" in query and not profundo) else buscadores
        for buscar_en in candidatos:
            hits = relevantes(query, buscar_en(query, n) or [])
            if hits:
                return hits
        return []

    def search(query: str, n: int = 6) -> list:
        return buscar(query, n, False)

    def profundo(query: str, n: int = 6) -> list:
        return buscar(query, n, True)

    search.profundo = profundo        # type: ignore[attr-defined]
    return search


def make_search(provider: str = "auto", tavily_key: str = "", *, exa_key: str = "", firecrawl_key: str = "",
                presupuesto: Presupuesto | None = None) -> SearchFn:
    provider = (provider or "auto").lower()
    presupuesto = presupuesto or Presupuesto()
    requiere = {"tavily": ("TAVILY_API_KEY", tavily_key), "exa": ("EXA_API_KEY", exa_key),
                "firecrawl": ("FIRECRAWL_API_KEY", firecrawl_key)}
    if provider in requiere and not requiere[provider][1]:
        raise ValueError(f"SEARCH_PROVIDER={provider} requiere {requiere[provider][0]} en .env")
    if provider == "tavily":
        return _cadena([_tavily(tavily_key)])
    if provider == "exa":
        return _cadena([_exa(exa_key)])
    if provider == "firecrawl":
        return _cadena([_firecrawl(firecrawl_key, presupuesto)])
    if provider == "ddgs":
        return _cadena([_ddgs()])
    cadena = [_ddgs()]
    if tavily_key:
        cadena.append(_tavily(tavily_key))
    if exa_key:
        cadena.append(_exa(exa_key))
    if firecrawl_key:
        cadena.append(_firecrawl(firecrawl_key, presupuesto))
    return _cadena(cadena)


PDF_MAX_BYTES = 8_000_000
PDF_MAX_PAGINAS = 120


def texto_pdf(datos: bytes, max_chars: int = 60_000) -> str:
    """Texto de un PDF (memorias anuales, informes, registros). Vacío si no se puede leer."""
    try:
        from pypdf import PdfReader
    except ImportError:          # falta `pip install -r requirements.txt`
        return ""
    try:
        lector = PdfReader(io.BytesIO(datos))
        partes, total = [], 0
        for pagina in lector.pages[:PDF_MAX_PAGINAS]:
            t = " ".join((pagina.extract_text() or "").split())
            if t:
                partes.append(t)
                total += len(t)
                if total >= max_chars:
                    break
        return " ".join(partes)[:max_chars]
    except Exception:  # noqa: BLE001  (PDF dañado, cifrado o cortado)
        return ""


def fetch_page(url: str, max_chars: int = 60_000, timeout: int = 10) -> str:
    """Texto visible de una página HTML o de un PDF (vacío si falla o es otro tipo de archivo).

    Devuelve hasta `max_chars`; después la investigación se queda con los trozos que hablan de lo que se
    busca (ver `pipeline.extracto`), no solo con el principio de la página.
    """
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=timeout, stream=True)
        ctype = r.headers.get("content-type", "").lower()
        if r.status_code != 200:
            return ""
        if "pdf" in ctype or urlparse(url).path.lower().endswith(".pdf"):
            return texto_pdf(r.raw.read(PDF_MAX_BYTES, decode_content=True), max_chars)
        if "html" not in ctype and "text" not in ctype:
            return ""
        raw = r.raw.read(1_500_000, decode_content=True)
        html = raw.decode(r.encoding or "utf-8", errors="ignore")
    except Exception:  # noqa: BLE001
        return ""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "svg"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split())[:max_chars]


def fetch_jina(url: str, max_chars: int = 60_000, api_key: str = "", timeout: int = 20) -> str:
    """Jina Reader: abre la página en un navegador (sirve para sitios hechos con JavaScript) y devuelve el texto.
    Gratis y sin clave, 20 páginas por minuto por IP; con clave el límite sube."""
    headers = {"X-Return-Format": "text", "X-Timeout": "15"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        r = requests.get(f"https://r.jina.ai/{url}", headers=headers, timeout=timeout)
        if r.status_code != 200:
            return ""
        return " ".join(r.text.split())[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


def fetch_firecrawl(url: str, api_key: str, max_chars: int = 60_000) -> str:
    """Firecrawl /scrape: navegador real, proxies y lector de PDF. 1 crédito por página."""
    try:
        r = requests.post(f"{FIRECRAWL_API}/scrape",
                          headers={"Authorization": f"Bearer {api_key}"},
                          json={"url": url, "formats": ["markdown"], "onlyMainContent": True, "timeout": 40000,
                                "maxAge": 7 * 24 * 3600 * 1000},
                          timeout=50)
        r.raise_for_status()
        texto = (r.json().get("data") or {}).get("markdown") or ""
        return " ".join(texto.split())[:max_chars]
    except Exception:  # noqa: BLE001
        return ""


MIN_TEXTO = 500     # menos que esto suele ser una página vacía (JavaScript), un bloqueo o un aviso de cookies
# Redes sociales y portales de video: no tienen el dato y no vale la pena gastar Jina ni Firecrawl en ellos.
SIN_LECTOR = ("youtube.com", "youtu.be", "facebook.com", "instagram.com", "tiktok.com", "twitter.com", "x.com",
              "linkedin.com", "pinterest.", "spotify.com")

# Registros, superintendencias, bolsas y reguladores: el dato más confiable (accionistas, grupo, estado) y los sitios que
# más fácil bloquean. Además de esta lista, cualquier dominio «.gob.» o «.gov.» cuenta como oficial.
OFICIALES = ("supercias.gob.ec", "sri.gob.ec", "rues.org.co", "supersociedades.gov.co", "superfinanciera.gov.co",
             "sunat.gob.pe", "smv.gob.pe", "sunarp.gob.pe", "cmfchile.cl", "sii.cl", "bvl.com.pe",
             "bolsadequito.com", "bolsadevaloresguayaquil.com", "bvc.com.co")


def es_oficial(url: str) -> bool:
    dom = urlparse(url if "//" in url else f"//{url}").netloc.lower().split(":")[0]
    if not dom:
        return False
    return (any(dom == d or dom.endswith("." + d) for d in OFICIALES)
            or ".gob." in f".{dom}" or ".gov." in f".{dom}")


class Cortes:
    """Pausa entre peticiones directas al mismo dominio (por defecto 2,5 s), para que un sitio oficial no nos bloquee."""

    def __init__(self, pausa: float = 2.5):
        self.pausa = pausa
        self._ultima: dict = {}
        self._candados: dict = {}
        self._global = threading.Lock()

    def esperar(self, dominio: str) -> None:
        with self._global:
            candado = self._candados.setdefault(dominio, threading.Lock())
        with candado:
            espera = self.pausa - (time.time() - self._ultima.get(dominio, 0.0))
            if espera > 0:
                time.sleep(espera)
            self._ultima[dominio] = time.time()


def make_fetch(*, firecrawl_key: str = "", presupuesto: Presupuesto | None = None, jina: bool = True,
               jina_key: str = "", directa=fetch_page, lector_jina=fetch_jina, lector_firecrawl=fetch_firecrawl,
               cortes: Cortes | None = None, tope_firecrawl: int | None = None):
    """Lector en capas: directa → Jina (gratis) → Firecrawl (créditos). Devuelve el texto más largo obtenido.

    Los sitios oficiales (`es_oficial`) van primero por Firecrawl, y si no se puede, directo con pausa por dominio.
    `fetch.limitado(n)` da un lector que comparte todo pero gasta como máximo `n` créditos de Firecrawl
    (se usa uno por investigación); `fetch.firecrawl_gastados()` dice cuántos lleva.
    """
    presupuesto = presupuesto or Presupuesto(0)
    cortes = cortes or Cortes()
    gastados = [0]
    candado = threading.Lock()

    def reservar(n: int) -> bool:
        with candado:
            if tope_firecrawl is not None and gastados[0] + n > tope_firecrawl:
                return False
            if presupuesto.reservar(n):
                gastados[0] += n
                return True
            return False

    def fetch(url: str) -> str:
        dominio = urlparse(url).netloc.lower()
        if any(d in dominio for d in SIN_LECTOR):
            return directa(url) or ""
        texto = ""
        if es_oficial(url):
            if firecrawl_key and reservar(1):
                texto = lector_firecrawl(url, firecrawl_key) or ""
                if len(texto) >= MIN_TEXTO:
                    log.info("Firecrawl leyó el sitio oficial %s (%d caracteres)", url, len(texto))
                    return texto
            cortes.esperar(dominio)
        directo = directa(url) or ""
        if len(directo) > len(texto):
            texto = directo
        if len(texto) >= MIN_TEXTO:
            return texto
        if jina:
            otro = lector_jina(url, api_key=jina_key) or ""
            if len(otro) > len(texto):
                texto = otro
            if len(texto) >= MIN_TEXTO:
                return texto
        if firecrawl_key and not es_oficial(url) and reservar(1):
            otro = lector_firecrawl(url, firecrawl_key) or ""
            if len(otro) > len(texto):
                log.info("Firecrawl leyó %s (%d caracteres)", url, len(otro))
                texto = otro
        return texto

    fetch.limitado = lambda n: make_fetch(      # type: ignore[attr-defined]
        firecrawl_key=firecrawl_key, presupuesto=presupuesto, jina=jina, jina_key=jina_key, directa=directa,
        lector_jina=lector_jina, lector_firecrawl=lector_firecrawl, cortes=cortes, tope_firecrawl=n)
    fetch.firecrawl_gastados = lambda: gastados[0]      # type: ignore[attr-defined]
    return fetch
