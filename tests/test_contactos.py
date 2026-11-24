"""Pruebas de la búsqueda de contactos con Apollo (sin red: Apollo simulado)."""
import io

import pytest
from fastapi.testclient import TestClient

from core import apollo as ap
from core.config import Settings
from core.db import DB
from server.main import create_app
from test_core import FakeLLM, fake_fetch, fake_search

H = {"X-Requested-With": "investigador"}
PERFILES = ("Esteban", "Nicolas", "Jorge", "Persona 4")

CARGOS = ["Gerente General", "Gerente Comercial", "Jefe de Recursos Humanos", "Analista de Calidad",
          "Jefe de Mantenimiento", "Supervisor de Operaciones", "Guardia de seguridad", "Ingeniero de Proyectos",
          "Asistente de Gerencia Comercial", "Jefe de Contabilidad"] + [f"Jefe de Planta {i}" for i in range(12)]

# Filas tal como vienen del Excel del perfilamiento (sin encabezados).
FILAS = [
    '001\tNOVACERO S.A\t1983\t8360\tActivo\tC2410.22\tFabricación de barras\tMetalurgica\thttps://www.novacero.com\tPanamericana Sur Km. 14\tPichincha\tQuito\thttps://www.novacero.com\tNOVACERO S.A. | LinkedIn\tBussines Number\t590038601001\tEcuador\tRUC\t0590038601001\tNOVACERO S.A\t1983\tActivo\tcompleto\tCampos no encontrados: 0\tFundada 1973.',
    'Acería del Ecuador C.A. Adelca\tEcuador\tRUC\t1790004724001\tACERIA DEL ECUADOR C.A. ADELCA\t1963\t2\tActivo\tC2410.25\tFabricación\tMetalurgica\thttps://www.adelca.com\tCalle del Establo 50\tPichincha\tQuito (Cumbayá)\thttps://www.adelca.com\thttps://www.linkedin.com/company/adelcaecuador/?originalSubdomain=ec\tBussines Number\t1790004724001\tEcuador\tRUC\t1790004724001\tACERIA DEL ECUADOR C.A. ADELCA\t1963\tActivo\tcompleto\tCampos no encontrados: 0\tCabeza del Grupo Adelca.',
    'Ecuadpremex S.A.\tEcuador\tRUC\t1791968891001\tECUADPREMEX S.A.\t2004\t152400\tActivo\tC1080.02\tPremezclas\tManufactura\thttps://ecuador.premexcorp.com\tAv. Pampite N133\tPichincha\tQuito\thttps://ecuador.premexcorp.com\tNo encontrado\tBussines Number\t1791968891001\tColombia\tNIT\t890922549-7\tPREMEX S.A.\t1979\tActivo\tcompleto\tCampos no encontrados: 1\tFilial de Premex.',
    'Procesadora Y Exportadora De Camaron Procamaronex C. Ltda.\tEcuador\tRUC\t0992838795001\tPROCESADORA Y EXPORTADORA DE CAMARON PROCAMARONEX C. LTDA.\t2013\t174221\tActivo\tA0321.02\tCamarón\tManufactura - Camarones\tNo encontrado\tParque Industrial Pascuales\tGuayas\tGuayaquil\thttps://www.linkedin.com/company/procamaronex/?originalSubdomain=ec\tNo encontrado\tBussines Number\t0992838795001\tEcuador\tRUC\t993360112001\tHOLDING DIOS.MAR CIA. LTDA.\t2021\tActivo\tcompleto\tCampos no encontrados: 2\tPlanta 6792.',
    'Autoridad Portuaria de Esmeraldas (APE)\tEcuador\tRUC\t0860010120001\tAUTORIDAD PORTUARIA DE ESMERALDAS\t1971\tN/A (entidad pública)\tActivo\tO8411\tPuertos\tPuertos\thttps://www.gob.ec/ape\tAv. Jaime Roldós\tEsmeraldas\tEsmeraldas\thttps://www.gob.ec/ape\thttps://www.linkedin.com/in/autoridad-esmeraldas-b16233141/\tBussines Number\t0860010120001\tEcuador\tRUC\t0860010120001\tAUTORIDAD PORTUARIA DE ESMERALDAS\t1971\tActivo\tcompleto\tCampos no encontrados: 0\tEntidad pública.',
]


