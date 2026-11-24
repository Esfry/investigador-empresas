"""Diagnóstico de la casa matriz de UNA empresa: qué consultas se hacen, qué páginas salen, cuáles se leen (y con qué
método) y si en el texto aparece algún accionista o controlante. No llama a Gemini: sirve para ver si el problema es
la búsqueda/lectura o la extracción.

Uso (desde la carpeta del proyecto):
    .venv\\Scripts\\python herramientas\\diagnostico_matriz.py "NOVACERO S.A." --id 0590038601001
    .venv\\Scripts\\python herramientas\\diagnostico_matriz.py "Fermagri S.A." --pais Ecuador

Escribe además `diagnostico_matriz.json` con todo lo leído.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

CLAVES = re.compile(r"accionist|socio|propietari|controlante|matriz|subsidiaria|filial de|holding|participaci", re.I)


def fragmentos(texto: str, n: int = 3, ancho: int = 140) -> list[str]:
    out = []
    for m in CLAVES.finditer(texto):
        a = max(0, m.start() - ancho // 2)
        out.append(re.sub(r"\s+", " ", texto[a:a + ancho]))
        if len(out) >= n:
            break
    return out


def gleif(nombre: str) -> list[str]:
    """Prueba rápida del registro público de LEI (trae «matriz directa» cuando la empresa tiene LEI)."""
    import requests
    try:
        r = requests.get("https://api.gleif.org/api/v1/lei-records", timeout=15,
                         params={"filter[entity.legalName]": nombre, "page[size]": 3})
        if r.status_code != 200:
            return [f"GLEIF respondió {r.status_code}"]
        datos = r.json().get("data", [])
        if not datos:
            return ["GLEIF: sin registro con ese nombre exacto"]
        out = []
        for d in datos:
            ent = d["attributes"]["entity"]
            rel = d.get("relationships", {}).get("direct-parent", {}).get("links", {}).get("reporting-exception") or \
                d.get("relationships", {}).get("direct-parent", {}).get("links", {}).get("lei-record")
            out.append(f'{ent["legalName"]["name"]} ({ent.get("legalAddress", {}).get("country")}) · matriz directa: {rel or "no informada"}')
        return out
    except Exception as exc:  # noqa: BLE001
        return [f"GLEIF falló: {type(exc).__name__}: {exc}"[:200]]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("nombre")
    ap.add_argument("--id", default="")
    ap.add_argument("--pais", default="Ecuador")
    ap.add_argument("--paginas", type=int, default=5, help="páginas a leer por consulta")
    a = ap.parse_args()

    from core import search as search_mod
    from core.config import Settings
    from core.pipeline import Empresa, queries_matriz

    cfg = Settings.from_env()
    print(f"Claves: Firecrawl={'sí' if cfg.firecrawl_api_key else 'NO'} Tavily={'sí' if cfg.tavily_api_key else 'NO'} "
          f"Exa={'sí' if cfg.exa_api_key else 'NO'}")
    presupuesto = search_mod.Presupuesto(cfg.firecrawl_tope_mes if cfg.firecrawl_api_key else 0)
    gastados = {"n": 0}
    reservar = presupuesto.reservar

    def contar(n):
        ok = reservar(n)
        if ok:
            gastados["n"] += n
        return ok

    presupuesto.reservar = contar
    buscar = search_mod.make_search(cfg.search_provider, cfg.tavily_api_key, exa_key=cfg.exa_api_key,
                                    firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto)
    profundo = getattr(buscar, "profundo", buscar)
    leer = search_mod.make_fetch(firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto, jina=cfg.jina,
                                 jina_key=cfg.jina_api_key).limitado(12)

    e = Empresa(nombre=a.nombre, id_num=a.id, id_tipo="", pais=a.pais)
    fila = {"matriz": "No encontrado", "id_matriz": "No encontrado", "pais_matriz": "No encontrado"}
    consultas = queries_matriz(e, fila)

    print("\n== GLEIF (registro público de LEI)")
    for linea in gleif(a.nombre):
        print("  ", linea)

    reporte = []
    for q in consultas:
        print(f"\n== CONSULTA: {q}")
        t = time.time()
        try:
            res = profundo(q, 6) or []
        except Exception as exc:  # noqa: BLE001
            print("   búsqueda falló:", type(exc).__name__, str(exc)[:120])
            continue
        print(f"   {len(res)} resultados en {time.time() - t:.1f}s")
        for h in res[:a.paginas]:
            url = h.get("url") or h.get("href") or ""
            dominio = urllib.parse.urlparse(url).netloc
            oficial = search_mod.es_oficial(url)
            antes = gastados["n"]
            t = time.time()
            try:
                texto = leer(url) or ""
            except Exception as exc:  # noqa: BLE001
                texto = ""
                print(f"   ✗ {dominio} falló: {type(exc).__name__}")
            via = "Firecrawl" if gastados["n"] > antes else "directo/Jina"
            frag = fragmentos(texto)
            print(f"   {'[OFICIAL] ' if oficial else ''}{dominio} · {len(texto)} caracteres · {via} · {time.time() - t:.1f}s")
            for f in frag:
                print(f"        … {f}")
            reporte.append({"consulta": q, "url": url, "oficial": oficial, "caracteres": len(texto), "via": via,
                            "fragmentos": frag, "titulo": h.get("title", "")})

    print(f"\nCréditos de Firecrawl gastados en este diagnóstico: {gastados['n']}")
    (ROOT / "diagnostico_matriz.json").write_text(json.dumps(
        {"empresa": a.nombre, "consultas": consultas, "paginas": reporte}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Detalle completo en diagnostico_matriz.json")


if __name__ == "__main__":
    main()
