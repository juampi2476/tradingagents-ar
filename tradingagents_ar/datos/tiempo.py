"""Qué se sabía en cada fecha. Algunas fuentes solo dan el dato de hoy (la composición de un fondo, el REM, los balances ya corregidos):
sirven para analizar hoy y nunca para una fecha pasada, aunque sea de ayer."""
from __future__ import annotations

import datetime as dt

AR = dt.timezone(dt.timedelta(hours=-3))


def hoy_ar() -> dt.date:
    """El día en la Argentina: el servidor corre en UTC y desde las 21 ya está en el día siguiente."""
    return dt.datetime.now(AR).date()


def es_hoy(hasta) -> bool:
    """¿La fecha de decisión es hoy? Si es anterior, no se puede usar nada que solo exista en su versión actual."""
    return dt.date.fromisoformat(str(hasta)[:10]) >= hoy_ar()