class FakeApollo:
    api_key = "clave-falsa"

    def __init__(self):
        self.revelados, self.org_busquedas, self.fallar_revelar = [], 0, False
        self.guardados, self.fallar_cruce, self.palabras_guardados = [], False, None

    DIRECTORIO = [
        {"id": "oa", "nombre": "Adelca", "dominio": "adelca.com", "linkedin": "http://www.linkedin.com/company/adelcaecuador"},
        {"id": "org1", "nombre": "Otra", "dominio": "", "linkedin": ""},
        {"id": "pk1", "nombre": "Pinturas Krema", "dominio": "krema.ec", "linkedin": ""},
        {"id": "pk2", "nombre": "Pinturas Unidas", "dominio": "unidas.ec", "linkedin": ""},
        {"id": "co1", "nombre": "Cementos Andinos", "dominio": "andinos.co", "linkedin": "", "pais": "Colombia"},
        {"id": "ec1", "nombre": "Cementos Andinos", "dominio": "andinos.ec", "linkedin": "", "pais": "Ecuador"},
    ]

    def buscar_organizaciones(self, nombre, pais=""):
        self.org_busquedas += 1
        self.nombres_probados = getattr(self, "nombres_probados", []) + [nombre]
        t = ap.norm(nombre)
        self.paises = getattr(self, "paises", []) + [pais]
        return [dict({"pais": ""}, ubicacion="Quito", empleados=10, **o) for o in self.DIRECTORIO
                if any(w in ap.norm(o["nombre"]) for w in t.split() if len(w) > 3)]

    def buscar_personas(self, *, dominio="", org_id="", pais=""):
        self.ultima_busqueda = {"dominio": dominio, "org_id": org_id, "pais": pais}
        return [{"id": f"p{i}", "first_name": f"Nombre{i}", "cargo": c, "empresa_apollo": "Acme"}
                for i, c in enumerate(CARGOS)], len(CARGOS)

    def contactos_guardados(self, palabras, max_paginas=5):
        self.palabras_guardados = palabras
        if self.fallar_cruce:
            raise ap.ApolloError("Apollo está limitando las consultas por minuto.", 429)
        return self.guardados

    def revelar(self, ids):
        if self.fallar_revelar:
            raise ap.ApolloError("Apollo está limitando", 429, parcial={ids[0]: {"correo": "x@a.com", "estado_correo": "verified"}})
        self.revelados += ids
        out = {}
        for i in ids:
            n = int(i[1:])
            out[i] = None if n == 7 else {
                "first_name": f"Nombre{n}", "last_name": f"Apellido{n}", "nombre": f"Nombre{n} Apellido{n}",
                "cargo": CARGOS[n], "correo": f"n{n}@acme.com", "estado_correo": "verified" if n != 5 else "guessed",
                "linkedin": f"https://linkedin.com/in/n{n}", "ciudad": "Quito", "departamento": "Pichincha",
                "pais": "Ecuador", "celular": ""}
        return out


@pytest.fixture
def entorno(tmp_path):
    cfg = Settings(gemini_api_key="g", db_path=str(tmp_path / "c.db"), usuarios=PERFILES, admin="Esteban",
                   clave_admin="claveAdmin1", secret_key="s" * 40, apollo_tope_dia=100)
    db = DB(cfg.db_path)
    fa = FakeApollo()
    app = create_app(cfg, db=db, llm=FakeLLM(), search=fake_search, fetch=fake_fetch, iniciar_cola=False, apollo=fa)
    c = TestClient(app)
    assert c.post("/api/ingresar", json={"usuario": "Nicolas"}, headers=H).status_code == 200
    return c, db, fa


def admin(c):
    c.post("/api/ingresar", json={"usuario": "Esteban"}, headers=H)
    assert c.post("/api/admin/entrar", json={"clave": "claveAdmin1"}, headers=H).status_code == 200


# ------------------------------------------------------------------ reglas
def test_seleccion_de_cargos_prioriza_comerciales_altos_y_excluye_rrhh():
    cand = ap.preparar_candidatos([{"id": f"p{i}", "first_name": "x", "cargo": c} for i, c in enumerate(CARGOS)])
    orden = [c["cargo"] for c in cand]
    assert orden[:2] == ["Gerente General", "Gerente Comercial"]
    no = {c["cargo"]: c["motivo"] for c in cand if not c["recomendado"]}
    assert set(no) == {"Jefe de Recursos Humanos", "Analista de Calidad", "Guardia de seguridad",
                       "Asistente de Gerencia Comercial", "Jefe de Contabilidad"}
    assert no["Jefe de Contabilidad"] == "Contabilidad o finanzas"
    assert sum(c["sugerido"] for c in cand) == 15
    assert orden.index("Jefe de Contabilidad") > orden.index("Ingeniero de Proyectos")   # poco útil va al final


@pytest.mark.parametrize("cargo,area,role", [
    ("Jefe Unidad Ingeniería y Análisis", "Engineering Department / Architecture", "Decision Maker"),
    ("Gerente de Distribución y Comercial", "Commercial / Marketing / Communication", "Decision Maker"),
    ("Supervisor de Mantenimiento", "Maintenance", "Some Influence"),
    ("Jefe Corporativo de Logística (e)", "Purchasing", "Decision Maker"),
    ("Ing. Electricista", "Engineering Department / Architecture", "Some Influence"),
    ("Gerente General", "C - Level Executive", "Decision Maker"),
    ("Analista de Calidad", "Quality", "No Influence"),
])
def test_area_y_role(cargo, area, role):
    assert ap.clasificar_area(cargo) == area and ap.clasificar_role(cargo) == role


def test_leer_empresas_del_perfilamiento():
    empresas, omitidas = ap.leer_empresas("\n".join(FILAS))
    por_ruc = {e["ruc"]: e for e in empresas}
    assert omitidas == ["ECUADPREMEX S.A."]                                   # sin LinkedIn: se avisa
    assert por_ruc["1791968891001"]["linkedin"] == ""                         # pero igual entra
    assert por_ruc["0590038601001"]["razon_social"] == "NOVACERO S.A" and por_ruc["0590038601001"]["web"] == "novacero.com"
    assert por_ruc["1790004724001"]["razon_social"] == "ACERIA DEL ECUADOR C.A. ADELCA"
    assert por_ruc["1790004724001"]["linkedin"].startswith("https://www.linkedin.com/company/adelca")
    assert por_ruc["0992838795001"]["web"] == ""                              # su web era el LinkedIn
    assert por_ruc["0860010120001"]["web"] == ""                              # gob.ec es de todo el gobierno
    assert all(e["pais"] == "Ecuador" for e in empresas)


