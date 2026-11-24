"""Mide el rendimiento REAL del pipeline (sin tocar la app ni su base de datos).

    .venv\\Scripts\\python herramientas\\benchmark_rendimiento.py
    .venv\\Scripts\\python herramientas\\benchmark_rendimiento.py --bloques perfil infra --solo "Novacero S.A." --pais Ecuador

Usa tus claves del .env, una base temporal (ignora la caché y no escribe en Neon) y fuerza la búsqueda. Gasta cuota real.
Mide, por empresa y bloque: tiempo de BÚSQUEDA+LECTURA, del MODELO (Gemini) y total, consultas, páginas, filas,
campos «No encontrado», tokens y créditos de Firecrawl. Guarda todo en benchmark_resultado.json.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _medicion import C, envolver_fetch, envolver_search, parchear_modelo       # noqa: E402
from core import llm as llm_mod                                                 # noqa: E402
from core import search as search_mod                                           # noqa: E402
from core.config import Settings                                                # noqa: E402
from core.db import DB                                                          # noqa: E402
from core.pipeline import Empresa, research_empresa                             # noqa: E402

EMPRESAS = [("Novacero S.A.", "Ecuador"), ("Electro Dunas S.A.A.", "Perú"), ("Cementos Argos S.A.", "Colombia")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bloques", nargs="+", default=["perfil", "grupo", "infra"], choices=["perfil", "grupo", "infra"])
    ap.add_argument("--solo", nargs="+", help="nombres de empresa (reemplaza la lista de prueba)")
    ap.add_argument("--pais", default="Colombia", help="país para --solo")
    a = ap.parse_args()
    empresas = [(n, a.pais) for n in a.solo] if a.solo else EMPRESAS

    cfg = Settings.from_env()
    if not cfg.gemini_api_key:
        sys.exit("Falta GEMINI_API_KEY en .env")
    db = DB(str(Path(tempfile.mkdtemp(prefix="bench_")) / "bench.db"))
    presupuesto = search_mod.Presupuesto(cfg.firecrawl_tope_mes if cfg.firecrawl_api_key else 0)
    reservar = presupuesto.reservar

    def contar(n):
        ok = reservar(n)
        if ok:
            C.firecrawl += n
        return ok

    presupuesto.reservar = contar
    parchear_modelo(llm_mod)
    llm = llm_mod.GeminiLLM(cfg.gemini_api_key, cfg.model, cfg.min_interval, respaldos=cfg.respaldos,
                            timeout_s=cfg.gemini_timeout, max_total_s=cfg.gemini_total_s)
    buscar = envolver_search(search_mod.make_search(cfg.search_provider, cfg.tavily_api_key, exa_key=cfg.exa_api_key,
                                                    firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto))
    leer = envolver_fetch(search_mod.make_fetch(firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto,
                                                jina=cfg.jina, jina_key=cfg.jina_api_key))
    print(f"Modelo: {cfg.model} | buscador: {cfg.search_provider} | tavily={bool(cfg.tavily_api_key)} "
          f"exa={bool(cfg.exa_api_key)} firecrawl={bool(cfg.firecrawl_api_key)} jina={cfg.jina}\n")

    filas_out, t_total = [], time.time()
    for nombre, pais in empresas:
        for bloque in a.bloques:
            C.reset()
            marcas, t0 = {}, time.time()

            def decir(msg, marcas=marcas, t0=t0):
                if "el modelo lee" in msg.lower() and "lee" not in marcas:
                    marcas["lee"] = time.time() - t0
                print(f"    [{time.time() - t0:5.1f}s] {msg}")

            print(f"== {nombre} ({pais}) · {bloque}")
            err, res = "", None
            try:
                res = research_empresa(Empresa(nombre=nombre, pais=pais), bloque=bloque, llm=llm, search=buscar, fetch=leer,
                                       db=db, usuario="benchmark", settings=cfg, force=True, progress=decir)
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"[:200]
                print("    ERROR", err)
            total = time.time() - t0
            lee = marcas.get("lee")
            r = {"empresa": nombre, "pais": pais, "bloque": bloque, "error": err, "total_s": round(total, 1),
                 "busqueda_y_lectura_s": round(lee, 1) if lee is not None else None,
                 "modelo_y_verificacion_s": round(total - lee, 1) if lee is not None else None,
                 "consultas": len(C.busquedas), "consultas_s_suma": round(sum(C.busquedas), 1),
                 "consultas_sin_resultado": sum(1 for h in C.hits if h == 0),
                 "paginas_leidas": len(C.lecturas), "lectura_mas_lenta_s": round(max(C.lecturas, default=0), 1),
                 "llamadas_modelo": len(C.modelo), "modelo_s_suma": round(sum(C.modelo), 1),
                 "firecrawl_creditos": C.firecrawl}
            if res is not None:
                r.update({"filas": len(res.filas), "descartadas": len(res.descartadas),
                          "no_encontrado": sum(x.get("_nne", 0) for x in res.filas),
                          "por_revisar": sum(1 for x in res.filas if x.get("_verificacion") == "dudoso"),
                          "tokens": res.uso.total_tokens, "avisos": res.avisos[:3], "notas": res.notas[:3]})
            filas_out.append(r)
            print(f"    -> total {r['total_s']}s | búsqueda+lectura {r['busqueda_y_lectura_s']}s | modelo+verif "
                  f"{r['modelo_y_verificacion_s']}s | {r['consultas']} consultas ({r['consultas_sin_resultado']} vacías) | "
                  f"{r['paginas_leidas']} páginas | filas {r.get('filas')} | no_encontrado {r.get('no_encontrado')} | "
                  f"tokens {r.get('tokens')} | firecrawl {r['firecrawl_creditos']}\n")

    print("=" * 70)
    ok = [r for r in filas_out if not r["error"] and r["busqueda_y_lectura_s"] is not None]
    for b in a.bloques:
        xs = [r for r in ok if r["bloque"] == b]
        if xs:
            print(f"{b:7s} n={len(xs)}  total mediana {st.median(r['total_s'] for r in xs):.0f}s  "
                  f"(búsqueda+lectura {st.median(r['busqueda_y_lectura_s'] for r in xs):.0f}s, "
                  f"modelo {st.median(r['modelo_y_verificacion_s'] for r in xs):.0f}s)")
    print(f"Tiempo total del benchmark: {time.time() - t_total:.0f}s")
    out = ROOT / "benchmark_resultado.json"
    out.write_text(json.dumps({"config": {"modelo": cfg.model, "buscador": cfg.search_provider, "max_sources": cfg.max_sources,
                                          "page_chars": cfg.page_chars, "lectura_max_s": cfg.lectura_max_s,
                                          "matriz_refuerzo": cfg.matriz_refuerzo, "min_interval": cfg.min_interval},
                               "resultados": filas_out}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Guardado en {out}")


if __name__ == "__main__":
    main()
