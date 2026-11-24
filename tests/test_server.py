"""Pruebas de la web: acceso, seguridad, investigaciones, exportación y consumo (sin red ni Gemini)."""
import io

import pytest
from fastapi.testclient import TestClient

from core.config import Settings
from core.db import DB
from server.auth import hash_clave, verificar_clave
from server.main import create_app
from test_core import FakeLLM, fake_fetch, fake_search

H = {"X-Requested-With": "investigador"}
PERFILES = ("Esteban", "Nicolas", "Jorge", "Persona 4")


@pytest.fixture
def entorno(tmp_path):
    cfg = Settings(gemini_api_key="clave-falsa", db_path=str(tmp_path / "w.db"), usuarios=PERFILES,
                   admin="Esteban", clave_admin="claveAdmin1", secret_key="s" * 40, model="m-ext",
                   model_verify="m-ext", max_empresas=5)
    db = DB(cfg.db_path)
    llm = FakeLLM()
    app = create_app(cfg, db=db, llm=llm, search=fake_search, fetch=fake_fetch, iniciar_cola=False)
    return TestClient(app), app, db, llm


def entrar(c, nombre="Esteban"):
    r = c.post("/api/ingresar", json={"usuario": nombre}, headers=H)
    assert r.status_code == 200, r.text
    return c


def como_admin(c):
    entrar(c, "Esteban")
    r = c.post("/api/admin/entrar", json={"clave": "claveAdmin1"}, headers=H)
    assert r.status_code == 200, r.text
    return c


def correr_cola(app):
    app.state.cola.correr_todo()


# ------------------------------------------------------------------ contraseñas
def test_hash_de_clave():
    h = hash_clave("mi-clave-larga")
    assert h.startswith("scrypt$") and "mi-clave" not in h
    assert verificar_clave("mi-clave-larga", h) and not verificar_clave("otra", h)
    assert hash_clave("x" * 8) != hash_clave("x" * 8)            # sal distinta cada vez


# ------------------------------------------------------------------ acceso
def test_se_entra_tocando_el_nombre_sin_contrasena(entorno):
    c, *_ = entorno
    assert c.get("/").status_code == 200 and "Investigador" in c.get("/").text
    assert c.get("/static/app.css").status_code == 200
    est = c.get("/api/estado").json()
    assert [p["nombre"] for p in est["perfiles"]] == list(PERFILES)
    assert [p["nombre"] for p in est["perfiles"] if p["admin"]] == ["Esteban"]
    for ruta in ("/api/yo", "/api/config", "/api/trabajos", "/api/consumo", "/api/registro"):
        assert c.get(ruta).status_code == 401, ruta          # hay que elegir perfil primero
    entrar(c, "Nicolas")
    yo = c.get("/api/yo").json()
    assert yo["usuario"] == "Nicolas" and not yo["admin"] and not yo["puede_admin"]
    for ruta in ("/api/config", "/api/trabajos", "/api/consumo", "/api/registro"):
        assert c.get(ruta).status_code == 200, ruta           # el uso y la información son de todos
    c.post("/api/salir", headers=H)
    assert c.get("/api/yo").status_code == 401


def test_perfil_inexistente_y_peticion_sin_cabecera(entorno):
    c, *_ = entorno
    assert c.post("/api/ingresar", json={"usuario": "Intruso"}, headers=H).status_code == 404
    # sin la cabecera propia de la página (p. ej. un formulario de otro sitio) se rechaza
    assert c.post("/api/ingresar", json={"usuario": "Esteban"}).status_code == 403


def test_cabeceras_de_seguridad_y_sin_indexar(entorno):
    c, *_ = entorno
    r = c.get("/api/estado")
    assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert "Disallow: /" in c.get("/robots.txt").text


