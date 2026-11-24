"""Cliente de Gemini (capa gratuita) con pausa entre llamadas, reintentos y conteo de tokens."""
from __future__ import annotations

import threading
import time

from .usage import Usage


class LLMError(RuntimeError):
    """Error del modelo con un mensaje entendible para el usuario.

    Si ocurre a mitad de una investigación, `partial` trae lo que alcanzó a terminar.
    """

    partial = None


def _friendly(msg: str) -> str:
    low = msg.lower()
    if "limit: 0" in low:
        return ("Este modelo no tiene cuota gratuita para tu clave (límite 0). "
                "Elige otro modelo en Ajustes.")
    if _saturado(msg):
        return ("Gemini está saturado o no respondió a tiempo, y los modelos de respaldo tampoco. "
                "Es temporal: intenta de nuevo en unos minutos.")
    if "429" in msg or "resource_exhausted" in low or "quota" in low:
        return ("Se alcanzó el límite gratuito de Gemini (por minuto o por día). "
                "Espera un rato o continúa mañana; lo ya verificado queda guardado.")
    if "api key" in low or "api_key" in low or "permission_denied" in low or "401" in msg or "403" in msg:
        return "Gemini rechazó la clave (GEMINI_API_KEY). Revisa que esté bien copiada en el archivo .env."
    if "not found" in low or "404" in msg:
        return ("Gemini no encontró el modelo configurado. Elige otro en Ajustes "
                "(«Cargar modelos de mi clave» muestra los vigentes).")
    return f"Error al llamar a Gemini: {msg[:300]}"


# Modelos que no sirven para leer texto y devolver JSON (se ocultan al listar).
_NO_TEXTO = ("tts", "image", "imagen", "live", "embedding", "transcribe", "veo", "audio",
             "robotics", "computer-use", "aqa")


def list_models(api_key: str) -> list[str]:
    """Modelos de texto disponibles para la clave (los que soportan generateContent)."""
    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        nombres = set()
        for m in client.models.list():
            if "generateContent" not in (getattr(m, "supported_actions", None) or []):
                continue
            nombre = (m.name or "").split("/", 1)[-1]
            if nombre and not any(t in nombre for t in _NO_TEXTO):
                nombres.add(nombre)
        return sorted(nombres)
    except Exception as exc:  # noqa: BLE001
        raise LLMError(_friendly(str(exc))) from exc


def _saturado(msg: str) -> bool:
    """El modelo está sobrecargado (503) o no respondió a tiempo: conviene pasar a otro en vez de esperar."""
    low = msg.lower()
    return ("503" in msg or "unavailable" in low or "overloaded" in low or "high demand" in low
            or "timed out" in low or "timeout" in low)


def _no_existe(msg: str) -> bool:
    """El modelo ya no existe para la clave (Google retira alias como «gemini-flash-lite-latest»)."""
    low = msg.lower()
    return "404" in msg or "not_found" in low or "not found" in low or "is not supported for generatecontent" in low


def _version(nombre: str) -> tuple:
    import re
    m = re.search(r"(\d+(?:\.\d+)?)", nombre)
    return (float(m.group(1)) if m else 0.0,)


def elegir_modelos(nombres: list[str], maximo: int = 3) -> list[str]:
    """De los modelos vigentes de la clave, los mejores para leer y devolver JSON con cuota gratis:
    primero los flash-lite (rápidos, con más cuota), luego los flash; los más nuevos primero, sin previews."""
    def apto(n):
        return "flash" in n and not any(t in n for t in ("preview", "exp", "thinking", "8b", "001", "002"))

    lite = sorted((n for n in nombres if apto(n) and "lite" in n), key=_version, reverse=True)
    flash = sorted((n for n in nombres if apto(n) and "lite" not in n), key=_version, reverse=True)
    return (lite + flash)[:maximo]


