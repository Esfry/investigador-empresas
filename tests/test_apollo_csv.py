"""Archivo descargado directo de Apollo → hoja «Contactos»."""
import pytest

from core import apollo as ap
from core import apollo_csv

ENC = ("First Name,Last Name,Title,Company,Company Name for Emails,Email,Email Status,Primary Email Source,"
       "Seniority,Departments,Work Direct Phone,Mobile Phone,Corporate Phone,# Employees,Industry,Keywords,"
       "Person Linkedin Url,Website,Company Linkedin Url,City,State,Country,Company Address,Technologies,"
       "Annual Revenue,Apollo Contact Id,Apollo Account Id")


def fila(nombre, apellido, cargo, empresa, correo, estado="Verified", movil="", directo="", id_=""):
    return (f'{nombre},{apellido},"{cargo}",{empresa},{empresa},{correo},{estado},Apollo,Director,Sales,{directo},'
            f'{movil},+593 2 000,500,mining,"acero, minería",http://www.linkedin.com/in/{nombre.lower()},'
            f'http://www.adelca.com,http://www.linkedin.com/company/adelca,Quito,Pichincha,Ecuador,"Av. X",'
            f'"Salesforce, Outlook",1000000,{id_ or nombre},acc1')


def archivo(*filas):
    return "﻿" + "\n".join([ENC, *filas]) + "\n"


CSV = archivo(
    fila("Ana", "Pérez", "Gerente Comercial", "ADELCA", "ana@adelca.com", movil="+593 99 111"),
    fila("Luis", "Mora", "Jefe de Recursos Humanos", "ADELCA", "luis@adelca.com"),
    fila("Eva", "Ruiz", "Contadora General", "ADELCA", "eva@adelca.com"),
    fila("Juan", "Paz", "Ingeniero de Mantenimiento", "ADELCA", "juan@adelca.com", estado="Unavailable"),
    fila("Rosa", "Gil", "Supervisora de Producción", "ADELCA", "rosa@adelca.com", directo="+593 2 555"),
    fila("Ana", "Pérez", "Gerente Comercial", "ADELCA", "ANA@adelca.com"),
    fila("Pablo", "Vega", "CEO", "Novacero", "pablo@novacero.com"),
)


def test_lee_las_columnas_utiles_y_las_empresas():
    r = apollo_csv.leer(CSV)
    assert r["columnas"] == 27 and r["filas"] == 7
    assert {e["apollo"]: e["personas"] for e in r["empresas"]} == {"ADELCA": 6, "Novacero": 1}


def test_por_defecto_pasan_todos_en_el_orden_del_archivo():
    r = apollo_csv.convertir(CSV)
    assert [f["correo"] for f in r["filas"]] == ["ana@adelca.com", "luis@adelca.com", "eva@adelca.com", "juan@adelca.com",
                                                 "rosa@adelca.com", "ANA@adelca.com", "pablo@novacero.com"]
    assert r["descartados"] == []
    assert next(f for f in r["filas"] if f["correo"] == "juan@adelca.com")["estatus"] == "Correo no disponible"


def test_con_filtros_encendidos():
    r = apollo_csv.convertir(CSV, {"ADELCA": {"razon_social": "ACERIA DEL ECUADOR C.A. ADELCA", "ruc": "1790103022001"}},
                             solo_verificados=True, filtrar_cargos=True, maximo=15, quitar_repetidos=True,
                             fecha="11/11/2026")
    por_correo = {f["correo"]: f for f in r["filas"]}
    assert set(por_correo) == {"ana@adelca.com", "rosa@adelca.com", "pablo@novacero.com"}
    ana = por_correo["ana@adelca.com"]
    assert set(ana) >= {k for k, _ in ap.COLUMNAS}
    assert (ana["fecha"], ana["plataforma"], ana["razon_social"], ana["ruc"], ana["salesforce"]) == \
        ("11/11/2026", "Apollo", "ACERIA DEL ECUADOR C.A. ADELCA", "1790103022001", "")
    assert (ana["first_name"], ana["last_name"], ana["nombre"], ana["celular"]) == ("Ana", "Pérez", "Ana Pérez", "+593 99 111")
    assert ana["linkedin"] == "http://www.linkedin.com/in/ana" and ana["ciudad"] == "Quito" and ana["pais"] == "Ecuador"
    assert ana["area"] and ana["role"] and ana["estatus"] == "Correo verificado"
    assert por_correo["rosa@adelca.com"]["celular"] == "+593 2 555"          # sin móvil: el directo
    assert por_correo["pablo@novacero.com"]["razon_social"] == "Novacero"    # sin razón social: la de Apollo
    assert por_correo["pablo@novacero.com"]["ruc"] == ""
    motivos = {d["correo"].lower(): d["motivo"] for d in r["descartados"]}
    assert "Recursos" in motivos["luis@adelca.com"] or "RRHH" in motivos["luis@adelca.com"]
    assert motivos["eva@adelca.com"] == "Contabilidad o finanzas"
    assert motivos["juan@adelca.com"].startswith("Correo no verificado")
    assert motivos["ana@adelca.com"] == "Repetido"


def test_primero_los_cargos_altos_y_maximo_por_empresa():
    r = apollo_csv.convertir(CSV, filtrar_cargos=True, maximo=1)
    adelca = [f for f in r["filas"] if f["razon_social"] == "ADELCA"]
    assert [f["correo"] for f in adelca] == ["ana@adelca.com"]
    assert any(d["motivo"] == "Pasa de 1 por empresa" for d in r["descartados"])