def test_modo_admin_solo_para_esteban_y_con_contrasena(entorno):
    c, *_ = entorno
    entrar(c, "Nicolas")
    assert c.post("/api/admin/entrar", json={"clave": "claveAdmin1"}, headers=H).status_code == 403
    c.post("/api/salir", headers=H)
    entrar(c, "Esteban")
    yo = c.get("/api/yo").json()
    assert yo["puede_admin"] and not yo["admin"] and yo["admin_configurado"]
    assert c.get("/api/admin").status_code == 403                # Esteban sin contraseña es un perfil normal
    assert c.post("/api/admin/entrar", json={"clave": "mala"}, headers=H).status_code == 401
    assert c.post("/api/admin/entrar", json={"clave": "claveAdmin1"}, headers=H).status_code == 200
    assert c.get("/api/yo").json()["admin"] and c.get("/api/admin").status_code == 200
    c.post("/api/admin/salir", headers=H)
    assert not c.get("/api/yo").json()["admin"] and c.get("/api/admin").status_code == 403
    # salir del perfil también quita el modo admin
    como_admin(c)
    c.post("/api/salir", headers=H)
    entrar(c, "Esteban")
    assert not c.get("/api/yo").json()["admin"]


def test_bloqueo_del_modo_admin_tras_cinco_intentos(entorno):
    c, *_ = entorno
    entrar(c, "Esteban")
    for _ in range(5):
        c.post("/api/admin/entrar", json={"clave": "incorrecta"}, headers=H)
    r = c.post("/api/admin/entrar", json={"clave": "claveAdmin1"}, headers=H)
    assert r.status_code == 429 and "min" in r.json()["detail"]


def test_sin_clave_admin_usa_la_que_ya_tenia_guardada(tmp_path):
    cfg = Settings(gemini_api_key="x", db_path=str(tmp_path / "g.db"), usuarios=PERFILES, secret_key="s" * 40)
    db = DB(cfg.db_path)
    c = entrar(TestClient(create_app(cfg, db=db, llm=FakeLLM(), search=fake_search, fetch=fake_fetch,
                                     iniciar_cola=False)))
    r = c.post("/api/admin/entrar", json={"clave": "lo-que-sea"}, headers=H)
    assert r.status_code == 409 and "CLAVE_ADMIN" in r.json()["detail"]
    db.guardar_usuario("Esteban", clave_hash=hash_clave("laDeAntes1"))       # contraseña de la versión anterior
    assert c.post("/api/admin/entrar", json={"clave": "laDeAntes1"}, headers=H).status_code == 200


def test_lo_sensible_es_solo_del_admin(entorno):
    c, *_ = entorno
    entrar(c, "Jorge")
    assert c.put("/api/modelos", json={"modelo": "gemini-x"}, headers=H).status_code == 403
    assert c.put("/api/limites", json={"tokens": 5, "llamadas": 5}, headers=H).status_code == 403
    assert c.get("/api/modelos-clave").status_code == 403
    assert c.put("/api/admin/columnas/perfil", json={"columnas": []}, headers=H).status_code == 403


# ------------------------------------------------------------------ configuración
def test_config_tiene_los_tres_bloques_y_sus_campos(entorno):
    c, *_ = entorno
    entrar(c)
    cfg = c.get("/api/config").json()
    assert [b["id"] for b in cfg["bloques"]] == ["perfil", "grupo", "infra"]
    perfil = cfg["bloques"][0]
    assert [x["key"] for x in perfil["campos"]] == ["nombre", "pais", "tipo_id", "numero_id"]
    assert cfg["bloques"][1]["matriz_es_clave"] and not cfg["bloques"][2]["matriz_es_clave"]
    infra = cfg["bloques"][2]
    assert infra["hoja"] == "Infraestructura" and len(infra["columnas"]) == 14
    assert [x["key"] for x in infra["campos"]] == ["nombre", "pais", "numero_id", "industria"]
    assert "casa matriz directa" in infra["campos"][0]["label"] and infra["campos"][0]["encabezado"] == "NOMBRE CASA MATRIZ"
    assert [c["key"] for c in infra["columnas"] if c["sugerida"]] == ["activos", "ndt"]
    grupo = cfg["bloques"][1]
    assert {x["grupo"] for x in grupo["campos"]} == {"empresa", "matriz", "global"}
    assert len(grupo["columnas"]) == 23 and len(perfil["columnas"]) == 18


