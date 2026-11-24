"""Contactos desde Apollo: buscar (gratis), revisar cargos y revelar correos (gasta créditos).

Flujo, empresa por empresa:
1. Buscar: personas de la empresa con correo verificado. Apollo no cobra esta búsqueda y no trae
   correos ni apellidos; solo el nombre y el cargo, que es lo que hace falta para revisar.
2. Revisar: la app ordena los cargos (primero los altos comerciales) y deja marcados hasta 15.
   El equipo corrige la selección mirando el cargo.
3. Confirmar: solo entonces se revelan los correos de los marcados (1 crédito por persona) y se
   clasifican AREA y ROLE para el Excel. Lo ya revelado queda guardado y no se vuelve a pagar.
   Al buscar, también se miran los contactos ya guardados en la cuenta de Apollo (los revelados antes
   de usar la API): esos salen como «Ya pagado» y no se cobran.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlparse

import requests

BASE = "https://api.apollo.io/api/v1"
MAX_POR_EMPRESA = 15
POR_PAGINA = 100
MAX_PAGINAS = 3
NE = "No encontrado"

# Columnas de la hoja «Contactos», en orden.
COLUMNAS = [("fecha", "Fecha Validación"), ("plataforma", "PLATAFORMA"), ("razon_social", "RAZON SOCIAL EMPRESA"),
            ("salesforce", "Si O ACTUALIZADOS EN SALESFORCE"), ("ruc", "RUC"), ("area", "AREA"), ("role", "ROLE"),
            ("first_name", "First Name"), ("last_name", "Last Name"), ("nombre", "NOMBRE CONTACTO"),
            ("cargo", "CARGO"), ("correo", "CORREO"), ("celular", "TELEFONO CELULAR"), ("ciudad", "CIUDAD"),
            ("departamento", "DEPARTAMENTO"), ("pais", "PAIS"), ("linkedin", "URL LINKEDIN CONTACTO"),
            ("estatus", "ESTATUS")]

AREAS = ["Technical / Production", "Maintenance", "Quality", "Studies / Development", "Project Management",
         "Engineering Department / Architecture", "Others", "C - Level Executive",
         "Commercial / Marketing / Communication", "Purchasing", "External Partner/Auditor/Consultant/Agency",
         "QHSE", "Import / Export", "Merchandiser", "Environment", "Business administration / Finance", "Security",
         "Executive management", "Facility Management", "Health & Safety", "CSR (Corporate Social Responsibility)",
         "Legal"]
ROLES = ["Decision Maker", "Some Influence", "No Influence"]


def norm(s) -> str:
    return unicodedata.normalize("NFKD", str(s or "").lower()).encode("ascii", "ignore").decode()


# ---------------------------------------------------------------- 1. búsqueda: qué cargos sirven
# Nada de RRHH, aseo, vigilancia ni cargos de apoyo: no son quienes aceptan una oferta.
EXCLUIR = re.compile(
    r"recursos humanos|talento humano|gestion humana|capital humano|\brrhh\b|\brr\.? ?hh\b|\bhr\b|human resources|"
    r"\bpeople\b|nomina|bienestar|seleccion|reclutamiento|recruit|aseo|limpieza|conserje|guard|vigilan|"
    r"chofer|conductor|mensajer|recepcion|practicante|pasante|\bintern\b|cocin|enfermer|medico|secretari|jardiner")
NIVEL_ALTO = re.compile(r"\b(?:ceo|cfo|coo|cto|cio|cco|vp)\b|\bchief|\bpresiden|vicepresiden|vice president|"
                        r"director|gerente|\bjef[ea]\b|jefatura|\bhead\b|manager|superintend|country|\bsocio\b|"
                        r"partner|owner|fundador|founder")
NIVEL_MEDIO = re.compile(r"supervisor|coordinador|coordinator|\blider\b|\blead\b|ingenier|engineer|\bing\b|"
                         r"especialista|specialist|responsable|encargad")
NIVEL_BAJO = re.compile(r"analista|analyst|asistente|assistant|auxiliar|tecnico|technician|operari|operador|"
                        r"operator|asesor|advisor|ejecutiv[oa] de|vendedor|representante|trainee")
C_LEVEL = re.compile(r"\b(?:ceo|cfo|coo|cto|cio|cco)\b|\bchief\b|\bpresiden|vicepresiden|vice president|"
                     r"general manager|country manager|managing director|gerente general|director general|"
                     r"director ejecutivo")
COMERCIAL = re.compile(r"comercial|\bventa|\bsales|negocio|business develop|key account|cuentas clave|"
                       r"\bexport|comercio exterior|\bcliente|\btrade|mercadeo|marketing")
# Áreas que rara vez compran servicios: no se excluyen, solo quedan al final de la lista.
# Contabilidad y finanzas no compran los servicios: no se recomiendan (decisión del equipo comercial).
FINANZAS = re.compile(r"financ|\bcfo\b|contab|contador|accounting|accountant|tesor|treasur|cartera|cobranza|"
                      r"facturacion|billing|credito y cobr|costos|presupuest|controller|contralor|auditor(?:ia)? interna|"
                      r"impuesto|tributar|\btax\b|nomina|payroll")
POCO_UTIL = re.compile(r"legal|juridic|abogad|sistemas|\bti\b|\bit\b|tecnologia|"
                       r"software|desarrollador|developer|comunicac|marketing digital|redes sociales|community|"
                       r"diseno grafico|auditor")


def prioridad(cargo: str) -> tuple[int | None, str]:
    """Puntaje del cargo (más alto = se ofrece primero) o None con el motivo de por qué no se recomienda."""
    t = norm(cargo)
    if not t.strip():
        return None, "Sin cargo"
    if EXCLUIR.search(t):
        return None, "RRHH, servicios o vigilancia"
    if FINANZAS.search(t):
        return None, "Contabilidad o finanzas"
    alto, medio, bajo = NIVEL_ALTO.search(t), NIVEL_MEDIO.search(t), NIVEL_BAJO.search(t)
    if not (alto or medio):
        return None, "Cargo operativo o de apoyo" if bajo else "Cargo sin nivel reconocible"
    inicio = min(m.start() for m in (alto, medio) if m)
    if bajo and bajo.start() < inicio:
        return None, "Cargo operativo o de apoyo"      # «Asistente de Gerencia», «Técnico Supervisor»
    if C_LEVEL.search(t):
        return 100, ""
    comercial, poco = bool(COMERCIAL.search(t)) and not POCO_UTIL.search(t), bool(POCO_UTIL.search(t))
    if alto:
        return (95 if comercial else 50 if poco else 85), ""
    return (60 if comercial else 20 if poco else 55), ""


def preparar_candidatos(personas: list[dict], ya_revelados=()) -> list[dict]:
    """Ordena las personas: primero las recomendadas (por prioridad); marca como sugeridas las 15 mejores.

    Las que ya tienen el correo revelado en la cuenta (`ya_revelados`, ids) y cumplen el filtro de cargo van
    primero, antes que las nuevas: no gastan créditos. Las que no cumplen el cargo siguen sin recomendarse."""
    ya = {str(i) for i in ya_revelados}
    vistos, out = set(), []
    for p in personas:
        if not p.get("id") or p["id"] in vistos:
            continue
        vistos.add(p["id"])
        pr, motivo = prioridad(p.get("cargo", ""))
        out.append({**p, "prioridad": pr if pr is not None else -1, "recomendado": pr is not None, "motivo": motivo,
                    "ya_revelado": str(p["id"]) in ya})
    # estable: dentro del mismo nivel, el orden de Apollo
    out.sort(key=lambda c: (0 if c["ya_revelado"] and c["recomendado"] else 1, -c["prioridad"]))
    for i, c in enumerate(out):
        c["sugerido"] = c["recomendado"] and i < MAX_POR_EMPRESA
    return out


# ---------------------------------------------------------------- 2. después de confirmar: AREA y ROLE
_AREAS_RX = [(a, re.compile(p)) for a, p in [
    ("C - Level Executive", C_LEVEL.pattern),
    ("Import / Export", r"comercio exterior|\bimport|\bexport|aduan"),
    ("Commercial / Marketing / Communication", r"comercial|\bventa|\bsales|marketing|mercadeo|comunicac|"
                                               r"communication|negocio|business develop|key account|cuentas clave|"
                                               r"\bcliente|customer|\btrade"),
    ("Merchandiser", r"merchandis|mercaderis"),
    ("Purchasing", r"\bcompra|adquisicion|procurement|purchas|abastecimiento|sourcing|logistic|supply chain|"
                   r"cadena de suministro|\bbodega|almacen"),
    ("Maintenance", r"mantenimiento|maintenance|confiabilidad|reliability"),
    ("QHSE", r"\b(?:qhse|hseq|hse|sso|sst|sig|ssoma)\b|seguridad,? salud y ambiente|sistemas? integrados? de gestion"),
    ("Quality", r"calidad|quality|aseguramiento|fiscalizac|laboratorio|inocuidad|haccp|food safety"),
    ("Health & Safety", r"seguridad y salud|salud ocupacional|seguridad industrial|seguridad ocupacional|\bsafety|"
                        r"prevencion de riesgos"),
    ("Environment", r"ambient|environment"),
    ("CSR (Corporate Social Responsibility)", r"sostenib|sustentab|responsabilidad social|\brse\b|sustainab|"
                                              r"relaciones comunitarias"),
    ("Project Management", r"proyecto|project|\bpmo\b"),
    ("Studies / Development", r"investigacion|\bi\+d|r&d|innovac|desarrollo de producto|research|estudios"),
    ("Technical / Production", r"produccion|production|operacion|operation|\bplanta|\bplant\b|manufactur|proceso|"
                               r"tecnic|technical|empaque|acuicultura|camaronera|granja|cultivo|flota|portuari|"
                               r"terminal|generacion"),
    ("Engineering Department / Architecture", r"ingenier|engineer|arquitect|diseno|\bing\b"),
    ("Facility Management", r"servicios generales|instalaciones|facilit|infraestructura"),
    ("Business administration / Finance", r"financ|contab|contador|tesor|administra|controller|contralor|"
                                          r"accounting|auditor(?:ia)? interna|costos|presupuesto"),
    ("Legal", r"legal|juridic|abogad|lawyer|counsel"),
    ("Security", r"seguridad fisica|\bsecurity|proteccion|vigilancia"),
    ("External Partner/Auditor/Consultant/Agency", r"consultor|consultant|asesor externo|auditor externo|freelance"),
    ("Executive management", r"gerente|director|manager|\bjef[ea]|\bhead\b|superintend"),
]]
# Tabla de jerarquías del equipo comercial.
_ROLE_DM = re.compile(r"\b(?:ceo|cfo|coo|cto|cio|cco|vp)\b|\bchief|global|latam|\bpresiden|vicepresiden|"
                      r"vice president|director|gerente|\bjef[ea]\b|jefatura|\bhead\b|manager|superintend|owner|"
                      r"fundador|founder|\bsocio\b|partner")
_ROLE_SOME = re.compile(r"coordinador|coordinator|supervisor|\blider\b|\blead\b|profesional|ingenier|engineer|"
                        r"especialista|specialist|\bing\b|encargad|responsable|administrador|planificador|planner")
_ROLE_NO = re.compile(r"analista|analyst|asistente|assistant|auxiliar|tecnico|technician|operari|operador|"
                      r"operator|asesor|advisor|ejecutiv[oa] de|vendedor|representante|trainee")


def clasificar_area(cargo: str) -> str:
    t = norm(cargo)
    return next((a for a, rx in _AREAS_RX if rx.search(t)), "Others")


def clasificar_role(cargo: str) -> str:
    t = norm(cargo)
    pos = {n: m.start() for n, rx in (("Decision Maker", _ROLE_DM), ("Some Influence", _ROLE_SOME),
                                      ("No Influence", _ROLE_NO)) if (m := rx.search(t))}
    if not pos:
        return "Some Influence"
    primero = min(pos, key=pos.get)
    if primero == "Some Influence" and "Decision Maker" in pos:
        return "Decision Maker"                           # «Ingeniero Jefe de Planta»
    return primero                                        # «Asistente de Gerente» → No Influence


# ---------------------------------------------------------------- empresas pegadas desde el Excel
_ID = re.compile(r"^\d{8,13}(?:-\d)?$")
_PAISES = {"ecuador": "Ecuador", "peru": "Perú", "colombia": "Colombia", "chile": "Chile"}
# Países que se pueden elegir en Contactos, con el nombre que usa Apollo para filtrar por ubicación.
PAISES = {"Ecuador": "Ecuador", "Perú": "Peru", "Colombia": "Colombia", "Chile": "Chile", "Venezuela": "Venezuela",
          "Panamá": "Panama", "Bolivia": "Bolivia", "México": "Mexico", "Argentina": "Argentina", "Brasil": "Brazil"}


def pais_apollo(pais: str) -> str:
    """«Perú» → «Peru» (como lo entiende Apollo). Vacío = sin filtro de país."""
    p = (pais or "").strip()
    return PAISES.get(p) or next((v for k, v in PAISES.items() if norm(k) == norm(p)), p)


def mismo_pais(a: str, b: str) -> bool:
    return norm(pais_apollo(a)) == norm(pais_apollo(b))
# Dominios compartidos por muchas organizaciones: con ellos Apollo traería gente de otras entidades,
# así que esas empresas se buscan por nombre.
_GENERICOS = ("gob.ec", "gob.pe", "gov.co", "gob.cl", "gov", "facebook.com", "instagram.com", "twitter.com", "x.com",
              "google.com", "wikipedia.org", "wixsite.com", "blogspot.com", "wordpress.com", "linktr.ee",
              "apollo.io")
_NO_NOMBRE = {"ruc", "nit", "rut", "activo", "bussines number", "business number", "vat / tax number"}


# Enlaces de Apollo: la ficha de una empresa (…/#/organizations/<id>) o de una persona (…/#/people/<id>).
_APOLLO_URL = re.compile(r"apollo\.io/\S*?(organizations|companies|accounts|people|contacts)/([0-9a-f]{20,32})", re.I)


def enlace_apollo(texto: str) -> tuple[str, str]:
    """(«organizations» | «accounts» | «people» | …, id) si el texto trae un enlace de Apollo; si no, ("", "")."""
    m = _APOLLO_URL.search(texto or "")
    if not m:
        return "", ""
    tipo = m.group(1).lower()
    return ("organizations" if tipo == "companies" else tipo), m.group(2).lower()


def url_org_apollo(org_id: str) -> str:
    return f"https://app.apollo.io/#/organizations/{org_id}" if org_id else ""


def url_persona_apollo(persona_id: str) -> str:
    return f"https://app.apollo.io/#/people/{persona_id}" if persona_id else ""


def dominio_de(valor: str) -> str:
    """El dominio de un sitio web («https://www.adelca.com/x» → «adelca.com»); vacío si no es un sitio."""
    v = (valor or "").strip()
    if not v:
        return ""
    if not re.match(r"^https?://", v, re.I):
        if not re.match(r"^[\w-]+(\.[\w-]+)*\.[a-z]{2,}(/\S*)?$", v, re.I):      # no «C2410.22» (CIIU)
            return ""
        v = "http://" + v
    host = (urlparse(v).hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    if "." not in host or not host.rsplit(".", 1)[-1].isalpha() or "linkedin." in host or any(host == g or host.endswith("." + g) for g in _GENERICOS):
        return ""
    return host


def _linkedin(celdas: list[str]) -> str:
    for c in celdas:
        if "linkedin.com" in c.lower() and re.match(r"^https?://", c.strip(), re.I):
            return c.strip()
    return "Sí" if any("linkedin" in c.lower() for c in celdas) else ""


def _nombres_alternos(celdas: list[str], comercial: str, razon: str) -> list[str]:
    """Otros nombres con que Apollo puede tener la empresa: el de su página de LinkedIn
    («Bilbo S.A. | LinkedIn» → «Bilbo S.A.»), el título de su web («Mafrico | Soluciones…» → «Mafrico»)
    y el nombre comercial del plan («Acería del Ecuador C.A. Adelca»)."""
    out = []
    for c in celdas:
        m = re.match(r"^(.{2,80}?)\s*[|–-]\s*linkedin\b", c.strip(), re.I)
        if m:
            out.append(m.group(1))
    for c in celdas:
        if "|" in c and "linkedin" not in c.lower() and not dominio_de(c):
            antes = c.split("|")[0].strip()
            if 2 < len(antes) <= 60:
                out.append(antes)
    if comercial and 2 < len(comercial) <= 120:
        out.append(comercial)
    vistos, limpio = {norm(razon)}, []
    for n in out:
        n = " ".join(n.split())
        if norm(n) not in vistos:
            vistos.add(norm(n))
            limpio.append(n)
    return limpio[:4]


def leer_empresas(texto: str, maximo: int = 100) -> tuple[list[dict], list[str]]:
    """Empresas pegadas desde el Excel del perfilamiento.

    Con encabezados, toma las columnas por nombre (razón social, RUC/NIT, país, web, LinkedIn). Sin
    encabezados, reconoce el número de identificación, el país, el sitio web y el LinkedIn de cada fila.
    Entran todas; las que no tienen LinkedIn se buscan en Apollo solo por nombre (su nombre vuelve en
    `sin_linkedin`, para avisar).
    """
    lineas = [ln for ln in (texto or "").replace("\r", "").split("\n") if ln.strip()]
    if not lineas:
        return [], []
    filas = [[c.strip() for c in ln.split("\t")] for ln in lineas]
    cab = [norm(c) for c in filas[0]]
    idx = {}
    vocab = ("razon social", "ruc", "nit", "linkedin", "web", "sitio", "pais", "nombre", "identificacion")
    es_cabecera = (sum(1 for c in cab if len(c) < 45 and any(k in c for k in vocab)) >= 2
                   and not any(_ID.match(c.replace(" ", "")) or c.startswith("http") for c in cab))
    if es_cabecera:
        def col(*claves):
            return next((i for i, c in enumerate(cab) if any(k in c for k in claves)), None)
        idx = {"razon": col("razon social", "nombre"), "ruc": col("ruc", "numero de identificacion", "nit"),
               "pais": col("pais"), "web": col("web", "sitio", "pagina"), "linkedin": col("linkedin"),
               "comercial": col("plan comercial", "nombre comercial", "nombre de empresa", "nombre empresa")}
        filas = filas[1:]
    empresas, omitidas, vistos = [], [], set()
    for f in filas:
        def celda(clave):
            i = idx.get(clave)
            return f[i] if i is not None and i < len(f) else ""
        if idx:
            razon, ruc, pais = celda("razon"), celda("ruc"), celda("pais")
            web = dominio_de(celda("web")) or next((d for c in f if (d := dominio_de(c))), "")
            linkedin = _linkedin([celda("linkedin")]) if idx.get("linkedin") is not None else _linkedin(f)
            comercial = celda("comercial") if idx.get("comercial") not in (None, idx.get("razon")) else ""
        else:
            ids = [i for i, c in enumerate(f) if _ID.match(c.replace(" ", ""))]
            # el primer RUC de 13 dígitos (Ecuador); si no hay, el primer número de identificación
            i_id = next((i for i in ids if len(f[i].replace(" ", "")) == 13), ids[0] if ids else None)
            ruc = f[i_id].replace(" ", "") if i_id is not None else ""
            textos = [c for c in f if c and not _ID.match(c.replace(" ", "")) and not re.match(r"^[\d.,/-]+$", c)
                      and norm(c) not in _NO_NOMBRE and norm(c) not in _PAISES and "linkedin" not in c.lower()
                      and not dominio_de(c) and not re.match(r"^https?://", c, re.I)]
            siguiente = f[i_id + 1] if i_id is not None and i_id + 1 < len(f) else ""
            razon = siguiente if siguiente in textos else (textos[0] if textos else "")
            pais = next((_PAISES[norm(c)] for c in f if norm(c) in _PAISES), "")
            web = next((d for c in f if (d := dominio_de(c))), "")
            linkedin = _linkedin(f)
            comercial = textos[0] if textos and textos[0] != razon else ""
        razon = " ".join(razon.split())[:200]
        if not razon:
            continue
        clave = ruc or norm(razon)
        if clave in vistos:
            continue
        vistos.add(clave)
        if not linkedin:
            omitidas.append(razon)
        empresas.append({"razon_social": razon, "ruc": ruc[:40], "pais": pais[:80], "web": web,
                         "linkedin": linkedin[:300],
                         "nombre_busqueda": next((c.strip() for c in f if enlace_apollo(c)[0] == "organizations"), ""),
                         "nombres": _nombres_alternos(f, comercial, razon)})
        if len(empresas) >= maximo:
            break
    return empresas, omitidas


# ---------------------------------------------------------------- encontrar la empresa en Apollo (sin sitio web)
_SUFIJO = re.compile(r"(?<![\w])(?:s\.?\s?a\.?\s?s\.?|s\.?\s?a\.?|c\.?\s?a\.?|s\.?\s?r\.?\s?l\.?|cia\.?|compa[nñ]ia|"
                     r"ltda\.?|limitada|sociedad an[oó]nima|en liquidaci[oó]n|s\.?\s?a\.?\s?c\.?|e\.?\s?p\.?)(?![\w])", re.I)
_GENERICAS = {"empresa", "empresas", "compania", "corporacion", "industrial", "industria", "industrias", "grupo",
              "comercial", "comercializadora", "procesadora", "exportadora", "importadora", "sociedad", "ecuador",
              "ecuatoriana", "del", "de", "la", "los", "las", "y", "the", "peru", "colombia", "chile", "sa"}


def sin_sufijos(nombre: str) -> str:
    """«ACERIA DEL ECUADOR C.A. ADELCA» → «ACERIA DEL ECUADOR ADELCA»."""
    limpio = _SUFIJO.sub(" ", nombre or "")
    limpio = re.sub(r"\([^)]*\)", " ", limpio)
    return " ".join(limpio.replace(",", " ").split()).strip(" .-")


def _tokens(nombre: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", norm(sin_sufijos(nombre))) if t not in _GENERICAS and len(t) > 2}


def slug_linkedin(url: str) -> str:
    m = re.search(r"linkedin\.com/company/([^/?#]+)", url or "", re.I)
    return m.group(1).lower() if m else ""


def variantes_nombre(empresa: dict) -> list[str]:
    """Nombres a probar en Apollo, del más probable al menos (máximo 4 búsquedas)."""
    out: list[str] = []

    def agregar(n):
        n = " ".join(str(n or "").split()).strip(" .,-|")
        if len(n) >= 3 and norm(n) not in {norm(x) for x in out}:
            out.append(n)
    if not enlace_apollo(empresa.get("nombre_busqueda", ""))[0]:
        agregar(empresa.get("nombre_busqueda"))
    for n in empresa.get("nombres") or []:          # LinkedIn, título de la web, nombre comercial
        agregar(sin_sufijos(n))
    slug = slug_linkedin(empresa.get("linkedin", ""))
    if slug:
        agregar(" ".join(re.sub(r"(?:-?s-?a|-?ecuador|-?ec|-?peru|-?colombia|-?chile|-?cia-?ltda)$", "", slug).split("-")))
    razon = sin_sufijos(empresa.get("razon_social", ""))
    palabras = razon.split()
    if len(palabras) > 1 and len(palabras[-1]) >= 4 and norm(palabras[-1]) not in _GENERICAS:
        agregar(palabras[-1])                       # «… ADELCA», «… HOLTRANSLOG», «… POFASA»
    agregar(razon)
    return out[:4]


def puntaje_org(org: dict, empresa: dict, variante: str) -> int:
    """Qué tan seguro es que esta organización de Apollo sea la empresa."""
    slug = slug_linkedin(empresa.get("linkedin", ""))
    if slug and slug_linkedin(org.get("linkedin", "")) == slug:
        return 100
    web = dominio_de(empresa.get("web", ""))
    if web and org.get("dominio") and org["dominio"].lower() == web:
        return 100
    t_org = _tokens(org.get("nombre", ""))
    if not t_org:
        return 0
    mejor = 0
    for n in [variante, empresa.get("razon_social", ""), *(empresa.get("nombres") or [])]:
        t = _tokens(n)
        if not t:
            continue
        if t == t_org:
            mejor = max(mejor, 90)
        elif t_org <= t or t <= t_org:
            mejor = max(mejor, 70)
        elif t & t_org:
            mejor = max(mejor, 40)
    return mejor


def encontrar_organizacion(apollo, empresa: dict) -> tuple[dict | None, list[dict], int, list[str]]:
    """Prueba los nombres de la empresa en Apollo.

    Devuelve (la organización si hay una clara, opciones para elegir, búsquedas hechas, nombres probados).
    Para en cuanto encuentra una que coincide por LinkedIn o por nombre exacto.
    """
    opciones: dict[str, dict] = {}
    probados = []
    for variante in variantes_nombre(empresa):
        probados.append(variante)
        for org in apollo.buscar_organizaciones(variante, empresa.get("pais", "")):
            if empresa.get("pais") and org.get("pais") and not mismo_pais(org["pais"], empresa["pais"]):
                continue                    # se llama parecido, pero es de otro país
            p = puntaje_org(org, empresa, variante)
            if org["id"] and p > opciones.get(org["id"], {}).get("puntaje", -1):
                opciones[org["id"]] = {**org, "puntaje": p}
        lista = sorted(opciones.values(), key=lambda o: -o["puntaje"])
        if lista and lista[0]["puntaje"] >= 90 and (len(lista) == 1 or lista[1]["puntaje"] < lista[0]["puntaje"]):
            return lista[0], [], len(probados), probados
    # sin coincidencia segura (LinkedIn, dominio o nombre exacto) la persona elige: un nombre parecido
    # puede ser otra empresa
    lista = sorted(opciones.values(), key=lambda o: -o["puntaje"])
    return None, lista[:8], len(probados), probados


# ---------------------------------------------------------------- cliente
class ApolloError(Exception):
    def __init__(self, mensaje: str, codigo: int = 502, parcial: dict | None = None):
        super().__init__(mensaje)
        self.mensaje, self.codigo, self.parcial = mensaje, codigo, parcial or {}


def _movil(telefonos) -> str:
    for t in telefonos or []:
        if isinstance(t, dict) and "mobile" in str(t.get("type") or "").lower():
            return t.get("sanitized_number") or t.get("raw_number") or ""
    return ""


def empresa_de_persona(p: dict) -> str:
    """El nombre de la empresa tal como lo tiene Apollo para esa persona."""
    org = p.get("organization") if isinstance(p.get("organization"), dict) else {}
    if org.get("name"):
        return org["name"]
    if p.get("organization_name"):
        return p["organization_name"]
    for h in p.get("employment_history") or []:
        if isinstance(h, dict) and h.get("current") and h.get("organization_name"):
            return h["organization_name"]
    return ""


def _persona(m: dict) -> dict:
    nombre = m.get("name") or f"{m.get('first_name') or ''} {m.get('last_name') or ''}".strip()
    return {"first_name": m.get("first_name") or "", "last_name": m.get("last_name") or "", "nombre": nombre,
            "cargo": m.get("title") or "", "correo": m.get("email") or "", "estado_correo": m.get("email_status") or "",
            "linkedin": m.get("linkedin_url") or "", "ciudad": m.get("city") or "", "departamento": m.get("state") or "",
            "pais": m.get("country") or "", "celular": _movil(m.get("phone_numbers")),
            "empresa_apollo": empresa_de_persona(m)}


class Apollo:
    def __init__(self, api_key: str, timeout: float = 40, sesion=None):
        self.api_key = (api_key or "").strip()
        self.timeout = timeout
        self.sesion = sesion or requests.Session()

    def _post(self, ruta: str, cuerpo: dict) -> dict:
        if not self.api_key:
            raise ApolloError("Falta la clave de Apollo (APOLLO_API_KEY) en el servidor.", 503)
        try:
            r = self.sesion.post(BASE + ruta, json=cuerpo, timeout=self.timeout, headers={
                "Content-Type": "application/json", "Cache-Control": "no-cache", "X-Api-Key": self.api_key})
        except requests.RequestException as exc:
            raise ApolloError("No pude conectar con Apollo. Intenta de nuevo en un momento.") from exc
        texto = (r.text or "")[:300]
        if r.status_code in (401, 403):
            raise ApolloError("Apollo rechazó la clave. Para buscar personas por API hace falta una «master key» "
                              "(en Apollo: Settings › Integrations › API).")
        if r.status_code == 429:
            raise ApolloError("Apollo está limitando las consultas por minuto. Espera un momento y repite.", 429)
        if r.status_code == 402 or "insufficient credit" in texto.lower():
            raise ApolloError("A la cuenta de Apollo no le quedan créditos para revelar correos.", 402)
        if r.status_code >= 400:
            raise ApolloError(f"Apollo respondió {r.status_code}: {texto}")
        try:
            return r.json()
        except ValueError as exc:
            raise ApolloError("Apollo devolvió una respuesta que no entiendo.") from exc

    def buscar_organizaciones(self, nombre: str, pais: str = "") -> list[dict]:
        """Empresas de Apollo con ese nombre (cuando no hay sitio web). Según el plan, puede gastar un crédito."""
        cuerpo = {"q_organization_name": nombre, "per_page": 10, "page": 1}
        if pais:
            cuerpo["organization_locations"] = [pais_apollo(pais)]
        r = self._post("/mixed_companies/search", cuerpo)
        out = []
        for o in (r.get("organizations") or []) + (r.get("accounts") or []):
            ubic = ", ".join(x for x in (o.get("city"), o.get("state"), o.get("country")) if x)
            out.append({"id": str(o.get("organization_id") or o.get("id") or ""), "nombre": o.get("name") or "",
                        "dominio": o.get("primary_domain") or dominio_de(o.get("website_url") or ""),
                        "linkedin": o.get("linkedin_url") or "", "ubicacion": ubic, "pais": o.get("country") or "",
                        "empleados": o.get("estimated_num_employees") or ""})
        return out

    def buscar_personas(self, *, dominio: str = "", org_id: str = "", pais: str = "") -> tuple[list[dict], int]:
        """Personas con correo verificado de la empresa; con `pais`, solo las que viven en ese país.
        No gasta créditos."""
        cuerpo = {"contact_email_status": ["verified"], "per_page": POR_PAGINA}
        if pais:
            cuerpo["person_locations"] = [pais_apollo(pais)]
        if dominio:
            cuerpo["q_organization_domains_list"] = [dominio]
        else:
            cuerpo["organization_ids"] = [org_id]
        out, total = [], 0
        for pagina in range(1, MAX_PAGINAS + 1):
            cuerpo["page"] = pagina
            r = self._post("/mixed_people/api_search", cuerpo)
            lote = r.get("people") or []
            total = int(r.get("total_entries") or (r.get("pagination") or {}).get("total_entries") or 0)
            for p in lote:
                if p.get("id"):
                    org = p.get("organization") if isinstance(p.get("organization"), dict) else {}
                    out.append({"id": str(p["id"]), "first_name": p.get("first_name") or "",
                                "cargo": " ".join(str(p.get("title") or "").split()),
                                "empresa_apollo": empresa_de_persona(p),
                                "org_id": str(p.get("organization_id") or org.get("id") or "")})
            if len(lote) < POR_PAGINA or (total and len(out) >= total):
                break
        return out, max(total, len(out))

    def revelar(self, ids: list[str]) -> dict[str, dict | None]:
        """Correo y datos completos de cada persona (1 crédito por persona que Apollo encuentra).

        Si falla a mitad de camino, la excepción trae en `parcial` lo que sí alcanzó a revelar (ya pagado).
        """
        res: dict[str, dict | None] = {}
        for n in range(0, len(ids), 10):
            lote = ids[n:n + 10]
            try:
                r = self._post("/people/bulk_match", {"details": [{"id": i} for i in lote],
                                                      "reveal_personal_emails": False, "reveal_phone_number": False})
            except ApolloError as exc:
                exc.parcial = res
                raise
            matches = r.get("matches") or []
            por_id = {str(m.get("id")): m for m in matches if isinstance(m, dict)}
            for pos, i in enumerate(lote):
                m = por_id.get(i)
                if m is None and pos < len(matches) and isinstance(matches[pos], dict) and not matches[pos].get("id"):
                    m = matches[pos]
                res[i] = _persona(m) if m else None
        return res

    def contactos_guardados(self, palabras: list[str], max_paginas: int = 5) -> list[dict]:
        """Contactos que ya están guardados en la cuenta de Apollo del equipo (los revelados antes de la API
        también). No gasta créditos. `palabras` son el dominio y/o el nombre de la empresa."""
        vistos: dict[str, dict] = {}
        for palabra in dict.fromkeys(" ".join(str(x or "").split()) for x in palabras):
            if not palabra:
                continue
            for pagina in range(1, max_paginas + 1):
                r = self._post("/contacts/search", {"q_keywords": palabra, "per_page": POR_PAGINA, "page": pagina})
                lote = [c for c in (r.get("contacts") or []) if isinstance(c, dict)]
                for c in lote:
                    vistos.setdefault(str(c.get("id") or c.get("person_id") or len(vistos)), c)
                paginas = int((r.get("pagination") or {}).get("total_pages") or 0)
                if len(lote) < POR_PAGINA or (paginas and pagina >= paginas):
                    break
        return list(vistos.values())


def correo_real(correo: str) -> bool:
    """Apollo pone un correo falso («email_not_unlocked@...») cuando el correo no está revelado."""
    c = (correo or "").strip().lower()
    return "@" in c and "not_unlocked" not in c and not c.startswith("email_not")


def cruzar_guardados(candidatos: list[dict], contactos: list[dict]) -> dict[str, dict]:
    """Cuáles de las personas encontradas ya son contactos de la cuenta con el correo revelado.

    Devuelve {id de persona: datos como los de `revelar`}. Se cruza por el id de persona de Apollo; si el
    contacto no lo trae, por nombre de pila + cargo, solo dentro de la misma empresa y si es único."""
    ids = {str(c["id"]) for c in candidatos if c.get("id")}
    con_correo = [c for c in contactos if correo_real(c.get("email"))]
    out: dict[str, dict] = {}
    for c in con_correo:
        pid = str(c.get("person_id") or "")
        if pid in ids:
            out[pid] = _persona(c)
    sin_id = [c for c in con_correo if not c.get("person_id")]
    for p in candidatos:
        pid = str(p.get("id") or "")
        if not pid or pid in out or not p.get("org_id"):
            continue
        clave = (norm(p.get("first_name")), norm(p.get("cargo")))
        if not clave[0] or not clave[1]:
            continue
        # el id del contacto en Apollo no sirve aquí; solo se acepta un único contacto de la misma empresa
        iguales = [c for c in sin_id if str(c.get("organization_id") or "") == str(p["org_id"])
                   and (norm(c.get("first_name")), norm(c.get("title"))) == clave]
        if len(iguales) == 1:
            out[pid] = _persona(iguales[0])
    return out


def correo_verificado(persona: dict) -> bool:
    """El correo sirve para el archivo final: existe y Apollo lo da por verificado (como pide `confirmar`)."""
    return correo_real(persona.get("correo")) and persona.get("estado_correo") in ("verified", "")


def candidatos_guardados(contactos: list[dict], *, org_id: str = "", dominio: str = "", pais: str = "",
                         excluir=()) -> list[tuple[dict, dict]]:
    """Contactos de la cuenta, con correo verificado ya revelado, que son de esta empresa y que la búsqueda de
    personas no trajo. Devuelve [(candidato, datos como los de `revelar`)].

    Son de la empresa si coincide el id de empresa de Apollo. Solo cuando el contacto no trae su empresa (o no se
    conoce el id) se mira el dominio del correo. Con `pais`, solo los de ese país (si el contacto no dice país,
    se deja pasar)."""
    ya = {str(i) for i in excluir}
    dominio = dominio_de(dominio) if dominio else ""
    out = []
    for c in contactos:
        pid = str(c.get("person_id") or "")
        if not pid or pid in ya or not correo_real(c.get("email")):
            continue
        persona = _persona(c)
        if not correo_verificado(persona):
            continue
        dom_correo = persona["correo"].rsplit("@", 1)[-1].lower()
        oid = str(c.get("organization_id") or "")
        if org_id and oid:
            de_la_empresa = oid == str(org_id)          # empresa elegida: solo esa ficha de Apollo, no otra parecida
        else:                                           # el contacto no dice su empresa: se juzga por el correo
            de_la_empresa = bool(dominio and (dom_correo == dominio or dom_correo.endswith("." + dominio)))
        if not de_la_empresa:
            continue
        if pais and persona["pais"] and not mismo_pais(persona["pais"], pais):
            continue
        ya.add(pid)
        out.append(({"id": pid, "first_name": persona["first_name"], "cargo": " ".join(persona["cargo"].split()),
                     "empresa_apollo": persona["empresa_apollo"],
                     "org_id": str(c.get("organization_id") or org_id or "")}, persona))
    return out


def fila_contacto(p: dict, persona: dict, empresa: dict, fecha: str) -> dict:
    """Una fila de la hoja «Contactos». AREA y ROLE se clasifican aquí, con el cargo ya confirmado."""
    cargo = persona.get("cargo") or p.get("cargo") or ""
    first = persona.get("first_name") or p.get("first_name") or ""
    return {"id": p["id"], "fecha": fecha, "plataforma": "Apollo", "razon_social": empresa.get("razon_social", ""),
            "salesforce": "", "ruc": empresa.get("ruc", ""), "area": clasificar_area(cargo),
            "role": clasificar_role(cargo), "first_name": first or NE,
            "last_name": persona.get("last_name") or NE, "nombre": persona.get("nombre") or first or NE,
            "cargo": cargo or NE, "correo": persona.get("correo") or NE, "celular": persona.get("celular") or NE,
            "ciudad": persona.get("ciudad") or NE, "departamento": persona.get("departamento") or NE,
            "pais": persona.get("pais") or NE, "linkedin": persona.get("linkedin") or NE,
            "estatus": "Correo verificado",
            "empresa_apollo": persona.get("empresa_apollo") or p.get("empresa_apollo") or ""}   # solo en pantalla
