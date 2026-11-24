"""Casa matriz directa (segunda pasada, validación, «matriz propia»), sitios oficiales con Firecrawl y velocidad."""
import json
import time
from types import SimpleNamespace

import pytest
from google.genai import types

import core.llm as llm_mod
from core.config import Settings
from core.db import DB
from core.llm import GeminiLLM, LLMError
from core.pipeline import (Empresa, aplicar_matriz_propia, gather_sources, nombre_empresa_valido, queries_matriz,
                           research_empresa)
from core.search import Cortes, Presupuesto, _cadena, es_oficial, make_fetch
from test_core import FakeLLM, _campo

LARGO = "texto útil " * 100


# ------------------------------------------------------------------ nombres que no son una empresa
@pytest.mark.parametrize("valor", ["accionistas nacionales", "Varios", "N/A", "Grupo", "socios y accionistas",
                                   "Accionistas extranjeros", "no aplica", "12345", ""])
def test_frases_genericas_no_son_casa_matriz(valor):
    assert not nombre_empresa_valido(valor)


@pytest.mark.parametrize("valor", ["CARULEN SA", "Grupo Almar", "Fideicomiso Limbomar", "Elementia Materiales, S.A.P.I."])
def test_nombres_de_empresa_si_valen(valor):
    assert nombre_empresa_valido(valor)


# ------------------------------------------------------------------ sitios oficiales
@pytest.mark.parametrize("url", ["https://www.supercias.gob.ec/x", "https://appscvsmv.supercias.gob.ec/portal",
                                 "https://www.smv.gob.pe/a", "https://www.cmfchile.cl/b", "https://www.sii.cl",
                                 "https://www.supersociedades.gov.co/c", "https://produccion.gob.ec/d", "https://rues.org.co/"])
def test_reconoce_sitios_oficiales(url):
    assert es_oficial(url)


@pytest.mark.parametrize("url", ["https://www.novacero.com/planta", "https://vistazo.com/a", "https://gobierno-falso.com"])
def test_no_confunde_sitios_comunes_con_oficiales(url):
    assert not es_oficial(url)


def _lector(directa="", jina="", fire="", tope=10, clave="fc-x", **kw):
    llamados = []
    p = Presupuesto(tope)
    f = make_fetch(firecrawl_key=clave, presupuesto=p, cortes=Cortes(0),
                   directa=lambda u: llamados.append("directa") or directa,
                   lector_jina=lambda u, api_key="": llamados.append("jina") or jina,
                   lector_firecrawl=lambda u, k: llamados.append("firecrawl") or fire, **kw)
    return f, llamados, p


def test_un_sitio_oficial_se_lee_primero_con_firecrawl_sin_tocar_el_sitio():
    f, llamados, p = _lector(directa="directa", fire=LARGO)
    assert f("https://www.supercias.gob.ec/x") == LARGO
    assert llamados == ["firecrawl"] and p.usados() == 1


def test_un_sitio_comun_sigue_leyendose_directo_primero():
    f, llamados, p = _lector(directa=LARGO)
    f("https://novacero.com/x")
    assert llamados == ["directa"] and p.usados() == 0


def test_sitio_oficial_sin_creditos_se_lee_directo_y_con_pausa():
    pausas = []

    class Registro(Cortes):
        def esperar(self, dominio):
            pausas.append(dominio)

    llamados = []
    f = make_fetch(firecrawl_key="fc-x", presupuesto=Presupuesto(0), cortes=Registro(0),
                   directa=lambda u: llamados.append("directa") or LARGO,
                   lector_jina=lambda u, api_key="": "", lector_firecrawl=lambda u, k: llamados.append("fc") or "")
    assert f("https://www.smv.gob.pe/a") == LARGO
    assert llamados == ["directa"] and pausas == ["www.smv.gob.pe"]


def test_una_investigacion_no_gasta_mas_creditos_que_su_tope():
    f, llamados, p = _lector(fire=LARGO)
    g = f.limitado(2)
    for i in range(5):
        g(f"https://www.smv.gob.pe/{i}")
    assert g.firecrawl_gastados() == 2 and p.usados() == 2          # el tope del mes lo comparte todo el equipo


def test_la_pausa_por_dominio_espera_entre_peticiones(monkeypatch):
    dormido = []
    monkeypatch.setattr("core.search.time.sleep", lambda s: dormido.append(round(s, 1)))
    c = Cortes(2.5)
    c.esperar("a.gob.pe")
    c.esperar("a.gob.pe")
    c.esperar("b.gob.pe")
    assert len(dormido) == 1 and 2.0 <= dormido[0] <= 2.5        # solo la segunda al mismo dominio espera