def test_el_modelo_lo_elige_el_admin_para_todo_el_equipo(entorno):
    c, app, db, _ = entorno
    entrar(c, "Jorge")
    assert c.get("/api/yo").json()["modelos"]["modelo"] == "m-ext"
    c.post("/api/salir", headers=H)
    como_admin(c)
    r = c.put("/api/modelos", json={"modelo": "gemini-x", "modelo_verif": "gemini-y"}, headers=H)
    assert r.json() == {"modelo": "gemini-x", "modelo_verif": "gemini-y"}
    c.post("/api/salir", headers=H)
    entrar(c, "Jorge")
    assert c.get("/api/yo").json()["modelos"]["modelo"] == "gemini-x"        # vale para todos
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [{"nombre": "X", "pais": "Perú"}]}).json()["id"]
    assert db.trabajo(id_)["entrada"]["modelo"] == "gemini-x"


def test_admin_quita_renombra_mueve_y_agrega_columnas(entorno):
    c, app, db, _ = entorno
    como_admin(c)
    adm = c.get("/api/admin").json()
    cols = adm["columnas"]["infra"]
    assert len(cols) == 14 and all(x["activa"] for x in cols)
    keys = [x["key"] for x in cols]
    # quitar «activos», renombrar «fuentes», poner «ciudad» de primera y agregar una vacía al final
    nueva = [x for x in cols if x["key"] == "ciudad"] + [x for x in cols if x["key"] != "ciudad"]
    for x in nueva:
        if x["key"] == "activos":
            x["activa"] = False
        if x["key"] == "fuentes":
            x["label"] = "Links"
    nueva.append({"key": "vacia_1", "label": "Comentario comercial", "activa": True})
    nueva.append({"key": "inventada", "label": "No vale", "activa": True})    # no existe: se ignora
    r = c.put("/api/admin/columnas/infra", json={"columnas": nueva}, headers=H)
    assert r.status_code == 200
    guardadas = r.json()["columnas"]
    assert [x["key"] for x in guardadas][0] == "ciudad" and "inventada" not in [x["key"] for x in guardadas]
    assert next(x for x in guardadas if x["key"] == "fuentes")["original"] == "Fuentes"
    # la web, la tabla y la exportación usan las columnas nuevas
    infra = next(b for b in c.get("/api/config").json()["bloques"] if b["id"] == "infra")
    labels = [x["label"] for x in infra["columnas"]]
    assert labels[0] == "Ciudad" or labels[0].lower().startswith("ciudad")
    assert "Links" in labels and labels[-1] == "Comentario comercial" and len(labels) == 14
    assert not any(x["key"] == "activos" for x in infra["columnas"])
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}]}).json()["id"]
    correr_cola(app)
    tsv = c.get(f"/api/trabajos/{id_}/exportar?formato=tsv&encabezados=1").json()["texto"].split("\n")
    enc = tsv[0].split("\t")
    assert enc[-1] == "Comentario comercial" and "Links" in enc and len(enc) == 14
    assert all(len(l.split("\t")) == 14 for l in tsv) and tsv[1].endswith("\t")   # la vacía va vacía
    # no se puede dejar la hoja sin columnas, y se puede volver a lo original
    todas_off = [{**x, "activa": False} for x in guardadas]
    assert c.put("/api/admin/columnas/infra", json={"columnas": todas_off}, headers=H).status_code == 400
    r = c.post("/api/admin/columnas/infra/restaurar", headers=H).json()["columnas"]
    assert [x["key"] for x in r] == keys and all(x["activa"] for x in r)
    assert c.put("/api/admin/columnas/plantas", json={"columnas": nueva}, headers=H).status_code == 404


