"""Salida: texto para copiar y pegar en Excel (TSV), archivo .xlsx y CSV de respaldo.

Siempre en el orden exacto de las columnas de la hoja. Las fuentes van en la columna «Fuentes» de la
hoja (Perfilamiento e Infraestructura); Grupo Empresarial no tiene esa columna, así que sus fuentes
quedan en la hoja «Revisión» del .xlsx.
"""
from __future__ import annotations

import csv
import io
import re

from .schemas import META_KEYS, SUGERIDAS, Col

MARCA_IA = " (sugerido por IA)"

# Si el texto empieza con alguno de estos, Excel puede tratarlo como fórmula al pegarlo.
# El texto sale de páginas web, así que se neutraliza (apóstrofo inicial = "es texto").
_INICIO_FORMULA = re.compile(r"^[=+\-@]")
_NUMERO = re.compile(r"^[+-]?[\d.,]+$")


def excel_disponible() -> bool:
    """¿Está instalada la librería que escribe .xlsx? (`pip install -r requirements.txt`)"""
    try:
        import openpyxl  # noqa: F401

        return True
    except ImportError:
        return False


def _seguro(v: str) -> str:
    if _INICIO_FORMULA.match(v) and not _NUMERO.match(v):
        return "'" + v
    return v


def _cell(v, seguro: bool = True) -> str:
    # Tabulaciones y saltos de línea rompen el pegado en celdas.
    limpio = re.sub(r"[\t\r\n]+", " ", str(v if v is not None else "")).strip()
    return _seguro(limpio) if seguro else limpio


def row_values(row: dict, cols: list[Col], seguro: bool = True, marcar_ia: bool = False) -> list[str]:
    """Valores de una fila en el orden de las columnas.

    `seguro=True` (para copiar y pegar) antepone un apóstrofo al texto que Excel tomaría por fórmula.
    En el .xlsx no hace falta: allí la celda se guarda explícitamente como texto.
    `marcar_ia=True` deja dicho en la celda cuáles valores son sugerencias de la IA (activos y NDT).
    """
    vals = []
    for c in cols:
        v = _cell(row.get(c.key, ""), seguro)
        if marcar_ia and c.key in SUGERIDAS and v:
            v += MARCA_IA
        vals.append(v)
    return vals


def to_tsv(rows: list[dict], cols: list[Col], headers: bool = False, marcar_ia: bool = False) -> str:
    lines = []
    if headers:
        lines.append("\t".join(c.label for c in cols))
    for r in rows:
        lines.append("\t".join(row_values(r, cols, marcar_ia=marcar_ia)))
    return "\n".join(lines)


def to_csv_bytes(rows: list[dict], cols: list[Col], marcar_ia: bool = False) -> bytes:
    """CSV que Excel abre con doble clic (separador «;» y BOM para que respete las tildes).

    Es el respaldo para cuando falta la librería de .xlsx.
    """
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";", quoting=csv.QUOTE_MINIMAL, lineterminator="\r\n")
    w.writerow([c.label for c in cols])
    for r in rows:
        w.writerow(row_values(r, cols, marcar_ia=marcar_ia))
    return buf.getvalue().encode("utf-8-sig")


def to_dataframe(rows: list[dict], cols: list[Col]):
    import pandas as pd

    keys = [c.key for c in cols] + META_KEYS
    return pd.DataFrame([{k: r.get(k, "") for k in keys} for r in rows], columns=keys)


# ---------------------------------------------------------------------------
# Excel
# ---------------------------------------------------------------------------
def _nombre(r: dict) -> str:
    return r.get("nombre_infra") or r.get("nombre") or r.get("razon_social") or ""


def filas_revision(hoja: str, rows: list[dict], descartadas: list[dict] | None = None) -> list[list[str]]:
    """Filas para la hoja 'Revisión': qué se verificó, con qué fuente y con qué cita."""
    out = []
    for r in rows:
        nombre = _nombre(r)
        if r.get("_campos_detalle") is not None:   # perfil: una línea por campo
            for campo, d in r["_campos_detalle"].items():
                out.append([hoja, f"{nombre} · {campo} = {d['valor']}", d["veredicto"], d["motivo"],
                            d["url"], d["cita"]])
        else:
            out.append([hoja, nombre, r.get("_verificacion", ""), r.get("_motivo", ""),
                        r.get("_fuente", ""), r.get("_cita", "")])
    for d in descartadas or []:
        out.append([hoja, _nombre(d), "descartada", d.get("_motivo", ""), d.get("_fuente", ""), d.get("_cita", "")])
    return out


def to_xlsx_bytes(hojas: list[tuple[str, list[dict], list[Col]]], *, incluir_dudosas: bool = True,
                  revision: list[list[str]] | None = None, marcar_ia: bool = False) -> bytes:
    """Libro de Excel con una hoja por bloque (mismas columnas que el Excel maestro).

    `hojas` = [(nombre_de_hoja, filas, columnas), ...]. Las filas por revisar salen en amarillo, las
    sugerencias de la IA en cursiva gris, y la hoja 'Revisión' lista fuente y cita de cada dato.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    cabecera = PatternFill("solid", fgColor="0E4B5A")
    amarillo = PatternFill("solid", fgColor="FFF2CC")
    sugerida = Font(italic=True, color="5C6669")
    wb = Workbook()
    wb.remove(wb.active)

    def escribir(ws, encabezados, filas, dudosas=None, cols_sugeridas=()):
        ws.append(encabezados)
        for celda in ws[1]:
            celda.font = Font(bold=True, color="FFFFFF")
            celda.fill = cabecera
            celda.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 42
        for i, valores in enumerate(filas):
            ws.append(valores)
            fila = ws.max_row
            for j, celda in enumerate(ws[fila]):
                if isinstance(celda.value, str) and celda.value.startswith("="):
                    celda.data_type = "s"          # texto, nunca fórmula
                if dudosas and dudosas[i]:
                    celda.fill = amarillo
                if j in cols_sugeridas and celda.value:
                    celda.font = sugerida
        ancho = [min(len(str(h)), 28) for h in encabezados]
        for valores in filas:
            for j, v in enumerate(valores):
                ancho[j] = max(ancho[j], min(len(str(v)), 60))
        for j, w in enumerate(ancho, start=1):
            ws.column_dimensions[get_column_letter(j)].width = min(max(w + 2, 10), 62)
        ws.freeze_panes = "A2"

    for nombre, filas, cols in hojas:
        visibles = [r for r in filas if incluir_dudosas or r.get("_verificacion") != "dudoso"]
        escribir(wb.create_sheet(nombre[:31]), [c.label for c in cols],
                 [row_values(r, cols, seguro=False, marcar_ia=marcar_ia) for r in visibles],
                 [r.get("_verificacion") == "dudoso" for r in visibles],
                 {j for j, c in enumerate(cols) if c.key in SUGERIDAS})
    if revision:
        escribir(wb.create_sheet("Revisión"),
                 ["Hoja", "Elemento", "Verificación", "Motivo", "Fuente", "Cita"], revision)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
