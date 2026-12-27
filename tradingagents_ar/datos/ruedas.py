"""Qué días abre la bolsa de Nueva York, por regla (sin depender de una fuente). Ahí cotizan todos los activos de Aciertos y del análisis del
día, incluidas las argentinas por su ADR. Los cierres extraordinarios (duelo nacional, tormentas) no salen de ninguna regla: se agregan a mano en
EXTRAORDINARIOS. Mientras uno no esté cargado, los resultados que vencen ese día quedan como no evaluables: no se corren de fecha."""
from __future__ import annotations

import datetime as dt
from functools import lru_cache


def _pascua(a: int) -> dt.date:
    g, c = a % 19, a // 100
    h = (c - c // 4 - (8 * c + 13) // 25 + 19 * g + 15) % 30
    i = h - (h // 28) * (1 - (h // 28) * (29 // (h + 1)) * ((21 - g) // 11))
    j = (a + a // 4 + i + 2 - c + c // 4) % 7
    m = 3 + (i - j + 40) // 44
    return dt.date(a, m, i - j + 28 - 31 * (m // 4))


def _n(a: int, mes: int, dia: int, n: int) -> dt.date:
    """El n-ésimo `dia` (0 = lunes) del mes; n = -1, el último."""
    if n > 0:
        p = dt.date(a, mes, 1)
        return p + dt.timedelta(days=(dia - p.weekday()) % 7 + 7 * (n - 1))
    u = dt.date(a, mes + 1, 1) - dt.timedelta(days=1)
    return u - dt.timedelta(days=(u.weekday() - dia) % 7)


EXTRAORDINARIOS = {dt.date(2012, 10, 29): "Huracán Sandy", dt.date(2012, 10, 30): "Huracán Sandy", dt.date(2018, 12, 5): "Duelo nacional", dt.date(2025, 1, 9): "Duelo nacional"}


@lru_cache(maxsize=32)
def feriados(a: int) -> dict:
    out = {_n(a, 1, 0, 3): "Martin Luther King", _n(a, 2, 0, 3): "Día de los Presidentes", _pascua(a) - dt.timedelta(days=2): "Viernes Santo",
           _n(a, 5, 0, -1): "Memorial Day", _n(a, 9, 0, 1): "Día del Trabajo de EE.UU.", _n(a, 11, 3, 4): "Acción de Gracias"}
    for m, d, n in ((1, 1, "Año Nuevo"), (6, 19, "Juneteenth"), (7, 4, "Independencia de EE.UU."), (12, 25, "Navidad")):
        f = dt.date(a, m, d)
        if f.weekday() == 5:                  # sábado: se pasa al viernes, salvo Año Nuevo, que no se recupera
            if (m, d) == (1, 1):
                continue
            f -= dt.timedelta(days=1)
        elif f.weekday() == 6:
            f += dt.timedelta(days=1)
        out[f] = n
    return out


def abre(d: dt.date) -> bool:
    return d.weekday() < 5 and d not in feriados(d.year) and d not in EXTRAORDINARIOS


def hora_cierre(d: dt.date) -> dt.time:
    """Hora de Nueva York. Hay tres ruedas cortas: la víspera de la Independencia, el viernes de Acción de Gracias y Nochebuena."""
    corta = (d.month, d.day) in ((7, 3), (12, 24)) or d - dt.timedelta(days=1) == _n(d.year, 11, 3, 4)
    return dt.time(13) if corta else dt.time(16)


def cerrada(d: dt.date, momento: dt.datetime, margen: int = 20) -> bool:
    """¿En ese momento ya había un cierre oficial de esa rueda? `margen`: minutos hasta que la fuente lo publica."""
    from zoneinfo import ZoneInfo
    m = momento.astimezone(ZoneInfo("America/New_York"))
    fin = dt.datetime.combine(d, hora_cierre(d), m.tzinfo) + dt.timedelta(minutes=margen)
    return m >= fin


def entre(desde: dt.date, hasta: dt.date) -> list[dt.date]:
    return [d for i in range((hasta - desde).days + 1) if abre(d := desde + dt.timedelta(days=i))]


def proxima_apertura(momento: dt.datetime) -> dt.date:
    """La primera rueda de Nueva York que abre después de ese momento: lo antes que alguien pudo operar algo publicado ahí."""
    from zoneinfo import ZoneInfo
    m = momento.astimezone(ZoneInfo("America/New_York"))
    d = m.date() if m.time() < dt.time(9, 30) else m.date() + dt.timedelta(days=1)
    while not abre(d):
        d += dt.timedelta(days=1)
    return d