# ------------------------------------------------------------------ investigaciones
def test_investigacion_completa_de_infraestructura(entorno):
    c, app, db, llm = entorno
    entrar(c)
    r = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú", "id_tipo": "RUC", "id_num": "20123456789",
         "industria": "Energía"}]})
    assert r.status_code == 200
    id_ = r.json()["id"]
    t = c.get(f"/api/trabajos/{id_}").json()
    assert t["estado"] == "en_cola" and t["puede_cancelar"]
    correr_cola(app)
    t = c.get(f"/api/trabajos/{id_}").json()
    assert t["estado"] == "listo" and t["hechos"] == 1 and t["hoja"] == "Infraestructura"
    filas = t["resultados"][0]["filas"]
    assert {f["tipo_infra"] for f in filas} == {"Subestación", "Central hidroeléctrica", "Planta"}
    assert t["destacadas"][0] == "tipo_infra" and any(c["sugerida"] for c in t["columnas"])
    assert t["resultados"][0]["uso"]["tokens"] == 300
    assert any("buscando fuentes" in m["msg"] for m in t["progreso"])
    lista = c.get("/api/trabajos").json()["trabajos"]
    assert lista[0]["id"] == id_ and lista[0]["filas"] == 3 and lista[0]["por_revisar"] == 1


def test_grupo_acepta_la_casa_matriz_global(entorno):
    c, app, db, llm = entorno
    entrar(c)
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "grupo", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú", "matriz": "Grupo Andino Energía",
         "pais_matriz": "Chile", "id_matriz": "76123456-7", "matriz_global": "Mega Global Holdings",
         "pais_matriz_global": "España"}]}).json()["id"]
    entrada = db.trabajo(id_)["entrada"]["empresas"][0]
    assert entrada["matriz_global"] == "Mega Global Holdings" and entrada["pais_matriz"] == "Chile"
    correr_cola(app)
    fila = c.get(f"/api/trabajos/{id_}").json()["resultados"][0]["filas"][0]
    assert fila["matriz_global"] == "Mega Global Holdings" and fila["verificado"] == "SI"
    prompt = next(p for p in llm.prompts if "TAREA: GRUPO" in p)
    assert '"matriz_global"' not in prompt                             # ya se sabía


def test_no_se_inventa_el_pais_de_la_matriz(entorno):
    c, app, db, _ = entorno
    entrar(c)
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "grupo", "empresas": [
        {"nombre": "Empresa A", "pais": "Perú", "matriz": "Grupo X"}]}).json()["id"]
    assert db.trabajo(id_)["entrada"]["empresas"][0]["pais_matriz"] == ""


def test_solo_se_aceptan_los_campos_del_bloque(entorno):
    """Si en el formulario quedó una matriz de otra pantalla, Perfilamiento no la usa."""
    c, app, db, llm = entorno
    entrar(c)
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "perfil", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú", "matriz": "Algo Viejo"}]}).json()["id"]
    entrada = db.trabajo(id_)["entrada"]["empresas"][0]
    assert entrada["matriz"] == ""


def test_validaciones_al_crear(entorno):
    c, *_ = entorno
    entrar(c)
    assert c.post("/api/trabajos", headers=H, json={"bloque": "plantas", "empresas": [{"nombre": "X"}]}).status_code == 400
    assert c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": []}).status_code == 400
    muchas = [{"nombre": f"E{i}"} for i in range(6)]
    assert c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": muchas}).status_code == 400


def test_sin_clave_de_gemini_no_deja_lanzar(tmp_path):
    cfg = Settings(gemini_api_key="", db_path=str(tmp_path / "n.db"), usuarios=PERFILES, secret_key="s" * 40)
    app = create_app(cfg, db=DB(cfg.db_path), llm=FakeLLM(), search=fake_search, fetch=fake_fetch, iniciar_cola=False)
    c = entrar(TestClient(app))
    assert c.get("/api/yo").json()["clave_gemini"] is False
    r = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [{"nombre": "X", "pais": "Perú"}]})
    assert r.status_code == 503 and "GEMINI_API_KEY" in r.json()["detail"]


