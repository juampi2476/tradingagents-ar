"""Memoria persistente: usuarios, sesiones, análisis, estrategias seguidas y portafolios.

- Si existe DATABASE_URL (Postgres, ej. Neon) la usa: los datos sobreviven aunque
  el servidor gratis se duerma o se reinicie.
- Si no, usa un archivo SQLite local (~/.tradingagents_ar.db), ideal para tu Mac.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
import zlib

URL = os.getenv("DATABASE_URL", "")
ES_PG = URL.startswith("postgres")
_LOCK = threading.Lock()
_conn_sqlite = None

ESQUEMA = [
    """CREATE TABLE IF NOT EXISTS usuarios (
        email TEXT PRIMARY KEY, creado TEXT, ultimo_login TEXT,
        dia_mail INTEGER DEFAULT 0, hora_mail INTEGER DEFAULT 10, mail_semanal INTEGER DEFAULT 1,
        perfil TEXT DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS codigos (
        email TEXT PRIMARY KEY, hash TEXT, expira TEXT, intentos INTEGER DEFAULT 0, enviado TEXT)""",
    """CREATE TABLE IF NOT EXISTS sesiones (token TEXT PRIMARY KEY, email TEXT, expira TEXT)""",
    """CREATE TABLE IF NOT EXISTS analisis (
        id TEXT PRIMARY KEY, email TEXT, ticker TEXT, tipo TEXT, fecha TEXT, creado TEXT,
        decision TEXT, exposicion REAL, stop REAL, objetivo REAL, horizonte INTEGER, confianza REAL,
        precio REAL, precio_usd REAL, ccl REAL, resumen TEXT, plan TEXT, ia TEXT, semanal INTEGER DEFAULT 0,
        datos TEXT)""",
    """CREATE TABLE IF NOT EXISTS seguimientos (
        email TEXT, ticker TEXT, tipo TEXT, estrategia TEXT DEFAULT '', activo INTEGER DEFAULT 1,
        creado TEXT, ultimo_envio TEXT, PRIMARY KEY (email, ticker))""",
    """CREATE TABLE IF NOT EXISTS portafolios (
        email TEXT PRIMARY KEY, posiciones TEXT, efectivo TEXT, fuente TEXT, actualizado TEXT)""",
    """CREATE TABLE IF NOT EXISTS tareas (nombre TEXT PRIMARY KEY, ultimo TEXT, estado TEXT)""",
    """CREATE TABLE IF NOT EXISTS quant_config (email TEXT PRIMARY KEY, config TEXT, actualizado TEXT, ultimo_envio TEXT)""",
    """CREATE TABLE IF NOT EXISTS quant_historial (email TEXT, fecha TEXT, datos TEXT, PRIMARY KEY (email, fecha))""",
    """CREATE TABLE IF NOT EXISTS cache_kv (clave TEXT PRIMARY KEY, creado REAL, datos TEXT)""",
    """CREATE TABLE IF NOT EXISTS limites (clave TEXT, t REAL)""",
    """CREATE INDEX IF NOT EXISTS limites_clave_t ON limites (clave, t)""",
]


# ------------------------------------------------------------------ conexión

def _sqlite():
    global _conn_sqlite
    if _conn_sqlite is None:
        ruta = os.getenv("SQLITE_PATH", os.path.expanduser("~/.tradingagents_ar.db"))
        _conn_sqlite = sqlite3.connect(ruta, check_same_thread=False)
        _conn_sqlite.row_factory = sqlite3.Row
    return _conn_sqlite


_conn_pg = None
_ultimo_uso = 0.0
_LOCK_PG = threading.Lock()
_INACTIVA_SEG = 120   # Neon cierra las conexiones quietas: pasado esto, se abre una nueva


def _conectar():
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(URL, row_factory=dict_row, autocommit=True, connect_timeout=15,
                           keepalives=1, keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
    # (el conector agrupado de Neon no acepta "options=-c statement_timeout"; por eso no se usa)


def _pg():
    """Conexión reutilizada (abrir una con TLS cuesta ~0,3-1 s), pero se renueva si estuvo quieta."""
    global _conn_pg, _ultimo_uso
    if _conn_pg is not None and (_conn_pg.closed or time.time() - _ultimo_uso > _INACTIVA_SEG):
        try:
            _conn_pg.close()
        except Exception:  # noqa: BLE001
            pass
        _conn_pg = None
    if _conn_pg is None:
        _conn_pg = _conectar()
    _ultimo_uso = time.time()
    return _conn_pg


def _correr(c, sql, params, uno, todos):
    cur = c.execute(sql, params)
    if uno:
        r = cur.fetchone()
        return dict(r) if r else None
    if todos:
        return [dict(r) for r in cur.fetchall()]
    return None


def ejecutar(sql: str, params: tuple = (), uno: bool = False, todos: bool = False):
    """SQL con '?' como marcador (se traduce a %s en Postgres)."""
    global _conn_pg
    if ES_PG:
        sql = sql.replace("?", "%s")
        if not _LOCK_PG.acquire(timeout=20):
            # la conexión compartida está ocupada hace mucho: esta consulta usa una propia y la cierra
            with _conectar() as c:
                return _correr(c, sql, params, uno, todos)
        try:
            for intento in range(2):   # si la conexión se cortó, se reconecta una vez
                try:
                    return _correr(_pg(), sql, params, uno, todos)
                except Exception:  # noqa: BLE001
                    try:
                        if _conn_pg is not None:
                            _conn_pg.close()
                    except Exception:  # noqa: BLE001
                        pass
                    _conn_pg = None
                    if intento:
                        raise
        finally:
            _LOCK_PG.release()
    c = _sqlite()
    with _LOCK_PG:
        r = _correr(c, sql, params, uno, todos)
        c.commit()
        return r


def iniciar():
    for s in ESQUEMA:
        ejecutar(s)
    _agregar_columna("seguimientos", "frecuencia", "TEXT DEFAULT 'semanal'")
    _agregar_columna("usuarios", "resumen_diario", "INTEGER DEFAULT 0")


def _agregar_columna(tabla: str, col: str, tipo: str):
    """Agrega una columna nueva sin tocar los datos existentes (no hace nada si ya está)."""
    if ES_PG:
        ejecutar(f"ALTER TABLE {tabla} ADD COLUMN IF NOT EXISTS {col} {tipo}")
        return
    if col not in {r["name"] for r in ejecutar(f"PRAGMA table_info({tabla})", todos=True)}:
        ejecutar(f"ALTER TABLE {tabla} ADD COLUMN {col} {tipo}")


def ahora() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _comprimir(obj) -> str:
    return base64.b64encode(zlib.compress(json.dumps(obj, ensure_ascii=False, default=str).encode(), 6)).decode()


def _descomprimir(txt):
    if not txt:
        return None
    try:
        return json.loads(zlib.decompress(base64.b64decode(txt)).decode())
    except Exception:  # noqa: BLE001
        return None


def _upsert(tabla, claves: dict, valores: dict):
    cols = list(claves) + list(valores)
    ph = ", ".join("?" for _ in cols)
    upd = ", ".join(f"{k}=excluded.{k}" for k in valores) or f"{list(claves)[0]}=excluded.{list(claves)[0]}"
    ejecutar(f"INSERT INTO {tabla} ({', '.join(cols)}) VALUES ({ph}) "
             f"ON CONFLICT ({', '.join(claves)}) DO UPDATE SET {upd}",
             tuple(claves.values()) + tuple(valores.values()))


# ------------------------------------------------------------------ usuarios y login

def _hash(codigo: str, email: str) -> str:
    return hashlib.sha256(f"{email}:{codigo}:{os.getenv('SECRETO', 'ta-ar')}".encode()).hexdigest()


def crear_codigo(email: str) -> str | None:
    """Genera un código de 6 dígitos (válido 15 min). None si se pidió hace menos de 45 s."""
    previo = ejecutar("SELECT enviado FROM codigos WHERE email=?", (email,), uno=True)
    if previo and previo.get("enviado"):
        try:
            if (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(previo["enviado"])).total_seconds() < 45:
                return None
        except ValueError:
            pass
    codigo = f"{secrets.randbelow(1_000_000):06d}"
    expira = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=15)).isoformat(timespec="seconds")
    _upsert("codigos", {"email": email}, {"hash": _hash(codigo, email), "expira": expira, "intentos": 0,
                                         "enviado": ahora()})
    return codigo


def verificar_codigo(email: str, codigo: str) -> str | None:
    """Devuelve un token de sesión si el código es correcto."""
    # Cada intento se cuenta ANTES de comparar, con un incremento atómico en la base: dos pedidos en paralelo
    # no pueden saltearse el máximo de 5 (antes se leía, se comparaba y recién después se sumaba).
    ejecutar("UPDATE codigos SET intentos=intentos+1 WHERE email=?", (email,))
    r = ejecutar("SELECT * FROM codigos WHERE email=?", (email,), uno=True)
    if not r or r["intentos"] > 5 or dt.datetime.fromisoformat(r["expira"]) < dt.datetime.now(dt.timezone.utc):
        return None
    if not secrets.compare_digest(r["hash"], _hash(codigo.strip(), email)):
        return None
    # Consumo ATÓMICO: un solo DELETE ... RETURNING. Si llegan dos pedidos a la vez con el mismo código válido,
    # solo uno borra la fila y recibe la sesión; el otro no borra nada y no entra (antes los dos podían pasar las
    # comprobaciones y crear dos sesiones). Funciona igual en SQLite (>= 3.35) y en PostgreSQL.
    consumido = ejecutar("DELETE FROM codigos WHERE email=? AND hash=? AND intentos<=5 RETURNING email",
                         (email, r["hash"]), uno=True)
    if not consumido:
        return None
    return crear_sesion(email)


def crear_sesion(email: str) -> str:
    token = secrets.token_urlsafe(32)
    expira = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=60)).isoformat(timespec="seconds")
    ejecutar("INSERT INTO sesiones (token, email, expira) VALUES (?, ?, ?)", (token, email, expira))
    # Un solo INSERT ... ON CONFLICT (SQLite >= 3.24 y PostgreSQL): antes se consultaba y después se insertaba,
    # y dos logins a la vez del mismo usuario nuevo chocaban con la clave única.
    ejecutar("INSERT INTO usuarios (email, creado, ultimo_login) VALUES (?, ?, ?) "
             "ON CONFLICT (email) DO UPDATE SET ultimo_login = excluded.ultimo_login", (email, ahora(), ahora()))
    return token


def email_de_sesion(token: str | None) -> str | None:
    if not token:
        return None
    r = ejecutar("SELECT email, expira FROM sesiones WHERE token=?", (token,), uno=True)
    if not r or dt.datetime.fromisoformat(r["expira"]) < dt.datetime.now(dt.timezone.utc):
        return None
    return r["email"]


def cerrar_sesion(token: str):
    ejecutar("DELETE FROM sesiones WHERE token=?", (token,))


def usuario(email: str) -> dict:
    return ejecutar("SELECT email, creado, dia_mail, hora_mail, mail_semanal, resumen_diario FROM usuarios WHERE email=?",
                    (email,), uno=True) or {}


def actualizar_usuario(email: str, **campos):
    permitidos = {k: v for k, v in campos.items() if k in ("dia_mail", "hora_mail", "mail_semanal", "resumen_diario")}
    for k, v in permitidos.items():
        ejecutar(f"UPDATE usuarios SET {k}=? WHERE email=?", (v, email))


# ------------------------------------------------------------------ análisis (memoria)

def guardar_analisis(id_: str, email: str | None, res: dict, semanal: bool = False):
    d = res.get("decision", {})
    p = res.get("paquete") or {}
    r = p.get("resumen") or {}
    a = p.get("arbitraje") or {}
    ejecutar("""INSERT INTO analisis (id, email, ticker, tipo, fecha, creado, decision, exposicion, stop, objetivo,
                horizonte, confianza, precio, precio_usd, ccl, resumen, plan, ia, semanal, datos)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
             (id_, email, res.get("ticker"), res.get("tipo"), res.get("fecha"), ahora(), d.get("decision"),
              d.get("exposicion"), d.get("stop_loss_pct"), d.get("take_profit_pct"), d.get("horizonte_dias"),
              d.get("confianza"), r.get("ultimo"), a.get("precio_usd"), a.get("ccl_mercado"), d.get("resumen"),
              (res.get("plan") or "")[:4000], res.get("ia"), 1 if semanal else 0, _comprimir(res)))


