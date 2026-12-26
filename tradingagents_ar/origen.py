"""De dónde viene la gente: cuántos entran y cuántos se registran por cada link (?de=…).

Guarda solo cantidades por día y por origen. No guarda quién es cada uno: ni mail, ni IP, ni historial."""
from __future__ import annotations

import datetime as dt
import re

from . import db

AR = dt.timezone(dt.timedelta(hours=-3))
_LISTO = False


def iniciar():
    global _LISTO
    if not _LISTO:
        db.ejecutar("CREATE TABLE IF NOT EXISTS origenes (dia TEXT, origen TEXT, visitas INTEGER DEFAULT 0, registros INTEGER DEFAULT 0, PRIMARY KEY (dia, origen))")
        _LISTO = True


def limpio(x) -> str:
    x = str(x or "").strip().lower()
    return x if re.fullmatch(r"[a-z0-9][a-z0-9_\-]{0,39}", x) else "directo"


def sumar(origen: str, que: str) -> None:
    """que: 'visitas' o 'registros'."""
    if que not in ("visitas", "registros"):
        raise ValueError(que)
    iniciar()
    dia, o = dt.datetime.now(AR).date().isoformat(), limpio(origen)
    if o != "directo" and not db.ejecutar("SELECT 1 AS x FROM origenes WHERE dia=? AND origen=?", (dia, o), uno=True) \
            and db.ejecutar("SELECT count(*) AS n FROM origenes WHERE dia=?", (dia,), uno=True)["n"] >= 100:
        o = "directo"                     # nadie puede llenar la tabla inventando nombres
    db.ejecutar(f"INSERT INTO origenes (dia, origen, {que}) VALUES (?,?,1) ON CONFLICT (dia, origen) DO UPDATE SET {que}=origenes.{que}+1", (dia, o))
