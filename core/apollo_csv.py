"""Archivo exportado de Apollo (.csv) → hoja «Contactos» con el formato final del equipo.

Cuando alguien descarga la lista directo desde Apollo, el archivo trae ~60 columnas (tecnologías,
financiación, secuencias…). Los contactos ya vienen elegidos: aquí solo se pasan TODOS, en el orden del
archivo, al formato final de la hoja (18 columnas), con AREA y ROLE clasificados. No gasta créditos.
Los filtros (correo verificado, cargos, máximo por empresa) existen pero vienen apagados.
"""
from __future__ import annotations

import csv
import io

from . import apollo as ap

MAX_BYTES = 8_000_000

# Encabezado normalizado del archivo de Apollo → campo. Se toma la primera columna que exista.
ALIAS = {
    "first_name": ["first name", "nombre", "first_name"],
    "last_name": ["last name", "apellido", "apellidos", "last_name"],
    "nombre": ["name", "full name", "nombre completo"],
    "cargo": ["title", "job title", "cargo", "titulo"],
    "empresa": ["company", "company name", "company name for emails", "organization name", "account name", "empresa"],
    "correo": ["email", "work email", "correo", "email address"],
    "estado_correo": ["email status", "estado del correo", "primary email status"],
    "celular": ["mobile phone", "telefono movil", "celular", "mobile"],
    "tel_directo": ["work direct phone", "direct phone", "telefono directo"],
    "tel_otro": ["other phone", "home phone"],
    "linkedin": ["person linkedin url", "linkedin url", "linkedin", "contact linkedin url"],
    "ciudad": ["city", "ciudad"],
    "departamento": ["state", "region", "departamento", "provincia"],
    "pais": ["country", "pais"],
    "id": ["apollo contact id", "contact id", "person id", "id"],
    "dominio": ["website", "company website", "domain"],
}
OBLIGATORIAS = ("cargo", "empresa", "correo")
# Estado del correo en Apollo → ESTATUS de la hoja (Verified = «Correo verificado»).
ESTADOS = {"extrapolated": "Correo extrapolado", "unavailable": "Correo no disponible", "guessed": "Correo adivinado",
           "unverified": "Correo sin verificar", "bounced": "Correo rebotado", "invalid": "Correo inválido",
           "catch-all": "Correo catch-all", "likely to engage": "Correo probable"}
NOMBRE_CAMPO = {"cargo": "Title", "empresa": "Company", "correo": "Email"}


def decodificar(datos: bytes | str) -> str:
    if isinstance(datos, str):
        return datos.lstrip("﻿")
    if len(datos) > MAX_BYTES:
        raise ValueError("El archivo pesa más de 8 MB. Divídelo o exporta menos columnas desde Apollo.")
    for cod in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return datos.decode(cod)
        except UnicodeDecodeError:
            continue
    return datos.decode("utf-8", errors="replace")


def _filas(texto: str) -> tuple[list[str], list[list[str]]]:
    muestra = texto[:20_000]
    try:
        dialecto = csv.Sniffer().sniff(muestra, delimiters=",;\t")
    except csv.Error:
        dialecto = csv.excel
    filas = [f for f in csv.reader(io.StringIO(texto), dialecto) if any(c.strip() for c in f)]
    if not filas:
        return [], []
    encabezados, datos = filas[0], filas[1:]
    if len(encabezados) == 1 and _delim(encabezados[0]):          # todo el archivo quedó en una columna
        encabezados = _partir(encabezados[0])
    if len(encabezados) > 1:
        # Excel a veces guarda cada fila entera dentro de UNA celda entre comillas: se vuelve a partir.
        datos = [_partir(f[0]) if len(f) == 1 and _delim(f[0]) else f for f in datos]
    return encabezados, datos


def _delim(celda: str) -> str:
    return max((",", ";", "\t"), key=celda.count) if any(d in celda for d in ",;\t") else ""


def _partir(celda: str) -> list[str]:
    return next(csv.reader(io.StringIO(celda), delimiter=_delim(celda)), [celda])


def mapa_columnas(encabezados: list[str]) -> dict[str, int]:
    norm = [ap.norm(h).strip() for h in encabezados]
    mapa = {}
    for campo, alias in ALIAS.items():
        for a in alias:
            if a in norm:
                mapa[campo] = norm.index(a)
                break
    return mapa


def verificado(estado: str) -> bool:
    return ap.norm(estado).strip() in ("verified", "verificado", "valid")


