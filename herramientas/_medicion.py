"""Cronómetros compartidos por benchmark_rendimiento.py y evaluar_contra_referencia.py.

Envuelven la búsqueda, el lector de páginas y Gemini para medir tiempos SIN perder los atributos que usa el pipeline
(`search.profundo`, `fetch.limitado`, `fetch.firecrawl_gastados`): si se perdieran, la medición no correría el mismo código
que la app.
"""
from __future__ import annotations

import threading
import time


class Cronos:
    """Acumula tiempos de llamadas hechas desde varios hilos."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.busquedas, self.lecturas, self.modelo, self.hits = [], [], [], []
        self.firecrawl = 0

    def add(self, lista, dt):
        with self.lock:
            lista.append(dt)


C = Cronos()


def _medir_busqueda(fn):
    def f(q, n=6):
        t = time.time()
        r = fn(q, n)
        C.add(C.busquedas, time.time() - t)
        C.add(C.hits, len(r or []))
        return r
    return f


def envolver_search(fn):
    f = _medir_busqueda(fn)
    if hasattr(fn, "profundo"):
        f.profundo = _medir_busqueda(fn.profundo)
    return f


def envolver_fetch(fn):
    def f(url):
        t = time.time()
        r = fn(url)
        C.add(C.lecturas, time.time() - t)
        return r

    if hasattr(fn, "limitado"):
        f.limitado = lambda n: envolver_fetch(fn.limitado(n))
    if hasattr(fn, "firecrawl_gastados"):
        f.firecrawl_gastados = fn.firecrawl_gastados
    return f


def parchear_modelo(llm_mod):
    orig = llm_mod.GeminiLLM.__call__

    def medido(self, *a, **k):
        t = time.time()
        try:
            return orig(self, *a, **k)
        finally:
            C.add(C.modelo, time.time() - t)

    llm_mod.GeminiLLM.__call__ = medido