def test_la_busqueda_profunda_si_prueba_los_buscadores_de_pago_con_site():
    pagados = []
    buscar = _cadena([lambda q, n=6: [], lambda q, n=6: pagados.append(q) or []])
    buscar('"X" site:smv.gob.pe', 6)
    assert pagados == []
    buscar.profundo('"X" site:smv.gob.pe', 6)
    assert len(pagados) == 1


# ------------------------------------------------------------------ velocidad
def _ajustes(**kw):
    return Settings(max_sources=8, results_per_query=6, page_chars=6000, **kw)


def test_las_consultas_se_buscan_a_la_vez():
    def lenta(q, n=6):
        time.sleep(0.25)
        return [{"title": q, "url": f"https://x{q[-1]}.com/a", "snippet": "s"}]

    t0 = time.time()
    fuentes = gather_sources(["q1", "q2", "q3"], lenta, lambda u: LARGO, _ajustes())
    assert time.time() - t0 < 0.6 and len(fuentes) == 3           # en serie serían 0,75 s


def test_una_pagina_lenta_no_frena_a_las_demas_y_queda_su_resumen():
    def buscar(q, n=6):
        return [{"title": "a", "url": "https://a.com/1", "snippet": "resumen de la lenta"},
                {"title": "b", "url": "https://b.com/1", "snippet": ""}]

    def leer(url):
        if "a.com" in url:
            time.sleep(1.0)
        return LARGO

    t0 = time.time()
    fuentes = gather_sources(["q"], buscar, leer, _ajustes(lectura_max_s=0.2))
    assert time.time() - t0 < 0.8
    por_url = {f["url"]: f["text"] for f in fuentes}
    assert por_url["https://a.com/1"] == "resumen de la lenta" and por_url["https://b.com/1"].startswith("texto útil")


def test_segunda_ronda_no_repite_paginas_y_sigue_la_numeracion():
    def buscar(q, n=6):
        return [{"title": "vieja", "url": "https://v.com/1", "snippet": "s"},
                {"title": "nueva", "url": "https://n.com/1", "snippet": "s"}]

    fuentes = gather_sources(["q"], buscar, lambda u: LARGO, _ajustes(), excluir_urls={"https://v.com/1"}, inicio_id=8)
    assert [(f["id"], f["url"]) for f in fuentes] == [("S9", "https://n.com/1")]


def test_un_buscador_que_falla_no_tumba_la_investigacion():
    def roto(q, n=6):
        raise RuntimeError("caído")

    assert gather_sources(["q1", "q2"], roto, lambda u: LARGO, _ajustes()) == []


# ------------------------------------------------------------------ tope total de Gemini
def test_una_llamada_atascada_no_pasa_del_tope_total(monkeypatch):
    class Lento:
        def __init__(self):
            self.n = 0

        def generate_content(self, model, contents, config):
            self.n += 1
            fin = time.time() + 0.03
            while time.time() < fin:
                pass
            raise Exception("504 DEADLINE_EXCEEDED")

    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    llm = GeminiLLM("clave", "m", min_interval=0, max_retries=5, max_total_s=0.05, respaldos=["otro"])
    llm._vigentes = []
    llm._client = SimpleNamespace(models=Lento())
    with pytest.raises(LLMError):
        llm("p")
    assert llm._client.models.n <= 3                    # sin tope serían 10 intentos con esperas crecientes


# ------------------------------------------------------------------ segunda pasada de la casa matriz
P1 = "Novacero S.A. RUC 0590038601001 inscrita en 1983. Estado: Activo."
P2 = "CARULEN SA es accionista mayoritario de Novacero S.A. con el 99 % de las acciones. CARULEN SA RUC 217488510012 Uruguay."
HITS1 = [{"title": "Registro", "url": "https://registro.com/a", "snippet": ""}]
HITS2 = [{"title": "SCVS", "url": "https://www.supercias.gob.ec/n", "snippet": ""}]
PAGINAS = {"https://registro.com/a": P1, "https://www.supercias.gob.ec/n": P2}
NOVACERO = Empresa(nombre="Novacero S.A.", id_num="0590038601001", id_tipo="RUC", pais="Ecuador")


def buscar_dos_rondas(q, n=6):
    """La primera ronda trae solo el registro; la de la casa matriz trae la página oficial."""
    segunda = any(t in q for t in ("casa matriz controladora", "quiénes somos", "composición accionaria", "site:supercias"))
    return HITS2 if segunda else HITS1