def test_leer_empresas_con_encabezados():
    texto = "Razón social\tRUC\tSitio web\tLinkedIn\nACME S.A.\t1790000000001\twww.acme.com.ec\thttps://linkedin.com/company/acme\nOTRA\t1790000000002\t\t"
    empresas, omitidas = ap.leer_empresas(texto)
    assert [e["web"] for e in empresas] == ["acme.com.ec", ""] and omitidas == ["OTRA"]


# ------------------------------------------------------------------ flujo en la web
def buscar(c, **extra):
    datos = {"razon_social": "ACME S.A.", "ruc": "1790000000001", "pais": "Ecuador", "web": "acme.com", **extra}
    r = c.post("/api/contactos/buscar", json=datos, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def test_buscar_revisar_confirmar_y_exportar(entorno):
    c, db, fa = entorno
    r = buscar(c)
    assert r["estado"] == "revision" and r["n_candidatos"] == len(CARGOS) and fa.org_busquedas == 0
    assert all(x["cargo"] for x in r["candidatos"]) and not fa.revelados          # buscar no revela nada
    assert c.get("/api/consumo").json()["apollo"]["hoy"] == 0

    # repetir la búsqueda no vuelve a llamar a Apollo
    assert buscar(c)["existente"] is True

    ids = ["p0", "p1", "p4", "p5", "p7", "p2"]          # p2 (RRHH) lo marca el revisor a mano: se respeta
    r = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ids}, headers=H).json()
    assert r["estado"] == "confirmada" and r["gastados"] == 5            # p7 no lo encontró Apollo: no cobra
    assert [x["first_name"] for x in r["contactos"]] == ["Nombre0", "Nombre1", "Nombre4", "Nombre2"]
    assert {d["motivo"] for d in r["descartados"]} == {"Correo guessed, no verificado", "Apollo no lo encontró"}
    f = r["contactos"][0]
    assert (f["area"], f["role"], f["plataforma"], f["salesforce"], f["last_name"], f["nombre"]) == \
           ("C - Level Executive", "Decision Maker", "Apollo", "", "Apellido0", "Nombre0 Apellido0")
    assert f["linkedin"] == "https://linkedin.com/in/n0" and f["ruc"] == "1790000000001"
    assert f["celular"] == "No encontrado" and f["estatus"] == "Correo verificado"
    uso = c.get("/api/consumo").json()["apollo"]
    assert uso["hoy"] == 5 and uso["mes"] == 5
    assert {p["usuario"]: p["creditos"] for p in uso["por_usuario"]}["Nicolas"] == 5

    # corregir AREA/ROLE
    assert c.put(f"/api/contactos/{r['id']}/contacto/0", json={"area": "Quality", "role": "Some Influence"},
                 headers=H).status_code == 200
    assert c.put(f"/api/contactos/{r['id']}/contacto/0", json={"area": "Inventada", "role": "Some Influence"},
                 headers=H).status_code == 400

    # otra empresa con una persona ya revelada: no se vuelve a pagar
    r2 = buscar(c, razon_social="OTRA S.A.", ruc="1790000000002", web="", nombre_busqueda="Otra")
    assert fa.org_busquedas == 1 and r2["org"].startswith("Por nombre") and r2["org_info"]["nombre"] == "Otra"
    assert next(x for x in r2["candidatos"] if x["id"] == "p0")["revelado"] is True
    r2 = c.post(f"/api/contactos/{r2['id']}/confirmar", json={"ids": ["p0", "p6"]}, headers=H).json()
    assert r2["gastados"] == 1 and fa.revelados.count("p0") == 1

    tsv = c.get("/api/contactos-exportar?formato=tsv&encabezados=1").json()
    lineas = tsv["texto"].split("\n")
    assert lineas[0].split("\t") == [lbl for _, lbl in ap.COLUMNAS] and tsv["filas"] == 6
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(c.get("/api/contactos-exportar").content))
    assert wb.sheetnames == ["Contactos", "Descartados"]
    assert [x.value for x in wb["Contactos"][1]][:6] == ["Fecha Validación", "PLATAFORMA", "RAZON SOCIAL EMPRESA",
                                                        "Si O ACTUALIZADOS EN SALESFORCE", "RUC", "AREA"]
    assert wb["Contactos"].cell(2, 6).value == "Quality"                  # la corrección quedó
    solo = c.get(f"/api/contactos-exportar?formato=tsv&ids={r2['id']}").json()
    assert solo["filas"] == 2