def test_cancelar_en_cola_y_permisos(entorno):
    c, app, db, _ = entorno
    entrar(c, "Esteban")
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "grupo", "empresas": [{"nombre": "X", "pais": "Perú"}]}).json()["id"]
    c.post("/api/salir", headers=H)
    entrar(c, "Jorge")
    assert c.post(f"/api/trabajos/{id_}/cancelar", headers=H).status_code == 403
    assert c.get(f"/api/trabajos/{id_}").json()["puede_cancelar"] is False
    c.post("/api/salir", headers=H)
    entrar(c, "Nicolas")
    id2 = c.post("/api/trabajos", headers=H, json={"bloque": "grupo", "empresas": [{"nombre": "Y", "pais": "Perú"}]}).json()["id"]
    c.post("/api/salir", headers=H)
    entrar(c, "Esteban")
    assert c.post(f"/api/trabajos/{id2}/cancelar", headers=H).status_code == 403   # sin modo admin, no
    assert c.post(f"/api/trabajos/{id_}/cancelar", headers=H).status_code == 200   # la suya, sí
    como_admin(c)
    assert c.post(f"/api/trabajos/{id2}/cancelar", headers=H).status_code == 200
    correr_cola(app)
    assert db.trabajo(id_)["estado"] == "cancelado" and db.trabajo(id2)["estado"] == "cancelado"


def test_varias_empresas_desde_tabla_pegada(entorno):
    c, app, *_ = entorno
    entrar(c)
    texto = "Nombre de Empresa\tPaís\tNOMBRE CASA MATRIZ\nEmpresa A\tPerú\tGrupo Andino Energía\nEmpresa B\tPerú\tGrupo Andino Energía\n"
    r = c.post("/api/tabla", headers=H, json={"bloque": "grupo", "texto": texto}).json()
    assert [e["nombre"] for e in r["empresas"]] == ["Empresa A", "Empresa B"] and r["avisos"] == []
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "grupo", "empresas": r["empresas"]}).json()["id"]
    correr_cola(app)
    t = c.get(f"/api/trabajos/{id_}").json()
    assert t["estado"] == "listo" and t["titulo"] == "Empresa A y 1 más"
    # la segunda empresa comparte casa matriz: sale de la caché
    assert [x["origen"] for x in t["resultados"]] == ["busqueda", "cache"]


def test_si_la_app_se_reinicia_sigue_donde_iba(tmp_path):
    cfg = Settings(gemini_api_key="x", db_path=str(tmp_path / "r.db"), usuarios=PERFILES, secret_key="s" * 40)
    db = DB(cfg.db_path)
    dos = [{"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}, {"nombre": "Empresa B", "pais": "Perú"}]
    db.crear_trabajo("a1", usuario="Esteban", bloque="infra", entrada={"empresas": dos}, total=2, titulo="A")
    db.crear_trabajo("b2", usuario="Jorge", bloque="infra", entrada={"empresas": dos[:1]}, total=1, titulo="B")
    db.actualizar_trabajo("a1", estado="corriendo", hechos=1, resultados=[{"empresa": dos[0], "filas": []}])
    app = create_app(cfg, db=db, llm=FakeLLM(), search=fake_search, fetch=fake_fetch, iniciar_cola=False)
    assert app.state.cola.pendientes() == ["a1", "b2"]
    assert "reinició" in db.trabajo("a1")["progreso"][-1]["msg"]
    app.state.cola.correr_todo()
    a1 = db.trabajo("a1")
    assert a1["estado"] == "listo" and a1["hechos"] == 2 and len(a1["resultados"]) == 2   # no repite la primera
    assert db.trabajo("b2")["estado"] == "listo"


def test_las_investigaciones_se_turnan_empresa_por_empresa(entorno):
    c, app, db, _ = entorno
    entrar(c, "Jorge")
    grande = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": f"Empresa {i}", "pais": "Perú"} for i in range(4)]}).json()["id"]
    c.post("/api/salir", headers=H)
    entrar(c, "Nicolas")
    chica = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}]}).json()["id"]
    t = c.get(f"/api/trabajos/{chica}").json()
    assert t["posicion"] == 1 and t["turnandose"] == 1
    cola = app.state.cola
    orden = []
    while cola.pendientes():
        id_ = cola._turnos.popleft()
        orden.append(id_)
        if cola.turno(id_):
            cola._turnos.append(id_)
    # la de una empresa termina en el segundo turno, no después de las cuatro de la grande
    assert orden[:3] == [grande, chica, grande] and orden.count(grande) == 4
    assert db.trabajo(chica)["estado"] == "listo" and db.trabajo(grande)["estado"] == "listo"


