"""Caché en dos niveles: disco (rápido, pero se borra cuando el servidor gratis se reinicia) y la base
de datos (Neon: sobrevive a los reinicios). Lo que tarda en calcularse o bajarse se guarda en los dos."""
import hashlib
import os
import pickle
import time

from ..config import CONFIG

LENTO_SEG = 0.8   # si algo tarda más que esto, también se guarda en la base de datos


def _ruta(clave: str) -> str:
    os.makedirs(CONFIG["cache_dir"], exist_ok=True)
    h = hashlib.md5(clave.encode()).hexdigest()
    return os.path.join(CONFIG["cache_dir"], h + ".pkl")


def _db():
    try:
        from .. import db
        return db if db.ES_PG else None
    except Exception:  # noqa: BLE001
        return None


def _a_disco(ruta: str, valor) -> None:
    tmp = ruta + f".{os.getpid()}.tmp"
    with open(tmp, "wb") as f:
        pickle.dump(valor, f)
    os.replace(tmp, ruta)


def cacheado(clave: str, funcion, ttl_horas: float = 12):
    """Devuelve el valor cacheado si es reciente; si no, llama a `funcion()`."""
    ruta = _ruta(clave)
    if os.path.exists(ruta) and (time.time() - os.path.getmtime(ruta)) < ttl_horas * 3600:
        try:
            with open(ruta, "rb") as f:
                return pickle.load(f)
        except Exception:  # noqa: BLE001
            pass
    db = _db()
    if db is not None:
        guardado = db.cache_leer(clave, ttl_horas)
        if guardado is not None:
            valor, creado = guardado
            _a_disco(ruta, valor)
            os.utime(ruta, (creado, creado))   # que venza cuando vence en la base, no más tarde
            return valor
    t0 = time.time()
    valor = funcion()
    if valor is not None:
        _a_disco(ruta, valor)
        if db is not None and time.time() - t0 > LENTO_SEG:
            db.cache_guardar(clave, valor)
    return valor
