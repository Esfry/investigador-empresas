"""Pruebas con respuestas simuladas: no usan la API de Gemini ni internet."""
import io
import json
import re
import sqlite3
from datetime import datetime, timezone

import pytest

from conftest import solo_sqlite
from core.config import Settings
from core.db import DB, inicio_dia_cuota
from core.export import MARCA_IA, excel_disponible, filas_revision, to_csv_bytes, to_tsv, to_xlsx_bytes
from core.llm import LLMError
from core.pipeline import Empresa, columnas_de, fecha_de, parse_pasted_table, research_empresa
from core.schemas import BLOQUES, GRUPO_COLS, HOJAS, INFRA_COLS, PERFIL_COLS
from core.usage import Usage
from core.util import parse_json_block, quote_in_source

TEXTO_S1 = ("Empresa Eléctrica Norte S.A.C. es filial de Grupo Andino Energía. "
            "La Central Hidroeléctrica Río Claro opera en la provincia de La Convención, Cusco, desde 2010. "
            "Empresa Eléctrica Norte S.A.C. RUC 20123456789 inscrita en 1999 en Registros Públicos. Estado: Activo. "
            "Su casa matriz es Grupo Andino Energía de Chile, con RUT 76123456-7, fundada en 1985, y está "
            "controlada por Mega Global Holdings de España.")
TEXTO_S2 = "Subestación Pachacámac ubicada en Lima, Av. Industrial 123, operada por Grupo Andino Energía."
PAGINAS = {"https://ex.com/a": TEXTO_S1, "https://osinergmin.gob.pe/b": TEXTO_S2}
HOY = fecha_de()


def fake_search(query, n=6):
    return [{"title": "Sitio A", "url": "https://ex.com/a", "snippet": ""},
            {"title": "OSINERGMIN", "url": "https://osinergmin.gob.pe/b", "snippet": ""}]


def fake_fetch(url):
    return PAGINAS.get(url, "")


def _campo(valor, fuente="S1", cita=""):
    return {"valor": valor, "fuente_id": fuente, "cita": cita}


MATRIZ = "Su casa matriz es Grupo Andino Energía de Chile"


class FakeLLM:
    """Responde según la TAREA que lea en el prompt, y reporta tokens como lo hace Gemini."""

    def __init__(self):
        self.calls = 0
        self.prompts = []
        self.models = []
        self.last_usage = None

    def campos_perfil(self):
        return {
            "razon_social": _campo("Empresa Eléctrica Norte S.A.C.", cita="Empresa Eléctrica Norte S.A.C. RUC 20123456789"),
            "tipo_id": _campo("RUC", cita="Empresa Eléctrica Norte S.A.C. RUC 20123456789"),
            "numero_id": _campo("20123456789", cita="Empresa Eléctrica Norte S.A.C. RUC 20123456789"),
            "anio_matricula": _campo("1999", fuente="S9", cita="inscrita en 1999"),     # fuente inexistente
            "estado": _campo("Activo", cita="Estado: Activo"),
            "matriz": _campo("Grupo Andino Energía", cita=MATRIZ),
            "pais_matriz": _campo("Chile", cita=MATRIZ),
            "tipo_id_matriz": _campo("RUT", cita="RUT de la matriz según otra página"),    # cita inventada
            "id_matriz": _campo("No encontrado", fuente="", cita=""),
            "anio_matriz": _campo("1985", cita="Grupo Andino Energía de Chile, con RUT 76123456-7, fundada en 1985"),
            "matriz_global": _campo("Mega Global Holdings", cita="controlada por Mega Global Holdings de España"),
            "pais_matriz_global": _campo("España", cita="controlada por Mega Global Holdings de España"),
        }

    def respuesta(self, prompt):
        if "TAREA: GRUPO_EMPRESARIAL" in prompt:
            return "```json\n" + json.dumps({
                "empresas": [
                    {"razon_social": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú", "tipo_id": "RUC",
                     "numero_id": "No encontrado", "anio_inicio": "", "direccion": "No encontrado",
                     "departamento": "Lima", "ciudad": "Lima", "estado": "Activo", "fuente_id": "S1",
                     "cita": "Empresa Eléctrica Norte S.A.C. es filial de Grupo Andino Energía"},
                    {"razon_social": "Filial Sin Fuente S.A.", "pais": "Perú", "fuente_id": "S9", "cita": "lo que sea"}],
                "matriz_global": {"nombre": "Mega Global Holdings", "pais": "España", "fuente_id": "S1",
                                  "cita": "está controlada por Mega Global Holdings de España"}}) + "\n```"
        if "TAREA: INFRAESTRUCTURA" in prompt:
            return json.dumps({"infraestructura": [
                {"tipo": "Subestación", "nombre": "Subestación Pachacámac", "descripcion": "Transforma energía",
                 "industrias": "Distribución eléctrica", "anio_inicio": "", "direccion": "Av. Industrial 123",
                 "provincia": "Lima", "ciudad": "Lima", "activos_criticos": "Transformadores, estructuras metálicas",
                 "pruebas_ndt": "VT, UT", "fuente_id": "S2",
                 "cita": "Subestación Pachacámac ubicada en Lima, Av. Industrial 123"},
                {"tipo": "Central hidroeléctrica", "nombre": "Central Hidroeléctrica Río Claro",
                 "descripcion": "Generación", "industrias": "Energía", "anio_inicio": "2010",
                 "direccion": "No encontrado", "provincia": "Cusco", "ciudad": "La Convención",
                 "activos_criticos": "Tuberías forzadas, turbinas, puentes grúa", "pruebas_ndt": "UT, MT, PT",
                 "fuente_id": "S1",
                 "cita": "La Central Hidroeléctrica Río Claro opera en la provincia de La Convención"},
                {"tipo": "Planta", "nombre": "Planta Fantasma", "descripcion": "x", "industrias": "x",
                 "direccion": "x", "provincia": "x", "ciudad": "Marte", "activos_criticos": "", "pruebas_ndt": "",
                 "fuente_id": "S2", "cita": "Planta Fantasma opera en Marte desde siempre"}]})
        if "TAREA: PERFIL" in prompt:
            return json.dumps({"campos": self.campos_perfil()})
        if "TAREA: VERIFICACION" in prompt:
            ids = [int(i) for i in re.findall(r'"i":\s*(\d+)', prompt)]
            return json.dumps({"veredictos": [{"i": i, "veredicto": "confirmado", "motivo": "ok"} for i in ids]})
        raise AssertionError("prompt inesperado")

    def __call__(self, prompt, **kwargs):
        self.calls += 1
        self.prompts.append(prompt)
        self.models.append(kwargs.get("model"))
        texto = self.respuesta(prompt)
        self.last_usage = Usage(1, 100, 50)
        return texto


