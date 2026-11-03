"""Arranca la app en tu computador.

    python run.py              -> http://localhost:8000 (solo este equipo)
    python run.py --red        -> también la ven otros equipos de tu red (te muestra la dirección)
"""
from __future__ import annotations

import argparse
import socket
import threading
import webbrowser

import uvicorn


def ip_local() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def main() -> None:
    p = argparse.ArgumentParser(description="Investigador de empresas")
    p.add_argument("--puerto", type=int, default=8000)
    p.add_argument("--red", action="store_true", help="permitir acceso desde otros equipos de la red")
    p.add_argument("--sin-navegador", action="store_true")
    a = p.parse_args()
    host = "0.0.0.0" if a.red else "127.0.0.1"
    url = f"http://localhost:{a.puerto}"
    print(f"\n  Investigador de empresas en {url}")
    if a.red:
        print(f"  Desde otros equipos de tu red: http://{ip_local()}:{a.puerto}")
    print("  Para detenerla: Ctrl+C\n")
    if not a.sin_navegador:   # se abre cuando el servidor ya está escuchando
        threading.Timer(2.0, webbrowser.open, args=(url,)).start()
    uvicorn.run("server.main:fabrica", factory=True, host=host, port=a.puerto, log_level="info")


if __name__ == "__main__":
    main()
