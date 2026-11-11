"""Buscadores en cadena, lector en capas (Jina / Firecrawl) y guías de investigación."""
from core import guias
from core.pipeline import Empresa, prompt_infra, prompt_perfil, queries_infra, queries_propiedad
from core.search import MIN_TEXTO, Presupuesto, _cadena, make_fetch, make_search

LARGO = "texto útil " * 100


# ---------------------------------------------------------------- buscadores
def test_la_cadena_pasa_al_siguiente_solo_si_el_anterior_no_trae_nada():
    llamados = []

    def vacio(q, n=6):
        llamados.append("a")
        return []

    def lleno(q, n=6):
        llamados.append("b")
        return [{"title": "t", "url": "https://x.com", "snippet": ""}]

    assert _cadena([vacio, lleno])("empresa", 6)[0]["url"] == "https://x.com"
    assert llamados == ["a", "b"]


def test_una_consulta_site_vacia_no_gasta_los_buscadores_de_pago():
    pagados = []
    buscar = _cadena([lambda q, n=6: [], lambda q, n=6: pagados.append(q) or []])
    assert buscar('"X" site:smv.gob.pe', 6) == []
    assert pagados == []


def test_proveedor_con_clave_obligatoria():
    import pytest
    for prov in ("tavily", "exa", "firecrawl"):
        with pytest.raises(ValueError):
            make_search(prov)


def test_presupuesto_respeta_el_tope_del_mes():
    p = Presupuesto(tope=3)
    assert p.reservar(2) and not p.reservar(2) and p.reservar(1)
    assert p.estado() == {"usados_mes": 3, "tope_mes": 3}
    assert not Presupuesto(tope=0).reservar(1)          # sin clave o tope 0 = apagado


def test_presupuesto_se_guarda_en_la_base(tmp_path):
    from core.db import DB
    db = DB(str(tmp_path / "t.db"))
    Presupuesto(10, db.get_setting, db.set_setting).reservar(4)
    assert Presupuesto(10, db.get_setting, db.set_setting).usados() == 4   # lo ve otro proceso/reinicio


# ---------------------------------------------------------------- lector en capas
def _lector(directa="", jina="", fire="", tope=5, clave="fc-x"):
    llamados = []
    p = Presupuesto(tope)
    f = make_fetch(firecrawl_key=clave, presupuesto=p,
                   directa=lambda u: llamados.append("directa") or directa,
                   lector_jina=lambda u, api_key="": llamados.append("jina") or jina,
                   lector_firecrawl=lambda u, k: llamados.append("firecrawl") or fire)
    return f, llamados, p


def test_pagina_normal_no_gasta_nada():
    f, llamados, p = _lector(directa=LARGO)
    assert f("https://a.com") == LARGO and llamados == ["directa"] and p.usados() == 0


def test_pagina_vacia_la_lee_jina_gratis():
    f, llamados, p = _lector(directa="cookies", jina=LARGO)
    assert f("https://a.com") == LARGO and llamados == ["directa", "jina"] and p.usados() == 0


def test_si_jina_tampoco_puede_entra_firecrawl_y_cuenta_el_credito():
    f, llamados, p = _lector(directa="", jina="x", fire=LARGO)
    assert f("https://a.com") == LARGO and llamados[-1] == "firecrawl" and p.usados() == 1


def test_sin_clave_o_sin_creditos_no_llama_a_firecrawl():
    f, llamados, _ = _lector(directa="", jina="corto", fire=LARGO, clave="")
    assert f("https://a.com") == "corto" and "firecrawl" not in llamados
    f, llamados, _ = _lector(directa="", jina="corto", fire=LARGO, tope=0)
    assert "firecrawl" not in llamados
    assert len(LARGO) >= MIN_TEXTO


# ---------------------------------------------------------------- guías
def test_las_guias_del_repositorio_se_cargan():
    tipos = {(g.tipo, g.nombre) for g in guias.cargar()}
    assert ("paises", "Perú") in tipos and ("investigaciones", "infra") in tipos
    assert all(g.texto or g.consultas for g in guias.cargar())


def test_consultas_de_pais_y_sector_van_primero_y_con_tope():
    e = Empresa("Electro Dunas S.A.A.", pais="Perú", industria="Energía")
    q = queries_infra(e)
    de_guias = guias.consultas("infra", e, {"nombre": e.nombre, "corto": "Electro Dunas", "matriz": e.nombre,
                                            "pais": e.pais, "id": ""})
    assert 1 <= len(de_guias) <= guias.MAX_CONSULTAS
    assert q[:len(de_guias)] == de_guias
    assert any("site:" in x for x in de_guias)