def leer_analisis(id_: str) -> dict | None:
    r = ejecutar("SELECT datos FROM analisis WHERE id=?", (id_,), uno=True)
    return _descomprimir(r["datos"]) if r else None


def historial(email: str, ticker: str | None = None, limite: int = 50) -> list:
    sql = ("SELECT id, ticker, tipo, fecha, creado, decision, exposicion, stop, objetivo, horizonte, confianza, "
           "precio, precio_usd, ccl, resumen, ia, semanal FROM analisis WHERE email=?")
    params = [email]
    if ticker:
        sql += " AND ticker=?"
        params.append(ticker)
    sql += " ORDER BY creado DESC LIMIT ?"
    params.append(limite)
    return ejecutar(sql, tuple(params), todos=True)


def ultimo_analisis(email: str, ticker: str) -> dict | None:
    h = historial(email, ticker, 1)
    return h[0] if h else None


# ------------------------------------------------------------------ estrategias seguidas

def seguir(email: str, ticker: str, tipo: str, estrategia: str = ""):
    previo = ejecutar("SELECT estrategia FROM seguimientos WHERE email=? AND ticker=?", (email, ticker), uno=True)
    _upsert("seguimientos", {"email": email, "ticker": ticker},
            {"tipo": tipo, "estrategia": estrategia or (previo or {}).get("estrategia", ""), "activo": 1,
             "creado": ahora()})