def test_confirmar_respeta_tope_maximo_y_solo_admin(entorno):
    c, db, fa = entorno
    r = buscar(c)
    muchos = [f"p{i}" for i in range(16)]
    assert c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": muchos}, headers=H).status_code == 422
    admin(c)
    assert c.put("/api/contactos-ajustes", json={"tope_dia": 3, "solo_admin": False, "precio_credito": 0.1},
                 headers=H).json()["tope_dia"] == 3
    c.post("/api/ingresar", json={"usuario": "Jorge"}, headers=H)
    res = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0", "p1", "p4", "p6"]}, headers=H)
    assert res.status_code == 409 and "Quedan 3" in res.json()["detail"] and not fa.revelados
    assert c.put("/api/contactos-ajustes", json={"tope_dia": 0, "solo_admin": True}, headers=H).status_code == 403
    admin(c)
    c.put("/api/contactos-ajustes", json={"tope_dia": 0, "solo_admin": True}, headers=H)
    c.post("/api/ingresar", json={"usuario": "Jorge"}, headers=H)
    assert c.get("/api/contactos").json()["puede_confirmar"] is False
    assert c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0"]}, headers=H).status_code == 403


def test_si_apollo_falla_a_mitad_se_guarda_lo_pagado(entorno):
    c, db, fa = entorno
    r = buscar(c)
    fa.fallar_revelar = True
    res = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0", "p1"]}, headers=H)
    assert res.status_code == 429
    assert c.get("/api/consumo").json()["apollo"]["hoy"] == 1
    fa.fallar_revelar = False
    r = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0", "p1"]}, headers=H).json()
    assert r["gastados"] == 1 and fa.revelados == ["p1"]                     # p0 ya estaba pagado


def test_empresa_no_encontrada_y_borrar(entorno):
    c, db, fa = entorno
    res = c.post("/api/contactos/buscar", json={"razon_social": "NoExiste S.A.", "web": ""}, headers=H)
    assert res.status_code == 404 and "sitio web" in res.json()["detail"] and "«NoExiste»" in res.json()["detail"]
    r = buscar(c)
    assert c.delete(f"/api/contactos/{r['id']}", headers=H).status_code == 200
    assert c.get("/api/contactos").json()["empresas"] == []


def test_cliente_apollo_mensajes(monkeypatch):
    class Resp:
        def __init__(self, code, data=None, text=""):
            self.status_code, self._d, self.text = code, data or {}, text
        def json(self):
            return self._d

    class Ses:
        def __init__(self, resps):
            self.resps, self.cuerpos = list(resps), []
        def post(self, url, json, timeout, headers):
            self.cuerpos.append((url, json))
            return self.resps.pop(0)

    with pytest.raises(ap.ApolloError, match="master key"):
        ap.Apollo("k", sesion=Ses([Resp(403)])).buscar_personas(dominio="a.com")
    ses = Ses([Resp(200, {"people": [{"id": 1, "first_name": "Ana", "title": " Jefe  de Calidad ",
                                       "organization": {"name": "Acme"}}], "total_entries": 1})])
    personas, total = ap.Apollo("k", sesion=ses).buscar_personas(dominio="a.com")
    assert personas == [{"id": "1", "first_name": "Ana", "cargo": "Jefe de Calidad", "empresa_apollo": "Acme",
                         "org_id": ""}]
    assert ses.cuerpos[0][1]["contact_email_status"] == ["verified"] and "person_locations" not in ses.cuerpos[0][1]
    ses = Ses([Resp(200, {"matches": [{"id": "1", "first_name": "Ana", "last_name": "Ríos", "name": "Ana Ríos",
                                       "email": "a@acme.com", "email_status": "verified",
                                       "phone_numbers": [{"type": "mobile", "sanitized_number": "+593999"}]}, None]})])
    out = ap.Apollo("k", sesion=ses).revelar(["1", "2"])
    assert out["1"]["celular"] == "+593999" and out["1"]["nombre"] == "Ana Ríos" and out["2"] is None
    with pytest.raises(ap.ApolloError, match="Falta la clave"):
        ap.Apollo("").buscar_personas(dominio="a.com")


# ------------------------------------------------------------------ encontrar la empresa sin sitio web
def test_variantes_de_nombre():
    e = {"razon_social": "ACERIA DEL ECUADOR C.A. ADELCA", "linkedin": "https://www.linkedin.com/company/adelcaecuador/?x=1",
         "nombres": ["Acería del Ecuador C.A. Adelca"]}
    v = ap.variantes_nombre(e)
    assert "adelca" in [ap.norm(x) for x in v] and len(v) <= 4
    assert ap.sin_sufijos("EMPACADORA BILBO S.A. BILBOSA") == "EMPACADORA BILBO BILBOSA"
    assert ap.sin_sufijos("BIOALIMENTAR CIA. LTDA.") == "BIOALIMENTAR"
    assert ap.sin_sufijos("EXTRACTORA EPACEM S.A. EN LIQUIDACION") == "EXTRACTORA EPACEM"


def test_nombres_alternos_al_pegar():
    empresas, _ = ap.leer_empresas("\n".join(FILAS))
    nov = next(e for e in empresas if e["ruc"] == "0590038601001")
    assert "NOVACERO S.A." in nov["nombres"]                               # de «NOVACERO S.A. | LinkedIn»
    adel = next(e for e in empresas if e["ruc"] == "1790004724001")
    assert adel["nombres"] == []                     # el nombre del plan es el mismo que la razón social
    assert "adelca" in [ap.norm(v) for v in ap.variantes_nombre(adel)]     # pero se prueba su nombre corto