def test_filtro_por_pais_dentro_de_una_guia_de_sector():
    e = Empresa("Celsia S.A.", pais="Colombia", industria="Energía")
    qs = guias.consultas("infra", e, {"nombre": e.nombre, "corto": "Celsia", "matriz": "", "pais": "", "id": ""},
                         maximo=20)
    assert not any("coes.org.pe" in q or "coordinador.cl" in q for q in qs)


def test_consulta_con_variable_vacia_se_omite():
    e = Empresa("Novacero S.A.", pais="Ecuador")          # sin RUC
    assert not any('""' in q for q in queries_propiedad(e))


def test_sin_guia_de_pais_quedan_las_genericas():
    e = Empresa("Acme Corp", pais="México")
    assert all("site:" not in q for q in queries_propiedad(e))


def test_la_guia_entra_en_los_prompts():
    e = Empresa("Electro Dunas S.A.A.", pais="Perú", industria="Energía")
    infra = prompt_infra(e, [])
    assert "EXCLUYE: oficinas administrativas" in infra and "GUÍA DE PAÍS Y SECTOR" in infra and "COES" in infra
    perfil = prompt_perfil(e, [], ["matriz"])
    assert "DIRECTA (N+1)" in perfil and "SMV" in perfil


def test_formato_de_guia(tmp_path):
    (tmp_path / "paises").mkdir()
    (tmp_path / "paises" / "x.md").write_text("---\nnombre: Xlandia\nclaves: xlandia\n---\n## Consultas\n"
                                              "- grupo: \"{matriz}\" filiales site:x.gob\n"
                                              "- infra@miner: \"{nombre}\" mina\n## Guía\nRegistro X.\n", "utf-8")
    e = Empresa("Uno", pais="Xlandia", matriz="Holding Uno")
    vars_ = {"nombre": "Uno", "corto": "Uno", "matriz": "Holding Uno", "pais": "Xlandia", "id": ""}
    assert guias.consultas("grupo", e, vars_, carpeta=str(tmp_path)) == ['"Holding Uno" filiales site:x.gob']
    assert guias.consultas("infra", e, vars_, carpeta=str(tmp_path)) == []      # no es minera
    assert "Registro X." in guias.texto_contexto(e, carpeta=str(tmp_path))


# ---------------------------------------------------------------- resultados basura
BASURA = [{"title": "YouTube", "url": "https://www.youtube.com/", "snippet": "Disfruta los videos"},
          {"title": "CNN World", "url": "https://www.cnn.com/world", "snippet": "Breaking news"}]
BUENO = {"title": "Novacero inaugura planta en Lasso", "url": "https://www.primicias.ec/x", "snippet": "La siderúrgica"}


def test_resultados_que_no_nombran_la_empresa_se_descartan():
    from core.search import relevantes
    assert relevantes('"Novacero S.A." plantas Ecuador', BASURA + [BUENO]) == [BUENO]
    assert relevantes("sin comillas", BASURA) == BASURA


def test_site_exige_el_dominio():
    from core.search import relevantes
    hits = [{"title": "Novacero", "url": "https://www.supercias.gob.ec/a", "snippet": ""},
            {"title": "Novacero", "url": "https://otro.com/a", "snippet": ""}]
    assert [h["url"] for h in relevantes('"Novacero" site:supercias.gob.ec', hits)] == ["https://www.supercias.gob.ec/a"]


def test_si_un_buscador_trae_basura_pasa_al_siguiente():
    usados = []
    buscar = _cadena([lambda q, n=6: usados.append("ddg") or BASURA, lambda q, n=6: usados.append("exa") or [BUENO]])
    assert buscar('"Novacero S.A." plantas', 6) == [BUENO] and usados == ["ddg", "exa"]


def test_identificacion_entre_comillas_cuenta_como_relevante():
    from core.search import relevantes
    hit = {"title": "Ficha RUC", "url": "https://x.ec/1790103022001", "snippet": ""}
    assert relevantes('"1790103022001" "ADELCA"', [hit]) == [hit]


def test_no_gasta_lectores_en_redes_sociales():
    f, llamados, p = _lector(directa="", jina=LARGO, fire=LARGO)
    assert f("https://www.youtube.com/watch?v=1") == "" and llamados == ["directa"] and p.usados() == 0
