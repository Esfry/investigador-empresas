"""Búsqueda web gratuita + descarga de páginas.

La búsqueda integrada de Gemini no está en la capa gratuita, así que la búsqueda la hace un
buscador aparte y Gemini solo lee y estructura lo encontrado:

- "ddgs":   DuckDuckGo, gratis y sin clave. No es oficial y a veces limita, sobre todo desde
            servidores en la nube.
- "tavily": API con capa gratuita (requiere TAVILY_API_KEY). Más estable desde un servidor.
- "auto":   DuckDuckGo y, si no devuelve nada y hay clave de Tavily, Tavily. (Por defecto.)

Un "hit" es un dict: {"title", "url", "snippet"}.
"""
from __future__ import annotations

import io
import time
from typing import Callable
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")

SearchFn = Callable[[str, int], list]


def _ddgs() -> SearchFn:
    def search(query: str, n: int = 6) -> list:
        try:
            from ddgs import DDGS
        except ImportError:  # nombre antiguo del paquete
            from duckduckgo_search import DDGS  # type: ignore

        for intento in range(2):
            try:
                raw = DDGS().text(query, max_results=n) or []
                return [{"title": r.get("title", ""), "url": r.get("href", ""),
                         "snippet": r.get("body", "")} for r in raw if r.get("href")]
            except Exception:  # noqa: BLE001  (límite de DuckDuckGo, red, etc.)
                time.sleep(2 + 3 * intento)
        return []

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


def _auto(tavily_key: str) -> SearchFn:
    ddg = _ddgs()
    tav = _tavily(tavily_key) if tavily_key else None

    def search(query: str, n: int = 6) -> list:
        hits = ddg(query, n)
        if not hits and tav is not None:
            hits = tav(query, n)
        return hits

    return search


def make_search(provider: str = "auto", tavily_key: str = "") -> SearchFn:
    provider = (provider or "auto").lower()
    if provider == "tavily":
        if not tavily_key:
            raise ValueError("SEARCH_PROVIDER=tavily requiere TAVILY_API_KEY en .env")
        return _tavily(tavily_key)
    if provider == "ddgs":
        return _ddgs()
    return _auto(tavily_key)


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


def fetch_page(url: str, max_chars: int = 60_000, timeout: int = 15) -> str:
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