def test_adelca_se_encuentra_por_linkedin_aunque_la_razon_social_sea_otra(entorno):
    c, db, fa = entorno
    r = buscar(c, razon_social="ACERIA DEL ECUADOR C.A. ADELCA", ruc="1790004724001", web="",
               linkedin="https://www.linkedin.com/company/adelcaecuador/?originalSubdomain=ec",
               nombres=["Acería del Ecuador C.A. Adelca"])
    assert r["org_info"]["nombre"] == "Adelca" and r["estado"] == "revision"
    assert all(x["empresa_apollo"] for x in r["candidatos"])                # siempre se ve la empresa en Apollo
    assert c.get("/api/consumo").json()["apollo"]["busquedas_empresa_hoy"] == fa.org_busquedas


def test_si_hay_varias_parecidas_se_elige(entorno):
    c, db, fa = entorno
    res = c.post("/api/contactos/buscar", json={"razon_social": "PINTURAS DEL PACIFICO S.A.", "ruc": "0990000000009",
                                                "web": ""}, headers=H).json()
    assert res["elegir"] is True and {o["id"] for o in res["opciones"]} == {"pk1", "pk2"}
    assert not db.contactos_lista()                                         # todavía no se guarda nada
    r = buscar(c, razon_social="PINTURAS DEL PACIFICO S.A.", ruc="0990000000009", web="", org_id="pk1",
               org_nombre="Pinturas Krema", org_dominio="krema.ec")
    assert r["org_info"]["nombre"] == "Pinturas Krema" and r["org"] == "Por nombre: Pinturas Krema (krema.ec)"


@pytest.mark.parametrize("cargo", ["Gerente Financiero", "Jefe de Contabilidad", "Contador General", "CFO",
                                   "Tesorero", "Gerente Administrativo y Financiero", "Jefe de Cartera y Cobranza"])
def test_finanzas_y_contabilidad_no_sirven(cargo):
    assert ap.prioridad(cargo) == (None, "Contabilidad o finanzas")


def test_la_seleccion_queda_guardada(entorno):
    c, db, fa = entorno
    r = buscar(c)
    sugerida = r["seleccion"]
    assert len(sugerida) == 15 and sugerida == [x["id"] for x in r["candidatos"] if x["sugerido"]]
    nueva = [i for i in sugerida if i != "p1"] + ["p9"]          # desmarca uno, marca otro
    res = c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": nueva}, headers=H).json()
    assert res["seleccion"] == nueva and res["seleccion_por"] == "Nicolas"
    assert c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": [f"p{i}" for i in range(16)]},
                 headers=H).status_code == 422                       # más de 15, no
    assert c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": ["p0", "inventado"]},
                 headers=H).json()["seleccion"] == ["p0"]            # ids que no son de la empresa se ignoran
    c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": nueva}, headers=H)
    otra = c.get(f"/api/contactos/{r['id']}").json()                # al volver a abrir (otra persona, otro día)
    assert otra["seleccion"] == nueva and otra["seleccion_por"] == "Nicolas"
    assert c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": []}, headers=H).status_code == 200
    assert c.get(f"/api/contactos/{r['id']}").json()["seleccion"] == []   # vacía también se respeta
    r = c.post("/api/contactos/buscar", json={"razon_social": "ACME S.A.", "ruc": "1790000000001", "web": "acme.com",
                                              "forzar": True}, headers=H).json()
    assert len(r["seleccion"]) == 15 and r["seleccion_por"] is None   # buscar de nuevo vuelve a la sugerida
    c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0"]}, headers=H)
    assert c.put(f"/api/contactos/{r['id']}/seleccion", json={"ids": ["p0"]}, headers=H).status_code == 409


def test_solo_empresas_del_pais_elegido(entorno):
    c, db, fa = entorno
    r = buscar(c, razon_social="CEMENTOS ANDINOS S.A.", ruc="1790000000077", web="", linkedin="", pais="Ecuador")
    assert r["org_info"]["dominio"] == "andinos.ec"                  # la de Colombia no cuenta
    assert set(fa.paises) == {"Ecuador"}                            # y se le pide a Apollo filtrar por país
    assert ap.pais_apollo("Perú") == "Peru" and ap.mismo_pais("Peru", "Perú")


