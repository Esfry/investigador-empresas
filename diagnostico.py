"""Diagnóstico: qué modelos sirven con TU clave, qué tan bien extraen, y si la búsqueda funciona desde tu red.

Uso (en la carpeta del proyecto, con el entorno activo):
    python diagnostico.py

Gasta muy poca cuota (unas 2 llamadas por modelo). Escribe el informe en data/diagnostico.json
y lo resume en pantalla. El informe NO incluye tu clave.
"""
from __future__ import annotations

import json
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from core.config import Settings
from core.llm import GeminiLLM, LLMError, list_models
from core.search import fetch_page, make_search
from core.util import parse_json_block, quote_in_source

# Texto de prueba con respuesta conocida: 3 filiales reales, 1 planta (no es filial) y 1 trampa
# (empresa con nombre parecido de otro grupo). Un buen modelo devuelve exactamente las 3 filiales.
FUENTE = (
    "Grupo Andino Energía S.A. es la casa matriz del grupo. Sus filiales son Eléctrica Norte S.A.C., "
    "constituida en 2004 en Lima; Transmisora del Sur S.A., con sede en Arequipa; y Andino Servicios "
    "Mineros S.R.L., que opera en Cusco desde 2012. El grupo también opera la Central Hidroeléctrica "
    "Río Claro en La Convención. No debe confundirse con Andino Energy Corp., empresa canadiense sin "
    "relación con el grupo."
)
ESPERADAS = {"electrica norte", "transmisora del sur", "andino servicios mineros"}
PROMPT = f"""TAREA: GRUPO_EMPRESARIAL
Identifica las FILIALES (empresas con razón social propia) del grupo de la casa matriz Grupo Andino Energía S.A.
NO incluyas plantas ni centrales. NO incluyas empresas de otros grupos con nombre parecido.
Cada elemento debe traer "fuente_id" y "cita" textual (máx. 25 palabras) copiada de la fuente.
Responde SOLO con JSON: {{"empresas": [{{"razon_social": "", "ciudad": "", "fuente_id": "", "cita": ""}}]}}

FUENTES:
[S1] Prueba — https://ejemplo.test
{FUENTE}"""

_NO_PROBAR = ("embedding", "aqa", "tts", "image", "live", "transcribe", "audio", "veo", "imagen",
              "robotics", "computer-use", "learnlm", "gemma", "banana", "omni", "pro", "argon", "preview",
              "research", "antigravity", "lyria")
# Los que vale la pena comparar, en orden de interés (solo se prueban los que tu clave tiene).
_PRIORIDAD = ("gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.5-flash",
              "gemini-3.6-flash", "gemini-3.7-flash", "gemini-3.8-flash", "gemini-flash-latest",
              "gemini-2.5-flash-lite", "gemini-2.5-flash")
TIEMPO_LIMITE = 60   # segundos: un modelo más lento no sirve para el día a día


