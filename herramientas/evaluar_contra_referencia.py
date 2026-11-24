"""Evalúa la CALIDAD del pipeline contra un universo ya completo (tu Excel de referencia).

    .venv\\Scripts\\python herramientas\\evaluar_contra_referencia.py                 # 6 empresas por bloque
    .venv\\Scripts\\python herramientas\\evaluar_contra_referencia.py --n 3 --bloques perfil infra
    .venv\\Scripts\\python herramientas\\evaluar_contra_referencia.py --solo NOVACERO ADELCA

Lee referencia/GESTION_UNIVERSO.xlsx (hojas Perfilamiento, Grupo Empresarial, Infraestructura Operativa), corre el
pipeline REAL sobre las empresas elegidas (sin caché, base temporal, usa tus claves y tu cuota) y compara:

  perfil : por campo -> correcto / incorrecto / faltante (razón social, año, estado, casa matriz, su id y país)
  grupo  : recall de filiales (cuántas de las del Excel encontró) y filas extra que no están en el Excel
  infra  : recall de instalaciones y filas extra

Ojo con cómo leerlo: las hojas de grupo e infraestructura del Excel las completó una investigación anterior, así que
no son verdad absoluta. Una fila «extra» puede ser un acierto que el Excel no tenía: revísalas en el JSON.
Guarda el detalle en evaluacion_resultado.json y los tiempos/tokens de cada corrida.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # la carpeta del proyecto
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

VACIOS = {"", "no encontrado", "no disponible", "n a", "na", "none", "null", "no disponible publicamente"}
# Palabras que no distinguen una instalación o una empresa de otra al comparar nombres.
STOP = set("""planta plantas centro centros de del la el los las y e en sa s a ca c cia ltda sas sociedad anonima
compania limitada operacion operaciones central parque bodega bodegas terminal instalacion instalaciones industrial
complejo portafolio sede oficina unidad ecuador peru colombia chile the and""".split())


def norm(s) -> str:
    s = unicodedata.normalize("NFKD", str(s or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def vacio(v) -> bool:
    return norm(v) in VACIOS


def digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def tokens(nombre: str) -> set:
    # Los nombres del Excel traen aclaraciones entre paréntesis («Planta Lasso (acería y laminación)»): no cuentan.
    sin_parentesis = re.sub(r"\([^)]*\)", " ", str(nombre or ""))
    t = set(norm(sin_parentesis or nombre).split()) or set(norm(nombre).split())
    d = {x for x in t if x not in STOP}
    return d or t


def similitud(a: str, b: str) -> float:
    """Coeficiente de solapamiento de las palabras que distinguen (0 a 1)."""
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / min(len(ta), len(tb))


def mismo_nombre(a: str, b: str, umbral: float = 0.6) -> bool:
    return similitud(a, b) >= umbral


def emparejar(ref: list[str], tool: list[str], umbral: float = 0.6):
    """Empareja 1 a 1 cada nombre de referencia con el mejor nombre de la herramienta.
    Devuelve (encontrados [(ref, tool)], faltan [ref], extras [tool])."""
    libres = list(range(len(tool)))
    enc, faltan = [], []
    for r in ref:
        mejor, mejor_s = None, 0.0
        for i in libres:
            s = similitud(r, tool[i])
            if s > mejor_s:
                mejor, mejor_s = i, s
        if mejor is not None and mejor_s >= umbral:
            enc.append((r, tool[mejor]))
            libres.remove(mejor)
        else:
            faltan.append(r)
    return enc, faltan, [tool[i] for i in libres]


# ----------------------------------------------------------------------------- referencia
def cargar_referencia(ruta: Path) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)

    def hoja(nombre: str):
        ws = next((w for w in wb.worksheets if norm(w.title) == norm(nombre)), None)
        if ws is None:
            raise SystemExit(f"No encuentro la hoja «{nombre}» en {ruta.name}. Hojas: {[w.title for w in wb.worksheets]}")
        filas = list(ws.iter_rows(values_only=True))
        cab = [norm(c) for c in filas[0]]
        out = []
        for f in filas[1:]:
            if not any(c is not None and str(c).strip() for c in f):
                continue
            out.append({cab[i]: ("" if f[i] is None else str(f[i]).strip()) for i in range(len(cab)) if cab[i]})
        return out

    perfil = [{
        "nombre": r.get("nombre plan comercial", ""), "pais": r.get("pais", ""), "tipo_id": r.get("tipo de identificacion", ""),
        "numero_id": r.get("numero de identificacion", ""), "razon_social": r.get("nombre razon social rues", ""),
        "anio_matricula": r.get("ano de matricula", ""), "estado": r.get("estado matricula", ""),
        "pais_matriz": r.get("pais casa matriz", ""), "tipo_id_matriz": r.get("tipo de identificacion casa matriz", ""),
        "id_matriz": r.get("numero de identificacion casa matriz", ""), "matriz": r.get("nombre casa matriz", ""),
    } for r in hoja("Perfilamiento") if r.get("nombre plan comercial")]

    grupo = [{
        "pais_emp": r.get("pais empresa plan comercial", ""), "id_emp": r.get("numero de identificacion empresa plan comercial", ""),
        "nombre_emp": r.get("nombre razon social empresa plan comercial", ""),
        "matriz_global": r.get("nombre casa matriz principal global", ""), "pais_global": r.get("pais casa matriz principal global", ""),
        "pais_matriz": r.get("pais casa matriz directa n 1", ""), "id_matriz": r.get("numero de identificacion casa matriz directa n 1", ""),
        "matriz": r.get("nombre razon social casa matriz directa n 1", ""),
        "filial": r.get("razon social de la empresa filial", ""),
    } for r in hoja("Grupo Empresarial") if r.get("razon social de la empresa filial") and r.get("nombre razon social casa matriz directa n 1")]

    infra = [{
        "numero_id": r.get("numero identificacion", ""), "razon_social": r.get("nombre razon social", ""),
        "tipo": r.get("tipo infraestructura operativa", ""), "nombre": r.get("nombre de la infraestructura operativa", ""),
    } for r in hoja("Infraestructura Operativa") if r.get("nombre de la infraestructura operativa") and r.get("nombre razon social")]
    return {"perfil": perfil, "grupo": grupo, "infra": infra}


def agrupar(filas: list[dict], clave) -> dict:
    out: dict = {}
    for f in filas:
        out.setdefault(clave(f), []).append(f)
    return out


def repartidas(items: list, n: int) -> list:
    """n elementos repartidos de forma pareja a lo largo de la lista (determinista)."""
    if n <= 0 or n >= len(items):
        return list(items)
    paso = len(items) / n
    return [items[int(i * paso)] for i in range(n)]


# ----------------------------------------------------------------------------- comparaciones
def comparar_perfil(ref: dict, fila: dict) -> dict:
    """Por campo: 'ok' | 'mal' | 'falta' (la herramienta no lo encontró) | 'sin_ref' (el Excel no lo trae)."""
    def veredicto(campo, igual):
        r, t = ref.get(campo, ""), fila.get(campo, "")
        if vacio(r):
            return "sin_ref"
        if vacio(t):
            return "falta"
        return "ok" if igual(r, t) else "mal"

    return {
        "razon_social": veredicto("razon_social", mismo_nombre),
        "anio_matricula": veredicto("anio_matricula", lambda r, t: digitos(r)[:4] == digitos(t)[:4]),
        "estado": veredicto("estado", lambda r, t: norm(r)[:5] == norm(t)[:5]),
        "matriz": veredicto("matriz", mismo_nombre),
        "id_matriz": veredicto("id_matriz", lambda r, t: digitos(r).lstrip("0") == digitos(t).lstrip("0") and digitos(r) != ""),
        "pais_matriz": veredicto("pais_matriz", lambda r, t: norm(r) == norm(t)),
    }


def nombre_fila(r: dict) -> str:
    return r.get("nombre_infra") or r.get("nombre") or r.get("razon_social") or ""


# ----------------------------------------------------------------------------- ejecución
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--xlsx", default=str(ROOT / "referencia" / "GESTION_UNIVERSO.xlsx"))
    ap.add_argument("--bloques", nargs="+", default=["perfil", "grupo", "infra"], choices=["perfil", "grupo", "infra"])
    ap.add_argument("--n", type=int, default=6, help="empresas por bloque, repartidas a lo largo del Excel (0 = todas)")
    ap.add_argument("--solo", nargs="+", help="solo empresas cuyo nombre contenga alguno de estos textos")
    a = ap.parse_args()

    ruta = Path(a.xlsx)
    if not ruta.exists():
        sys.exit(f"No encuentro {ruta}. Copia el Excel de referencia ahí o pásalo con --xlsx.")
    ref = cargar_referencia(ruta)
    print(f"Referencia: {len(ref['perfil'])} empresas en perfil, {len(ref['grupo'])} filiales, {len(ref['infra'])} instalaciones")

    # Piezas que sí necesitan las dependencias de la app (por eso se importan aquí, no arriba).
    from _medicion import C, envolver_fetch, envolver_search, parchear_modelo
    from core import llm as llm_mod
    from core import search as search_mod
    from core.config import Settings
    from core.db import DB
    from core.pipeline import Empresa, research_empresa

    cfg = Settings.from_env()
    if not cfg.gemini_api_key:
        sys.exit("Falta GEMINI_API_KEY en .env")
    db = DB(str(Path(tempfile.mkdtemp(prefix="eval_")) / "eval.db"))
    presupuesto = search_mod.Presupuesto(cfg.firecrawl_tope_mes if cfg.firecrawl_api_key else 0)
    reservar = presupuesto.reservar

    def contar(n):
        ok = reservar(n)
        if ok:
            C.firecrawl += n
        return ok

    presupuesto.reservar = contar
    parchear_modelo(llm_mod)
    llm = llm_mod.GeminiLLM(cfg.gemini_api_key, cfg.model, cfg.min_interval, respaldos=cfg.respaldos, timeout_s=cfg.gemini_timeout)
    buscar = envolver_search(search_mod.make_search(cfg.search_provider, cfg.tavily_api_key, exa_key=cfg.exa_api_key,
                                                    firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto))
    leer = envolver_fetch(search_mod.make_fetch(firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto,
                                                jina=cfg.jina, jina_key=cfg.jina_api_key))

    def filtrar(items, nombre_de):
        if a.solo:
            items = [x for x in items if any(norm(s) in norm(nombre_de(x)) for s in a.solo)]
        return items

    def correr(e, bloque):
        C.reset()
        t0 = time.time()
        try:
            res = research_empresa(e, bloque=bloque, llm=llm, search=buscar, fetch=leer, db=db, usuario="evaluacion",
                                   settings=cfg, force=True, progress=lambda m: None)
            return res, "", time.time() - t0
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"[:200], time.time() - t0

    salida: dict = {"config": {"modelo": cfg.model, "buscador": cfg.search_provider, "max_sources": cfg.max_sources,
                               "page_chars": cfg.page_chars}, "perfil": [], "grupo": [], "infra": []}
    resumen: dict = {}

    # ---- PERFIL
    if "perfil" in a.bloques:
        elegidas = repartidas(filtrar(ref["perfil"], lambda x: x["nombre"]), a.n if not a.solo else 0)
        cuenta = {c: {"ok": 0, "mal": 0, "falta": 0, "sin_ref": 0} for c in
                  ("razon_social", "anio_matricula", "estado", "matriz", "id_matriz", "pais_matriz")}
        for i, r in enumerate(elegidas, 1):
            print(f"\n[perfil {i}/{len(elegidas)}] {r['nombre']}")
            e = Empresa(nombre=r["nombre"], id_num=r["numero_id"], id_tipo=r["tipo_id"], pais=r["pais"] or "Ecuador")
            res, err, dt = correr(e, "perfil")
            if res is None or not res.filas:
                print("   ERROR", err or "sin filas")
                salida["perfil"].append({"empresa": r["nombre"], "error": err or "sin filas", "segundos": round(dt, 1)})
                continue
            fila = res.filas[0]
            v = comparar_perfil(r, fila)
            for c, x in v.items():
                cuenta[c][x] += 1
            print("   ", {c: x for c, x in v.items()}, f"({dt:.0f}s)")
            salida["perfil"].append({"empresa": r["nombre"], "veredicto": v, "segundos": round(dt, 1),
                                     "tokens": res.uso.total_tokens, "firecrawl": C.firecrawl,
                                     "avisos": res.avisos[:3], "notas": res.notas[:3],
                                     "referencia": {k: r[k] for k in ("razon_social", "anio_matricula", "estado", "matriz", "id_matriz", "pais_matriz")},
                                     "herramienta": {k: fila.get(k, "") for k in ("razon_social", "anio_matricula", "estado", "matriz", "id_matriz", "pais_matriz")}})
        resumen["perfil"] = cuenta

    # ---- GRUPO  (se investiga la casa matriz directa que dice el Excel, para medir solo las filiales)
    if "grupo" in a.bloques:
        grupos = agrupar(ref["grupo"], lambda f: norm(f["matriz"]))
        lista = [v for v in grupos.values() if len(v) >= 2]
        lista = filtrar(lista, lambda v: v[0]["matriz"] + " " + v[0]["nombre_emp"])
        elegidos = repartidas(lista, a.n if not a.solo else 0)
        tot_ref = tot_enc = tot_extra = 0
        for i, filas in enumerate(elegidos, 1):
            f0 = filas[0]
            nombre_emp = next((f["nombre_emp"] for f in filas if f["nombre_emp"]), f0["matriz"])
            print(f"\n[grupo {i}/{len(elegidos)}] matriz {f0['matriz']} ({len(filas)} filiales en el Excel)")
            e = Empresa(nombre=nombre_emp, pais=f0["pais_emp"] or "Ecuador", matriz=f0["matriz"], pais_matriz=f0["pais_matriz"],
                        id_matriz=f0["id_matriz"], matriz_global=f0["matriz_global"], pais_matriz_global=f0["pais_global"])
            res, err, dt = correr(e, "grupo")
            if res is None:
                print("   ERROR", err)
                salida["grupo"].append({"matriz": f0["matriz"], "error": err, "segundos": round(dt, 1)})
                continue
            ref_n = sorted({f["filial"] for f in filas})
            tool_n = [nombre_fila(x) for x in res.filas if not vacio(nombre_fila(x))]
            enc, faltan, extras = emparejar(ref_n, tool_n)
            tot_ref += len(ref_n); tot_enc += len(enc); tot_extra += len(extras)
            print(f"    recall {len(enc)}/{len(ref_n)} | extras {len(extras)} | {dt:.0f}s")
            salida["grupo"].append({"matriz": f0["matriz"], "ref": len(ref_n), "encontradas": len(enc), "extras": extras,
                                    "devueltas": len(tool_n), "herramienta": tool_n, "faltan": faltan, "segundos": round(dt, 1), "tokens": res.uso.total_tokens, "firecrawl": C.firecrawl})
        resumen["grupo"] = {"ref": tot_ref, "encontradas": tot_enc, "extras": tot_extra}

    # ---- INFRA
    if "infra" in a.bloques:
        porempresa = agrupar(ref["infra"], lambda f: norm(f["razon_social"]))
        lista = filtrar([v for v in porempresa.values() if len(v) >= 2], lambda v: v[0]["razon_social"])
        elegidos = repartidas(lista, a.n if not a.solo else 0)
        pais_por_id = {digitos(p["numero_id"]): p["pais"] for p in ref["perfil"] if p["numero_id"]}
        tot_ref = tot_enc = tot_extra = 0
        for i, filas in enumerate(elegidos, 1):
            f0 = filas[0]
            print(f"\n[infra {i}/{len(elegidos)}] {f0['razon_social']} ({len(filas)} instalaciones en el Excel)")
            e = Empresa(nombre=f0["razon_social"], id_num=f0["numero_id"], pais=pais_por_id.get(digitos(f0["numero_id"]), "Ecuador") or "Ecuador")
            res, err, dt = correr(e, "infra")
            if res is None:
                print("   ERROR", err)
                salida["infra"].append({"empresa": f0["razon_social"], "error": err, "segundos": round(dt, 1)})
                continue
            ref_n = [f["nombre"] for f in filas]
            tool_n = [nombre_fila(x) for x in res.filas if not vacio(nombre_fila(x))]
            enc, faltan, extras = emparejar(ref_n, tool_n)
            tot_ref += len(ref_n); tot_enc += len(enc); tot_extra += len(extras)
            print(f"    recall {len(enc)}/{len(ref_n)} | extras {len(extras)} | {dt:.0f}s")
            salida["infra"].append({"empresa": f0["razon_social"], "ref": len(ref_n), "encontradas": len(enc), "extras": extras,
                                    "devueltas": len(tool_n), "herramienta": tool_n, "faltan": faltan, "segundos": round(dt, 1), "tokens": res.uso.total_tokens, "firecrawl": C.firecrawl})
        resumen["infra"] = {"ref": tot_ref, "encontradas": tot_enc, "extras": tot_extra}

    print("\n" + "=" * 70 + "\nRESUMEN")
    if "perfil" in resumen:
        print("PERFIL (por campo: correcto / incorrecto / no encontrado / sin dato en el Excel)")
        for c, x in resumen["perfil"].items():
            print(f"  {c:15s} {x['ok']:3d} / {x['mal']:3d} / {x['falta']:3d} / {x['sin_ref']:3d}")
    for b in ("grupo", "infra"):
        if b in resumen:
            x = resumen[b]
            pct = 100 * x["encontradas"] / x["ref"] if x["ref"] else 0
            print(f"{b.upper():6s} recall {x['encontradas']}/{x['ref']} ({pct:.0f} %), filas extra a revisar: {x['extras']}")
    todos = [r for b in ("perfil", "grupo", "infra") for r in salida[b] if "segundos" in r and not r.get("error")]
    if todos:
        seg = sorted(r["segundos"] for r in todos)
        print(f"TIEMPO por corrida: mediana {seg[len(seg) // 2]:.0f} s, máximo {seg[-1]:.0f} s | "
              f"créditos de Firecrawl: {sum(r.get('firecrawl', 0) for r in todos)}")
        resumen["tiempo"] = {"mediana_s": seg[len(seg) // 2], "maximo_s": seg[-1],
                             "firecrawl": sum(r.get("firecrawl", 0) for r in todos)}
    salida["resumen"] = resumen
    out = ROOT / "evaluacion_resultado.json"
    out.write_text(json.dumps(salida, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nDetalle (qué faltó y qué sobró) en {out}")


if __name__ == "__main__":
    main()