def test_terminar_grupo_historial_y_devolver(entorno):
    c, db, fa = entorno
    a = buscar(c)
    c.post(f"/api/contactos/{a['id']}/confirmar", json={"ids": ["p0", "p1"]}, headers=H)
    b = buscar(c, razon_social="OTRA S.A.", ruc="1790000000002", web="", nombre_busqueda="Otra")
    assert c.post("/api/contactos/archivar", json={"nombre": " Lote  prueba "}, headers=H).json()["empresas"] == 2
    lista = c.get("/api/contactos").json()
    assert lista["empresas"] == [] and lista["n_lotes"] == 1                       # Contactos quedó limpio
    assert c.post("/api/contactos/archivar", json={}, headers=H).status_code == 400
    lote = c.get("/api/contactos-lotes").json()["lotes"][0]
    assert (lote["nombre"], lote["n_empresas"], lote["n_confirmadas"], lote["n_contactos"], lote["creditos"]) == \
           ("Lote prueba", 2, 1, 2, 2)
    det = c.get(f"/api/contactos-lotes/{lote['id']}").json()
    assert {e["razon_social"] for e in det["empresas"]} == {"ACME S.A.", "OTRA S.A."}
    assert c.get(f"/api/contactos-exportar?formato=tsv&lote={lote['id']}").json()["filas"] == 2
    assert c.get("/api/contactos-exportar?formato=tsv").status_code == 400          # el grupo actual está vacío
    vb = c.get(f"/api/contactos/{b['id']}").json()
    assert vb["lote"] == lote["id"] and vb["lote_nombre"] == "Lote prueba"
    assert c.put(f"/api/contactos/{b['id']}/seleccion", json={"ids": ["p0"]}, headers=H).status_code == 409
    assert c.post(f"/api/contactos/{b['id']}/confirmar", json={"ids": ["p0"]}, headers=H).status_code == 409

    # la misma empresa en un grupo nuevo: se trae del historial, sin Apollo y sin volver a cobrar
    busquedas = fa.org_busquedas
    n = buscar(c)
    assert n["copiada_de"] == "Lote prueba" and n["estado"] == "revision" and n["seleccion"] == ["p0", "p1"]
    assert fa.org_busquedas == busquedas
    assert c.post(f"/api/contactos/{n['id']}/confirmar", json={"ids": ["p0", "p1"]}, headers=H).json()["gastados"] == 0

    # devolver el grupo: ACME ya está en Contactos y se queda en el historial; OTRA vuelve
    r = c.post(f"/api/contactos-lotes/{lote['id']}/restaurar", headers=H).json()
    assert r == {"devueltas": 1, "quedaron": ["ACME S.A."]}
    assert c.post(f"/api/contactos/{a['id']}/restaurar", headers=H).status_code == 409
    c.delete(f"/api/contactos/{n['id']}", headers=H)                                  # (sin admin, confirmada no)
    assert c.get(f"/api/contactos/{n['id']}").status_code == 200
    admin(c)
    c.delete(f"/api/contactos/{n['id']}", headers=H)
    assert c.post(f"/api/contactos/{a['id']}/restaurar", headers=H).json()["lote"] is None
    assert c.get("/api/contactos-lotes").json()["lotes"] == []                          # el grupo vacío se borra
    assert len(c.get("/api/contactos").json()["empresas"]) == 2


def test_enlace_de_apollo_va_directo_a_la_empresa(entorno):
    c, db, fa = entorno
    oid = "5e66b6381e05b4008c8331b8"
    assert ap.enlace_apollo(f"https://app.apollo.io/#/organizations/{oid}?x=1") == ("organizations", oid)
    assert ap.enlace_apollo("https://app.apollo.io/#/people/64a1b2c3d4e5f60718293a4b")[0] == "people"
    assert ap.dominio_de("https://app.apollo.io/#/organizations/" + oid) == ""
    antes = fa.org_busquedas
    r = buscar(c, razon_social="CEMENTOS ANDINOS S.A.", ruc="1790000000088", web="",
               nombre_busqueda=f"https://app.apollo.io/#/organizations/{oid}")
    assert fa.org_busquedas == antes and fa.ultima_busqueda["org_id"] == oid       # sin buscar por nombre
    assert r["org"] == "Por enlace de Apollo" and r["org_info"]["id"] == oid and r["org_info"]["nombre"] == "Acme"
    res = c.post("/api/contactos/buscar", json={"razon_social": "OTRA", "ruc": "1790000000089",
                                                "nombre_busqueda": "https://app.apollo.io/#/accounts/" + oid}, headers=H)
    assert res.status_code == 400 and "/organizations/" in res.json()["detail"]


def test_enlace_de_apollo_al_pegar_y_cualquier_pais(entorno):
    c, db, fa = entorno
    texto = "Razón social\tRUC\tApollo\nACME S.A.\t1790000000001\thttps://app.apollo.io/#/organizations/5e66b6381e05b4008c8331b8"
    e = ap.leer_empresas(texto)[0][0]
    assert e["nombre_busqueda"].endswith("5e66b6381e05b4008c8331b8") and e["web"] == ""
    fa.paises = []
    res = c.post("/api/contactos/buscar", json={"razon_social": "CEMENTOS ANDINOS S.A.", "ruc": "1790000000077",
                                                "pais": ""}, headers=H).json()
    assert set(fa.paises) == {""}                                     # sin filtro de país
    # sin país hay dos «Cementos Andinos» (Colombia y Ecuador): se pide elegir
    assert res["elegir"] is True and {o["id"] for o in res["opciones"]} == {"co1", "ec1"}


def test_pais_de_los_contactos(entorno):
    c, db, fa = entorno
    buscar(c, pais="Ecuador", pais_contactos="Perú")
    assert fa.ultima_busqueda["pais"] == "Perú"
    lote = c.post("/api/contactos/archivar", json={}, headers=H).json()
    # la misma empresa con otro país de contactos: no se trae del historial, se busca de nuevo
    r = buscar(c, pais="Ecuador", pais_contactos="Ecuador")
    assert "copiada_de" not in r and fa.ultima_busqueda["pais"] == "Ecuador" and r["empresa"]["pais_contactos"] == "Ecuador"


def test_cliente_filtra_personas_por_pais():
    class Ses:
        def __init__(self): self.cuerpos = []
        def post(self, url, json, timeout, headers):
            self.cuerpos.append(json)
            return type("R", (), {"status_code": 200, "text": "", "json": lambda s: {"people": [], "total_entries": 0}})()
    ses = Ses()
    ap.Apollo("k", sesion=ses).buscar_personas(dominio="a.com", pais="Perú")
    ap.Apollo("k", sesion=ses).buscar_personas(dominio="a.com")
    assert ses.cuerpos[0]["person_locations"] == ["Peru"] and "person_locations" not in ses.cuerpos[1]


