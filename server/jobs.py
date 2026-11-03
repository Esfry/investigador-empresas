"""Cola de investigaciones: corren en segundo plano, turnándose empresa por empresa.

Una sola cola para todo el equipo: así se respeta el límite por minuto de Gemini (que es de la clave,
no de cada persona) y el buscador no nos bloquea por hacer muchas consultas a la vez. Pero no es una
fila india: cada investigación abierta avanza una empresa por turno, así que si alguien lanza 30
empresas y otro una sola, la de una sale en el siguiente turno en vez de esperar las 30.

El avance se guarda en la base después de cada empresa: si la app se reinicia, sigue donde iba.
"""
from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import asdict, replace
from datetime import datetime, timezone

from core.llm import LLMError
from core.pipeline import Empresa, research_empresa

log = logging.getLogger("investigador.trabajos")

ACTIVOS = ("en_cola", "corriendo")


def _ahora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def serializar(res, error: str = "") -> dict:
    return {
        "empresa": asdict(res.empresa),
        "origen": res.origen,
        "filas": res.filas,
        "descartadas": res.descartadas,
        "avisos": res.avisos,
        "notas": res.notas,
        "uso": {"llamadas": res.uso.calls, "tokens_in": res.uso.prompt_tokens,
                "tokens_out": res.uso.output_tokens, "tokens": res.uso.total_tokens},
        "duracion_s": round(res.duracion_s, 1),
        "error": error,
    }


class Cola:
    def __init__(self, *, db, settings, llm, search, fetch, iniciar: bool = True):
        self.db, self.settings, self.llm, self.search, self.fetch = db, settings, llm, search, fetch
        self._turnos: deque[str] = deque()
        self._hay = threading.Condition()
        self._cancelados: set[str] = set()
        self._en_curso: str | None = None
        self._hilo = None
        self._recuperar()
        if iniciar:
            self._hilo = threading.Thread(target=self._bucle, name="cola-investigaciones", daemon=True)
            self._hilo.start()

    def _recuperar(self) -> None:
        """Al arrancar: lo que estaba abierto se retoma desde la última empresa terminada."""
        for t in self.db.trabajos_pendientes():
            if t["estado"] == "corriendo":
                progreso = t["progreso"] + [{"t": _ahora(), "empresa": "",
                                             "msg": "La app se reinició; sigo donde iba (lo terminado quedó guardado)."}]
                self.db.actualizar_trabajo(t["id"], progreso=progreso[-150:])
            self._turnos.append(t["id"])

    # ------------------------------------------------------------ lo que usa la web
    def encolar(self, id_: str) -> None:
        with self._hay:
            self._turnos.append(id_)
            self._hay.notify()

    def pendientes(self) -> list[str]:
        with self._hay:
            return list(self._turnos)

    def turnandose_con(self, id_: str) -> int:
        """Cuántas otras investigaciones abiertas se reparten los turnos con esta."""
        otras = set(self.pendientes())
        if self._en_curso:
            otras.add(self._en_curso)
        otras.discard(id_)
        return len(otras)

    def posicion(self, id_: str) -> int:
        """Turnos antes de que empiece esta (0 = es la siguiente o ya está avanzando)."""
        lista = self.pendientes()
        return lista.index(id_) + (1 if self._en_curso else 0) if id_ in lista else 0

    def cancelar(self, id_: str) -> None:
        self._cancelados.add(id_)

    # ------------------------------------------------------------ el trabajo
    def _bucle(self) -> None:
        while True:
            with self._hay:
                while not self._turnos:
                    self._hay.wait()
                id_ = self._turnos.popleft()
                self._en_curso = id_
            seguir = False
            try:
                seguir = self.turno(id_)
            except Exception:  # noqa: BLE001 — la cola no debe morir por un error
                log.exception("Error procesando %s", id_)
                self.db.actualizar_trabajo(id_, estado="error", error="Error interno inesperado. Revisa el registro.")
            finally:
                with self._hay:
                    self._en_curso = None
                    if seguir:
                        self._turnos.append(id_)       # vuelve al final: le toca a la siguiente

    def procesar(self, id_: str) -> None:
        """Hace la investigación completa de una vez (lo usan las pruebas)."""
        while self.turno(id_):
            pass

    def correr_todo(self) -> None:
        """Atiende la cola por turnos hasta vaciarla, sin hilo (lo usan las pruebas)."""
        while self._turnos:
            id_ = self._turnos.popleft()
            if self.turno(id_):
                self._turnos.append(id_)

    def turno(self, id_: str) -> bool:
        """Investiga la siguiente empresa de esta investigación. Devuelve True si le quedan más."""
        t = self.db.trabajo(id_)
        if not t or t["estado"] not in ACTIVOS:
            self._cancelados.discard(id_)
            return False
        if id_ in self._cancelados:
            self.db.actualizar_trabajo(id_, estado="cancelado")
            self._cancelados.discard(id_)
            return False
        entrada = t["entrada"]
        empresas = [Empresa(**e) for e in entrada.get("empresas", [])]
        i = int(t["hechos"] or 0)
        if i >= len(empresas):
            self.db.actualizar_trabajo(id_, estado="listo")
            return False
        if t["estado"] == "en_cola":
            self.db.actualizar_trabajo(id_, estado="corriendo")

        cfg = replace(self.settings, model=entrada.get("modelo") or self.settings.model,
                      model_verify=entrada.get("modelo_verif") or entrada.get("modelo") or self.settings.model)
        progreso: list[dict] = t["progreso"]
        resultados: list[dict] = t["resultados"]
        e = empresas[i]

        def decir(msg: str) -> None:
            progreso.append({"t": _ahora(), "empresa": e.nombre, "msg": msg})
            self.db.actualizar_trabajo(id_, progreso=progreso[-150:])

        try:
            res = research_empresa(e, bloque=t["bloque"], llm=self.llm, search=self.search, fetch=self.fetch,
                                   db=self.db, usuario=t["usuario"], settings=cfg,
                                   force=bool(entrada.get("forzar")), progress=decir)
            resultados.append(serializar(res))
            decir("Listo.")
        except LLMError as exc:
            if exc.partial is not None:
                resultados.append(serializar(exc.partial, error=str(exc)))
            decir(f"Error: {exc}")
            self.db.actualizar_trabajo(id_, estado="error", error=str(exc), hechos=i,
                                       resultados=resultados, progreso=progreso[-150:])
            return False
        except Exception as exc:  # noqa: BLE001
            log.exception("Fallo investigando %s", e.nombre)
            decir("Error inesperado con esta empresa; sigo con la siguiente.")
            resultados.append({"empresa": asdict(e), "origen": "", "filas": [], "descartadas": [],
                               "avisos": [f"Error inesperado: {type(exc).__name__}"], "notas": [],
                               "uso": {"llamadas": 0, "tokens_in": 0, "tokens_out": 0, "tokens": 0},
                               "duracion_s": 0, "error": str(exc)[:300]})
        quedan = i + 1 < len(empresas)
        campos = {"hechos": i + 1, "resultados": resultados, "progreso": progreso[-150:]}
        if not quedan:
            campos["estado"] = "listo"
        # Si la cancelaron mientras investigaba esta empresa, se respeta (y lo hecho queda).
        if self.db.trabajo(id_)["estado"] == "cancelado" or id_ in self._cancelados:
            campos["estado"] = "cancelado"
            self._cancelados.discard(id_)
            quedan = False
        self.db.actualizar_trabajo(id_, **campos)
        return quedan
