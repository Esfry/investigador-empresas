"""Base de datos: SQLite en tu equipo, Postgres (Neon) cuando la app está alojada.

Tablas:
- usage_log: quién consultó qué, cuándo, con qué modelo y cuántos tokens gastó.
- cache:     lo ya verificado, para no gastar cuota dos veces.
- ajustes:   configuración del equipo (modelo, límites, columnas de las hojas, secretos de la app).
- usuarios:  perfiles con su contraseña (hash scrypt) y bloqueo por intentos fallidos.
- trabajos:  cada investigación lanzada desde la web, con su progreso y resultados.
- contactos: la búsqueda de contactos de Apollo de cada empresa (candidatos, revisión y contactos confirmados).
- apollo_uso: créditos de Apollo gastados (quién, cuándo, en qué empresa).
- lotes_contactos: grupos de empresas de Contactos ya terminados (el historial de contactos).

Las bases creadas con versiones anteriores se migran solas (se agregan columnas, no se borra nada).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import (Column, Float, Integer, MetaData, String, Table, Text, create_engine, delete,
                        func, inspect, insert, select, text, update)

metadata = MetaData()

usage_log = Table(
    "usage_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text, nullable=False),
    Column("usuario", Text, nullable=False),
    Column("empresa", Text, nullable=False),
    Column("identificacion", Text),
    Column("pais", Text),
    Column("origen", Text, nullable=False),          # busqueda | cache | error
    Column("n_empresas", Integer, default=0),
    Column("n_plantas", Integer, default=0),
    Column("n_infra", Integer, default=0),
    Column("n_no_encontrado", Integer, default=0),
    Column("n_por_revisar", Integer, default=0),
    Column("n_descartadas", Integer, default=0),
    Column("duracion_s", Float, default=0),
    Column("detalle", Text),
    Column("bloque", Text),
    Column("modelo", Text),
    Column("llamadas", Integer, default=0),
    Column("tokens_in", Integer, default=0),
    Column("tokens_out", Integer, default=0),
)
cache = Table(
    "cache", metadata,
    Column("scope", String(40), primary_key=True),
    Column("key", String(300), primary_key=True),
    Column("ts", Text, nullable=False),
    Column("etiqueta", Text),
    Column("payload", Text, nullable=False),
)
ajustes = Table(
    "ajustes", metadata,
    Column("clave", String(200), primary_key=True),
    Column("valor", Text),
)
usuarios = Table(
    "usuarios", metadata,
    Column("nombre", String(80), primary_key=True),
    Column("clave_hash", Text),
    Column("creado", Text),
    Column("ultimo_ingreso", Text),
    Column("intentos", Integer, default=0),
    Column("bloqueado_hasta", Text),
)
trabajos = Table(
    "trabajos", metadata,
    Column("id", String(40), primary_key=True),
    Column("usuario", Text, nullable=False),
    Column("bloque", Text, nullable=False),
    Column("estado", Text, nullable=False),          # en_cola | corriendo | listo | error | cancelado | interrumpido
    Column("creado", Text, nullable=False),
    Column("actualizado", Text, nullable=False),
    Column("total", Integer, default=0),
    Column("hechos", Integer, default=0),
    Column("entrada", Text),                         # JSON: empresas, forzar, modelos
    Column("progreso", Text),                        # JSON: lista de mensajes
    Column("resultados", Text),                      # JSON: lista por empresa
    Column("error", Text),
    Column("titulo", Text),
)

contactos = Table(
    "contactos", metadata,
    Column("id", String(40), primary_key=True),
    Column("usuario", Text, nullable=False),
    Column("creado", Text, nullable=False),
    Column("actualizado", Text, nullable=False),
    Column("ruc", Text),
    Column("razon_social", Text),
    Column("estado", Text, nullable=False),          # revision | confirmada
    Column("empresa", Text),                         # JSON: razón social, RUC, país, web, LinkedIn
    Column("org", Text),                             # cómo la encontró Apollo (dominio o nombre)
    Column("org_info", Text),                        # JSON: nombre, dominio y LinkedIn de la empresa en Apollo
    Column("seleccion", Text),                       # JSON: ids marcados en la revisión (vacío = la sugerida)
    Column("seleccion_por", Text),
    Column("seleccion_ts", Text),
    Column("lote", String(40)),                      # vacío = en Contactos; si no, el grupo terminado al que pasó
    Column("total", Integer, default=0),             # personas con correo verificado en Apollo
    Column("candidatos", Text),                      # JSON
    Column("contactos", Text),                       # JSON: filas de la hoja Contactos
    Column("descartados", Text),                     # JSON
    Column("creditos", Integer, default=0),
    Column("confirmado_por", Text),
    Column("confirmado", Text),
)
apollo_uso = Table(
    "apollo_uso", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ts", Text, nullable=False),
    Column("usuario", Text, nullable=False),
    Column("empresa", Text),
    Column("tipo", Text, nullable=False),            # revelado | busqueda | busqueda_empresa
    Column("cantidad", Integer, default=0),
)
lotes_ct = Table(
    "lotes_contactos", metadata,
    Column("id", String(40), primary_key=True),
    Column("nombre", Text, nullable=False),
    Column("usuario", Text, nullable=False),
    Column("creado", Text, nullable=False),
    Column("pais", Text),
)
_JSON_CONTACTOS = ("empresa", "candidatos", "contactos", "descartados", "org_info")
BOGOTA = timezone(timedelta(hours=-5))               # Colombia no cambia de hora


def inicio_dia_bogota() -> datetime:
    return datetime.now(BOGOTA).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def inicio_mes_bogota() -> datetime:
    return datetime.now(BOGOTA).replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def inicio_dia_cuota() -> datetime:
    """Medianoche en hora del Pacífico (cuando Google reinicia la cuota diaria), en UTC.

    Si falta la base de zonas horarias (Windows sin `tzdata`), se usa UTC-8 como aproximación.
    """
    ahora = datetime.now(timezone.utc)
    try:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("America/Los_Angeles")
    except Exception:  # noqa: BLE001
        tz = timezone(timedelta(hours=-8))
    local = ahora.astimezone(tz)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def url_de_base(valor: str | None, ruta_sqlite) -> str:
    """Normaliza la URL de la base. Sin DATABASE_URL se usa un archivo SQLite local."""
    if not valor:
        Path(ruta_sqlite).parent.mkdir(parents=True, exist_ok=True)
        return f"sqlite:///{Path(ruta_sqlite).as_posix()}"
    if valor.startswith("postgres://"):
        valor = "postgresql://" + valor[len("postgres://"):]
    if valor.startswith("postgresql://"):
        valor = "postgresql+psycopg://" + valor[len("postgresql://"):]
    return valor


class DB:
    def __init__(self, path=None, url: str | None = None):
        """`path`: archivo SQLite (compatibilidad); `url`: cualquier URL de SQLAlchemy (p. ej. Postgres)."""
        self.url = url_de_base(url, path or "data/investigador.db")
        es_sqlite = self.url.startswith("sqlite")
        self.engine = create_engine(
            self.url, future=True, pool_pre_ping=True,
            connect_args={"check_same_thread": False, "timeout": 30} if es_sqlite else {})
        metadata.create_all(self.engine)
        self._migrar()

    def _migrar(self) -> None:
        """Agrega a las tablas existentes las columnas que no tengan (bases de versiones anteriores)."""
        insp = inspect(self.engine)
        with self.engine.begin() as c:
            for tabla in metadata.sorted_tables:
                existentes = {col["name"] for col in insp.get_columns(tabla.name)}
                for col in tabla.columns:
                    if col.name not in existentes:
                        tipo = col.type.compile(dialect=self.engine.dialect)
                        defecto = " DEFAULT 0" if isinstance(col.type, (Integer, Float)) else ""
                        c.execute(text(f'ALTER TABLE {tabla.name} ADD COLUMN {col.name} {tipo}{defecto}'))

    # ---- log -------------------------------------------------------------
    def log(self, *, usuario, empresa, identificacion="", pais="", origen, bloque="", modelo="",
            n_empresas=0, n_plantas=0, n_infra=0, n_no_encontrado=0,
            n_por_revisar=0, n_descartadas=0, duracion_s=0.0, detalle="",
            llamadas=0, tokens_in=0, tokens_out=0) -> None:
        with self.engine.begin() as c:
            c.execute(insert(usage_log).values(
                ts=_now(), usuario=usuario, empresa=empresa, identificacion=identificacion, pais=pais,
                origen=origen, n_empresas=n_empresas, n_plantas=n_plantas, n_infra=n_infra,
                n_no_encontrado=n_no_encontrado, n_por_revisar=n_por_revisar, n_descartadas=n_descartadas,
                duracion_s=round(duracion_s, 1), detalle=detalle, bloque=bloque, modelo=modelo,
                llamadas=int(llamadas), tokens_in=int(tokens_in), tokens_out=int(tokens_out)))

    def recent_logs(self, limit: int = 200) -> list[dict]:
        with self.engine.connect() as c:
            filas = c.execute(select(usage_log).order_by(usage_log.c.id.desc()).limit(limit))
            return [dict(f._mapping) for f in filas]

    def stats(self) -> dict:
        with self.engine.connect() as c:
            filas = c.execute(select(usage_log.c.usuario, usage_log.c.origen, func.count())
                              .group_by(usage_log.c.usuario, usage_log.c.origen)).all()
        por_usuario: dict[str, int] = {}
        busquedas = en_cache = 0
        for usuario, origen, nn in filas:
            por_usuario[usuario] = por_usuario.get(usuario, 0) + nn
            if origen in ("busqueda", "mixto"):
                busquedas += nn
            elif origen == "cache":
                en_cache += nn
        return {"total": sum(por_usuario.values()), "busquedas": busquedas,
                "desde_cache": en_cache, "por_usuario": por_usuario}

    def _uso(self, desde: str, usuario: str | None) -> dict:
        q = select(func.coalesce(func.sum(usage_log.c.llamadas), 0),
                   func.coalesce(func.sum(usage_log.c.tokens_in), 0),
                   func.coalesce(func.sum(usage_log.c.tokens_out), 0)).where(usage_log.c.ts >= desde)
        if usuario:
            q = q.where(usage_log.c.usuario == usuario)
        with self.engine.connect() as c:
            lla, tin, tout = c.execute(q).one()
        return {"llamadas": int(lla), "tokens_in": int(tin), "tokens_out": int(tout), "tokens": int(tin + tout)}

    def uso_desde(self, horas: float = 24, usuario: str | None = None) -> dict:
        """Llamadas y tokens gastados en las últimas `horas` (de todos, o de un usuario)."""
        return self._uso((datetime.now(timezone.utc) - timedelta(hours=horas)).isoformat(timespec="seconds"),
                         usuario)

    def uso_del_dia(self, usuario: str | None = None) -> dict:
        """Uso desde el último reinicio de cuota de Google: medianoche en hora del Pacífico."""
        return self._uso(inicio_dia_cuota().isoformat(timespec="seconds"), usuario)

    def uso_del_dia_por_usuario(self) -> dict[str, dict]:
        desde = inicio_dia_cuota().isoformat(timespec="seconds")
        q = (select(usage_log.c.usuario, func.coalesce(func.sum(usage_log.c.llamadas), 0),
                    func.coalesce(func.sum(usage_log.c.tokens_in), 0) + func.coalesce(func.sum(usage_log.c.tokens_out), 0))
             .where(usage_log.c.ts >= desde).group_by(usage_log.c.usuario))
        with self.engine.connect() as c:
            return {u: {"llamadas": int(lla), "tokens": int(tok)} for u, lla, tok in c.execute(q)}

    # ---- caché -----------------------------------------------------------
    def cache_get(self, scope: str, key: str, max_age_days: int | None = None):
        with self.engine.connect() as c:
            f = c.execute(select(cache.c.ts, cache.c.etiqueta, cache.c.payload)
                          .where(cache.c.scope == scope, cache.c.key == key)).first()
        if not f:
            return None
        if max_age_days is not None:
            edad = datetime.now(timezone.utc) - datetime.fromisoformat(f.ts)
            if edad > timedelta(days=max_age_days):
                return None
        return {"ts": f.ts, "etiqueta": f.etiqueta, "payload": json.loads(f.payload)}

    def cache_put(self, scope: str, key: str, payload: dict, etiqueta: str = "") -> None:
        with self.engine.begin() as c:
            c.execute(delete(cache).where(cache.c.scope == scope, cache.c.key == key))
            c.execute(insert(cache).values(scope=scope, key=key, ts=_now(), etiqueta=etiqueta,
                                           payload=json.dumps(payload, ensure_ascii=False)))

    def cache_count(self) -> int:
        with self.engine.connect() as c:
            return int(c.execute(select(func.count()).select_from(cache)).scalar_one())

    # ---- ajustes ---------------------------------------------------------
    def get_setting(self, clave: str, default: str | None = None) -> str | None:
        with self.engine.connect() as c:
            v = c.execute(select(ajustes.c.valor).where(ajustes.c.clave == clave)).scalar_one_or_none()
        return default if v is None else v

    def set_setting(self, clave: str, valor: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(ajustes).where(ajustes.c.clave == clave))
            c.execute(insert(ajustes).values(clave=clave, valor=valor))

    # ---- usuarios --------------------------------------------------------
    def usuario(self, nombre: str) -> dict | None:
        with self.engine.connect() as c:
            f = c.execute(select(usuarios).where(usuarios.c.nombre == nombre)).first()
        return dict(f._mapping) if f else None

    def guardar_usuario(self, nombre: str, **campos) -> None:
        with self.engine.begin() as c:
            existe = c.execute(select(usuarios.c.nombre).where(usuarios.c.nombre == nombre)).first()
            if existe:
                if campos:
                    c.execute(update(usuarios).where(usuarios.c.nombre == nombre).values(**campos))
            else:
                c.execute(insert(usuarios).values(nombre=nombre, creado=_now(), **campos))

    # ---- trabajos --------------------------------------------------------
    def crear_trabajo(self, id_: str, *, usuario: str, bloque: str, entrada: dict, total: int, titulo: str) -> None:
        ahora = _now()
        with self.engine.begin() as c:
            c.execute(insert(trabajos).values(
                id=id_, usuario=usuario, bloque=bloque, estado="en_cola", creado=ahora, actualizado=ahora,
                total=total, hechos=0, entrada=json.dumps(entrada, ensure_ascii=False), progreso="[]",
                resultados="[]", titulo=titulo))

    def actualizar_trabajo(self, id_: str, **campos) -> None:
        for k in ("entrada", "progreso", "resultados"):
            if k in campos and not isinstance(campos[k], str):
                campos[k] = json.dumps(campos[k], ensure_ascii=False)
        campos["actualizado"] = _now()
        with self.engine.begin() as c:
            c.execute(update(trabajos).where(trabajos.c.id == id_).values(**campos))

    @staticmethod
    def _decodificar(f) -> dict:
        d = dict(f._mapping)
        for k in ("entrada", "progreso", "resultados"):
            d[k] = json.loads(d[k]) if d.get(k) else ([] if k != "entrada" else {})
        return d

    def trabajo(self, id_: str) -> dict | None:
        with self.engine.connect() as c:
            f = c.execute(select(trabajos).where(trabajos.c.id == id_)).first()
        return self._decodificar(f) if f else None

    def trabajos_recientes(self, usuario: str | None = None, limite: int = 50) -> list[dict]:
        cols = [trabajos.c.id, trabajos.c.usuario, trabajos.c.bloque, trabajos.c.estado, trabajos.c.creado,
                trabajos.c.actualizado, trabajos.c.total, trabajos.c.hechos, trabajos.c.titulo,
                trabajos.c.resultados, trabajos.c.error, trabajos.c.entrada]
        q = select(*cols).order_by(trabajos.c.creado.desc()).limit(limite)
        if usuario:
            q = q.where(trabajos.c.usuario == usuario)
        with self.engine.connect() as c:
            filas = c.execute(q).all()
        out = []
        for f in filas:
            d = dict(f._mapping)
            res = json.loads(d.pop("resultados") or "[]")
            entrada = json.loads(d.pop("entrada") or "{}")
            d["empresas"] = [e.get("nombre", "") for e in entrada.get("empresas", [])][:60]   # para buscar
            d["filas"] = sum(len(r.get("filas", [])) for r in res)
            d["por_revisar"] = sum(1 for r in res for x in r.get("filas", []) if x.get("_verificacion") == "dudoso")
            d["tokens"] = sum(r.get("uso", {}).get("tokens", 0) for r in res)
            out.append(d)
        return out

    def trabajos_pendientes(self) -> list[dict]:
        with self.engine.connect() as c:
            filas = c.execute(select(trabajos).where(trabajos.c.estado.in_(("en_cola", "corriendo")))
                              .order_by(trabajos.c.creado)).all()
        return [self._decodificar(f) for f in filas]

    # ---- contactos (Apollo) ------------------------------------------------
    def crear_contactos(self, id_: str, *, usuario: str, empresa: dict, **campos) -> None:
        ahora = _now()
        fila = {"id": id_, "usuario": usuario, "creado": ahora, "actualizado": ahora, "estado": "revision",
                "ruc": empresa.get("ruc", ""), "razon_social": empresa.get("razon_social", ""), "empresa": empresa,
                "candidatos": [], "contactos": [], "descartados": [], "org_info": {}, "creditos": 0, **campos}
        for k in _JSON_CONTACTOS:
            fila[k] = json.dumps(fila[k], ensure_ascii=False)
        with self.engine.begin() as c:
            c.execute(insert(contactos).values(**fila))

    def actualizar_contactos(self, id_: str, **campos) -> None:
        for k in _JSON_CONTACTOS:
            if k in campos and not isinstance(campos[k], str):
                campos[k] = json.dumps(campos[k], ensure_ascii=False)
        campos["actualizado"] = _now()
        with self.engine.begin() as c:
            c.execute(update(contactos).where(contactos.c.id == id_).values(**campos))

    @staticmethod
    def _decodificar_contactos(f) -> dict:
        d = dict(f._mapping)
        for k in _JSON_CONTACTOS:
            d[k] = json.loads(d[k]) if d.get(k) else ({} if k in ("empresa", "org_info") else [])
        d["seleccion"] = json.loads(d["seleccion"]) if d.get("seleccion") else None
        return d

    def contactos_de(self, id_: str) -> dict | None:
        with self.engine.connect() as c:
            f = c.execute(select(contactos).where(contactos.c.id == id_)).first()
        return self._decodificar_contactos(f) if f else None

    def contactos_por_ruc(self, ruc: str, razon_social: str = "", archivadas: bool = False) -> dict | None:
        """La búsqueda más reciente de esa empresa (por RUC; si no hay RUC, por razón social), entre las que
        están en Contactos o, con `archivadas`, entre las de grupos ya terminados."""
        cond = contactos.c.ruc == ruc if ruc else func.lower(contactos.c.razon_social) == razon_social.lower()
        cond_lote = contactos.c.lote.isnot(None) if archivadas else contactos.c.lote.is_(None)
        with self.engine.connect() as c:
            f = c.execute(select(contactos).where(cond, cond_lote).order_by(contactos.c.creado.desc())).first()
        return self._decodificar_contactos(f) if f else None

    def contactos_lista(self, limite: int = 300, lote: str | None = None) -> list[dict]:
        """Las empresas de Contactos (`lote=None`), las de un grupo terminado o todas (`lote="*"`)."""
        q = select(contactos)
        if lote is None:
            q = q.where(contactos.c.lote.is_(None))
        elif lote != "*":
            q = q.where(contactos.c.lote == lote)
        with self.engine.connect() as c:
            filas = c.execute(q.order_by(contactos.c.actualizado.desc()).limit(limite)).all()
        return [self._decodificar_contactos(f) for f in filas]

    def borrar_contactos(self, id_: str) -> None:
        with self.engine.begin() as c:
            c.execute(delete(contactos).where(contactos.c.id == id_))

    def apollo_registrar(self, *, usuario: str, empresa: str, tipo: str, cantidad: int) -> None:
        with self.engine.begin() as c:
            c.execute(insert(apollo_uso).values(ts=_now(), usuario=usuario, empresa=empresa, tipo=tipo,
                                                cantidad=int(cantidad)))

    def apollo_uso(self, desde: datetime, usuario: str | None = None) -> dict[str, int]:
        """Suma por tipo (revelado, busqueda, busqueda_empresa) desde una fecha."""
        q = (select(apollo_uso.c.tipo, func.coalesce(func.sum(apollo_uso.c.cantidad), 0))
             .where(apollo_uso.c.ts >= desde.isoformat(timespec="seconds")).group_by(apollo_uso.c.tipo))
        if usuario:
            q = q.where(apollo_uso.c.usuario == usuario)
        with self.engine.connect() as c:
            return {t: int(n) for t, n in c.execute(q)}

    def apollo_creditos_por_usuario(self, desde: datetime) -> dict[str, int]:
        q = (select(apollo_uso.c.usuario, func.coalesce(func.sum(apollo_uso.c.cantidad), 0))
             .where(apollo_uso.c.ts >= desde.isoformat(timespec="seconds"), apollo_uso.c.tipo == "revelado")
             .group_by(apollo_uso.c.usuario))
        with self.engine.connect() as c:
            return {u: int(n) for u, n in c.execute(q)}

    # ---- grupos de contactos terminados (historial) ----------------------------
    def archivar_contactos(self, lote_id: str, *, nombre: str, usuario: str, pais: str) -> int:
        """Pasa todas las empresas de Contactos a un grupo nuevo del historial."""
        with self.engine.begin() as c:
            c.execute(insert(lotes_ct).values(id=lote_id, nombre=nombre, usuario=usuario, creado=_now(), pais=pais))
            return c.execute(update(contactos).where(contactos.c.lote.is_(None)).values(lote=lote_id)).rowcount

    def lotes_contactos(self) -> list[dict]:
        """Los grupos terminados, del más reciente al más viejo, con sus totales."""
        with self.engine.connect() as c:
            lotes = [dict(f._mapping) for f in c.execute(select(lotes_ct).order_by(lotes_ct.c.creado.desc()))]
            filas = c.execute(select(contactos.c.lote, contactos.c.estado, contactos.c.creditos, contactos.c.contactos)
                              .where(contactos.c.lote.isnot(None))).all()
        agg: dict[str, dict] = {}
        for lote, estado, creditos, cont in filas:
            a = agg.setdefault(lote, {"n_empresas": 0, "n_confirmadas": 0, "n_contactos": 0, "creditos": 0})
            a["n_empresas"] += 1
            a["n_confirmadas"] += int(estado == "confirmada")
            a["n_contactos"] += len(json.loads(cont or "[]"))
            a["creditos"] += int(creditos or 0)
        return [{**l, **agg[l["id"]]} for l in lotes if l["id"] in agg]

    def lote_contactos(self, lote_id: str) -> dict | None:
        return next((l for l in self.lotes_contactos() if l["id"] == lote_id), None)

    def limpiar_lotes(self) -> None:
        """Borra los grupos que quedaron sin empresas (se devolvieron o se quitaron todas)."""
        with self.engine.begin() as c:
            usados = select(contactos.c.lote).where(contactos.c.lote.isnot(None))
            c.execute(delete(lotes_ct).where(lotes_ct.c.id.notin_(usados)))
