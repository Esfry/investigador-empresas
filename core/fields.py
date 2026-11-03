"""Qué datos se piden en cada investigación, y cómo se reconocen al pegar filas de las hojas.

- Perfilamiento: la empresa del plan comercial.
- Grupo empresarial: la empresa del plan comercial + su casa matriz directa (sobre la que se buscan
  las filiales) + la casa matriz global (opcional).
- Infraestructura: la CASA MATRIZ DIRECTA, que es sobre la que se busca.
"""
from __future__ import annotations

from dataclasses import dataclass

from .util import norm


@dataclass(frozen=True)
class Campo:
    key: str
    label: str
    ayuda: str = ""
    placeholder: str = ""
    grupo: str = "empresa"          # "empresa" | "matriz" | "global"


CAMPOS: dict[str, Campo] = {
    "nombre": Campo("nombre", "Razón social", "Como aparece en el plan comercial.", "p. ej. NOVACERO S.A."),
    "pais": Campo("pais", "País", "Evita confundirla con una empresa homónima de otro país.", "Ecuador"),
    "tipo_id": Campo("tipo_id", "Tipo de identificación", "RUC, NIT, RUT, etc.", "RUC"),
    "numero_id": Campo("numero_id", "Número de identificación", "", "1790000000001"),
    "industria": Campo("industria", "Industria", "Afina la búsqueda (energía, minería, acero…).", "Energía"),
    "matriz": Campo("matriz", "Razón social", "", "p. ej. Grupo Andino Energía", grupo="matriz"),
    "pais_matriz": Campo("pais_matriz", "País", "", "Chile", grupo="matriz"),
    "tipo_id_matriz": Campo("tipo_id_matriz", "Tipo de identificación", "", "RUT", grupo="matriz"),
    "id_matriz": Campo("id_matriz", "Número de identificación", "", "76123456-7", grupo="matriz"),
    "matriz_global": Campo("matriz_global", "Razón social", "", "p. ej. Mega Global Holdings", grupo="global"),
    "pais_matriz_global": Campo("pais_matriz_global", "País", "", "España", grupo="global"),
    "tipo_id_matriz_global": Campo("tipo_id_matriz_global", "Tipo de identificación", "", "CIF", grupo="global"),
    "id_matriz_global": Campo("id_matriz_global", "Número de identificación", "", "", grupo="global"),
}

# Etiquetas propias de cada investigación (si no hay, se usa la general).
ETIQUETAS: dict[str, dict[str, str]] = {
    "perfil": {"nombre": "Razón social (como está en el plan comercial)"},
    "grupo": {"nombre": "Razón social de la empresa del plan comercial"},
    "infra": {"nombre": "Razón social de la casa matriz directa",
              "pais": "País de la casa matriz directa",
              "numero_id": "Número de identificación de la casa matriz directa"},
}

# Ayudas y ejemplos propios de cada investigación.
AYUDAS: dict[str, dict[str, tuple[str, str]]] = {
    "infra": {"nombre": ("Como en la columna «NOMBRE CASA MATRIZ» del Perfilamiento.", "p. ej. Grupo Andino Energía"),
              "pais": ("", "Chile"),
              "numero_id": ("", "76123456-7")},
}

CAMPOS_BLOQUE: dict[str, list[str]] = {
    "perfil": ["nombre", "pais", "tipo_id", "numero_id"],
    "grupo": ["nombre", "pais", "tipo_id", "numero_id",
              "matriz", "pais_matriz", "tipo_id_matriz", "id_matriz",
              "matriz_global", "pais_matriz_global", "tipo_id_matriz_global", "id_matriz_global"],
    "infra": ["nombre", "pais", "numero_id", "industria"],
}

# Orden en que se muestran.
ORDEN = list(CAMPOS)

# Lo mínimo para que valga la pena buscar.
OBLIGATORIOS = ["nombre", "pais"]