class PerfilCompleto(FakeLLM):
    def campos_perfil(self):
        c = super().campos_perfil()
        c["anio_matricula"] = _campo("1999", cita="RUC 20123456789 inscrita en 1999")
        c["tipo_id_matriz"] = _campo("RUT", cita="con RUT 76123456-7")
        c["id_matriz"] = _campo("76123456-7", cita="con RUT 76123456-7")
        return c


@pytest.fixture
def settings(tmp_path):
    return Settings(db_path=str(tmp_path / "t.db"), max_sources=8, page_chars=6000, cache_days=180,
                    model="m-ext", model_verify="m-ext")


EMPRESA = Empresa(nombre="Empresa Eléctrica Norte S.A.C.", id_num="20123456789", id_tipo="RUC", pais="Perú",
                  matriz="Grupo Andino Energía", pais_matriz="Chile", id_tipo_matriz="RUT", id_matriz="76123456-7",
                  industria="Energía")
SIN_DATOS = Empresa(nombre="Empresa Eléctrica Norte S.A.C.", pais="Perú")
MATRIZ_DIRECTA = Empresa(nombre="Grupo Andino Energía", id_num="76123456-7", pais="Chile", industria="Energía")


def correr(e, bloque, settings, llm=None, db=None, **kw):
    llm = llm or FakeLLM()
    db = db or DB(settings.db_path)
    res = research_empresa(e, bloque=bloque, llm=llm, search=fake_search, fetch=fake_fetch, db=db,
                           usuario="Esteban", settings=settings, **kw)
    return res, llm, db


def por_label(row, cols):
    return {c.label: row.get(c.key, "") for c in cols}


# --------------------------------------------------------------------------
# Columnas de las hojas
# --------------------------------------------------------------------------
def test_las_hojas_tienen_las_columnas_reales_en_orden():
    assert [c.label for c in PERFIL_COLS] == [
        "Fecha", "NOMBRE PLAN COMERCIAL", "País", "Tipo de Identificación", "Numero de Identificación",
        "NOMBRE RAZON SOCIAL (RUES)", "Año de Matricula", "Tipo Campo SF", "ID Empresa SF", "País CASA MATRIZ",
        "Tipo de Identificación CASA MATRIZ", "Numero de Identificación CASA MATRIZ", "NOMBRE CASA MATRIZ",
        "AÑO inicio CASA MATRIZ", "ESTADO", "PERFILAMIENTO", "Observaciones", "Fuentes"]
    assert [c.label for c in GRUPO_COLS] == [
        "Fecha Validación", "País Empresa Plan Comercial", "Tipo de Identificación Empresa Plan comercial",
        "Numero de Identificación Empresa Plan comercial", "NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL",
        "Pais Casa Matriz Principal (Global)", "Nombre Casa Matriz Principal (Global)",
        "Tipo de Identificación Casa Matriz GLOBAL", "Numero de Identificacion Casa Matriz GLOBAL",
        "Pais Casa Matriz Directa (N+1)", "Tipo de Identificación Casa Matriz Directa (N+1)",
        "Numero de Identificación Casa Matriz Directa (N+1)", "NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)",
        "PAIS DE LA FILIAL CASA MATRIZ DIRECTA", "Tipo de Identificación Empresa Filial",
        "Numero de Identificación Empresa Filial", "RAZON SOCIAL DE LA EMPRESA FILIAL", "Año INICIO FILIAL",
        "Direccion Fisica FILIAL", "Departamento/ Provincia/ Estado/ Region FILIAL", "Ciudad FILIAL", "ESTADO",
        "VERIFICADO"]
    assert [c.label for c in INFRA_COLS] == [
        "Fecha Validación", "Número Identificación", "Nombre Razón Social", "Tipo Infraestructura Operativa",
        "Nombre de la Infraestructura Operativa", "Descripción de la Infraestructura Operativa",
        "Industrias o nichos abastecidos", "Año Inicio", "Dirección Física", "Departamento/Provincia",
        "Ciudad/Distrito", "Tipo Activos Críticos (aptos para Izaje, RBI y NDT)", "Pruebas NDT aplicables", "Fuentes"]
    for cols in (PERFIL_COLS, GRUPO_COLS, INFRA_COLS):
        assert len({c.key for c in cols}) == len(cols)          # claves únicas