class GeminiLLM:
    def __init__(self, api_key: str, model: str, min_interval: float = 4.5, max_retries: int = 5,
                 respaldos: list[str] | tuple = (), timeout_s: float = 60, max_total_s: float = 120):
        self.api_key = api_key
        self.timeout_s = timeout_s         # una llamada que tarde más se corta (y pasa al respaldo)
        self.max_total_s = max_total_s     # tope para TODA la llamada (reintentos y respaldos incluidos); 0 = sin tope
        self.model = model
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.respaldos = list(respaldos)   # modelos a usar si el pedido está saturado o ya no existe
        self._retirados: set[str] = set()         # modelos que respondieron 404: no se vuelven a intentar
        self._vigentes: list[str] | None = None   # modelos descubiertos con la clave cuando los configurados no existen
        self.calls = 0
        self._client = None
        self._last = 0.0
        self._lock = threading.Lock()
        self._tl = threading.local()   # uso y modelo de la última llamada, por hilo

    @property
    def last_usage(self) -> Usage | None:
        """Llamadas y tokens de la última llamada exitosa hecha desde este hilo."""
        return getattr(self._tl, "usage", None)

    @property
    def last_model(self) -> str | None:
        """Modelo que respondió de verdad la última llamada (puede ser un respaldo)."""
        return getattr(self._tl, "model", None)

    def _get_client(self):
        if self._client is None:
            from google import genai  # import perezoso: las pruebas no lo necesitan
            from google.genai import types

            # Tiempo límite por llamada y sin reintentos internos del SDK: los reintentos los decide esta clase.
            self._client = genai.Client(api_key=self.api_key, http_options=types.HttpOptions(
                timeout=int(self.timeout_s * 1000), retry_options=types.HttpRetryOptions(attempts=1)))
        return self._client

    def _pace(self) -> None:
        with self._lock:
            espera = self.min_interval - (time.time() - self._last)
            if espera > 0:
                time.sleep(espera)
            self._last = time.time()

    @staticmethod
    def _usage_de(resp) -> Usage:
        um = getattr(resp, "usage_metadata", None)

        def n(campo: str) -> int:
            return int(getattr(um, campo, 0) or 0)

        # Los tokens de "pensamiento" del modelo se cobran/cuentan como salida.
        return Usage(calls=1,
                     prompt_tokens=n("prompt_token_count") + n("tool_use_prompt_token_count"),
                     output_tokens=n("candidates_token_count") + n("thoughts_token_count"))

    def __call__(self, prompt: str, *, model: str | None = None, system: str | None = None,
                 temperature: float = 0.1) -> str:
        from google.genai import types

        client = self._get_client()
        config = types.GenerateContentConfig(system_instruction=system, temperature=temperature)
        self._tl.usage = None
        self._tl.model = None
        pedido = model or self.model
        cola = [pedido] + [m for m in self.respaldos if m and m != pedido]
        vivos = [m for m in cola if m not in self._retirados]
        cola = vivos or (cola + [m for m in self._descubrir() if m not in cola])
        ultimo_error = ""
        t_inicio = time.time()

        def sin_tiempo() -> bool:
            return bool(self.max_total_s) and time.time() - t_inicio >= self.max_total_s

        i = 0
        while i < len(cola):
            actual = cola[i]
            i += 1
            hay_respaldo = i < len(cola)
            for intento in range(self.max_retries):
                if sin_tiempo():
                    # Sin este tope, los reintentos con espera creciente y los modelos de respaldo podían sumar
                    # varios minutos (una empresa llegó a tardar más de 6) por una sola llamada atascada.
                    raise LLMError(_friendly(ultimo_error or "503 UNAVAILABLE"))
                self._pace()
                try:
                    resp = client.models.generate_content(model=actual, contents=prompt, config=config)
                    self.calls += 1
                    self._tl.usage = self._usage_de(resp)
                    self._tl.model = actual
                    return resp.text or ""
                except Exception as exc:  # noqa: BLE001
                    msg = ultimo_error = str(exc)
                    # El modelo ya no existe (o no tiene cuota gratis): se pasa al siguiente sin esperar. Si se
                    # acaban los configurados, se buscan los vigentes de la clave y se usa el mejor.
                    if _no_existe(msg) or "limit: 0" in msg.lower():
                        if _no_existe(msg):
                            self._retirados.add(actual)
                        if not hay_respaldo:
                            nuevos = [m for m in self._descubrir() if m not in cola]
                            cola.extend(nuevos)
                        break
                    # Saturado y con respaldo disponible: tras 2 intentos se pasa al siguiente modelo.
                    if _saturado(msg) and hay_respaldo and intento >= 1:
                        break
                    transitorio = any(t in msg for t in (
                        "429", "RESOURCE_EXHAUSTED", "500", "503", "UNAVAILABLE", "INTERNAL",
                        "DEADLINE", "timed out")) and "limit: 0" not in msg.lower()
                    if not transitorio or intento == self.max_retries - 1:
                        if _saturado(msg) and hay_respaldo:
                            break
                        raise LLMError(_friendly(msg)) from exc
                    espera = min(60, (3 if _saturado(msg) else 8) * 2 ** intento)
                    if self.max_total_s:        # no dormir más de lo que queda del tope
                        espera = max(0.0, min(espera, self.max_total_s - (time.time() - t_inicio)))
                    time.sleep(espera)
        raise LLMError(_friendly(ultimo_error) if ultimo_error else "No se pudo completar la llamada a Gemini.")

    def _descubrir(self) -> list[str]:
        """Una sola vez por proceso: pregunta a Google qué modelos tiene la clave y elige los mejores."""
        if self._vigentes is None:
            try:
                self._vigentes = elegir_modelos(list_models(self.api_key))
            except Exception:  # noqa: BLE001
                self._vigentes = []
            if self._vigentes:
                import logging
                logging.getLogger(__name__).warning("Modelos configurados no disponibles; se usan: %s",
                                                    ", ".join(self._vigentes))
        return self._vigentes