def dejar_de_seguir(email: str, ticker: str):
    ejecutar("UPDATE seguimientos SET activo=0 WHERE email=? AND ticker=?", (email, ticker))


def guardar_estrategia(email: str, ticker: str, estrategia: str):
    ejecutar("UPDATE seguimientos SET estrategia=? WHERE email=? AND ticker=?", (estrategia[:2000], email, ticker))


def seguimientos(email: str, solo_activos: bool = True) -> list:
    sql = "SELECT * FROM seguimientos WHERE email=?" + (" AND activo=1" if solo_activos else "") + " ORDER BY ticker"
    return ejecutar(sql, (email,), todos=True)


def guardar_frecuencia(email: str, ticker: str, frecuencia: str):
    ejecutar("UPDATE seguimientos SET frecuencia=? WHERE email=? AND ticker=?", (frecuencia, email, ticker))


def marcar_envio(email: str, ticker: str):
    ejecutar("UPDATE seguimientos SET ultimo_envio=? WHERE email=? AND ticker=?", (ahora(), email, ticker))


def usuarios_resumen_diario() -> list:
    return ejecutar("SELECT email FROM usuarios WHERE resumen_diario=1", todos=True)


def usuarios_con_seguimientos() -> list:
    return ejecutar("""SELECT u.email, u.dia_mail, u.hora_mail, u.mail_semanal FROM usuarios u
                       WHERE u.mail_semanal=1 AND EXISTS (SELECT 1 FROM seguimientos s
                       WHERE s.email=u.email AND s.activo=1)""", todos=True)