# Encabezados que se le piden al usuario al pegar filas (los de la hoja Perfilamiento, de donde suelen salir).
ENCABEZADO = {
    "nombre": "NOMBRE PLAN COMERCIAL", "pais": "País", "tipo_id": "Tipo de Identificación",
    "numero_id": "Numero de Identificación", "industria": "Industria",
    "matriz": "NOMBRE CASA MATRIZ", "pais_matriz": "País CASA MATRIZ",
    "tipo_id_matriz": "Tipo de Identificación CASA MATRIZ", "id_matriz": "Numero de Identificación CASA MATRIZ",
    "matriz_global": "Nombre Casa Matriz Principal (Global)",
    "pais_matriz_global": "Pais Casa Matriz Principal (Global)",
    "tipo_id_matriz_global": "Tipo de Identificación Casa Matriz GLOBAL",
    "id_matriz_global": "Numero de Identificacion Casa Matriz GLOBAL",
}
# Para Infraestructura se pegan las columnas de la casa matriz (se investiga sobre ella).
ENCABEZADO_INFRA = {"nombre": "NOMBRE CASA MATRIZ", "pais": "País CASA MATRIZ",
                    "numero_id": "Numero de Identificación CASA MATRIZ", "industria": "Industria"}

# Encabezados que se reconocen al pegar, de cualquiera de las tres hojas. El primero que aparezca gana.
_ALIAS: dict[str, list[str]] = {
    "nombre": ["NOMBRE PLAN COMERCIAL", "NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL", "Nombre de Empresa",
               "Nombre Razón Social", "NOMBRE RAZON SOCIAL (RUES)", "Razón social", "Empresa", "Nombre"],
    "pais": ["País", "País Empresa Plan Comercial"],
    "tipo_id": ["Tipo de Identificación", "Tipo de Identificación Empresa Plan comercial"],
    "numero_id": ["Numero de Identificación", "Numero de Identificación Empresa Plan comercial",
                  "Número Identificación", "RUC", "NIT", "RUT"],
    "matriz": ["NOMBRE CASA MATRIZ", "NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)", "Casa matriz"],
    "pais_matriz": ["País CASA MATRIZ", "Pais Casa Matriz Directa (N+1)"],
    "tipo_id_matriz": ["Tipo de Identificación CASA MATRIZ", "Tipo de Identificación Casa Matriz Directa (N+1)"],
    "id_matriz": ["Numero de Identificación CASA MATRIZ", "Numero de Identificación Casa Matriz Directa (N+1)",
                  "RUC CASA MATRIZ"],
    "matriz_global": ["Nombre Casa Matriz Principal (Global)"],
    "pais_matriz_global": ["Pais Casa Matriz Principal (Global)"],
    "tipo_id_matriz_global": ["Tipo de Identificación Casa Matriz GLOBAL"],
    "id_matriz_global": ["Numero de Identificacion Casa Matriz GLOBAL"],
    "industria": ["Industria", "Industrias o nichos abastecidos", "Mercado", "Sector"],
}
ALIAS_NORM: dict[str, list[str]] = {c: [norm(h).replace(" ", "") for h in hs] for c, hs in _ALIAS.items()}


def campos_para(bloque: str) -> list[str]:
    """Campos a mostrar para la investigación elegida, en orden."""
    pedidos = set(CAMPOS_BLOQUE.get(bloque, []))
    return [c for c in ORDEN if c in pedidos]


def etiqueta(bloque: str, campo: str) -> str:
    return ETIQUETAS.get(bloque, {}).get(campo, CAMPOS[campo].label)


def ayuda(bloque: str, campo: str) -> str:
    return AYUDAS.get(bloque, {}).get(campo, (CAMPOS[campo].ayuda, ""))[0]


def ejemplo(bloque: str, campo: str) -> str:
    return AYUDAS.get(bloque, {}).get(campo, ("", CAMPOS[campo].placeholder))[1] or CAMPOS[campo].placeholder


def encabezado(bloque: str, campo: str) -> str:
    return (ENCABEZADO_INFRA if bloque == "infra" else ENCABEZADO).get(campo, ENCABEZADO[campo])


def matriz_es_clave(bloque: str) -> bool:
    """¿La casa matriz directa es el dato sobre el que se busca (y por eso va en primer plano)?"""
    return bloque == "grupo"
