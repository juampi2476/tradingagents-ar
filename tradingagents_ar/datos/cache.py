"""Caché en disco muy simple (pickle). Evita bajar dos veces lo mismo."""
import hashlib
import os
import pickle
import time

from ..config import CONFIG


def _ruta(clave: str) -> str:
    os.makedirs(CONFIG["cache_dir"], exist_ok=True)
    h = hashlib.md5(clave.encode()).hexdigest()
    return os.path.join(CONFIG["cache_dir"], h + ".pkl")


def cacheado(clave: str, funcion, ttl_horas: float = 12):
    """Devuelve el valor cacheado si es reciente; si no, llama a `funcion()`."""
    ruta = _ruta(clave)
    if os.path.exists(ruta) and (time.time() - os.path.getmtime(ruta)) < ttl_horas * 3600:
        with open(ruta, "rb") as f:
            return pickle.load(f)
    valor = funcion()
    if valor is not None:
        with open(ruta, "wb") as f:
            pickle.dump(valor, f)
    return valor