def _norm(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    for x in (" s.a.c.", " s.a.", " s.r.l.", ",", "."):
        s = s.replace(x, "")
    return " ".join(s.split())


def evaluar(llm: GeminiLLM, modelo: str) -> dict:
    r: dict = {"modelo": modelo}
    t0 = time.time()
    try:
        texto = llm(PROMPT, model=modelo)
    except LLMError as exc:
        r.update(ok=False, error=str(exc), segundos=round(time.time() - t0, 1))
        return r
    r["segundos"] = round(time.time() - t0, 1)
    u = llm.last_usage
    r["tokens_entrada"], r["tokens_salida"] = (u.prompt_tokens, u.output_tokens) if u else (0, 0)
    try:
        data = parse_json_block(texto)
        empresas = data.get("empresas", []) if isinstance(data, dict) else []
        r["json_valido"] = True
    except ValueError:
        r.update(ok=True, json_valido=False, puntaje=0, muestra=texto[:200])
        return r
    nombres = [_norm(e.get("razon_social", "")) for e in empresas]
    aciertos = sum(1 for esp in ESPERADAS if any(esp in n for n in nombres))
    extras = sum(1 for n in nombres if not any(esp in n for esp in ESPERADAS))
    citas_ok = sum(1 for e in empresas if quote_in_source(str(e.get("cita", "")), FUENTE))
    # 10 puntos: 2 por filial correcta, -2 por cada intrusa (planta, homónima), 1 por cada cita textual, JSON 1
    puntaje = 2 * aciertos - 2 * extras + min(citas_ok, 3) + 1
    r.update(ok=True, aciertos=aciertos, intrusas=extras, citas_textuales=citas_ok,
             puntaje=max(0, puntaje), devolvio=[e.get("razon_social") for e in empresas])
    return r


def main() -> None:
    cfg = Settings.from_env()
    informe: dict = {"fecha": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                     "python": sys.version.split()[0], "sistema": platform.platform(),
                     "modelo_actual": cfg.model}
    if not cfg.gemini_api_key:
        print("Falta GEMINI_API_KEY en .env")
        return

    print("1/3 Modelos disponibles para tu clave…")
    try:
        disponibles = list_models(cfg.gemini_api_key)
    except LLMError as exc:
        print("   ", exc)
        disponibles = []
    informe["disponibles"] = disponibles
    candidatos = [m for m in _PRIORIDAD if m in disponibles]
    candidatos += [m for m in sorted(disponibles, reverse=True)
                    if m.startswith("gemini") and m not in candidatos and not any(x in m for x in _NO_PROBAR)]
    candidatos = candidatos[:10]          # máximo 10 para no gastar cuota
    print(f"    {len(disponibles)} modelos de texto; pruebo {len(candidatos)}: {', '.join(candidatos)}")

    print("2/3 Probando cada modelo con una extracción de respuesta conocida…")
    llm = GeminiLLM(cfg.gemini_api_key, cfg.model, min_interval=2.0, max_retries=1, timeout_s=TIEMPO_LIMITE)
    pruebas = []
    for m in candidatos:
        r = evaluar(llm, m)
        pruebas.append(r)
        if r.get("ok") and r.get("json_valido"):
            print(f"    {m:32s} puntaje {r['puntaje']:>2}/10 · {r['segundos']:>5}s · "
                    f"{r['tokens_entrada'] + r['tokens_salida']} tokens · devolvió {r['devolvio']}")
        else:
            print(f"    {m:32s} NO SIRVE · {r.get('error') or 'respuesta sin JSON'}"[:160])
    informe["pruebas"] = pruebas

    print("3/3 Búsqueda web y lectura de páginas desde tu red…")
    busqueda: dict = {}
    try:
        t0 = time.time()
        hits = make_search(cfg.search_provider, cfg.tavily_api_key, exa_key=cfg.exa_api_key,
                           firecrawl_key=cfg.firecrawl_api_key)('"Novacero" Ecuador acero', 5)
        busqueda.update(proveedor=cfg.search_provider, resultados=len(hits), segundos=round(time.time() - t0, 1),
                        urls=[h["url"] for h in hits])
        leidas = 0
        for h in hits[:3]:
            if len(fetch_page(h["url"], 3000)) > 200:
                leidas += 1
        busqueda["paginas_legibles_de_3"] = leidas
        print(f"    {len(hits)} resultados en {busqueda['segundos']}s; {leidas} de 3 páginas legibles")
    except Exception as exc:  # noqa: BLE001
        busqueda["error"] = str(exc)[:300]
        print("    error:", exc)
    informe["busqueda"] = busqueda

    sirven = [p for p in pruebas if p.get("ok") and p.get("json_valido")]
    if sirven:
        # Primero la calidad; entre iguales, el más rápido. Lo que pasa de 30 s se penaliza: frena a todo el equipo.
        mejor = max(sirven, key=lambda p: (p["puntaje"] - (3 if p["segundos"] > 30 else 0), -p["segundos"]))
        informe["recomendado"] = mejor["modelo"]
        print(f"\nRecomendado por este diagnóstico: {mejor['modelo']}")
    Path("data").mkdir(exist_ok=True)
    Path("data/diagnostico.json").write_text(json.dumps(informe, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Informe guardado en data/diagnostico.json (no incluye tu clave). Avísale a Claude.")


if __name__ == "__main__":
    main()