# ------------------------------------------------------------------ contactos ya revelados en la cuenta
def _contacto_guardado(n, **extra):
    return {"id": f"c{n}", "person_id": f"p{n}", "first_name": f"Nombre{n}", "last_name": f"Apellido{n}",
            "name": f"Nombre{n} Apellido{n}", "title": CARGOS[n], "email": f"n{n}@acme.com",
            "email_status": "verified", "linkedin_url": f"https://linkedin.com/in/n{n}", "city": "Quito",
            "state": "Pichincha", "country": "Ecuador", **extra}


def test_cruzar_guardados_por_id_y_sin_falsos_positivos():
    cand = [{"id": "p0", "first_name": "Nombre0", "cargo": CARGOS[0], "org_id": "o1"},
            {"id": "p1", "first_name": "Nombre1", "cargo": CARGOS[1], "org_id": "o1"},
            {"id": "p2", "first_name": "Nombre2", "cargo": CARGOS[2], "org_id": "o1"}]
    guardados = [_contacto_guardado(0),
                 _contacto_guardado(1, email="email_not_unlocked@acme.com"),       # sigue sin revelar
                 _contacto_guardado(5)]                                           # otra persona: no es candidata
    out = ap.cruzar_guardados(cand, guardados)
    assert set(out) == {"p0"} and out["p0"]["correo"] == "n0@acme.com" and out["p0"]["nombre"] == "Nombre0 Apellido0"
    assert out["p0"]["estado_correo"] == "verified"


def test_cruzar_guardados_sin_id_solo_si_es_unico_y_de_la_misma_empresa():
    cand = [{"id": "p0", "first_name": "Nombre0", "cargo": CARGOS[0], "org_id": "o1"}]
    sin_id = _contacto_guardado(0, person_id=None, organization_id="o1")
    assert set(ap.cruzar_guardados(cand, [sin_id])) == {"p0"}
    assert ap.cruzar_guardados(cand, [sin_id, dict(sin_id, id="c99", email="otro@acme.com")]) == {}   # dos iguales
    assert ap.cruzar_guardados(cand, [dict(sin_id, organization_id="o2")]) == {}                       # otra empresa
    assert ap.cruzar_guardados(cand, [dict(sin_id, organization_id=None)]) == {}


def test_cliente_contactos_guardados_pagina_y_no_repite():
    class Resp:
        status_code, text = 200, ""
        def __init__(self, data):
            self._d = data
        def json(self):
            return self._d

    class Ses:
        def __init__(self, resps):
            self.resps, self.cuerpos = list(resps), []
        def post(self, url, json, timeout, headers):
            self.cuerpos.append((url, json))
            return Resp(self.resps.pop(0))

    pag1 = {"contacts": [{"id": f"c{i}", "person_id": f"p{i}", "email": f"{i}@a.com"} for i in range(ap.POR_PAGINA)],
            "pagination": {"total_pages": 2}}
    pag2 = {"contacts": [{"id": "c0", "person_id": "p0"}, {"id": "cx", "person_id": "px"}],   # c0 ya venía
            "pagination": {"total_pages": 2}}
    ses = Ses([pag1, pag2])
    out = ap.Apollo("k", sesion=ses).contactos_guardados(["acme.com", ""])
    assert len(out) == ap.POR_PAGINA + 1 and len(ses.cuerpos) == 2          # el nombre vacío no consulta
    assert all(u.endswith("/contacts/search") for u, _ in ses.cuerpos)
    assert ses.cuerpos[0][1]["q_keywords"] == "acme.com" and ses.cuerpos[1][1]["page"] == 2


def test_buscar_marca_ya_revelados_y_confirmar_no_los_cobra(entorno):
    c, db, fa = entorno
    fa.guardados = [_contacto_guardado(0), _contacto_guardado(1)]
    r = buscar(c)
    assert r["ya_revelados_apollo"] == 2 and r["aviso_cruce"] == ""
    assert fa.palabras_guardados[0] == "acme.com"
    ya = {x["id"] for x in r["candidatos"] if x["revelado"]}
    assert ya == {"p0", "p1"}
    r = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p0", "p1", "p4"]}, headers=H).json()
    assert fa.revelados == ["p4"] and r["gastados"] == 1                      # solo p4 gasta crédito
    correos = {x["id"]: x["correo"] for x in r["contactos"]}
    assert correos["p0"] == "n0@acme.com" and correos["p1"] == "n1@acme.com"
    assert c.get("/api/contactos").json()["uso"]["hoy"] == 1


def test_si_falla_el_cruce_la_busqueda_sigue_y_avisa(entorno):
    c, db, fa = entorno
    fa.fallar_cruce = True
    r = buscar(c)
    assert r["ya_revelados_apollo"] == 0 and "limitando" in r["aviso_cruce"] and r["n_candidatos"] == len(CARGOS)
    assert not any(x["revelado"] for x in r["candidatos"])


