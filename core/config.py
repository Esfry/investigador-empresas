"""Configuración leída del archivo .env (o de variables de entorno del hosting)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

ROOT = Path(__file__).resolve().parent.parent

# Modelos con capa gratuita según la página de precios de Google al 9-oct-2026.
# Cámbialos con la variable MODELOS o con «Cargar modelos de mi clave» en Ajustes.
MODELOS_POR_DEFECTO = ("gemini-flash-lite-latest", "gemini-flash-latest", "gemini-3.5-flash",
                       "gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.8-flash")


def _num(name: str, default, cast):
    try:
        return cast(os.getenv(name, default))
    except (TypeError, ValueError):
        return cast(default)


def _lista(name: str) -> tuple:
    return tuple(x.strip() for x in os.getenv(name, "").split(",") if x.strip())


@dataclass
class Settings:
    gemini_api_key: str = ""
    # Elegido con diagnostico.py sobre la clave del equipo (27-oct-2026): el único con cuota gratuita que
    # respondió perfecto y rápido (3 s). flash-latest y 3.8-flash también acertaron, pero tardaron 3 y 9 min.
    model: str = "gemini-flash-lite-latest"
    model_verify: str = ""          # vacío = usa el mismo modelo
    respaldos: tuple = ("gemini-3.5-flash-lite", "gemini-flash-latest")   # si el elegido está saturado
    gemini_timeout: float = 60      # segundos máximos por llamada
    gemini_total_s: float = 120     # tope para toda la llamada con reintentos y respaldos (0 = sin tope)
    modelos: tuple = MODELOS_POR_DEFECTO
    search_provider: str = "auto"   # "auto" (DuckDuckGo → Tavily → Exa → Firecrawl), "ddgs", "tavily", "exa" o "firecrawl"
    tavily_api_key: str = ""
    exa_api_key: str = ""           # https://dashboard.exa.ai (capa gratis mensual)
    firecrawl_api_key: str = ""     # https://www.firecrawl.dev (1.000 créditos/mes gratis)
    firecrawl_tope_mes: int = 900   # créditos de Firecrawl por mes para todo el equipo (0 = apagado)
    jina: bool = True               # leer con Jina Reader (gratis) las páginas que salen vacías
    jina_api_key: str = ""          # opcional: sube el límite de Jina de 20 a 500 páginas por minuto
    apollo_api_key: str = ""        # contactos: https://app.apollo.io › Settings › Integrations › API (master key)
    apollo_tope_dia: int = 100      # créditos de Apollo por día para todo el equipo (0 = sin tope); se cambia en Ajustes
    usuarios: tuple = ("Esteban", "Nicolas", "Jorge", "Persona 4")
    admin: str = "Esteban"          # el único perfil que puede entrar en modo administrador
    clave_admin: str = ""           # contraseña del modo administrador (vacío = la que ya tenga guardada)
    database_url: str = ""          # vacío = SQLite local en data/investigador.db
    db_path: str = str(ROOT / "data" / "investigador.db")
    secret_key: str = ""            # firma las sesiones; vacío = se genera y se guarda en la base
    cookie_segura: bool = False     # True en hosting con HTTPS
    min_interval: float = 4.5       # segundos entre llamadas a Gemini (límite por minuto)
    max_sources: int = 8            # páginas que lee el modelo por bloque
    page_chars: int = 6000          # caracteres por página
    lectura_max_s: float = 30       # tope para leer las páginas de un bloque: las que no alcanzan se quedan con el resumen
    matriz_refuerzo: bool = True    # 2.ª pasada enfocada en la casa matriz directa cuando la 1.ª no la deja confirmada
    matriz_propia: bool = False     # si no hay controlante distinta, anotar la propia empresa como matriz («por revisar»); apagado: en la medición acertó 1 de 6 y erró 4
    firecrawl_por_bloque: int = 6   # créditos de Firecrawl que puede gastar una investigación (una empresa, un bloque)
    results_per_query: int = 6
    cache_days: int = 180
    max_empresas: int = 30          # máximo por consulta
    # Cuota diaria de tu clave (la ves en https://aistudio.google.com/rate-limit).
    # 0 = sin barra. Se puede cambiar desde la app y queda guardado para el equipo.
    limite_llamadas_dia: int = 0
    limite_tokens_dia: int = 0

    @classmethod
    def from_env(cls) -> "Settings":
        model = os.getenv("GEMINI_MODEL", cls.model).strip()
        usuarios = _lista("USUARIOS") or cls.usuarios
        en_hosting = bool(os.getenv("RENDER") or os.getenv("DATABASE_URL"))
        return cls(
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            model=model,
            model_verify=os.getenv("GEMINI_MODEL_VERIFY", "").strip() or model,
            respaldos=_lista("MODELOS_RESPALDO") or cls.respaldos,
            modelos=_lista("MODELOS") or MODELOS_POR_DEFECTO,
            search_provider=os.getenv("SEARCH_PROVIDER", "auto").strip().lower(),
            tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
            exa_api_key=os.getenv("EXA_API_KEY", "").strip(),
            firecrawl_api_key=os.getenv("FIRECRAWL_API_KEY", "").strip(),
            firecrawl_tope_mes=_num("FIRECRAWL_TOPE_MES", 900, int),
            jina=os.getenv("JINA", "1").strip() != "0",
            jina_api_key=os.getenv("JINA_API_KEY", "").strip(),
            apollo_api_key=os.getenv("APOLLO_API_KEY", "").strip(),
            apollo_tope_dia=_num("APOLLO_TOPE_DIA", 100, int),
            usuarios=usuarios,
            admin=os.getenv("ADMIN", usuarios[0]).strip(),
            clave_admin=os.getenv("CLAVE_ADMIN", "").strip(),
            database_url=os.getenv("DATABASE_URL", "").strip(),
            db_path=os.getenv("DB_PATH", cls.db_path),
            secret_key=os.getenv("SECRET_KEY", "").strip(),
            cookie_segura=os.getenv("COOKIE_SEGURA", "1" if en_hosting else "0") == "1",
            min_interval=_num("GEMINI_MIN_INTERVAL", 4.5, float),
            gemini_timeout=_num("GEMINI_TIMEOUT", 60, float),
            gemini_total_s=_num("GEMINI_TOTAL_S", 120, float),
            max_sources=_num("MAX_SOURCES", 8, int),
            page_chars=_num("PAGE_CHARS", 6000, int),
            lectura_max_s=_num("LECTURA_MAX_S", 30, float),
            matriz_refuerzo=os.getenv("MATRIZ_REFUERZO", "1").strip() != "0",
            matriz_propia=os.getenv("MATRIZ_PROPIA", "0").strip() == "1",
            firecrawl_por_bloque=_num("FIRECRAWL_POR_BLOQUE", 6, int),
            results_per_query=_num("RESULTS_PER_QUERY", 6, int),
            cache_days=_num("CACHE_DAYS", 180, int),
            max_empresas=_num("MAX_EMPRESAS", 30, int),
            limite_llamadas_dia=_num("LIMITE_LLAMADAS_DIA", 0, int),
            limite_tokens_dia=_num("LIMITE_TOKENS_DIA", 0, int),
        )