class LLMDosPasadas(FakeLLM):
    """Primera pasada: «accionistas nacionales» (no es una empresa). Segunda: la casa matriz verdadera."""
    segunda_encuentra = True

    def respuesta(self, prompt):
        if "TAREA: PERFIL" in prompt and "SEGUNDA PASADA" in prompt:
            if not self.segunda_encuentra:
                return json.dumps({"campos": {"matriz": _campo("No encontrado", "", "")}})
            return json.dumps({"campos": {
                "matriz": _campo("CARULEN SA", "S2", "CARULEN SA es accionista mayoritario de Novacero S.A."),
                "pais_matriz": _campo("Uruguay", "S2", "CARULEN SA RUC 217488510012 Uruguay"),
                "id_matriz": _campo("217488510012", "S2", "CARULEN SA RUC 217488510012")}})
        if "TAREA: PERFIL" in prompt:
            return json.dumps({"campos": {
                "razon_social": _campo("Novacero S.A.", "S1", "Novacero S.A. RUC 0590038601001"),
                "anio_matricula": _campo("1983", "S1", "inscrita en 1983"),
                "estado": _campo("Activo", "S1", "Estado: Activo"),
                "matriz": _campo("accionistas nacionales", "S1", "Novacero S.A. RUC 0590038601001")}})
        return super().respuesta(prompt)


@pytest.fixture
def ajustes(tmp_path):
    return Settings(db_path=str(tmp_path / "t.db"), max_sources=8, page_chars=6000, cache_days=180,
                    model="m", model_verify="m", lectura_max_s=5)


def perfil(ajustes, llm, e=NOVACERO, buscar=buscar_dos_rondas, fetch=None):
    return research_empresa(e, bloque="perfil", llm=llm, search=buscar, fetch=fetch or (lambda u: PAGINAS.get(u, "")),
                            db=DB(ajustes.db_path), usuario="Esteban", settings=ajustes)


def test_la_segunda_pasada_encuentra_la_casa_matriz_con_fuentes_oficiales(ajustes):
    res = perfil(ajustes, LLMDosPasadas())
    fila = res.filas[0]
    assert fila["matriz"] == "CARULEN SA" and fila["pais_matriz"] == "Uruguay" and fila["id_matriz"] == "217488510012"
    assert fila["_campos_detalle"]["matriz"]["veredicto"] == "confirmado"
    assert "supercias.gob.ec" in fila["fuentes"]                       # la fuente de la segunda pasada queda citada
    assert fila["razon_social"] == "Novacero S.A." and fila["estado"] == "Activo"


def test_accionistas_nacionales_no_pasa_como_casa_matriz(ajustes):
    ajustes.matriz_refuerzo = False
    ajustes.matriz_propia = False
    fila = perfil(ajustes, LLMDosPasadas()).filas[0]
    assert fila["matriz"] == "No encontrado"


def test_sin_refuerzo_no_hay_segunda_pasada(ajustes):
    ajustes.matriz_refuerzo = False
    llm = LLMDosPasadas()
    perfil(ajustes, llm)
    assert not any("SEGUNDA PASADA" in p for p in llm.prompts)


def test_si_la_segunda_pasada_no_halla_controlante_la_matriz_es_la_propia_empresa_por_revisar(ajustes):
    llm = LLMDosPasadas()
    llm.segunda_encuentra = False
    ajustes.matriz_propia = True
    res = perfil(ajustes, llm)
    fila = res.filas[0]
    assert fila["matriz"] == "Novacero S.A." and fila["id_matriz"] == "0590038601001" and fila["pais_matriz"] == "Ecuador"
    assert fila["_campos_detalle"]["matriz"]["veredicto"] == "dudoso"
    assert fila["perfilamiento"] == "Incompleto" and "REVISAR" in fila["observaciones"]
    assert any("propia" in n for n in res.notas)


def test_la_regla_de_matriz_propia_se_puede_apagar(ajustes):
    ajustes.matriz_propia = False
    llm = LLMDosPasadas()
    llm.segunda_encuentra = False
    assert perfil(ajustes, llm).filas[0]["matriz"] == "No encontrado"


def test_no_pisa_la_matriz_que_escribio_el_usuario():
    e = Empresa(nombre="X S.A.", pais="Chile", matriz="Grupo Y S.A.")
    fila = {"matriz": "Grupo Y S.A.", "_campos_detalle": {}}
    assert aplicar_matriz_propia(e, fila) is False


def test_si_gemini_falla_en_la_segunda_pasada_se_conserva_la_primera(ajustes):
    class Falla(LLMDosPasadas):
        def respuesta(self, prompt):
            if "SEGUNDA PASADA" in prompt:
                raise LLMError("Gemini saturado")
            return super().respuesta(prompt)

    ajustes.matriz_propia = False
    res = perfil(ajustes, Falla())
    fila = res.filas[0]
    assert fila["razon_social"] == "Novacero S.A." and fila["matriz"] == "No encontrado"
    assert any("segunda pasada" in a for a in res.avisos)