# ------------------------------------------------------------------ prioridad de los ya revelados
def test_preparar_candidatos_prioriza_ya_revelados_que_cumplen_el_cargo():
    personas = [{"id": f"p{i}", "first_name": f"N{i}", "cargo": c} for i, c in enumerate(CARGOS)]
    # p12 («Jefe de Planta 2»): cumple el cargo. p6 («Guardia de seguridad») y p2 (RRHH): no lo cumplen.
    cand = ap.preparar_candidatos(personas, ya_revelados={"p12", "p6", "p2"})
    ids = [c["id"] for c in cand]
    assert ids[0] == "p12" and cand[0]["ya_revelado"] and cand[0]["sugerido"]       # antes que «Gerente General»
    assert ids[1] == "p0"                                                           # luego, el orden de siempre
    for malo in ("p6", "p2"):
        c = next(x for x in cand if x["id"] == malo)
        assert c["ya_revelado"] and not c["recomendado"] and not c["sugerido"]
    assert sum(c["sugerido"] for c in cand) == 15
    # sin revelados, el orden no cambia
    assert [c["id"] for c in ap.preparar_candidatos(personas)] == [c["id"] for c in ap.preparar_candidatos(personas, ())]
    assert ap.preparar_candidatos(personas)[0]["id"] == "p0"


def test_candidatos_guardados_filtra_empresa_pais_y_correo():
    base = {"person_id": "x1", "first_name": "Ana", "last_name": "Ríos", "title": "Gerente Comercial",
            "email": "ana@acme.com", "email_status": "verified", "organization_id": "o1", "country": "Ecuador"}
    def uno(**extra):
        return ap.candidatos_guardados([{**base, **extra}], org_id="o1", dominio="acme.com", pais="Ecuador")
    assert [c["id"] for c, _ in uno()] == ["x1"]
    cand, persona = uno()[0]
    assert cand["cargo"] == "Gerente Comercial" and cand["org_id"] == "o1" and persona["correo"] == "ana@acme.com"
    assert uno(organization_id="otra", email="ana@otra.com") == []                   # otra empresa
    assert uno(organization_id="otra") == []         # otra ficha de Apollo con el mismo dominio: no entra
    assert uno(organization_id="otra", email="ana@mail.acme.com") == []
    assert [c["id"] for c, _ in uno(organization_id=None)] == ["x1"]                 # sin empresa: por el correo
    assert [c["id"] for c, _ in uno(organization_id=None, email="ana@mail.acme.com")] == ["x1"]
    # sin empresa elegida (no se conoce el id), el dominio del correo basta
    assert ap.candidatos_guardados([{**base, "organization_id": "otra"}], org_id="", dominio="acme.com") != []
    assert uno(country="Perú") == []                                                 # otro país
    assert [c["id"] for c, _ in uno(country="")] == ["x1"]                           # sin país: pasa
    assert uno(email="email_not_unlocked@acme.com") == []                            # no revelado
    assert uno(email_status="unavailable") == []                                     # correo no verificado
    assert uno(person_id=None) == []
    assert ap.candidatos_guardados([base], org_id="o1", excluir={"x1"}) == []        # ya viene en la búsqueda


def test_ya_revelado_que_la_busqueda_no_trajo_aparece_primero_y_preseleccionado(entorno):
    c, db, fa = entorno
    fa.guardados = [
        _contacto_guardado(12),                                              # también está en la búsqueda
        {"id": "cx", "person_id": "px", "first_name": "Lucía", "last_name": "Mora", "name": "Lucía Mora",
         "title": "Gerente de Operaciones", "email": "lucia@acme.com", "email_status": "verified",
         "organization_id": None, "country": "Ecuador", "linkedin_url": "https://linkedin.com/in/lucia"},
        {"id": "cy", "person_id": "py", "first_name": "Raúl", "last_name": "Paz", "name": "Raúl Paz",
         "title": "Guardia de seguridad", "email": "raul@acme.com", "email_status": "verified",
         "organization_id": None, "country": "Ecuador"},                      # revelado, pero no cumple el cargo
        {"id": "cz", "person_id": "pz", "first_name": "Otro", "last_name": "X", "name": "Otro X",
         "title": "Gerente General", "email": "otro@otraempresa.com", "email_status": "verified",
         "organization_id": "zzz", "country": "Ecuador"},                     # de otra empresa: no entra
    ]
    r = buscar(c)
    orden = [x["id"] for x in r["candidatos"]]
    assert orden[:2] == ["p12", "px"] or orden[:2] == ["px", "p12"]            # los dos revelados que cumplen, primero
    assert set(orden[:2]) == {"p12", "px"} and "pz" not in orden
    py = next(x for x in r["candidatos"] if x["id"] == "py")
    assert py["revelado"] and not py["recomendado"] and orden.index("py") > 2
    assert all(x["sugerido"] for x in r["candidatos"][:2]) and r["ya_revelados_apollo"] == 3
    assert r["total"] >= len(r["candidatos"]) - 1
    assert set(r["seleccion"][:2]) == {"p12", "px"}
    # al confirmar los dos primeros y uno nuevo, solo el nuevo cuesta un crédito
    r = c.post(f"/api/contactos/{r['id']}/confirmar", json={"ids": ["p12", "px", "p0"]}, headers=H).json()
    assert fa.revelados == ["p0"] and r["gastados"] == 1
    assert {x["correo"] for x in r["contactos"]} >= {"n12@acme.com", "lucia@acme.com", "n0@acme.com"}

