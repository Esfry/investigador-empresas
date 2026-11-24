"""Servidor web: API JSON + la página (web/).

Local:    python run.py            (abre http://localhost:8000)
Hosting:  uvicorn server.main:app --host 0.0.0.0 --port $PORT
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from core import apollo as ap
from core import apollo_csv
from core import columnas as columnas_hoja
from core.config import ROOT, Settings
from core.db import DB, inicio_dia_bogota, inicio_dia_cuota, inicio_mes_bogota
from core.export import filas_revision, to_csv_bytes, to_tsv, to_xlsx_bytes
from core.fields import (CAMPOS, CAMPOS_BLOQUE, OBLIGATORIOS, ayuda, campos_para, ejemplo, encabezado, etiqueta,
                         matriz_es_clave)
from core.llm import GeminiLLM, LLMError, list_models
from core.pipeline import (Empresa, confirmar_matriz_persona, fecha_de, matriz_de_persona, matriz_por_confirmar,
                           parse_pasted_table)
from core.util import norm
from core.schemas import BLOQUES, HOJAS, LLM_KEYS_EMPRESA, LLM_KEYS_INFRA, LLM_KEYS_PERFIL, SUGERIDAS, Col
from core.search import Presupuesto, make_fetch, make_search

from .auth import Accesos, ErrorAcceso, secreto_persistente
from .jobs import ACTIVOS, Cola

# Columnas que llena la investigación (las demás vienen de lo que escribe el usuario). En pantalla van primero.
DESTACADAS = {"perfil": LLM_KEYS_PERFIL + ["perfilamiento", "observaciones"],
              "grupo": LLM_KEYS_EMPRESA + ["verificado"],
              "infra": LLM_KEYS_INFRA + ["activos", "ndt"]}

log = logging.getLogger("investigador")
WEB = ROOT / "web"
VERSION = "2.8"


def huella_web() -> str:
    """Huella de los archivos de la página: cambia sola cada vez que se publica algo nuevo.

    Va en los enlaces a app.js y app.css (así el navegador nunca usa una copia vieja) y en /api/estado
    (así la página abierta sabe que hay una versión nueva y pide recargar).
    """
    h = hashlib.sha1()
    for nombre in ("index.html", "app.js", "app.css"):
        h.update((WEB / nombre).read_bytes())
    return h.hexdigest()[:12]

INFO_BLOQUES = {
    "perfil": {"nombre": "Perfilamiento", "icono": "id",
               "desc": "La ficha de la empresa del plan comercial: razón social oficial, identificación, año de "
                       "matrícula, estado y su casa matriz directa (N+1) y global.",
               "sale": "Una fila por empresa", "objetivo": "la empresa del plan comercial"},
    "grupo": {"nombre": "Grupo empresarial", "icono": "grupo",
              "desc": "Las filiales de la casa matriz directa: empresas con razón social propia que pertenecen a "
                      "su grupo, con la matriz global y la directa en cada fila.",
              "sale": "Una fila por filial", "objetivo": "la casa matriz directa de la empresa"},
    "infra": {"nombre": "Infraestructura", "icono": "planta",
              "desc": "Las instalaciones operativas de la casa matriz directa: plantas, centrales, subestaciones, "
                      "almacenes, puertos y líneas de transmisión (sin oficinas ni puntos de venta), con los activos críticos y pruebas NDT que sugiere la IA.",
              "sale": "Una fila por instalación", "objetivo": "la casa matriz directa"},
}


# ---------------------------------------------------------------- modelos de entrada
class Ingreso(BaseModel):
    usuario: str


class IngresoAdmin(BaseModel):
    clave: str = Field(max_length=200)


class Modelos(BaseModel):
    modelo: str = Field(min_length=3, max_length=80)
    modelo_verif: str = Field(default="", max_length=80)


class Limites(BaseModel):
    tokens: int = Field(ge=0, le=10**10)
    llamadas: int = Field(ge=0, le=10**7)


class Tabla(BaseModel):
    bloque: str
    texto: str = Field(max_length=200_000)


class EmpresaIn(BaseModel):
    nombre: str = Field(min_length=1, max_length=200)
    pais: str = Field(default="", max_length=80)
    id_tipo: str = Field(default="", max_length=30)
    id_num: str = Field(default="", max_length=40)
    industria: str = Field(default="", max_length=80)
    matriz: str = Field(default="", max_length=200)
    pais_matriz: str = Field(default="", max_length=80)
    id_tipo_matriz: str = Field(default="", max_length=30)
    id_matriz: str = Field(default="", max_length=40)
    matriz_global: str = Field(default="", max_length=200)
    pais_matriz_global: str = Field(default="", max_length=80)
    id_tipo_matriz_global: str = Field(default="", max_length=30)
    id_matriz_global: str = Field(default="", max_length=40)


class MatrizConfirmada(BaseModel):
    empresa: str = Field(min_length=1, max_length=200)
    propia: bool = False
    matriz: str = Field(default="", max_length=200)
    pais: str = Field(default="", max_length=80)
    id_tipo: str = Field(default="", max_length=40)
    id_num: str = Field(default="", max_length=60)


class NuevoTrabajo(BaseModel):
    bloque: str
    empresas: list[EmpresaIn]
    forzar: bool = False


class Repetir(BaseModel):
    forzar: bool = True


class ColumnaIn(BaseModel):
    key: str = Field(min_length=1, max_length=40)
    label: str = Field(default="", max_length=120)
    activa: bool = True


class ColumnasIn(BaseModel):
    columnas: list[ColumnaIn] = Field(max_length=60)


class ArchivoApollo(BaseModel):
    texto: str = Field(max_length=apollo_csv.MAX_BYTES)
    nombre: str = Field(default="", max_length=200)


class EmpresaCsv(BaseModel):
    razon_social: str = Field(default="", max_length=300)
    ruc: str = Field(default="", max_length=40)


class ConvertirApollo(ArchivoApollo):
    empresas: dict[str, EmpresaCsv] = Field(default_factory=dict)
    solo_verificados: bool = False      # los contactos del archivo ya vienen elegidos: sin filtros por defecto
    filtrar_cargos: bool = False
    maximo: int = Field(default=0, ge=0, le=1000)
    formato: str = "json"           # json (vista previa) | tsv (copiar) | xlsx
    encabezados: bool = False


class TextoEmpresas(BaseModel):
    texto: str = Field(max_length=400_000)


class EmpresaContactos(BaseModel):
    razon_social: str = Field(min_length=1, max_length=200)
    ruc: str = Field(default="", max_length=40)
    pais: str = Field(default="", max_length=80)               # país de la empresa (para encontrarla)
    pais_contactos: str = Field(default="", max_length=80)     # país de las personas (vacío = cualquiera)
    web: str = Field(default="", max_length=300)
    linkedin: str = Field(default="", max_length=300)
    nombre_busqueda: str = Field(default="", max_length=200)
    nombres: list[str] = Field(default_factory=list, max_length=6)       # LinkedIn, web, nombre comercial
    forzar: bool = False
    # la empresa de Apollo que eligió la persona cuando había varias parecidas
    org_id: str = Field(default="", max_length=60)
    org_nombre: str = Field(default="", max_length=200)
    org_dominio: str = Field(default="", max_length=200)
    org_linkedin: str = Field(default="", max_length=300)


class Confirmar(BaseModel):
    ids: list[str] = Field(max_length=ap.MAX_POR_EMPRESA)


class Archivar(BaseModel):
    nombre: str = Field(default="", max_length=120)


class Seleccion(BaseModel):
    ids: list[str] = Field(max_length=ap.MAX_POR_EMPRESA)


class EditarContacto(BaseModel):
    area: str = Field(max_length=80)
    role: str = Field(max_length=40)


class AjustesApollo(BaseModel):
    tope_dia: int = Field(ge=0, le=1_000_000)
    solo_admin: bool = False
    precio_credito: float = Field(default=0, ge=0, le=1000)


# ---------------------------------------------------------------- app
def create_app(settings: Settings | None = None, *, db: DB | None = None, llm=None, search=None, fetch=None,
               iniciar_cola: bool = True, apollo=None) -> FastAPI:
    cfg = settings or Settings.from_env()
    db = db or DB(cfg.db_path, url=cfg.database_url or None)
    secreto = cfg.secret_key or secreto_persistente(db, "secreto:sesiones", lambda: secrets.token_urlsafe(48))
    accesos = Accesos(db, cfg.usuarios, cfg.admin, cfg.clave_admin)
    llm = llm or GeminiLLM(cfg.gemini_api_key, cfg.model, cfg.min_interval, respaldos=cfg.respaldos,
                           timeout_s=cfg.gemini_timeout, max_total_s=cfg.gemini_total_s)
    # Créditos de Firecrawl del mes, compartidos por el equipo (se guardan en la base).
    presupuesto = Presupuesto(cfg.firecrawl_tope_mes if cfg.firecrawl_api_key else 0, db.get_setting, db.set_setting)
    search = search or make_search(cfg.search_provider, cfg.tavily_api_key, exa_key=cfg.exa_api_key,
                                   firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto)
    # La página completa (luego se toma lo relevante); si sale vacía, Jina y después Firecrawl.
    fetch = fetch or make_fetch(firecrawl_key=cfg.firecrawl_api_key, presupuesto=presupuesto, jina=cfg.jina,
                                jina_key=cfg.jina_api_key)
    cola = Cola(db=db, settings=cfg, llm=llm, search=search, fetch=fetch, iniciar=iniciar_cola)
    apollo = apollo or ap.Apollo(cfg.apollo_api_key)
    if not accesos.admin_configurado():
        log.warning("No hay contraseña de administrador: agrega CLAVE_ADMIN al .env para poder entrar en modo admin.")

    build = huella_web()
    app = FastAPI(title="Investigador de empresas", version=VERSION, docs_url=None, redoc_url=None)
    app.state.cfg, app.state.db, app.state.cola, app.state.accesos = cfg, db, cola, accesos
    app.add_middleware(SessionMiddleware, secret_key=secreto, session_cookie="investigador",
                       max_age=14 * 24 * 3600, same_site="lax", https_only=cfg.cookie_segura)
    modelos_cache: dict = {"t": 0.0, "lista": []}

    @app.middleware("http")
    async def seguridad(request: Request, call_next):
        # Las peticiones que cambian algo deben venir de nuestra propia página (cabecera propia: un sitio
        # ajeno no puede ponerla sin permiso CORS, que no damos).
        if request.method in ("POST", "PUT", "DELETE") and request.url.path.startswith("/api/"):
            if request.headers.get("x-requested-with") != "investigador":
                return JSONResponse({"detail": "Petición no permitida."}, status_code=403)
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if request.url.path.startswith("/api/"):
            resp.headers.setdefault("Cache-Control", "no-store")
        return resp

    @app.exception_handler(ErrorAcceso)
    async def _acceso(_: Request, exc: ErrorAcceso):
        return JSONResponse({"detail": exc.mensaje}, status_code=exc.codigo)

    def usuario_actual(request: Request) -> str:
        u = request.session.get("usuario")
        if not u or u not in cfg.usuarios:
            raise HTTPException(401, "Inicia sesión.")
        return u

    def es_admin(request: Request) -> bool:
        return bool(request.session.get("admin")) and request.session.get("usuario") == cfg.admin

    def requiere_admin(request: Request, usuario: str = Depends(usuario_actual)) -> str:
        if not es_admin(request):
            raise HTTPException(403, "Solo el administrador puede cambiar esto.")
        return usuario

    def modelos_equipo() -> dict:
        """El modelo es uno para todo el equipo y lo elige el administrador."""
        return {"modelo": db.get_setting("modelo:equipo") or cfg.model,
                "modelo_verif": db.get_setting("modelo_verif:equipo") or ""}

    def cols(bloque: str):
        return columnas_hoja.efectivas(db, bloque)

    def cols_json(bloque: str) -> list[dict]:
        return [{"key": c.key, "label": c.label, "sugerida": c.key in SUGERIDAS} for c in cols(bloque)]

    def limites() -> dict:
        def leer(clave, defecto):
            try:
                return int(db.get_setting(f"limite:{clave}", "") or defecto)
            except ValueError:
                return defecto
        return {"tokens": leer("tokens", cfg.limite_tokens_dia), "llamadas": leer("llamadas", cfg.limite_llamadas_dia)}

    def trabajo_de(id_: str) -> dict:
        t = db.trabajo(id_)
        if not t:
            raise HTTPException(404, "No encontré esa investigación.")
        return t

    # ------------------------------------------------------------ acceso
    @app.get("/api/estado")
    def estado(request: Request):
        return {"version": VERSION, "build": build, "perfiles": accesos.estado_perfiles(),
                "clave_gemini": bool(cfg.gemini_api_key),
                "sesion": request.session.get("usuario") in cfg.usuarios}

    @app.post("/api/ingresar")
    def ingresar(datos: Ingreso, request: Request):
        accesos.ingresar(datos.usuario)
        request.session.clear()
        request.session["usuario"] = datos.usuario
        return {"usuario": datos.usuario}

    @app.post("/api/salir")
    def salir(request: Request):
        request.session.clear()
        return {"ok": True}

    @app.post("/api/admin/entrar")
    def entrar_admin(datos: IngresoAdmin, request: Request, usuario: str = Depends(usuario_actual)):
        accesos.entrar_admin(usuario, datos.clave)
        request.session["admin"] = True
        return {"admin": True}

    @app.post("/api/admin/salir")
    def salir_admin(request: Request, usuario: str = Depends(usuario_actual)):
        request.session.pop("admin", None)
        return {"admin": False}

    @app.get("/api/yo")
    def yo(request: Request, usuario: str = Depends(usuario_actual)):
        return {"usuario": usuario, "admin": es_admin(request), "puede_admin": usuario == cfg.admin,
                "admin_configurado": accesos.admin_configurado(), "modelos": modelos_equipo(),
                "clave_gemini": bool(cfg.gemini_api_key), "clave_apollo": bool(apollo.api_key)}

    # ------------------------------------------------------------ configuración
    @app.get("/api/config")
    def config(usuario: str = Depends(usuario_actual)):
        bloques = []
        for b in BLOQUES:
            campos = [{"key": c, "label": etiqueta(b, c), "ayuda": ayuda(b, c),
                       "placeholder": ejemplo(b, c), "grupo": CAMPOS[c].grupo,
                       "obligatorio": c in OBLIGATORIOS, "encabezado": encabezado(b, c)} for c in campos_para(b)]
            bloques.append({"id": b, "hoja": HOJAS[b], "matriz_es_clave": matriz_es_clave(b), "campos": campos,
                            "columnas": cols_json(b),
                            **INFO_BLOQUES[b]})
        return {"bloques": bloques, "modelos": list(cfg.modelos), "modelo_defecto": cfg.model,
                "respaldos": list(cfg.respaldos), "max_empresas": cfg.max_empresas}

    @app.put("/api/modelos")
    def guardar_modelos(datos: Modelos, usuario: str = Depends(requiere_admin)):
        db.set_setting("modelo:equipo", datos.modelo.strip())
        db.set_setting("modelo_verif:equipo", datos.modelo_verif.strip())
        return modelos_equipo()

    @app.get("/api/modelos-clave")
    def modelos_clave(usuario: str = Depends(requiere_admin)):
        if time.time() - modelos_cache["t"] > 3600 or not modelos_cache["lista"]:
            try:
                modelos_cache.update(t=time.time(), lista=list_models(cfg.gemini_api_key))
            except LLMError as exc:
                raise HTTPException(502, str(exc)) from exc
        return {"modelos": modelos_cache["lista"]}

    # ------------------------------------------------------------ investigaciones
    @app.post("/api/tabla")
    def leer_tabla(datos: Tabla, usuario: str = Depends(usuario_actual)):
        if datos.bloque not in BLOQUES:
            raise HTTPException(400, "Investigación desconocida.")
        empresas, avisos = parse_pasted_table(datos.texto, datos.bloque)
        if len(empresas) > cfg.max_empresas:
            avisos.append(f"Hay {len(empresas)} empresas; el máximo por consulta es {cfg.max_empresas}. "
                          "Se tomarán las primeras.")
            empresas = empresas[:cfg.max_empresas]
        return {"empresas": [asdict(e) for e in empresas], "avisos": avisos}

    @app.post("/api/trabajos")
    def crear_trabajo(datos: NuevoTrabajo, usuario: str = Depends(usuario_actual)):
        if datos.bloque not in BLOQUES:
            raise HTTPException(400, "Investigación desconocida.")
        if not cfg.gemini_api_key:
            raise HTTPException(503, "Falta la clave de Gemini (GEMINI_API_KEY) en el servidor.")
        if not datos.empresas:
            raise HTTPException(400, "Agrega al menos una empresa.")
        if len(datos.empresas) > cfg.max_empresas:
            raise HTTPException(400, f"Máximo {cfg.max_empresas} empresas por consulta.")
        validos = set(CAMPOS_BLOQUE[datos.bloque]) | {"nombre", "pais"}
        mapa = {"tipo_id": "id_tipo", "numero_id": "id_num", "tipo_id_matriz": "id_tipo_matriz",
                "tipo_id_matriz_global": "id_tipo_matriz_global"}
        permitidos = {mapa.get(c, c) for c in validos}
        empresas = []
        for e in datos.empresas:
            d = {k: (v or "").strip() for k, v in e.model_dump().items() if k in permitidos}
            if not d.get("nombre"):
                continue
            empresas.append(asdict(Empresa(**d)))
        if not empresas:
            raise HTTPException(400, "Ninguna empresa tiene nombre.")
        return {"id": lanzar(usuario, datos.bloque, empresas, datos.forzar)}

    def lanzar(usuario: str, bloque: str, empresas: list[dict], forzar: bool) -> str:
        p = modelos_equipo()
        id_ = uuid.uuid4().hex[:12]
        titulo = empresas[0]["nombre"] + (f" y {len(empresas) - 1} más" if len(empresas) > 1 else "")
        db.crear_trabajo(id_, usuario=usuario, bloque=bloque, total=len(empresas), titulo=titulo,
                         entrada={"empresas": empresas, "forzar": forzar,
                                  "modelo": p["modelo"], "modelo_verif": p["modelo_verif"]})
        cola.encolar(id_)
        return id_

    @app.get("/api/trabajos")
    def listar(ambito: str = "mios", usuario: str = Depends(usuario_actual)):
        return {"trabajos": db.trabajos_recientes(usuario if ambito == "mios" else None, 200)}

    @app.get("/api/trabajos/{id_}")
    def ver(id_: str, request: Request, usuario: str = Depends(usuario_actual)):
        t = trabajo_de(id_)
        activo = t["estado"] in ACTIVOS
        t["posicion"] = cola.posicion(id_) if t["estado"] == "en_cola" else 0
        t["turnandose"] = cola.turnandose_con(id_) if activo else 0
        t["hoja"] = HOJAS[t["bloque"]]
        t["destacadas"] = DESTACADAS[t["bloque"]]
        t["columnas"] = cols_json(t["bloque"])
        suya = t["usuario"] == usuario or es_admin(request)
        t["puede_cancelar"] = activo and suya
        t["puede_continuar"] = (suya and t["estado"] in ("error", "interrumpido", "cancelado")
                                and int(t["hechos"] or 0) < int(t["total"] or 0))
        return t

    @app.post("/api/trabajos/{id_}/cancelar")
    def cancelar(id_: str, request: Request, usuario: str = Depends(usuario_actual)):
        t = trabajo_de(id_)
        if t["usuario"] != usuario and not es_admin(request):
            raise HTTPException(403, "Solo quien la lanzó (o el administrador) puede cancelarla.")
        if t["estado"] in ACTIVOS:
            cola.cancelar(id_)
            if t["estado"] == "en_cola":
                db.actualizar_trabajo(id_, estado="cancelado")
        return {"ok": True}

    @app.post("/api/trabajos/{id_}/reanudar")
    def reanudar(id_: str, request: Request, usuario: str = Depends(usuario_actual)):
        """Sigue una investigación que se cortó (error de Gemini, reinicio o cancelada) desde donde iba."""
        t = trabajo_de(id_)
        if t["usuario"] != usuario and not es_admin(request):
            raise HTTPException(403, "Solo quien la lanzó (o el administrador) puede continuarla.")
        if t["estado"] not in ("error", "interrumpido", "cancelado"):
            raise HTTPException(409, "Esta investigación no está detenida.")
        if not cfg.gemini_api_key:
            raise HTTPException(503, "Falta la clave de Gemini (GEMINI_API_KEY) en el servidor.")
        hechos = int(t["hechos"] or 0)
        progreso = t["progreso"] + [{"t": datetime.now(timezone.utc).isoformat(timespec="seconds"), "empresa": "",
                                     "msg": f"{usuario} la continuó desde la empresa {hechos + 1} de {t['total']}."}]
        db.actualizar_trabajo(id_, estado="en_cola", error="", resultados=t["resultados"][:hechos],
                              progreso=progreso[-150:])
        cola.encolar(id_)
        return {"id": id_}

    @app.post("/api/trabajos/{id_}/repetir")
    def repetir(id_: str, datos: Repetir, usuario: str = Depends(usuario_actual)):
        """Lanza de nuevo las mismas empresas (por defecto sin usar lo guardado)."""
        t = trabajo_de(id_)
        if not cfg.gemini_api_key:
            raise HTTPException(503, "Falta la clave de Gemini (GEMINI_API_KEY) en el servidor.")
        empresas = t["entrada"].get("empresas") or []
        if not empresas:
            raise HTTPException(400, "Esa investigación no tiene empresas.")
        return {"id": lanzar(usuario, t["bloque"], empresas, datos.forzar)}

    def exigir_matrices_confirmadas(t: dict) -> None:
        """Un Perfilamiento con una casa matriz asumida («la propia empresa») no se exporta hasta que alguien la confirme."""
        if t["bloque"] != "perfil":
            return
        faltan = [f.get("nombre") or r["empresa"].get("nombre", "") for r in t["resultados"]
                  for f in r.get("filas", []) if matriz_por_confirmar(f)]
        if faltan:
            raise HTTPException(409, "Confirma la casa matriz (es la propia empresa u otra) antes de copiar o descargar: "
                                + ", ".join(faltan[:5]) + ("…" if len(faltan) > 5 else "") + ".")

    @app.post("/api/trabajos/{id_}/matriz")
    def confirmar_matriz(id_: str, datos: MatrizConfirmada, usuario: str = Depends(usuario_actual)):
        t = trabajo_de(id_)
        if t["bloque"] != "perfil":
            raise HTTPException(400, "Solo el Perfilamiento tiene casa matriz por confirmar.")
        if t["estado"] in ACTIVOS:
            raise HTTPException(409, "La investigación sigue en curso. Espera a que termine.")
        objetivo = norm(datos.empresa)
        cambiadas = 0
        for r in t["resultados"]:
            for f in r.get("filas", []):
                if norm(f.get("nombre", "")) != objetivo or not (matriz_por_confirmar(f) or matriz_de_persona(f)):
                    continue
                try:
                    confirmar_matriz_persona(f, usuario=usuario, propia=datos.propia, matriz=datos.matriz,
                                             pais=datos.pais, id_tipo=datos.id_tipo, id_num=datos.id_num)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
                cambiadas += 1
        if not cambiadas:
            raise HTTPException(404, "Esa empresa no tiene una casa matriz por confirmar en esta investigación.")
        db.actualizar_trabajo(id_, resultados=t["resultados"])
        return {"confirmadas": cambiadas}

    @app.get("/api/exportar")
    def exportar_varias(ids: str, dudosas: int = 1, ia: int = 1, usuario: str = Depends(usuario_actual)):
        """Un solo Excel con varias investigaciones: una hoja por investigación (Perfilamiento, Grupo,
        Infraestructura) con todas sus filas juntas, y la hoja «Revisión»."""
        lista = [i for i in dict.fromkeys(x.strip() for x in ids.split(",")) if i][:60]
        if not lista:
            raise HTTPException(400, "Elige al menos una investigación.")
        por_bloque: dict[str, list] = {b: [] for b in BLOQUES}
        descartes: dict[str, list] = {b: [] for b in BLOQUES}
        for i in lista:
            t = trabajo_de(i)
            exigir_matrices_confirmadas(t)
            por_bloque[t["bloque"]] += [x for r in t["resultados"] for x in r.get("filas", [])]
            descartes[t["bloque"]] += [d for r in t["resultados"] for d in r.get("descartadas", [])]
        hojas, revision = [], []
        for b in BLOQUES:
            if not por_bloque[b]:
                continue
            hojas.append((HOJAS[b], por_bloque[b], cols(b)))
            visibles = [x for x in por_bloque[b] if dudosas or x.get("_verificacion") != "dudoso"]
            revision += filas_revision(HOJAS[b], visibles, descartes[b])
        if not hojas:
            raise HTTPException(400, "Esas investigaciones no tienen filas para exportar.")
        datos = to_xlsx_bytes(hojas, marcar_ia=bool(ia), incluir_dudosas=bool(dudosas), revision=revision)
        nombre = f"investigaciones_{fecha_de().replace('/', '-')}_{len(lista)}.xlsx"
        return Response(datos, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}"'})

    @app.get("/api/trabajos/{id_}/exportar")
    def exportar(id_: str, formato: str = "xlsx", dudosas: int = 1, ia: int = 1, encabezados: int = 0,
                 usuario: str = Depends(usuario_actual)):
        t = trabajo_de(id_)
        exigir_matrices_confirmadas(t)
        bloque = t["bloque"]
        columnas = cols(bloque)
        filas = [x for r in t["resultados"] for x in r.get("filas", [])]
        visibles = [x for x in filas if dudosas or x.get("_verificacion") != "dudoso"]
        nombre = f"{bloque}_{t['creado'][:10]}_{id_[:6]}"
        if formato == "tsv":
            return {"texto": to_tsv(visibles, columnas, headers=bool(encabezados), marcar_ia=bool(ia)),
                    "filas": len(visibles)}
        if formato == "csv":
            return Response(to_csv_bytes(visibles, columnas, marcar_ia=bool(ia)), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{nombre}.csv"'})
        if formato == "xlsx":
            descartes = [d for r in t["resultados"] for d in r.get("descartadas", [])]
            datos = to_xlsx_bytes([(HOJAS[bloque], filas, columnas)], marcar_ia=bool(ia),
                                  incluir_dudosas=bool(dudosas),
                                  revision=filas_revision(HOJAS[bloque], visibles, descartes))
            return Response(datos, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            headers={"Content-Disposition": f'attachment; filename="{nombre}.xlsx"'})
        raise HTTPException(400, "Formato desconocido.")

    # ------------------------------------------------------------ contactos (Apollo)
    def ajustes_apollo() -> dict:
        def leer(clave, defecto, cast):
            try:
                return cast(db.get_setting(f"apollo:{clave}", "") or defecto)
            except ValueError:
                return cast(defecto)
        return {"tope_dia": leer("tope_dia", cfg.apollo_tope_dia, int), "solo_admin": leer("solo_admin", 0, int) == 1,
                "precio_credito": leer("precio_credito", 0, float)}

    def uso_apollo() -> dict:
        hoy, mes = db.apollo_uso(inicio_dia_bogota()), db.apollo_uso(inicio_mes_bogota())
        por_usuario = db.apollo_creditos_por_usuario(inicio_dia_bogota())
        return {"hoy": hoy.get("revelado", 0), "mes": mes.get("revelado", 0),
                "busquedas_hoy": hoy.get("busqueda", 0), "busquedas_empresa_hoy": hoy.get("busqueda_empresa", 0),
                "busquedas_empresa_mes": mes.get("busqueda_empresa", 0),
                "por_usuario": [{"usuario": u, "creditos": por_usuario.get(u, 0)} for u in cfg.usuarios],
                **ajustes_apollo()}

    def revelado(id_persona: str):
        c = db.cache_get("apollo_persona", id_persona)
        return c["payload"] if c else None

    def resumen_contactos(r: dict, completo: bool = False) -> dict:
        cand = r["candidatos"]
        d = {k: r[k] for k in ("id", "usuario", "creado", "actualizado", "estado", "ruc", "razon_social", "org", "total",
                               "creditos", "confirmado_por", "confirmado", "seleccion_por", "seleccion_ts", "lote")}
        d.update(empresa=r["empresa"], org_info=r.get("org_info") or {}, n_candidatos=len(cand), n_recomendados=sum(1 for c in cand if c["recomendado"]),
                 n_contactos=len(r["contactos"]), n_descartados=len(r["descartados"]))
        if completo:
            ya = {c["id"] for c in cand if revelado(c["id"]) is not None}
            d["lote_nombre"] = (db.lote_contactos(r["lote"]) or {}).get("nombre", "") if r.get("lote") else ""
            validos = {c["id"] for c in cand}
            sel = r.get("seleccion")
            d.update(candidatos=[{**c, "revelado": c["id"] in ya} for c in cand], contactos=r["contactos"],
                     descartados=r["descartados"],
                     seleccion=[i for i in sel if i in validos] if sel is not None else
                     [c["id"] for c in cand if c.get("sugerido")])
        return d

    def contactos_reg(id_: str) -> dict:
        r = db.contactos_de(id_)
        if not r:
            raise HTTPException(404, "No encontré esa búsqueda de contactos.")
        return r

    def error_apollo(exc: ap.ApolloError) -> HTTPException:
        return HTTPException(exc.codigo if exc.codigo in (402, 404, 409, 429, 503) else 502, exc.mensaje)

    @app.get("/api/contactos")
    def contactos_lista(request: Request, usuario: str = Depends(usuario_actual)):
        a = ajustes_apollo()
        return {"empresas": [resumen_contactos(r) for r in db.contactos_lista()], "uso": uso_apollo(),
                "n_lotes": len(db.lotes_contactos()),
                "clave_apollo": bool(apollo.api_key), "max": ap.MAX_POR_EMPRESA, "areas": ap.AREAS, "roles": ap.ROLES,
                "columnas": [{"key": k, "label": lbl} for k, lbl in ap.COLUMNAS], "paises": list(ap.PAISES),
                "puede_confirmar": not a["solo_admin"] or es_admin(request)}

    @app.post("/api/contactos/leer")
    def contactos_leer(datos: TextoEmpresas, usuario: str = Depends(usuario_actual)):
        empresas, sin_linkedin = ap.leer_empresas(datos.texto)
        return {"empresas": empresas, "sin_linkedin": sin_linkedin}

    @app.post("/api/contactos/buscar")
    def contactos_buscar(datos: EmpresaContactos, usuario: str = Depends(usuario_actual)):
        """Busca en Apollo las personas con correo verificado de una empresa. No gasta créditos de correo."""
        d = datos.model_dump()
        elegida = {"id": d.pop("org_id").strip(), "nombre": d.pop("org_nombre").strip(),
                   "dominio": d.pop("org_dominio").strip(), "linkedin": d.pop("org_linkedin").strip()}
        empresa = {k: " ".join(str(v).split()) for k, v in d.items() if k not in ("forzar", "nombres")}
        empresa["nombres"] = [" ".join(str(n).split())[:200] for n in d["nombres"] if str(n).strip()][:6]
        previa = db.contactos_por_ruc(empresa["ruc"], empresa["razon_social"])
        if previa and (previa["estado"] == "confirmada" or not (datos.forzar or elegida["id"])):
            return {**resumen_contactos(previa, True), "existente": True}
        if not previa and not (datos.forzar or elegida["id"]):
            # ya se trabajó en un grupo terminado: se trae de ahí, sin consultar Apollo, con la selección de
            # entonces (lo ya revelado no se vuelve a cobrar al confirmar)
            vieja = db.contactos_por_ruc(empresa["ruc"], empresa["razon_social"], archivadas=True)
            # solo si se buscó con el mismo país de contactos; si no, se busca de nuevo (buscar es gratis)
            if vieja and ap.mismo_pais(vieja["empresa"].get("pais_contactos", ""), empresa["pais_contactos"]):
                sel = ([c["id"] for c in vieja["contactos"]] if vieja["estado"] == "confirmada"
                       else vieja.get("seleccion"))
                id_ = uuid.uuid4().hex[:12]
                db.crear_contactos(id_, usuario=usuario,
                                   empresa={**vieja["empresa"], **{k: v for k, v in empresa.items() if v}},
                                   org=vieja["org"], org_info=vieja["org_info"], total=vieja["total"],
                                   candidatos=vieja["candidatos"],
                                   seleccion=json.dumps(sel) if sel is not None else None)
                return {**resumen_contactos(db.contactos_de(id_), True),
                        "copiada_de": (db.lote_contactos(vieja["lote"]) or {}).get("nombre", "un grupo anterior")}
        dominio = ap.dominio_de(empresa["web"])
        tipo_ap, id_ap = ap.enlace_apollo(empresa["nombre_busqueda"] or empresa["web"])
        if tipo_ap and tipo_ap != "organizations":
            raise HTTPException(400, "Ese enlace de Apollo no es la ficha de una empresa. En Apollo abre la empresa "
                                     "(no la cuenta guardada ni una persona) y copia el enlace que tiene "
                                     "«/organizations/».")
        try:
            if id_ap:                          # enlace directo a la empresa en Apollo: sin buscar por nombre
                org_txt, personas_kw = "Por enlace de Apollo", {"org_id": id_ap}
                org_info = {"nombre": "", "dominio": "", "linkedin": "", "id": id_ap}
            elif dominio:
                org_txt, personas_kw = f"Por sitio web: {dominio}", {"dominio": dominio}
                org_info = {"nombre": "", "dominio": dominio, "linkedin": empresa["linkedin"] if ap.slug_linkedin(empresa["linkedin"]) else ""}
            else:
                if elegida["id"]:
                    org = elegida
                    empresa["org_elegida"] = elegida      # «Buscar de nuevo» usa la misma
                else:
                    org, opciones, intentos, probados = ap.encontrar_organizacion(apollo, empresa)
                    db.apollo_registrar(usuario=usuario, empresa=empresa["razon_social"], tipo="busqueda_empresa",
                                        cantidad=intentos)
                    if not org and opciones:
                        return {"elegir": True, "opciones": opciones, "probados": probados, "empresa": empresa}
                    if not org:
                        raise HTTPException(404, "No encontré la empresa en Apollo. Probé con: "
                                                 + ", ".join(f"«{n}»" for n in probados)
                                                 + ". Escribe su sitio web o el nombre como sale en LinkedIn.")
                org_txt = f"Por nombre: {org['nombre']}" + (f" ({org['dominio']})" if org.get("dominio") else "")
                org_info = {k: org.get(k, "") for k in ("nombre", "dominio", "linkedin", "id")}
                personas_kw = {"org_id": org["id"]}
            personas, total = apollo.buscar_personas(**personas_kw, pais=empresa["pais_contactos"])
        except ap.ApolloError as exc:
            raise error_apollo(exc) from exc
        if not org_info["nombre"]:            # por sitio web: el nombre que más se repite entre las personas
            nombres = [p["empresa_apollo"] for p in personas if p.get("empresa_apollo")]
            org_info["nombre"] = max(set(nombres), key=nombres.count) if nombres else ""
        if not org_info.get("id"):             # por sitio web: el id de Apollo que más se repite
            ids = [p["org_id"] for p in personas if p.get("org_id")]
            org_info["id"] = max(set(ids), key=ids.count) if ids else ""
        for p in personas:
            p["empresa_apollo"] = p.get("empresa_apollo") or org_info["nombre"]
        db.apollo_registrar(usuario=usuario, empresa=empresa["razon_social"], tipo="busqueda", cantidad=1)
        # Cruce con los contactos que la cuenta de Apollo ya tiene revelados (también los de antes de la API):
        # se guardan como «ya pagados» y al confirmar no se cobran. Los que cumplen el filtro de cargo van primero
        # y quedan preseleccionados. Buscar contactos guardados no gasta créditos.
        ya_revelados, ya_ids, aviso_cruce = 0, set(), ""
        try:
            guardados = apollo.contactos_guardados([org_info.get("dominio") or dominio, org_info.get("nombre")])
            cruzados = ap.cruzar_guardados(personas, guardados)
            extra = ap.candidatos_guardados(guardados, org_id=org_info.get("id", ""),
                                            dominio=org_info.get("dominio") or dominio,
                                            pais=empresa["pais_contactos"], excluir={p["id"] for p in personas})
            for cand, persona in extra:           # revelados que la búsqueda de personas no trajo
                personas.append(cand)
                cruzados[cand["id"]] = persona
            total = max(total, len(personas))
            for pid, m in cruzados.items():
                if revelado(pid) is None:
                    db.cache_put("apollo_persona", pid, m, etiqueta=empresa["razon_social"])
                if ap.correo_verificado(m):
                    ya_ids.add(pid)
            ya_revelados = len(cruzados)
        except ap.ApolloError as exc:
            aviso_cruce = ("No pude revisar los contactos que ya tenías revelados en Apollo (" + exc.mensaje
                           + "). Si los hay, confirmar los cobraría otra vez: repite la búsqueda antes de confirmar.")
        campos = {"org": org_txt, "org_info": org_info, "seleccion": None, "seleccion_por": None, "seleccion_ts": None,
                  "total": total, "candidatos": ap.preparar_candidatos(personas, ya_ids),
                  "empresa": empresa, "ruc": empresa["ruc"], "razon_social": empresa["razon_social"]}
        if previa:
            db.actualizar_contactos(previa["id"], usuario=usuario, **campos)
            id_ = previa["id"]
        else:
            id_ = uuid.uuid4().hex[:12]
            db.crear_contactos(id_, usuario=usuario, **campos)
        return {**resumen_contactos(db.contactos_de(id_), True), "ya_revelados_apollo": ya_revelados,
                "aviso_cruce": aviso_cruce}

    @app.get("/api/contactos/{id_}")
    def contactos_ver(id_: str, usuario: str = Depends(usuario_actual)):
        return resumen_contactos(contactos_reg(id_), True)

    @app.delete("/api/contactos/{id_}")
    def contactos_borrar(id_: str, request: Request, usuario: str = Depends(usuario_actual)):
        r = contactos_reg(id_)
        if r["estado"] == "confirmada" and not es_admin(request):
            raise HTTPException(403, "Solo el administrador puede quitar una empresa ya confirmada.")
        db.borrar_contactos(id_)
        db.limpiar_lotes()
        return {"ok": True}

    @app.post("/api/contactos/archivar")
    def contactos_archivar(datos: Archivar, usuario: str = Depends(usuario_actual)):
        """«Terminar grupo y limpiar»: las empresas de Contactos pasan a un grupo del historial."""
        activos = db.contactos_lista(5000)
        if not activos:
            raise HTTPException(400, "No hay empresas en Contactos.")
        paises = [r["empresa"].get("pais", "") for r in activos if r["empresa"].get("pais")]
        pais = max(set(paises), key=paises.count) if paises else ""
        nombre = " ".join(datos.nombre.split()) or (f"{pais} · {fecha_de()}" if pais else f"Grupo del {fecha_de()}")
        lote_id = uuid.uuid4().hex[:12]
        n = db.archivar_contactos(lote_id, nombre=nombre, usuario=usuario, pais=pais)
        return {"id": lote_id, "nombre": nombre, "empresas": n}

    @app.get("/api/contactos-lotes")
    def contactos_lotes(usuario: str = Depends(usuario_actual)):
        return {"lotes": db.lotes_contactos()}

    @app.get("/api/contactos-lotes/{lote_id}")
    def contactos_lote(lote_id: str, usuario: str = Depends(usuario_actual)):
        lote = db.lote_contactos(lote_id)
        if not lote:
            raise HTTPException(404, "No encontré ese grupo.")
        return {"lote": lote, "empresas": [resumen_contactos(r) for r in db.contactos_lista(5000, lote=lote_id)]}

    @app.post("/api/contactos-lotes/{lote_id}/restaurar")
    def contactos_lote_restaurar(lote_id: str, usuario: str = Depends(usuario_actual)):
        """Devuelve un grupo terminado a Contactos (menos las empresas que ya están de nuevo en Contactos)."""
        if not db.lote_contactos(lote_id):
            raise HTTPException(404, "No encontré ese grupo.")
        devueltas, quedaron = 0, []
        for r in db.contactos_lista(5000, lote=lote_id):
            if db.contactos_por_ruc(r["ruc"], r["razon_social"]):
                quedaron.append(r["razon_social"])
                continue
            db.actualizar_contactos(r["id"], lote=None)
            devueltas += 1
        db.limpiar_lotes()
        return {"devueltas": devueltas, "quedaron": quedaron}

    @app.post("/api/contactos/{id_}/restaurar")
    def contactos_restaurar(id_: str, usuario: str = Depends(usuario_actual)):
        r = contactos_reg(id_)
        if not r.get("lote"):
            return resumen_contactos(r, True)
        if db.contactos_por_ruc(r["ruc"], r["razon_social"]):
            raise HTTPException(409, f"«{r['razon_social']}» ya está en Contactos: quita esa búsqueda o sigue con ella.")
        db.actualizar_contactos(id_, lote=None)
        db.limpiar_lotes()
        return resumen_contactos(db.contactos_de(id_), True)

    @app.post("/api/contactos/{id_}/confirmar")
    def contactos_confirmar(id_: str, datos: Confirmar, request: Request, usuario: str = Depends(usuario_actual)):
        """Revela los correos de las personas marcadas (1 crédito por persona nueva) y arma sus filas."""
        r = contactos_reg(id_)
        a = ajustes_apollo()
        if a["solo_admin"] and not es_admin(request):
            raise HTTPException(403, "Confirmar gasta créditos de Apollo y el administrador lo dejó solo para él.")
        if r.get("lote"):
            raise HTTPException(409, "Esta empresa está en el historial: devuélvela a Contactos para confirmarla.")
        if r["estado"] == "confirmada":
            raise HTTPException(409, "Esta empresa ya está confirmada.")
        por_id = {c["id"]: c for c in r["candidatos"]}
        ids = list(dict.fromkeys(i for i in datos.ids if i in por_id))
        if not ids:
            raise HTTPException(400, "Marca al menos una persona.")
        nuevos = [i for i in ids if revelado(i) is None]
        if a["tope_dia"] and nuevos:
            usados = db.apollo_uso(inicio_dia_bogota()).get("revelado", 0)
            if usados + len(nuevos) > a["tope_dia"]:
                quedan = max(0, a["tope_dia"] - usados)
                raise HTTPException(409, f"Hoy el equipo lleva {usados} de {a['tope_dia']} créditos de Apollo y esto "
                                         f"gastaría {len(nuevos)}. Quedan {quedan}: desmarca personas o pide al "
                                         "administrador que suba el tope.")
        try:
            obtenidos = apollo.revelar(nuevos) if nuevos else {}
        except ap.ApolloError as exc:
            obtenidos = exc.parcial
            for i, m in obtenidos.items():
                db.cache_put("apollo_persona", i, m or {}, etiqueta=r["razon_social"])
            pagados = sum(1 for m in obtenidos.values() if m)
            if pagados:
                db.apollo_registrar(usuario=usuario, empresa=r["razon_social"], tipo="revelado", cantidad=pagados)
                db.actualizar_contactos(id_, creditos=int(r["creditos"] or 0) + pagados)
            raise error_apollo(exc) from exc
        for i, m in obtenidos.items():
            db.cache_put("apollo_persona", i, m or {}, etiqueta=r["razon_social"])
        pagados = sum(1 for m in obtenidos.values() if m)
        if pagados:
            db.apollo_registrar(usuario=usuario, empresa=r["razon_social"], tipo="revelado", cantidad=pagados)
        fecha, filas, descartados = fecha_de(), [], []
        for i in ids:
            p, m = por_id[i], revelado(i) or {}
            if not m.get("correo") or m.get("estado_correo") not in ("verified", ""):
                motivo = "Apollo no lo encontró" if not m else (
                    "Sin correo" if not m.get("correo") else f"Correo {m.get('estado_correo')}, no verificado")
                descartados.append({"id": i, "first_name": p["first_name"], "cargo": p["cargo"],
                                    "correo": m.get("correo", ""), "motivo": motivo})
            else:
                filas.append(ap.fila_contacto(p, m, r["empresa"], fecha))
        db.actualizar_contactos(id_, estado="confirmada", contactos=filas, descartados=descartados,
                                creditos=int(r["creditos"] or 0) + pagados, confirmado_por=usuario,
                                confirmado=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        return {**resumen_contactos(db.contactos_de(id_), True), "gastados": pagados}

    @app.put("/api/contactos/{id_}/seleccion")
    def contactos_seleccion(id_: str, datos: Seleccion, usuario: str = Depends(usuario_actual)):
        """Guarda a quién dejó marcado el equipo, para que no se pierda al salir o recargar."""
        r = contactos_reg(id_)
        if r.get("lote"):
            raise HTTPException(409, "Esta empresa está en el historial: devuélvela a Contactos para seguir.")
        if r["estado"] == "confirmada":
            raise HTTPException(409, "Esta empresa ya está confirmada.")
        validos = {c["id"] for c in r["candidatos"]}
        ids = list(dict.fromkeys(i for i in datos.ids if i in validos))
        ahora = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.actualizar_contactos(id_, seleccion=json.dumps(ids), seleccion_por=usuario, seleccion_ts=ahora)
        return {"seleccion": ids, "seleccion_por": usuario, "seleccion_ts": ahora}

    @app.put("/api/contactos/{id_}/contacto/{indice}")
    def contactos_editar(id_: str, indice: int, datos: EditarContacto, usuario: str = Depends(usuario_actual)):
        """Corrige AREA o ROLE de un contacto ya confirmado."""
        r = contactos_reg(id_)
        if datos.area not in ap.AREAS or datos.role not in ap.ROLES:
            raise HTTPException(400, "AREA o ROLE fuera de la lista.")
        if not 0 <= indice < len(r["contactos"]):
            raise HTTPException(404, "No encontré ese contacto.")
        filas = r["contactos"]
        filas[indice].update(area=datos.area, role=datos.role)
        db.actualizar_contactos(id_, contactos=filas)
        return {"ok": True}

    @app.put("/api/contactos-ajustes")
    def contactos_ajustes(datos: AjustesApollo, usuario: str = Depends(requiere_admin)):
        db.set_setting("apollo:tope_dia", str(datos.tope_dia))
        db.set_setting("apollo:solo_admin", "1" if datos.solo_admin else "0")
        db.set_setting("apollo:precio_credito", str(datos.precio_credito))
        return ajustes_apollo()

    # ------------------------------------------------------------ archivo descargado de Apollo (.csv)
    def _conocidas() -> dict[str, dict]:
        """Razón social y RUC de empresas ya trabajadas en Contactos, por su nombre (para prellenar)."""
        out = {}
        for r in db.contactos_lista(2000, lote="*"):
            dato = {"razon_social": r.get("razon_social") or "", "ruc": r.get("ruc") or ""}
            for nombre in (r.get("razon_social"), (r.get("org_info") or {}).get("nombre"),
                           (r.get("empresa") or {}).get("nombre_busqueda")):
                if nombre:
                    out.setdefault(ap.norm(nombre).strip(), dato)
            for c in r.get("contactos") or []:
                if c.get("empresa_apollo"):
                    out.setdefault(ap.norm(c["empresa_apollo"]).strip(), dato)
        return out

    @app.post("/api/contactos-csv/leer")
    def contactos_csv_leer(datos: ArchivoApollo, usuario: str = Depends(usuario_actual)):
        try:
            leido = apollo_csv.leer(datos.texto)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        conocidas = _conocidas()
        empresas = []
        for e in sorted(leido["empresas"], key=lambda x: -x["personas"]):
            dato = conocidas.get(ap.norm(e["apollo"]).strip(), {})
            empresas.append({**e, "razon_social": dato.get("razon_social", ""), "ruc": dato.get("ruc", ""),
                             "conocida": bool(dato)})
        return {"empresas": empresas, "filas": leido["filas"], "columnas": leido["columnas"],
                "sin_estado_correo": leido["sin_estado_correo"]}

    @app.post("/api/contactos-csv/convertir")
    def contactos_csv_convertir(datos: ConvertirApollo, usuario: str = Depends(usuario_actual)):
        try:
            r = apollo_csv.convertir(datos.texto, {k: v.model_dump() for k, v in datos.empresas.items()},
                                     solo_verificados=datos.solo_verificados, filtrar_cargos=datos.filtrar_cargos,
                                     maximo=datos.maximo, fecha=fecha_de())
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        cols = [Col(k, lbl) for k, lbl in ap.COLUMNAS]
        if datos.formato == "json":
            return {"filas": r["filas"], "descartados": r["descartados"], "empresas": r["empresas"],
                    "leidas": r["leidas"]}
        if not r["filas"]:
            raise HTTPException(400, "Con esos filtros no queda ningún contacto.")
        if datos.formato == "tsv":
            return {"texto": to_tsv(r["filas"], cols, headers=datos.encabezados), "filas": len(r["filas"])}
        if datos.formato != "xlsx":
            raise HTTPException(400, "Formato desconocido.")
        hojas = [("Contactos", r["filas"], cols)]
        if r["descartados"]:
            hojas.append(("Descartados", r["descartados"], [Col("razon_social", "RAZON SOCIAL EMPRESA"),
                                                            Col("first_name", "First Name"), Col("cargo", "CARGO"),
                                                            Col("correo", "CORREO"), Col("motivo", "Motivo")]))
        base = re.sub(r"[^\w.-]+", "_", Path(datos.nombre or "apollo").stem)[:60] or "apollo"
        nombre = f"contactos_{base}_{fecha_de().replace('/', '-')}"
        return Response(to_xlsx_bytes(hojas), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}.xlsx"'})

    @app.get("/api/contactos-exportar")
    def contactos_exportar(ids: str = "", formato: str = "xlsx", encabezados: int = 0, lote: str = "",
                           usuario: str = Depends(usuario_actual)):
        """El archivo final: los contactos de las empresas confirmadas (todas, o las de `ids`)."""
        elegidos = {x.strip() for x in ids.split(",") if x.strip()}
        regs = [r for r in db.contactos_lista(5000, lote=lote or None)
                if r["estado"] == "confirmada" and (not elegidos or r["id"] in elegidos)]
        regs.sort(key=lambda r: r["confirmado"] or "")
        filas = [f for r in regs for f in r["contactos"]]
        cols = [Col(k, lbl) for k, lbl in ap.COLUMNAS]
        if not filas:
            raise HTTPException(400, "Todavía no hay contactos confirmados para exportar.")
        nombre = f"contactos_{fecha_de().replace('/', '-')}_{len(regs)}"
        if formato == "tsv":
            return {"texto": to_tsv(filas, cols, headers=bool(encabezados)), "filas": len(filas)}
        if formato == "csv":
            return Response(to_csv_bytes(filas, cols), media_type="text/csv",
                            headers={"Content-Disposition": f'attachment; filename="{nombre}.csv"'})
        if formato != "xlsx":
            raise HTTPException(400, "Formato desconocido.")
        descartes = [{**d, "razon_social": r["razon_social"]} for r in regs for d in r["descartados"]]
        hojas = [("Contactos", filas, cols)]
        if descartes:
            hojas.append(("Descartados", descartes, [Col("razon_social", "RAZON SOCIAL EMPRESA"),
                                                     Col("first_name", "First Name"), Col("cargo", "CARGO"),
                                                     Col("correo", "CORREO"), Col("motivo", "Motivo")]))
        return Response(to_xlsx_bytes(hojas), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{nombre}.xlsx"'})

    # ------------------------------------------------------------ consumo e historial
    @app.get("/api/consumo")
    def consumo(usuario: str = Depends(usuario_actual)):
        reinicio = inicio_dia_cuota() + timedelta(days=1)
        por_usuario = db.uso_del_dia_por_usuario()
        return {"equipo": db.uso_del_dia(), "mio": db.uso_del_dia(usuario), "limites": limites(),
                "por_usuario": [{"usuario": u, **por_usuario.get(u, {"llamadas": 0, "tokens": 0})}
                                for u in cfg.usuarios],
                "reinicio": reinicio.isoformat(timespec="seconds"),
                "segundos_para_reinicio": int((reinicio - datetime.now(timezone.utc)).total_seconds()),
                "cache": db.cache_count(), "apollo": uso_apollo(), "buscador": buscador()}

    def buscador() -> dict:
        activos = ["DuckDuckGo"] if cfg.search_provider in ("auto", "ddgs") else []
        activos += [n for n, k in (("Tavily", cfg.tavily_api_key), ("Exa", cfg.exa_api_key),
                                   ("Firecrawl", cfg.firecrawl_api_key))
                    if k and cfg.search_provider in ("auto", n.lower())]
        return {"busqueda": activos, "jina": cfg.jina, "firecrawl": bool(cfg.firecrawl_api_key),
                **presupuesto.estado()}

    @app.put("/api/limites")
    def guardar_limites(datos: Limites, usuario: str = Depends(requiere_admin)):
        db.set_setting("limite:tokens", str(datos.tokens))
        db.set_setting("limite:llamadas", str(datos.llamadas))
        return limites()

    @app.get("/api/registro")
    def registro(usuario: str = Depends(usuario_actual)):
        return {"registro": db.recent_logs(300)}

    # ------------------------------------------------------------ administración
    @app.get("/api/admin")
    def admin(usuario: str = Depends(requiere_admin)):
        return {"columnas": {b: columnas_hoja.configuracion(db, b) for b in BLOQUES},
                "hojas": {b: HOJAS[b] for b in BLOQUES}, "perfiles": accesos.estado_perfiles(),
                "clave_desde_env": bool(cfg.clave_admin)}

    def _bloque_valido(bloque: str) -> str:
        if bloque not in BLOQUES:
            raise HTTPException(404, "Hoja desconocida.")
        return bloque

    @app.put("/api/admin/columnas/{bloque}")
    def guardar_columnas(bloque: str, datos: ColumnasIn, usuario: str = Depends(requiere_admin)):
        try:
            return {"columnas": columnas_hoja.guardar(db, _bloque_valido(bloque),
                                                      [c.model_dump() for c in datos.columnas])}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/admin/columnas/{bloque}/restaurar")
    def restaurar_columnas(bloque: str, usuario: str = Depends(requiere_admin)):
        return {"columnas": columnas_hoja.restaurar(db, _bloque_valido(bloque))}

    # ------------------------------------------------------------ página
    @app.get("/api/salud")
    def salud():
        return {"ok": True}

    @app.get("/robots.txt", include_in_schema=False)
    def robots():
        # La página es pública: al menos que los buscadores no la indexen.
        return PlainTextResponse("User-agent: *\nDisallow: /\n")

    app.mount("/static", StaticFiles(directory=WEB), name="static")

    @app.get("/", include_in_schema=False)
    def inicio():
        html = re.sub(r"(/static/app\.(?:css|js))\?v=[\w.-]+", rf"\1?v={build}", (WEB / "index.html").read_text("utf-8"))
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    return app


def fabrica() -> FastAPI:
    """Punto de entrada para uvicorn:  uvicorn server.main:fabrica --factory"""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return create_app()
