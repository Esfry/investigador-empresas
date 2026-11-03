"""Si defines TEST_DATABASE_URL (p. ej. un Postgres), todas las pruebas corren contra esa base.

    TEST_DATABASE_URL=postgresql://usuario@localhost/investigador pytest

Así se comprueba que la app funciona igual en SQLite (tu equipo) y en Postgres (el hosting).
"""
import os

import pytest

URL = os.getenv("TEST_DATABASE_URL")
solo_sqlite = pytest.mark.skipif(bool(URL), reason="prueba específica de bases SQLite antiguas")

if URL:
    import core.db as dbmod
    from sqlalchemy import create_engine

    _original = dbmod.DB.__init__

    def _con_url(self, path=None, url=None):
        _original(self, path, url=URL)

    @pytest.fixture(autouse=True)
    def _base_limpia(monkeypatch):
        motor = create_engine(dbmod.url_de_base(URL, None))
        dbmod.metadata.drop_all(motor)
        motor.dispose()
        monkeypatch.setattr(dbmod.DB, "__init__", _con_url)
        yield
