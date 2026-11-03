"""Qué datos se piden en cada investigación."""
from core.fields import (ALIAS_NORM, CAMPOS, OBLIGATORIOS, ORDEN, campos_para, encabezado, etiqueta,
                         matriz_es_clave)
from core.schemas import BLOQUES


def test_perfilamiento_pide_solo_la_empresa_del_plan_comercial():
    assert campos_para("perfil") == ["nombre", "pais", "tipo_id", "numero_id"]


def test_grupo_pide_empresa_matriz_directa_y_global():
    campos = campos_para("grupo")
    assert {"matriz", "pais_matriz", "id_matriz", "tipo_id_matriz"} <= set(campos)
    assert {"matriz_global", "pais_matriz_global", "id_matriz_global"} <= set(campos)
    assert matriz_es_clave("grupo") and "industria" not in campos


def test_infraestructura_pide_la_casa_matriz_directa():
    assert campos_para("infra") == ["nombre", "pais", "numero_id", "industria"]
    assert not matriz_es_clave("infra")
    assert "casa matriz directa" in etiqueta("infra", "nombre")
    assert encabezado("infra", "nombre") == "NOMBRE CASA MATRIZ"       # se pega la columna de la matriz
    assert encabezado("perfil", "nombre") == "NOMBRE PLAN COMERCIAL"


def test_los_campos_salen_en_orden_y_sin_repetir():
    for b in BLOQUES:
        campos = campos_para(b)
        assert len(campos) == len(set(campos))
        assert campos == [c for c in ORDEN if c in set(campos)]
        assert set(OBLIGATORIOS) <= set(campos)


def test_cada_campo_tiene_etiqueta_y_se_reconoce_al_pegar():
    for b in BLOQUES:
        for c in campos_para(b):
            assert c in CAMPOS and c in ALIAS_NORM and etiqueta(b, c)


def test_un_bloque_inexistente_no_pide_nada():
    assert campos_para("plantas") == []