def test_ejemplo_real_grupo_fajardo():
    """Las filas tal como las pidió el equipo (11-nov-2026)."""
    from core.export import to_tsv
    from core.schemas import Col
    filas_csv = [
        fila("Nicole", "Troya", "Jefe de Control Interno y Riesgos", "Grupo Fajardo", "coordinadorcontraloria1@grupofajardo.com.ec"),
        fila("Quality", "X", "Quality Analyst", "Grupo Fajardo", "calcivar@grupofajardo.com.ec"),
    ]
    texto = archivo(*filas_csv).replace("http://www.linkedin.com/in/nicole", "http://www.linkedin.com/in/nicole-troya-99645715a")
    texto = texto.replace("Quito,Pichincha,Ecuador", "Guayaquil,Guayas,Ecuador")
    r = apollo_csv.convertir(texto, {"Grupo Fajardo": {"razon_social": "GRUPO CORPORATIVO FAJARDO"}}, fecha="11/11/2026")
    linea = to_tsv(r["filas"][:1], [Col(k, lbl) for k, lbl in ap.COLUMNAS]).splitlines()[0]
    assert linea == ("11/11/2026\tApollo\tGRUPO CORPORATIVO FAJARDO\t\t\tExecutive management\tDecision Maker\tNicole\t"
                     "Troya\tNicole Troya\tJefe de Control Interno y Riesgos\tcoordinadorcontraloria1@grupofajardo.com.ec\t"
                     "No encontrado\tGuayaquil\tGuayas\tEcuador\thttp://www.linkedin.com/in/nicole-troya-99645715a\t"
                     "Correo verificado")


def test_punto_y_coma_y_codificacion_de_excel():
    texto = "Nombre;Apellido;Cargo;Empresa;Correo;Estado del correo\nMaría;Núñez;Gerente de Operaciones;Holcim;m@h.com;Verified\n"
    r = apollo_csv.convertir(texto.encode("cp1252"))
    assert r["filas"][0]["first_name"] == "María" and r["filas"][0]["cargo"] == "Gerente de Operaciones"


def test_archivo_que_no_es_de_apollo():
    with pytest.raises(ValueError, match="faltan las columnas"):
        apollo_csv.leer("a,b,c\n1,2,3\n")


def test_endpoints(tmp_path):
    from fastapi.testclient import TestClient

    from core.config import Settings
    from server.main import create_app
    app = create_app(Settings(db_path=str(tmp_path / "t.db"), usuarios=("Esteban", "Nicolas"), admin="Esteban"),
                     iniciar_cola=False, llm=lambda *a, **k: "{}")
    c = TestClient(app)
    H = {"X-Requested-With": "investigador"}
    assert c.post("/api/ingresar", headers=H, json={"usuario": "Nicolas"}).status_code == 200
    r = c.post("/api/contactos-csv/leer", headers=H, json={"texto": CSV, "nombre": "export.csv"}).json()
    assert r["filas"] == 7 and r["empresas"][0]["apollo"] == "ADELCA"
    cuerpo = {"texto": CSV, "nombre": "export.csv", "empresas": {"ADELCA": {"razon_social": "ADELCA C.A.", "ruc": "1790103022001"}}}
    t = c.post("/api/contactos-csv/convertir", headers=H, json={**cuerpo, "formato": "tsv", "encabezados": True}).json()
    lineas = t["texto"].splitlines()
    assert lineas[0].split("\t") == [lbl for _, lbl in ap.COLUMNAS] and t["filas"] == 7
    x = c.post("/api/contactos-csv/convertir", headers=H, json={**cuerpo, "formato": "xlsx"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    from io import BytesIO

    from openpyxl import load_workbook
    libro = load_workbook(BytesIO(x.content))
    assert libro.sheetnames == ["Contactos"]
    assert [c.value for c in libro["Contactos"][1]] == [lbl for _, lbl in ap.COLUMNAS]
    assert c.post("/api/contactos-csv/leer", headers=H, json={"texto": "x,y\n1,2"}).status_code == 400


def test_filas_guardadas_por_excel_en_una_sola_celda():
    """Contactos_Starkist_Co.csv (11-nov-2026): encabezados normales, pero cada fila entera entre comillas en UNA celda."""
    import csv
    import io
    lineas = CSV.lstrip("﻿").splitlines()
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    buf.write(lineas[0] + "\r\n")
    for l in lineas[1:]:
        w.writerow([l])
    r = apollo_csv.convertir(buf.getvalue().encode("utf-8"))
    assert len(r["filas"]) == 7 and r["filas"][0]["first_name"] == "Ana" and r["filas"][0]["cargo"] == "Gerente Comercial"
    assert r["filas"][0]["ciudad"] == "Quito" and r["filas"][0]["linkedin"] == "http://www.linkedin.com/in/ana"


def test_estatus_en_espanol_y_sin_correo():
    texto = ("First Name,Last Name,Title,Company Name,Email,Email Status\n"
             "Bryan,Quezada,Quality Monitor,StarKist Co.,b@s.com,Extrapolated\n"
             "Juan Carlos,Neira,Chief of Operations,StarKist Co.,,Unavailable\n")
    f = apollo_csv.convertir(texto)["filas"]
    assert [x["estatus"] for x in f] == ["Correo extrapolado", "Sin correo"]
    assert f[1]["correo"] == "No encontrado"