# ------------------------------------------------------------------ portafolio

def guardar_portafolio(email: str, posiciones: list, efectivo: dict, fuente: str):
    _upsert("portafolios", {"email": email},
            {"posiciones": json.dumps(posiciones), "efectivo": json.dumps(efectivo), "fuente": fuente,
             "actualizado": ahora()})


def leer_portafolio(email: str) -> dict | None:
    r = ejecutar("SELECT * FROM portafolios WHERE email=?", (email,), uno=True)
    if not r:
        return None
    return {"posiciones": json.loads(r["posiciones"] or "[]"), "efectivo": json.loads(r["efectivo"] or "{}"),
            "fuente": r["fuente"], "actualizado": r["actualizado"]}


# ------------------------------------------------------------------ tareas programadas

def marcar_tarea(nombre: str, estado: str):
    _upsert("tareas", {"nombre": nombre}, {"ultimo": ahora(), "estado": estado})


def leer_tarea(nombre: str) -> dict | None:
    return ejecutar("SELECT * FROM tareas WHERE nombre=?", (nombre,), uno=True)


# ------------------------------------------------------------------ analista quant

def guardar_quant_config(email: str, config: dict):
    _upsert("quant_config", {"email": email}, {"config": json.dumps(config), "actualizado": ahora()})


def leer_quant_config(email: str) -> dict | None:
    r = ejecutar("SELECT config, actualizado, ultimo_envio FROM quant_config WHERE email=?", (email,), uno=True)
    if not r:
        return None
    return {**json.loads(r["config"] or "{}"), "actualizado": r["actualizado"], "ultimo_envio": r["ultimo_envio"]}


def quant_usuarios() -> list:
    rows = ejecutar("SELECT email, config, ultimo_envio FROM quant_config", todos=True) or []
    return [{"email": r["email"], **json.loads(r["config"] or "{}"), "ultimo_envio": r["ultimo_envio"]} for r in rows]