def test_la_matriz_conocida_pero_sin_identificacion_busca_solo_la_identificacion(ajustes):
    e = Empresa(nombre="Novacero S.A.", id_num="0590038601001", id_tipo="RUC", pais="Ecuador", matriz="CARULEN SA",
                pais_matriz="Uruguay")
    llm = LLMDosPasadas()
    res = perfil(ajustes, llm, e=e)
    fila = res.filas[0]
    assert fila["matriz"] == "CARULEN SA"
    segunda = [p for p in llm.prompts if "SEGUNDA PASADA" in p]
    pedidos = segunda[0].split("CAMPOS A COMPLETAR (solo estos):")[1].split("ENFOQUE")[0]
    assert "- id_matriz:" in pedidos and "- matriz:" not in pedidos       # la matriz ya la sabe: solo falta su número


def test_la_segunda_pasada_usa_la_busqueda_profunda_y_cuenta_los_creditos(ajustes):
    usadas = []

    def buscar(q, n=6):
        return HITS1

    def profundo(q, n=6):
        usadas.append(q)
        return HITS2

    buscar.profundo = profundo
    p = Presupuesto(10)
    fetch = make_fetch(firecrawl_key="fc-x", presupuesto=p, cortes=Cortes(0), directa=lambda u: PAGINAS.get(u, ""),
                       lector_jina=lambda u, api_key="": "", lector_firecrawl=lambda u, k: PAGINAS[u] * 20)
    res = research_empresa(NOVACERO, bloque="perfil", llm=LLMDosPasadas(), search=buscar, fetch=fetch,
                           db=DB(ajustes.db_path), usuario="Esteban", settings=ajustes)
    assert usadas and res.filas[0]["matriz"] == "CARULEN SA"
    assert p.usados() >= 1 and any("Firecrawl" in n for n in res.notas)


def test_las_consultas_de_matriz_incluyen_los_registros_oficiales_del_pais():
    q = queries_matriz(NOVACERO, {"matriz": "No encontrado", "_campos_detalle": {}})
    assert any("site:supercias.gob.ec" in x for x in q)
    q_peru = queries_matriz(Empresa(nombre="Electro Dunas S.A.A.", pais="Perú"), {"matriz": "No encontrado", "_campos_detalle": {}})
    assert any("site:smv.gob.pe" in x for x in q_peru)


def test_la_matriz_propia_viene_encendida_y_pide_revisar_en_emis_o_supercias(ajustes):
    assert ajustes.matriz_propia is True
    llm = LLMDosPasadas()
    llm.segunda_encuentra = False
    fila = perfil(ajustes, llm).filas[0]
    assert fila["matriz"] == "Novacero S.A."
    assert "EMIS" in fila["observaciones"] and "Superintendencia" in fila["observaciones"]
    assert fila["perfilamiento"] == "Incompleto"
    assert fila["_campos_detalle"]["matriz"].get("propia") is True      # la pantalla pide confirmarla antes de seguir



# ---- tiempos: cortacircuito de DuckDuckGo y segunda pasada solo si hay de qué agarrarse
def test_habla_de_propiedad():
    from core.pipeline import habla_de_propiedad
    assert habla_de_propiedad("La compañía es subsidiaria de Carulen S.A.")
    assert habla_de_propiedad("Detalles de Accionistas 79,97%")
    assert not habla_de_propiedad("Planta industrial en Lasso, Cotopaxi. Productos de acero.")
    assert not habla_de_propiedad("")


def test_el_cortacircuito_se_abre_tras_fallos_seguidos_y_se_cierra_con_un_exito():
    from core.search import _Cortacircuito
    c = _Cortacircuito(fallos_max=2, pausa_s=60)
    assert not c.abierto()
    c.fallo()
    assert not c.abierto()
    c.exito()
    c.fallo()
    assert not c.abierto()          # el éxito reinició la cuenta
    c.fallo()
    assert c.abierto()


def test_la_segunda_pasada_no_llama_al_modelo_si_ninguna_fuente_nueva_habla_de_propiedad(ajustes):
    class SoloFicha:
        llamadas = 0

        def __call__(self, *a, **k):
            SoloFicha.llamadas += 1
            raise AssertionError("no debía llamarse al modelo")

    from core.pipeline import refuerzo_matriz
    pagina = "Fábrica de acero. Productos, contacto y ubicación de plantas. " * 5
    buscar = lambda q, n=6: [{"title": "Novacero", "url": "https://sitio-nuevo.com/p", "snippet": "Novacero acero"}]
    buscar.profundo = buscar
    fila = {"matriz": "No encontrado", "id_matriz": "No encontrado", "pais_matriz": "No encontrado",
            "_campos_detalle": {}}
    desc, avisos, completa = refuerzo_matriz(NOVACERO, fila, {}, search=buscar, fetch=lambda u: pagina,
                                             ask=SoloFicha(), model_verify="m", settings=ajustes)
    assert SoloFicha.llamadas == 0 and desc == [] and avisos == []