def test_solo_existen_tres_bloques_y_cada_uno_tiene_su_hoja():
    assert BLOQUES == ("perfil", "grupo", "infra")
    assert set(HOJAS) == set(BLOQUES)
    assert columnas_de("grupo") is GRUPO_COLS and columnas_de("infra") is INFRA_COLS


# --------------------------------------------------------------------------
# Utilidades y entrada
# --------------------------------------------------------------------------
def test_parse_json_con_cercas_y_texto():
    assert parse_json_block('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_block('Aquí va: {"a": [1, 2]} fin') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        parse_json_block("sin json")


def test_cita_en_fuente():
    assert quote_in_source("Planta Río Claro opera en Cusco", "La Planta Río Claro opera en Cusco desde 2010")
    assert not quote_in_source("Planta Fantasma opera en Marte", TEXTO_S1)
    assert not quote_in_source("No encontrado", TEXTO_S1)


def test_fecha_de_validacion_en_formato_colombiano():
    assert re.fullmatch(r"\d{2}/\d{2}/\d{4}", HOY)
    assert fecha_de("2026-10-19T03:00:00+00:00") == "18/10/2026"      # 10 p. m. del 18 en Bogotá


def test_tabla_pegada_desde_la_hoja_perfilamiento():
    txt = ("Fecha\tNOMBRE PLAN COMERCIAL\tPaís\tTipo de Identificación\tNumero de Identificación\t"
           "NOMBRE RAZON SOCIAL (RUES)\tPaís CASA MATRIZ\tTipo de Identificación CASA MATRIZ\t"
           "Numero de Identificación CASA MATRIZ\tNOMBRE CASA MATRIZ\n"
           "27/10/2026\tNovacero\tEcuador\tRUC\t1790000000001\tNOVACERO S.A.\tEcuador\tRUC\t1790000000002\tGrupo Acero\n"
           "\t\t\t\t\t\t\t\t\t\n"
           "27/10/2026\tAdelca\tEcuador\tRUC\t1790000000003\t\t\t\t\t\n")
    emps, avisos = parse_pasted_table(txt, "grupo")
    assert [e.nombre for e in emps] == ["Novacero", "Adelca"]           # NOMBRE PLAN COMERCIAL manda
    n = emps[0]
    assert (n.pais, n.id_tipo, n.id_num) == ("Ecuador", "RUC", "1790000000001")
    assert (n.matriz, n.pais_matriz, n.id_tipo_matriz, n.id_matriz) == ("Grupo Acero", "Ecuador", "RUC", "1790000000002")
    assert emps[1].matriz == "" and emps[1].pais_matriz == ""          # no se inventa
    assert avisos == []
    assert parse_pasted_table("a\tb\n1\t2")[0] == []


def test_tabla_pegada_desde_la_hoja_grupo():
    txt = ("Fecha Validación\tPaís Empresa Plan Comercial\tTipo de Identificación Empresa Plan comercial\t"
           "Numero de Identificación Empresa Plan comercial\tNOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL\t"
           "Pais Casa Matriz Principal (Global)\tNombre Casa Matriz Principal (Global)\t"
           "Pais Casa Matriz Directa (N+1)\tNumero de Identificación Casa Matriz Directa (N+1)\t"
           "NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)\n"
           "01/10/2026\tPerú\tRUC\t20111\tEmpresa A\tEspaña\tMega Global\tChile\t76111\tGrupo X\n")
    (e,), _ = parse_pasted_table(txt, "grupo")
    assert (e.nombre, e.pais, e.id_num, e.matriz, e.pais_matriz, e.id_matriz) == \
           ("Empresa A", "Perú", "20111", "Grupo X", "Chile", "76111")
    assert (e.matriz_global, e.pais_matriz_global) == ("Mega Global", "España")


def test_infraestructura_pegada_investiga_la_casa_matriz_sin_repetirla():
    txt = ("NOMBRE PLAN COMERCIAL\tPaís\tNumero de Identificación\tNOMBRE CASA MATRIZ\tPaís CASA MATRIZ\t"
           "Numero de Identificación CASA MATRIZ\n"
           "Empresa A\tPerú\t20111\tGrupo X\tChile\t76111\n"
           "Empresa B\tPerú\t20222\tGrupo X\tChile\t76111\n"           # misma matriz: una sola vez
           "Empresa C\tPerú\t20333\t\t\t\n")                          # sin matriz: ella misma
    emps, _ = parse_pasted_table(txt, "infra")
    assert [(e.nombre, e.id_num, e.pais) for e in emps] == [("Grupo X", "76111", "Chile"), ("Empresa C", "20333", "Perú")]


def test_aviso_de_columnas_depende_del_bloque():
    txt = "NOMBRE PLAN COMERCIAL\tPaís\nEmpresa A\tPerú\n"
    assert parse_pasted_table(txt, "perfil")[1] == []
    assert "NOMBRE CASA MATRIZ" in parse_pasted_table(txt, "grupo")[1][0]


# --------------------------------------------------------------------------
# Perfilamiento
# --------------------------------------------------------------------------
def test_perfil_llena_la_hoja_real(settings):
    res, llm, db = correr(SIN_DATOS, "perfil", settings)
    assert llm.calls == 2 and len(res.filas) == 1
    f = por_label(res.filas[0], PERFIL_COLS)
    assert f["Fecha"] == HOY and f["NOMBRE PLAN COMERCIAL"] == "Empresa Eléctrica Norte S.A.C."
    assert f["NOMBRE RAZON SOCIAL (RUES)"] == "Empresa Eléctrica Norte S.A.C."
    assert (f["Tipo de Identificación"], f["Numero de Identificación"], f["ESTADO"]) == ("RUC", "20123456789", "Activo")
    assert f["Año de Matricula"] == "No encontrado"                    # su fuente no existe: descartado
    assert f["Tipo Campo SF"] == "" and f["ID Empresa SF"] == ""        # Salesforce no se llena
    assert (f["NOMBRE CASA MATRIZ"], f["País CASA MATRIZ"], f["AÑO inicio CASA MATRIZ"]) == \
           ("Grupo Andino Energía", "Chile", "1985")
    assert f["Numero de Identificación CASA MATRIZ"] == "No encontrado"
    assert f["Tipo de Identificación CASA MATRIZ"] == "RUT"             # queda, pero por revisar
    assert f["PERFILAMIENTO"] == "Incompleto"
    assert f["Observaciones"] == ("2 campos 'No encontrado' | Casa matriz global: Mega Global Holdings (España) | "
                                  "[REVISAR: tipo_id_matriz (la cita no aparece en la fuente)]")
    assert f["Fuentes"] == "https://ex.com/a"
    assert [d["nombre"] for d in res.descartadas] == ["anio_matricula = 1999"]
    assert db.cache_get("perfil", "empresa electrica norte s a c|peru")


def test_perfil_completo(settings):
    res, _, _ = correr(SIN_DATOS, "perfil", settings, llm=PerfilCompleto())
    f = por_label(res.filas[0], PERFIL_COLS)
    assert f["PERFILAMIENTO"] == "Completo" and f["Año de Matricula"] == "1999"
    assert f["Numero de Identificación CASA MATRIZ"] == "76123456-7"
    assert f["Observaciones"].startswith("0 campos")


def test_perfil_no_pide_lo_que_el_usuario_ya_escribio(settings):
    _, llm, _ = correr(EMPRESA, "perfil", settings)
    prompt = next(p for p in llm.prompts if "TAREA: PERFIL" in p)
    assert "número de identificación tributaria de la empresa" not in prompt
    assert "razón social de la casa matriz DIRECTA" not in prompt
    assert "razón social oficial" in prompt and "año de matrícula" in prompt


# --------------------------------------------------------------------------
# Grupo empresarial
# --------------------------------------------------------------------------
def test_grupo_llena_la_hoja_real(settings):
    res, llm, db = correr(EMPRESA, "grupo", settings)
    prompt = next(p for p in llm.prompts if "TAREA: GRUPO_EMPRESARIAL" in p)
    assert "FILIALES" in prompt and "NO incluyas plantas" in prompt and '"matriz_global"' in prompt
    assert llm.calls == 2
    assert [d["nombre"] for d in res.descartadas] == ["Filial Sin Fuente S.A."]
    f = por_label(res.filas[0], GRUPO_COLS)
    assert f["Fecha Validación"] == HOY
    assert (f["País Empresa Plan Comercial"], f["Tipo de Identificación Empresa Plan comercial"],
            f["Numero de Identificación Empresa Plan comercial"], f["NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL"]) == \
           ("Perú", "RUC", "20123456789", "Empresa Eléctrica Norte S.A.C.")
    assert (f["Pais Casa Matriz Principal (Global)"], f["Nombre Casa Matriz Principal (Global)"]) == \
           ("España", "Mega Global Holdings")                        # sacada de las fuentes del grupo
    assert (f["Pais Casa Matriz Directa (N+1)"], f["Tipo de Identificación Casa Matriz Directa (N+1)"],
            f["Numero de Identificación Casa Matriz Directa (N+1)"], f["NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)"]) == \
           ("Chile", "RUT", "76123456-7", "Grupo Andino Energía")
    assert (f["RAZON SOCIAL DE LA EMPRESA FILIAL"], f["PAIS DE LA FILIAL CASA MATRIZ DIRECTA"], f["Ciudad FILIAL"]) == \
           ("Empresa Eléctrica Norte S.A.C.", "Perú", "Lima")
    assert f["VERIFICADO"] == "SI"
    assert any("Casa matriz global según" in n for n in res.notas)
    assert [r["bloque"] for r in db.recent_logs()] == ["grupo"]


def test_grupo_marca_por_revisar(settings):
    class Dudosa(FakeLLM):
        def respuesta(self, prompt):
            if "TAREA: VERIFICACION" in prompt:
                return json.dumps({"veredictos": [{"i": 0, "veredicto": "dudoso", "motivo": "no es clara"}]})
            return super().respuesta(prompt)

    res, _, _ = correr(EMPRESA, "grupo", settings, llm=Dudosa())
    assert res.filas[0]["verificado"] == "POR REVISAR"


def test_grupo_sin_matriz_conocida_usa_la_empresa_misma(settings):
    sin_matriz = Empresa(nombre="Grupo Andino Energía", pais="Chile", id_tipo="RUT", id_num="76123456-7")
    res, _, _ = correr(sin_matriz, "grupo", settings)
    f = por_label(res.filas[0], GRUPO_COLS)
    assert f["NOMBRE RAZON SOCIAL CASA MATRIZ DIRECTA (N+1)"] == "Grupo Andino Energía"
    assert f["Numero de Identificación Casa Matriz Directa (N+1)"] == "76123456-7"


def test_grupo_reusa_matriz_directa_y_global_del_perfil(settings):
    _, llm, db = correr(SIN_DATOS, "perfil", settings, llm=PerfilCompleto())
    res, _, _ = correr(SIN_DATOS, "grupo", settings, llm=llm, db=db)
    e = res.empresa
    assert (e.matriz, e.pais_matriz, e.id_matriz) == ("Grupo Andino Energía", "Chile", "76123456-7")
    assert (e.matriz_global, e.pais_matriz_global) == ("Mega Global Holdings", "España")
    assert any("Perfilamiento guardado" in n for n in res.notas)
    prompt = next(p for p in llm.prompts if "TAREA: GRUPO_EMPRESARIAL" in p)
    assert '"matriz_global"' not in prompt                             # ya se sabía: no se vuelve a pedir


def test_una_matriz_dudosa_del_perfil_no_se_reusa(settings):
    class MatrizDudosa(FakeLLM):
        def campos_perfil(self):
            c = super().campos_perfil()
            c["matriz"]["cita"] = "cita inventada que no está en ninguna fuente"
            return c

    llm = MatrizDudosa()
    _, _, db = correr(SIN_DATOS, "perfil", settings, llm=llm)
    res, _, _ = correr(SIN_DATOS, "grupo", settings, llm=llm, db=db)
    assert res.empresa.matriz == ""


def test_el_grupo_se_comparte_entre_empresas_de_la_misma_matriz(settings):
    _, llm, db = correr(EMPRESA, "grupo", settings)
    otra = Empresa(nombre="Otra Filial S.A.", id_num="20999", id_tipo="RUC", pais="Perú",
                   matriz="Grupo Andino Energía", id_matriz="76123456-7")
    res, _, _ = correr(otra, "grupo", settings, llm=llm, db=db)
    assert res.origen == "cache"
    f = por_label(res.filas[0], GRUPO_COLS)
    assert f["NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL"] == "Otra Filial S.A."   # re-estampada con la nueva
    assert f["Numero de Identificación Empresa Plan comercial"] == "20999"


# --------------------------------------------------------------------------
# Infraestructura (sobre la casa matriz directa)
# --------------------------------------------------------------------------
def test_infraestructura_llena_la_hoja_real(settings):
    res, llm, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    prompt = next(p for p in llm.prompts if "TAREA: INFRAESTRUCTURA" in p)
    assert "EMPRESA INVESTIGADA (casa matriz directa): Grupo Andino Energía" in prompt
    assert "NO SALEN DE LAS FUENTES" in prompt and "pruebas_ndt" in prompt
    tipos = {r["nombre_infra"]: r["tipo_infra"] for r in res.filas}
    assert tipos == {"Subestación Pachacámac": "Subestación", "Central Hidroeléctrica Río Claro": "Central hidroeléctrica",
                     "Planta Fantasma": "Planta"}
    f = por_label(res.filas[1], INFRA_COLS)
    assert (f["Fecha Validación"], f["Número Identificación"], f["Nombre Razón Social"]) == \
           (HOY, "76123456-7", "Grupo Andino Energía")
    assert f["Descripción de la Infraestructura Operativa"] == "Generación"
    assert f["Industrias o nichos abastecidos"] == "Energía" and f["Año Inicio"] == "2010"
    assert f["Tipo Activos Críticos (aptos para Izaje, RBI y NDT)"] == "Tuberías forzadas, turbinas, puentes grúa"
    assert f["Pruebas NDT aplicables"] == "UT, MT, PT"
    assert f["Fuentes"] == "https://ex.com/a"
    fantasma = next(r for r in res.filas if r["nombre_infra"] == "Planta Fantasma")
    assert fantasma["_verificacion"] == "dudoso" and fantasma["activos"] == ""


def test_bloque_desconocido_falla_claro(settings):
    with pytest.raises(ValueError, match="Bloque desconocido"):
        correr(EMPRESA, "plantas", settings)


def test_cada_bloque_usa_su_propia_busqueda(settings):
    _, llm_g, _ = correr(EMPRESA, "grupo", settings)
    _, llm_i, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    assert not any("TAREA: INFRAESTRUCTURA" in p or "TAREA: PERFIL" in p for p in llm_g.prompts)
    assert not any("TAREA: GRUPO" in p or "TAREA: PERFIL" in p for p in llm_i.prompts)


# --------------------------------------------------------------------------
# Caché
# --------------------------------------------------------------------------
def test_cache_evita_gastar_de_nuevo_y_forzar_la_ignora(settings):
    res, llm, db = correr(MATRIZ_DIRECTA, "infra", settings)
    llamadas = llm.calls
    res2, _, _ = correr(MATRIZ_DIRECTA, "infra", settings, llm=llm, db=db)
    assert llm.calls == llamadas and res2.origen == "cache" and res2.uso.calls == 0
    assert [r["nombre_infra"] for r in res2.filas] == [r["nombre_infra"] for r in res.filas]
    assert res2.filas[0]["fecha"] == res.filas[0]["fecha"]               # conserva la fecha de validación
    correr(MATRIZ_DIRECTA, "infra", settings, llm=llm, db=db, force=True)
    assert llm.calls > llamadas


def test_un_resultado_vacio_no_se_guarda_y_se_vuelve_a_intentar(settings):
    class SinNada(FakeLLM):
        def respuesta(self, prompt):
            return '{"empresas": []}' if "TAREA: GRUPO" in prompt else super().respuesta(prompt)

    res, _, db = correr(EMPRESA, "grupo", settings, llm=SinNada())
    assert res.filas == [] and db.cache_count() == 0
    res2, _, _ = correr(EMPRESA, "grupo", settings, db=db)
    assert res2.origen == "busqueda" and len(res2.filas) == 1


@solo_sqlite
def test_migra_base_vieja_conserva_filiales_y_rehace_lo_que_cambio(tmp_path):
    ruta = tmp_path / "vieja.db"
    c = sqlite3.connect(ruta)
    c.executescript("""
        CREATE TABLE usage_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, usuario TEXT NOT NULL,
            empresa TEXT NOT NULL, identificacion TEXT, pais TEXT, origen TEXT NOT NULL,
            n_empresas INTEGER DEFAULT 0, n_plantas INTEGER DEFAULT 0, n_infra INTEGER DEFAULT 0,
            n_no_encontrado INTEGER DEFAULT 0, n_por_revisar INTEGER DEFAULT 0, n_descartadas INTEGER DEFAULT 0,
            duracion_s REAL DEFAULT 0, detalle TEXT);
        CREATE TABLE cache (scope TEXT NOT NULL, key TEXT NOT NULL, ts TEXT NOT NULL, etiqueta TEXT,
            payload TEXT NOT NULL, PRIMARY KEY (scope, key));
    """)
    c.execute("INSERT INTO usage_log (ts, usuario, empresa, origen) "
              "VALUES ('2026-10-09T10:00:00+00:00','Esteban','Vieja','busqueda')")
    ts = "2026-10-19T15:00:00+00:00"
    viejo_grupo = {"empresas": [{"nombre": "Filial Vieja", "pais": "Perú", "ciudad": "Lima", "_bloque": "Empresa",
                                 "_verificacion": "confirmado"}], "plantas": [], "descartadas": []}
    c.execute("INSERT INTO cache VALUES ('grupo', '76123456 7', ?, 'Grupo Andino', ?)", (ts, json.dumps(viejo_grupo)))
    c.execute("INSERT INTO cache VALUES ('infra', '76123456 7', ?, 'Andino', ?)",
              (ts, json.dumps({"v": 3, "rows": [{"clientes": "Sede vieja"}], "descartadas": []})))
    c.execute("INSERT INTO cache VALUES ('perfil', '20123456789', ?, 'Norte', ?)",
              (ts, json.dumps({"v": 3, "rows": [{"nombre": "X", "ciiu": "1", "_bloque": "Perfil",
                                                 "_campos_detalle": {"ciiu": {}}}], "descartadas": []})))
    c.commit()
    c.close()

    db = DB(ruta)
    assert db.recent_logs()[0]["empresa"] == "Vieja"
    st = Settings(db_path=str(ruta), model="m", model_verify="m", cache_days=3650)

    res, llm, _ = correr(EMPRESA, "grupo", st, db=db)            # filiales viejas: siguen valiendo
    assert llm.calls == 0 and res.origen == "cache"
    f = por_label(res.filas[0], GRUPO_COLS)
    assert f["RAZON SOCIAL DE LA EMPRESA FILIAL"] == "Filial Vieja" and f["VERIFICADO"] == "SI"
    assert f["Fecha Validación"] == "19/10/2026"                    # la de cuando se verificó
    assert f["NOMBRE RAZON SOCIAL EMPRESA PLAN COMERCIAL"] == EMPRESA.nombre

    _, llm_i, _ = correr(MATRIZ_DIRECTA, "infra", st, db=db)         # infraestructura vieja: se rehace
    assert llm_i.calls == 2
    _, llm_p, _ = correr(EMPRESA, "perfil", st, db=db)               # perfil viejo: se rehace
    assert llm_p.calls == 2


# --------------------------------------------------------------------------
# Tokens, modelo y errores
# --------------------------------------------------------------------------
def test_conteo_de_tokens_y_registro(settings):
    res, llm, db = correr(EMPRESA, "grupo", settings)
    assert (res.uso.calls, res.uso.prompt_tokens, res.uso.output_tokens) == (2, 200, 100)
    assert db.uso_del_dia() == {"llamadas": 2, "tokens_in": 200, "tokens_out": 100, "tokens": 300}
    assert db.uso_del_dia(usuario="otro")["llamadas"] == 0
    correr(EMPRESA, "grupo", settings, llm=llm, db=db)
    assert db.uso_del_dia()["llamadas"] == 2


def test_el_dia_de_cuota_arranca_a_medianoche_del_pacifico():
    inicio = inicio_dia_cuota()
    assert inicio <= datetime.now(timezone.utc)
    assert (datetime.now(timezone.utc) - inicio).total_seconds() < 24 * 3600
    from zoneinfo import ZoneInfo
    local = inicio.astimezone(ZoneInfo("America/Los_Angeles"))
    assert (local.hour, local.minute) == (0, 0)


def test_se_usa_el_modelo_elegido_para_extraer_y_otro_para_verificar(settings):
    st = Settings(db_path=settings.db_path, model="modelo-extractor", model_verify="modelo-auditor")
    _, llm, db = correr(MATRIZ_DIRECTA, "infra", st)
    por_tarea = {("VERIFICACION" if "TAREA: VERIFICACION" in p else "EXTRACCION"): m
                 for p, m in zip(llm.prompts, llm.models)}
    assert por_tarea == {"EXTRACCION": "modelo-extractor", "VERIFICACION": "modelo-auditor"}
    assert db.recent_logs()[0]["modelo"] == "modelo-extractor / modelo-auditor"


def test_si_falla_el_modelo_queda_registro_y_lo_parcial(settings):
    class Falla(FakeLLM):
        def respuesta(self, prompt):
            if "TAREA: VERIFICACION" in prompt:
                raise LLMError("cuota agotada")
            return super().respuesta(prompt)

    db = DB(settings.db_path)
    with pytest.raises(LLMError) as ei:
        correr(MATRIZ_DIRECTA, "infra", settings, llm=Falla(), db=db)
    assert ei.value.partial is not None and ei.value.partial.bloque == "infra"
    log = db.recent_logs()[0]
    assert log["origen"] == "error" and log["tokens_in"] == 100


def test_json_invalido_o_verificador_roto_no_se_cachea(settings):
    class Roto(FakeLLM):
        def respuesta(self, prompt):
            return "esto no es json" if "TAREA: VERIFICACION" in prompt else super().respuesta(prompt)

    class Basura(FakeLLM):
        def respuesta(self, prompt):
            return "no hay json aquí"

    db = DB(settings.db_path)
    r, _, _ = correr(MATRIZ_DIRECTA, "infra", settings, llm=Roto(), db=db)
    assert all(x["_verificacion"] == "dudoso" for x in r.filas)
    assert db.cache_count() == 0 and any("verificador" in a for a in r.avisos)
    r, _, _ = correr(EMPRESA, "grupo", settings, llm=Basura(), db=db)
    assert r.filas == [] and db.cache_count() == 0 and any("JSON" in a for a in r.avisos)


def test_sin_fuentes_no_se_llama_al_modelo_ni_se_guarda(settings):
    db = DB(settings.db_path)
    llm = FakeLLM()
    perfil = research_empresa(SIN_DATOS, bloque="perfil", llm=llm, search=lambda q, n=6: [],
                              fetch=fake_fetch, db=db, usuario="Esteban", settings=settings)
    assert llm.calls == 0 and len(perfil.filas) == 1
    f = por_label(perfil.filas[0], PERFIL_COLS)
    assert f["ESTADO"] == "No encontrado" and f["PERFILAMIENTO"] == "Incompleto"
    assert f["Observaciones"] == "10 campos 'No encontrado'"
    assert any("no devolvió fuentes" in a for a in perfil.avisos)
    infra = research_empresa(MATRIZ_DIRECTA, bloque="infra", llm=llm, search=lambda q, n=6: [],
                             fetch=fake_fetch, db=db, usuario="Esteban", settings=settings)
    assert infra.filas == [] and llm.calls == 0 and db.cache_count() == 0


# --------------------------------------------------------------------------
# Salida
# --------------------------------------------------------------------------
def test_copiar_respeta_las_columnas_de_cada_hoja(settings):
    db = DB(settings.db_path)
    for e, bloque, cols, n in ((SIN_DATOS, "perfil", PERFIL_COLS, 18), (EMPRESA, "grupo", GRUPO_COLS, 23),
                               (MATRIZ_DIRECTA, "infra", INFRA_COLS, 14)):
        res, _, _ = correr(e, bloque, settings, db=db)
        lineas = to_tsv(res.filas, cols, headers=True).split("\n")
        assert len(lineas) == 1 + len(res.filas)
        assert all(len(l.split("\t")) == len(cols) == n for l in lineas), bloque
        assert lineas[0].split("\t") == [c.label for c in cols]


def test_las_sugerencias_de_la_ia_se_pueden_marcar(settings):
    res, _, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    central = next(r for r in res.filas if r["tipo_infra"] == "Central hidroeléctrica")
    limpia = to_tsv([central], INFRA_COLS).split("\t")
    marcada = to_tsv([central], INFRA_COLS, marcar_ia=True).split("\t")
    assert limpia[11] == "Tuberías forzadas, turbinas, puentes grúa"
    assert marcada[11] == limpia[11] + MARCA_IA and marcada[12] == "UT, MT, PT" + MARCA_IA
    assert marcada[5] == limpia[5]                                     # solo esas dos columnas


def test_texto_web_no_se_convierte_en_formula(settings):
    res, _, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    peligrosa = dict(res.filas[0], nombre_infra='=HYPERLINK("http://x","clic")', direccion="-5 Calle", anio="-12.5")
    fila = to_tsv([peligrosa], INFRA_COLS).split("\t")
    assert fila[4].startswith("'=") and fila[8] == "'-5 Calle" and fila[7] == "-12.5"
    from openpyxl import load_workbook
    celda = load_workbook(io.BytesIO(to_xlsx_bytes([("Infraestructura", [peligrosa], INFRA_COLS)]))) \
        ["Infraestructura"].cell(row=2, column=5)
    assert celda.data_type == "s" and celda.value.startswith("=HYPERLINK")


def test_excel_una_hoja_mas_revision(settings):
    res, _, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    rev = filas_revision(HOJAS["infra"], res.filas, res.descartadas)
    data = to_xlsx_bytes([(HOJAS["infra"], res.filas, INFRA_COLS)], revision=rev, marcar_ia=True)
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames == ["Infraestructura", "Revisión"]
    ws = wb["Infraestructura"]
    assert [c.value for c in ws[1]] == [c.label for c in INFRA_COLS] and ws.freeze_panes == "A2"
    fantasma = next(r for r in ws.iter_rows(min_row=2) if r[4].value == "Planta Fantasma")
    assert fantasma[0].fill.fgColor.rgb.endswith("FFF2CC")              # por revisar: amarillo
    central = next(r for r in ws.iter_rows(min_row=2) if "Río Claro" in str(r[4].value))
    assert central[11].font.italic and central[11].value.endswith(MARCA_IA)   # sugerencia de la IA
    textos = [[c.value for c in f] for f in wb["Revisión"].iter_rows(min_row=2)]
    assert any(t[1] == "Planta Fantasma" and t[2] == "dudoso" for t in textos)
    wb2 = load_workbook(io.BytesIO(to_xlsx_bytes([(HOJAS["infra"], res.filas, INFRA_COLS)], incluir_dudosas=False)))
    assert all(r[4].value != "Planta Fantasma" for r in wb2["Infraestructura"].iter_rows(min_row=2))


def test_excel_de_grupo_lleva_las_fuentes_en_revision(settings):
    res, _, _ = correr(EMPRESA, "grupo", settings)
    rev = filas_revision(HOJAS["grupo"], res.filas, res.descartadas)
    assert rev[0][:3] == ["Grupo Empresarial", "Empresa Eléctrica Norte S.A.C.", "confirmado"] and rev[0][4] == "https://ex.com/a"
    assert rev[-1][1:3] == ["Filial Sin Fuente S.A.", "descartada"]


def test_csv_de_respaldo_lo_abre_excel_en_espanol(settings):
    res, _, _ = correr(MATRIZ_DIRECTA, "infra", settings)
    data = to_csv_bytes(res.filas, INFRA_COLS)
    assert data.startswith(b"\xef\xbb\xbf")
    texto = data.decode("utf-8-sig")
    assert texto.splitlines()[0].split(";")[4] == "Nombre de la Infraestructura Operativa"
    assert len(texto.splitlines()) == 1 + len(res.filas) and "Subestación" in texto


def test_sabemos_si_se_puede_exportar_a_excel():
    assert excel_disponible() is True


# ------------------------------------------------------------------ fuentes largas y PDF
def test_extracto_se_queda_con_lo_relevante_de_una_pagina_larga():
    from core.pipeline import Empresa, claves_para, extracto
    relleno = "Texto de menú y noticias sin relación con nada. " * 400
    util = "La Central Hidroeléctrica Río Claro de Andino Energía tiene 120 MW y está ubicada en Cusco."
    texto = "Inicio del sitio. " + relleno + util + relleno
    claves = claves_para("infra", Empresa("Andino Energía S.A."))
    ex = extracto(texto, claves, 3000)
    assert len(ex) <= 3000 and "Central Hidroeléctrica Río Claro" in ex and ex.startswith("Inicio del sitio")
    assert extracto("corto", claves, 3000) == "corto"


def test_pdf_ilegible_no_rompe():
    from core.search import texto_pdf
    assert texto_pdf(b"esto no es un pdf") == ""


def test_la_busqueda_del_dueno_tiene_cupo_propio_en_el_perfil(settings):
    """Antes los directorios de RUC llenaban las 8 fuentes y la casa matriz nunca llegaba al modelo."""
    from core.pipeline import research_empresa
    consultas = []

    def buscador(q, n=6):
        consultas.append(q)
        if "subsidiaria" in q or "accionista" in q or "adquiri" in q or "grupo" in q or "memoria" in q:
            return [{"title": f"Noticia {i}", "url": f"https://noticias{i}.com/x", "snippet": "es subsidiaria de"}
                    for i in range(6)] + [{"title": "dir", "url": "https://www.datosperu.org/otra", "snippet": "x"}]
        return [{"title": f"Directorio {i}", "url": f"https://directorio{i}.pe/{len(consultas)}", "snippet": "RUC"}
                for i in range(6)]

    leidas = []
    def lector(u):
        leidas.append(u)
        return "texto de la página " + u

    s = settings
    research_empresa(Empresa("Electro Dunas S.A.A", pais="Perú"), bloque="perfil", llm=FakeLLM(), search=buscador,
                     fetch=lector, db=DB(s.db_path), usuario="t", settings=s)
    # La consulta del dueño puede venir de la guía de Perú (SMV) o de las genéricas: lo que importa es el cupo.
    assert any(q.startswith('"Electro Dunas"') and ("subsidiaria" in q or "accionistas" in q) for q in consultas)
    dueno = [u for u in leidas if "noticias" in u]
    assert len(dueno) >= 5 and not any("datosperu" in u for u in leidas)
    assert len(leidas) <= s.max_sources + 1