def leer(datos: bytes | str) -> dict:
    """Lee el archivo y devuelve las personas con los campos de la hoja + las empresas que aparecen."""
    encabezados, filas = _filas(decodificar(datos))
    if not encabezados:
        raise ValueError("El archivo está vacío.")
    mapa = mapa_columnas(encabezados)
    faltan = [NOMBRE_CAMPO[c] for c in OBLIGATORIAS if c not in mapa]
    if faltan:
        raise ValueError("No parece un archivo exportado de Apollo: faltan las columnas " + ", ".join(faltan) + ".")

    def celda(fila, campo):
        i = mapa.get(campo)
        return fila[i].strip() if i is not None and i < len(fila) else ""

    personas, empresas = [], {}
    for n, f in enumerate(filas):
        p = {c: celda(f, c) for c in ALIAS}
        if not (p["correo"] or p["cargo"] or p["nombre"] or p["first_name"]):
            continue
        if not p["nombre"]:
            p["nombre"] = f"{p['first_name']} {p['last_name']}".strip()
        if not p["first_name"] and p["nombre"]:
            p["first_name"], _, resto = p["nombre"].partition(" ")
            p["last_name"] = p["last_name"] or resto
        p["celular"] = p["celular"] or p["tel_directo"] or p["tel_otro"]
        p["id"] = p["id"] or f"csv-{n}"
        p["_n"] = n
        p["empresa"] = p["empresa"] or "(sin empresa)"
        personas.append(p)
        e = empresas.setdefault(ap.norm(p["empresa"]).strip(), {"apollo": p["empresa"], "personas": 0,
                                                                 "dominio": p["dominio"]})
        e["personas"] += 1
    return {"personas": personas, "empresas": list(empresas.values()), "columnas": len(encabezados),
            "filas": len(personas), "sin_estado_correo": "estado_correo" not in mapa}


def convertir(datos: bytes | str, empresas: dict[str, dict] | None = None, *, solo_verificados: bool = False,
              filtrar_cargos: bool = False, maximo: int = 0, quitar_repetidos: bool = False, fecha: str = "") -> dict:
    """Filas de la hoja «Contactos» y descartados con su motivo.

    `empresas`: {nombre de la empresa en Apollo: {"razon_social": ..., "ruc": ...}} que escribió el usuario.
    """
    leido = leer(datos)
    empresas = {ap.norm(k).strip(): v for k, v in (empresas or {}).items()}
    grupos: dict[str, list] = {}
    descartados, vistos = [], set()
    for p in leido["personas"]:
        dato = empresas.get(ap.norm(p["empresa"]).strip(), {})
        razon = (dato.get("razon_social") or "").strip() or p["empresa"]
        base = {"razon_social": razon, "first_name": p["first_name"] or p["nombre"], "cargo": p["cargo"],
                "correo": p["correo"]}
        clave = ap.norm(p["correo"]).strip() or p["id"]
        if quitar_repetidos and clave in vistos:
            descartados.append({**base, "motivo": "Repetido"})
            continue
        vistos.add(clave)
        if solo_verificados and not leido["sin_estado_correo"] and not verificado(p["estado_correo"]):
            descartados.append({**base, "motivo": f"Correo no verificado ({p['estado_correo'] or 'sin estado'})"})
            continue
        pr, motivo = ap.prioridad(p["cargo"])
        if filtrar_cargos and pr is None:
            descartados.append({**base, "motivo": motivo})
            continue
        grupos.setdefault(razon, []).append((pr if pr is not None else -1, p, dato, razon))

    filas = []
    ordenar = filtrar_cargos or bool(maximo)       # sin filtros se respeta el orden del archivo tal cual
    if not ordenar:
        grupos = {"": [x for lista in grupos.values() for x in lista]}
        grupos[""].sort(key=lambda x: x[1]["_n"])
    for razon, lista in grupos.items():
        if ordenar:
            lista.sort(key=lambda x: -x[0])                   # estable: dentro del mismo nivel, el orden del archivo
        for i, (_, p, dato, razon) in enumerate(lista):
            base = {"razon_social": razon, "first_name": p["first_name"], "cargo": p["cargo"], "correo": p["correo"]}
            if maximo and i >= maximo:
                descartados.append({**base, "motivo": f"Pasa de {maximo} por empresa"})
                continue
            persona = {k: p[k] for k in ("first_name", "last_name", "nombre", "cargo", "correo", "celular", "linkedin",
                                         "ciudad", "departamento", "pais")}
            fila = ap.fila_contacto({"id": p["id"]}, persona,
                                    {"razon_social": razon, "ruc": (dato.get("ruc") or "").strip()}, fecha)
            if not p["correo"]:
                fila["estatus"] = "Sin correo"
            elif p["estado_correo"] and not verificado(p["estado_correo"]):   # vacío o «Verified»: «Correo verificado»
                fila["estatus"] = ESTADOS.get(ap.norm(p["estado_correo"]).strip(), f"Correo {p['estado_correo'].lower()}")
            filas.append(fila)
    return {"filas": filas, "descartados": descartados, "empresas": len({f["razon_social"] for f in filas}),
            "leidas": leido["filas"]}
