"""Columnas EXACTAS de las hojas del Excel maestro.

El orden y los encabezados son los de las hojas reales del equipo, para que lo que se copie se pegue
sin reordenar nada. Cada columna tiene una clave interna única (`key`); el encabezado (`label`) es el de
la hoja. Si una hoja cambia, este es el único archivo que hay que tocar.
"""
from __future__ import annotations

from dataclasses import dataclass

NO_ENCONTRADO = "No encontrado"

# Los tres tipos de investigación. Se hace UNO por consulta: son estructuras distintas.
BLOQUES = ("perfil", "grupo", "infra")
HOJAS = {
    "perfil": "Perfilamiento Empresa",
    "grupo": "Grupo Empresarial",
    "infra": "Infraestructura",
}


@dataclass(frozen=True)
class Col:
    key: str
    label: str


# ---------------------------------------------------------------------------
# Hoja «Perfilamiento Empresa» — 18 columnas. Las de Salesforce (SF) quedan vacías.
# ---------------------------------------------------------------------------
PERFIL_COLS: list[Col] = [
    Col("fecha", "Fecha"),
    Col("nombre", "NOMBRE PLAN COMERCIAL"),                 # como viene en el plan comercial (lo que escribes)
    Col("pais", "País"),
    Col("tipo_id", "Tipo de Identificación"),
    Col("numero_id", "Numero de Identificación"),
    Col("razon_social", "NOMBRE RAZON SOCIAL (RUES)"),      # la razón social oficial del registro
    Col("anio_matricula", "Año de Matricula"),
    Col("tipo_campo_sf", "Tipo Campo SF"),                  # Salesforce: no se llena
    Col("id_sf", "ID Empresa SF"),                          # Salesforce: no se llena
    Col("pais_matriz", "País CASA MATRIZ"),                 # casa matriz DIRECTA (N+1)
    Col("tipo_id_matriz", "Tipo de Identificación CASA MATRIZ"),
    Col("id_matriz", "Numero de Identificación CASA MATRIZ"),
    Col("matriz", "NOMBRE CASA MATRIZ"),
    Col("anio_matriz", "AÑO inicio CASA MATRIZ"),
    Col("estado", "ESTADO"),
    Col("perfilamiento", "PERFILAMIENTO"),                  # Completo | Incompleto
    Col("observaciones", "Observaciones"),
    Col("fuentes", "Fuentes"),
]

# ---------------------------------------------------------------------------
# Hoja «Grupo Empresarial» — 23 columnas. Una fila por filial de la casa matriz directa.
# ---------------------------------------------------------------------------
GRUPO_COLS: list[Col] = [
    Col("fecha", "Fecha Validación"),
    Col("pais_emp", "País Empresa Plan Comercial"),
    Col("tipo_id_emp", "Tipo de Identificación Empresa Plan comercial"),
    Col("id_emp", "Numero de Identificación Empresa Plan comercial"),
    Col("nombre_emp", "NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL"),
    Col("pais_global", "Pais Casa Matriz Principal (Global)"),
    Col("matriz_global", "Nombre Casa Matriz Principal (Global)"),
    Col("tipo_id_global", "Tipo de Identificación Casa Matriz GLOBAL"),
    Col("id_global", "Numero de Identificacion Casa Matriz GLOBAL"),
    Col("pais_matriz", "Pais Casa Matriz Directa (N+1)"),
    Col("tipo_id_matriz", "Tipo de Identificación Casa Matriz Directa (N+1)"),
    Col("id_matriz", "Numero de Identificación Casa Matriz Directa (N+1)"),
    Col("matriz", "NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)"),
    Col("pais", "PAIS DE LA FILIAL CASA MATRIZ DIRECTA"),
    Col("tipo_id", "Tipo de Identificación Empresa Filial"),
    Col("numero_id", "Numero de Identificación Empresa Filial"),
    Col("nombre", "RAZON SOCIAL DE LA EMPRESA FILIAL"),
    Col("anio", "Año INICIO FILIAL"),
    Col("direccion", "Direccion Fisica FILIAL"),
    Col("departamento", "Departamento/ Provincia/ Estado/ Region FILIAL"),
    Col("ciudad", "Ciudad FILIAL"),
    Col("estado", "ESTADO"),
    Col("verificado", "VERIFICADO"),                        # SI | POR REVISAR
]