# ------------------------------------------------------------------ exportar
def test_exportar_en_tres_formatos(entorno):
    c, app, *_ = entorno
    entrar(c)
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú", "id_num": "20123456789"}]}).json()["id"]
    correr_cola(app)
    tsv = c.get(f"/api/trabajos/{id_}/exportar?formato=tsv&dudosas=0&encabezados=1").json()
    lineas = tsv["texto"].split("\n")
    assert tsv["filas"] == 2 and len(lineas) == 3 and lineas[0].startswith("Fecha Validación\tNúmero Identificación\t")
    assert "(sugerido por IA)" in tsv["texto"]
    sin_marca = c.get(f"/api/trabajos/{id_}/exportar?formato=tsv&ia=0").json()["texto"]
    assert "(sugerido por IA)" not in sin_marca
    x = c.get(f"/api/trabajos/{id_}/exportar?formato=xlsx")
    assert x.status_code == 200 and ".xlsx" in x.headers["content-disposition"]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(x.content))
    assert wb.sheetnames == ["Infraestructura", "Revisión"] and wb["Infraestructura"].max_row == 4
    v = c.get(f"/api/trabajos/{id_}/exportar?formato=csv")
    assert v.content.startswith(b"\xef\xbb\xbf") and "text/csv" in v.headers["content-type"]
    assert c.get(f"/api/trabajos/{id_}/exportar?formato=pdf").status_code == 400
    assert c.get("/api/trabajos/noexiste/exportar").status_code == 404