def marcar_quant_envio(email: str):
    ejecutar("UPDATE quant_config SET ultimo_envio=? WHERE email=?", (ahora(), email))


def guardar_quant_historial(email: str, fecha: str, datos: dict):
    _upsert("quant_historial", {"email": email, "fecha": fecha}, {"datos": _comprimir(datos)})


def quant_historial(email: str, limite: int = 24) -> list:
    rows = ejecutar("SELECT fecha, datos FROM quant_historial WHERE email=? ORDER BY fecha DESC LIMIT ?",
                    (email, limite), todos=True) or []
    return [{"fecha": r["fecha"], **(_descomprimir(r["datos"]) or {})} for r in rows]


# ------------------------------------------------------------------ caché persistente (sobrevive a reinicios)

def _clave_cache() -> bytes:
    """Clave para firmar el caché. Sale de las variables de entorno del servidor (CACHE_CLAVE o, si no
    está, la URL de la base), que no están guardadas en la base: quien solo pueda escribir la tabla no
    puede fabricar un blob válido."""
    import hashlib
    sec = os.getenv("CACHE_CLAVE") or os.getenv("DATABASE_URL") or os.getenv("APP_CLAVE") or ""
    return hashlib.sha256(("cache-v1|" + sec).encode()).digest()


def cache_leer(clave: str, ttl_horas: float):
    """(objeto, cuándo se guardó) si tiene menos de ttl_horas y la firma HMAC es válida; si no, None.
    Un pickle se deserializa SOLO si lo firmó este servidor (un pickle alterado podría ejecutar código)."""
    import hmac
    import pickle
    import time
    try:
        r = ejecutar("SELECT creado, datos FROM cache_kv WHERE clave=?", (clave,), uno=True)
    except Exception:  # noqa: BLE001
        return None
    if not r or time.time() - float(r["creado"] or 0) > ttl_horas * 3600:
        return None
    try:
        firma, _, cuerpo = str(r["datos"]).partition(":")
        if not cuerpo:
            return None                       # formato viejo, sin firma: se recalcula
        crudo = base64.b64decode(cuerpo)
        esperada = hmac.new(_clave_cache(), clave.encode() + b"|" + crudo, "sha256").hexdigest()
        if not hmac.compare_digest(firma, esperada):
            return None                       # alterado: no se deserializa
        return pickle.loads(zlib.decompress(crudo)), float(r["creado"])
    except Exception:  # noqa: BLE001
        return None


def cache_guardar(clave: str, obj) -> None:
    import hmac
    import pickle
    import random
    import time
    try:
        crudo = zlib.compress(pickle.dumps(obj, protocol=4), 6)
        firma = hmac.new(_clave_cache(), clave.encode() + b"|" + crudo, "sha256").hexdigest()
        datos = firma + ":" + base64.b64encode(crudo).decode()
        if len(datos) > 20_000_000:
            return
        _upsert("cache_kv", {"clave": clave}, {"creado": time.time(), "datos": datos})
        if random.random() < 0.05:   # limpieza de vez en cuando: lo de más de 3 días no sirve
            ejecutar("DELETE FROM cache_kv WHERE creado < ?", (time.time() - 3 * 86400,))
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ límites de pedidos (login)

def contar_intento(clave: str, ventana_seg: float) -> int:
    """Registra un intento y devuelve cuántos hubo en la ventana (incluido este). En la BASE, no en memoria:
    sobrevive a reinicios y se comparte entre instancias. Primero se inserta (y se confirma: autocommit) y después
    se cuenta; así, aunque lleguen pedidos en paralelo, el k-ésimo en insertarse ve al menos k intentos y nunca
    pasan más que el máximo (con una ráfaga simultánea puede frenar antes: los rechazados también cuentan)."""
    t = time.time()
    ejecutar("INSERT INTO limites (clave, t) VALUES (?, ?)", (clave[:200], t))
    r = ejecutar("SELECT COUNT(*) AS n FROM limites WHERE clave=? AND t>?", (clave[:200], t - ventana_seg), uno=True)
    if secrets.randbelow(200) == 0:                       # limpieza de vez en cuando (nada sirve pasado un día)
        ejecutar("DELETE FROM limites WHERE t<?", (t - 86400,))
    return int(r["n"]) if r else 1


def borrar_limites() -> None:
    """Solo para pruebas."""
    ejecutar("DELETE FROM limites")