# ---------------------------------------------------------------------------
# Hoja «Infraestructura» — 14 columnas. Se investiga sobre la CASA MATRIZ DIRECTA.
# ---------------------------------------------------------------------------
INFRA_COLS: list[Col] = [
    Col("fecha", "Fecha Validación"),
    Col("numero_id", "Número Identificación"),              # de la casa matriz directa investigada
    Col("razon_social", "Nombre Razón Social"),             # de la casa matriz directa investigada
    Col("tipo_infra", "Tipo Infraestructura Operativa"),
    Col("nombre_infra", "Nombre de la Infraestructura Operativa"),
    Col("descripcion", "Descripción de la Infraestructura Operativa"),
    Col("industrias", "Industrias o nichos abastecidos"),
    Col("anio", "Año Inicio"),
    Col("direccion", "Dirección Física"),
    Col("provincia", "Departamento/Provincia"),
    Col("ciudad", "Ciudad/Distrito"),
    Col("activos", "Tipo Activos Críticos (aptos para Izaje, RBI y NDT)"),   # sugerido por la IA
    Col("ndt", "Pruebas NDT aplicables"),                                    # sugerido por la IA
    Col("fuentes", "Fuentes"),
]

# Columnas que la IA sugiere con criterio técnico (no salen de las fuentes).
SUGERIDAS = {"activos", "ndt"}

# Campos del perfil que el modelo puede aportar, con la descripción que se le da en el prompt.
# `matriz_global` y `pais_matriz_global` no son columnas de la hoja: van a Observaciones y
# alimentan la hoja Grupo Empresarial.
CAMPOS_PERFIL: list[tuple[str, str]] = [
    ("razon_social", "razón social oficial tal como figura en el registro mercantil o tributario"),
    ("tipo_id", "tipo de identificación tributaria (RUC, NIT, RUT, etc.)"),
    ("numero_id", "número de identificación tributaria de la empresa"),
    ("anio_matricula", "año de matrícula mercantil o de constitución de la empresa"),
    ("estado", "estado legal de la empresa (Activa, Inactiva, Cancelada, En liquidación, etc.)"),
    ("matriz", "razón social de la casa matriz DIRECTA (N+1): la propietaria inmediata"),
    ("pais_matriz", "país de la casa matriz directa"),
    ("tipo_id_matriz", "tipo de identificación tributaria de la casa matriz directa"),
    ("id_matriz", "número de identificación tributaria de la casa matriz directa"),
    ("anio_matriz", "año de inicio o constitución de la casa matriz directa"),
    ("matriz_global", "casa matriz GLOBAL: la controlante final del grupo (si la directa es la última, es la misma)"),
    ("pais_matriz_global", "país de la casa matriz global"),
]
EXTRA_PERFIL = {"matriz_global", "pais_matriz_global"}   # se buscan pero no son columnas

# Campos que aporta el modelo en cada hoja (para contar los «No encontrado»).
LLM_KEYS_PERFIL = [c for c, _ in CAMPOS_PERFIL if c not in EXTRA_PERFIL]
LLM_KEYS_EMPRESA = ["pais", "tipo_id", "numero_id", "nombre", "anio",
                    "direccion", "departamento", "ciudad", "estado"]
LLM_KEYS_INFRA = ["tipo_infra", "nombre_infra", "descripcion", "industrias", "anio",
                  "direccion", "provincia", "ciudad"]

# Metadatos que acompañan a cada fila (no se pegan en Excel).
META_KEYS = ["_fuente", "_verificacion", "_motivo"]