# ------------------------------------------------------------------ consumo
def test_consumo_del_equipo_por_persona_y_limites(entorno):
    c, app, *_ = entorno
    entrar(c, "Nicolas")
    c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [{"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}]})
    correr_cola(app)
    r = c.get("/api/consumo").json()
    assert r["equipo"]["tokens"] == 300 and r["mio"]["llamadas"] == 2
    assert [p["usuario"] for p in r["por_usuario"]] == list(PERFILES)
    assert next(p for p in r["por_usuario"] if p["usuario"] == "Nicolas")["tokens"] == 300
    assert 0 < r["segundos_para_reinicio"] <= 24 * 3600
    assert r["limites"] == {"tokens": 0, "llamadas": 0}
    c.post("/api/salir", headers=H)
    como_admin(c)
    assert c.put("/api/limites", json={"tokens": 1000000, "llamadas": 250}, headers=H).json() == {"tokens": 1000000, "llamadas": 250}
    assert c.get("/api/consumo").json()["limites"]["tokens"] == 1000000
    assert c.put("/api/limites", json={"tokens": -1, "llamadas": 0}, headers=H).status_code == 422


# ------------------------------------------------------------------ continuar, repetir y exportar varias
def test_continuar_una_investigacion_que_fallo(entorno):
    c, app, db, llm = entorno
    entrar(c, "Nicolas")
    dos = [{"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}, {"nombre": "Empresa B", "pais": "Perú"}]
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": dos}).json()["id"]
    # simula que Gemini cortó en la segunda empresa (con un resultado parcial)
    t = db.trabajo(id_)
    app.state.cola._turnos.clear()
    db.actualizar_trabajo(id_, estado="error", error="cuota", hechos=1,
                          resultados=[{"empresa": dos[0], "filas": [{"x": 1}]}, {"empresa": dos[1], "filas": []}])
    assert c.post(f"/api/trabajos/{id_}/reanudar", headers=H).status_code == 200
    t = db.trabajo(id_)
    assert t["estado"] == "en_cola" and len(t["resultados"]) == 1 and "continuó" in t["progreso"][-1]["msg"]
    correr_cola(app)
    t = db.trabajo(id_)
    assert t["estado"] == "listo" and t["hechos"] == 2 and len(t["resultados"]) == 2
    assert c.post(f"/api/trabajos/{id_}/reanudar", headers=H).status_code == 409      # ya terminó
    c.post("/api/salir", headers=H)
    entrar(c, "Jorge")
    db.actualizar_trabajo(id_, estado="error")
    assert c.post(f"/api/trabajos/{id_}/reanudar", headers=H).status_code == 403      # no es suya


def test_repetir_sin_lo_guardado(entorno):
    c, app, db, _ = entorno
    entrar(c)
    id_ = c.post("/api/trabajos", headers=H, json={"bloque": "infra", "empresas": [
        {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}]}).json()["id"]
    correr_cola(app)
    nuevo = c.post(f"/api/trabajos/{id_}/repetir", json={"forzar": True}, headers=H).json()["id"]
    t = db.trabajo(nuevo)
    assert nuevo != id_ and t["entrada"]["forzar"] is True and t["entrada"]["empresas"][0]["nombre"].startswith("Empresa")
    correr_cola(app)
    assert c.get(f"/api/trabajos/{nuevo}").json()["resultados"][0]["origen"] == "busqueda"   # no usó la caché


def test_un_excel_con_varias_investigaciones(entorno):
    c, app, *_ = entorno
    entrar(c)
    e = {"nombre": "Empresa Eléctrica Norte S.A.C.", "pais": "Perú"}
    ids = [c.post("/api/trabajos", headers=H, json={"bloque": b, "empresas": [e]}).json()["id"]
           for b in ("infra", "perfil", "infra")]
    correr_cola(app)
    r = c.get(f"/api/exportar?ids={','.join(ids)}")
    assert r.status_code == 200 and "investigaciones_" in r.headers["content-disposition"]
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(r.content))
    assert wb.sheetnames == ["Perfilamiento Empresa", "Infraestructura", "Revisión"]
    assert wb["Infraestructura"].max_row == 1 + 6 and wb["Perfilamiento Empresa"].max_row == 2
    assert c.get("/api/exportar?ids=").status_code == 400
    assert c.get("/api/exportar?ids=noexiste").status_code == 404


def test_la_pagina_lleva_la_huella_de_sus_archivos(entorno):
    c, *_ = entorno
    build = c.get("/api/estado").json()["build"]
    html = c.get("/").text
    assert len(build) == 12 and f"/static/app.js?v={build}" in html and f"/static/app.css?v={build}" in html


def test_consumo_muestra_buscadores_y_creditos_de_firecrawl(entorno):
    c, app, *_ = entorno
    entrar(c, "Nicolas")
    b = c.get("/api/consumo").json()["buscador"]
    assert b["firecrawl"] is False and b["tope_mes"] == 0 and b["usados_mes"] == 0
    assert "DuckDuckGo" in b["busqueda"]


# ------------------------------------------------------------------ casa matriz asumida: confirmar antes de exportar
def _perfil_con_matriz_propia(db, id_="p1"):
    fila = {"nombre": "Novacero S.A.", "razon_social": "Novacero S.A.", "pais": "Ecuador", "tipo_id": "RUC",
            "numero_id": "0590038601001", "matriz": "Novacero S.A.", "pais_matriz": "Ecuador",
            "tipo_id_matriz": "RUC", "id_matriz": "0590038601001", "perfilamiento": "Incompleto",
            "_pedidos": [], "_verificacion": "dudoso", "_motivo": "matriz: asumida",
            "_campos_detalle": {"matriz": {"valor": "Novacero S.A.", "fuente_id": "", "cita": "", "url": "",
                                           "veredicto": "dudoso", "propia": True, "motivo": "asumida"}}}
    db.crear_trabajo(id_, usuario="Esteban", bloque="perfil", entrada={"empresas": []}, total=1, titulo="Novacero")
    db.actualizar_trabajo(id_, estado="terminado", hechos=1,
                          resultados=[{"empresa": {"nombre": "Novacero S.A."}, "filas": [fila], "descartadas": []}])


def test_no_se_exporta_un_perfil_con_matriz_asumida_hasta_confirmarla(entorno):
    c, app, db, _ = entorno
    entrar(c)
    _perfil_con_matriz_propia(db)
    for formato in ("tsv", "csv", "xlsx"):
        r = c.get(f"/api/trabajos/p1/exportar?formato={formato}")
        assert r.status_code == 409 and "Novacero S.A." in r.json()["detail"], formato
    assert c.get("/api/exportar?ids=p1").status_code == 409
    r = c.post("/api/trabajos/p1/matriz", json={"empresa": "novacero s.a.", "propia": True}, headers=H)
    assert r.status_code == 200 and r.json()["confirmadas"] == 1
    assert c.get("/api/trabajos/p1/exportar?formato=tsv").status_code == 200
    fila = c.get("/api/trabajos/p1").json()["resultados"][0]["filas"][0]
    det = fila["_campos_detalle"]["matriz"]
    assert det["veredicto"] == "confirmado" and det["origen"] == "persona" and det["confirmado_por"] == "Esteban"
    assert not det.get("propia") and fila["_verificacion"] == "confirmado" and fila["matriz"] == "Novacero S.A."
    assert "REVISAR" not in fila["observaciones"]


def test_se_puede_escribir_otra_casa_matriz_y_cambiarla_despues(entorno):
    c, app, db, _ = entorno
    entrar(c)
    _perfil_con_matriz_propia(db)
    r = c.post("/api/trabajos/p1/matriz", headers=H, json={"empresa": "Novacero S.A.", "propia": False,
                                                          "matriz": " Carulen   SA ", "pais": "Uruguay",
                                                          "id_num": "217488510012"})
    assert r.status_code == 200
    fila = c.get("/api/trabajos/p1").json()["resultados"][0]["filas"][0]
    assert (fila["matriz"], fila["pais_matriz"], fila["id_matriz"]) == ("Carulen SA", "Uruguay", "217488510012")
    assert fila["tipo_id_matriz"] == "No encontrado"           # no lo dio la persona: no se inventa
    r = c.post("/api/trabajos/p1/matriz", headers=H, json={"empresa": "Novacero S.A.", "propia": True})
    assert r.status_code == 200                                # «Cambiar» después de confirmar
    assert c.get("/api/trabajos/p1").json()["resultados"][0]["filas"][0]["matriz"] == "Novacero S.A."


def test_confirmar_matriz_valida_los_datos(entorno):
    c, app, db, _ = entorno
    entrar(c)
    _perfil_con_matriz_propia(db)
    sin_nombre = c.post("/api/trabajos/p1/matriz", headers=H, json={"empresa": "Novacero S.A.", "propia": False})
    assert sin_nombre.status_code == 400
    otra = c.post("/api/trabajos/p1/matriz", headers=H, json={"empresa": "Otra S.A.", "propia": True})
    assert otra.status_code == 404
    assert c.get("/api/trabajos/p1").json()["resultados"][0]["filas"][0]["_campos_detalle"]["matriz"]["propia"]
