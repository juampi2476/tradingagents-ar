"""Cliente de IA para todos los proveedores, eligiendo solo el mejor modelo.

Proveedores: Claude (Anthropic), OpenAI, Gemini (Google), Grok (xAI), DeepSeek,
Mistral, OpenRouter, Groq y Ollama (local). Más "mock" para probar sin IA.

Cómo elige el modelo (como el paper: uno "profundo" para debatir y decidir y uno
"rápido" para los analistas):
  1. Le pide a cada proveedor la lista de modelos que tiene HOY.
  2. Busca la familia preferida (ej. Claude Opus, Gemini Pro, GPT Astra) y toma
     la versión más nueva. Si no encuentra, usa una lista de respaldo.
  3. Si un modelo no existe más, se quedó sin cupo o falla, prueba el siguiente.
  4. Si el proveedor entero falla (clave mala, sin crédito), pasa a otro proveedor
     configurado (respaldo automático).
Reintenta solo ante límites por minuto (429) y errores temporales del servidor.

Podés forzar modelos con TA_MODELO_PROFUNDO / TA_MODELO_RAPIDO, o por proveedor,
ej. GEMINI_MODELO_PROFUNDO.
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
from collections import Counter

import requests

from .config import CONFIG

VER = r"(\d{1,2}(?:[.-]\d{1,2})*)"  # versiones tipo 5-5 o 6.3 (no fechas de snapshot)

PROVEEDORES = {
    "anthropic": {
        "nombre": "Claude (Anthropic)", "env": ["ANTHROPIC_API_KEY"], "base": None, "gratis": False,
        "web": "https://console.anthropic.com",
        "profundo": [rf"^claude-opus-{VER}$", rf"^claude-sonnet-{VER}$"],
        "rapido": [rf"^claude-sonnet-{VER}$", rf"^claude-haiku-{VER}$"],
        "fijos_profundo": ["claude-opus-5-5", "claude-sonnet-5-5"],
        "fijos_rapido": ["claude-sonnet-5-5", "claude-haiku-5-5"],
    },
    "openai": {
        "nombre": "ChatGPT (OpenAI)", "env": ["OPENAI_API_KEY"], "base": None, "gratis": False,
        "web": "https://platform.openai.com/api-keys", "razona": True,
        "profundo": [rf"^gpt-{VER}-astra$", rf"^gpt-{VER}-sol$", rf"^gpt-{VER}$"],
        "rapido": [rf"^gpt-{VER}-sol$", rf"^gpt-{VER}-terra$", rf"^gpt-{VER}-mini$"],
        "fijos_profundo": ["gpt-6.3-astra", "gpt-6.2-astra", "gpt-6-astra", "gpt-6.2-sol", "gpt-5.6-sol"],
        "fijos_rapido": ["gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.1-terra", "gpt-5.6-sol"],
    },
    "gemini": {
        "nombre": "Gemini (Google)", "env": ["GEMINI_API_KEY", "GOOGLE_API_KEY"], "gratis": True,
        "base": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "web": "https://aistudio.google.com/apikey", "razona": True,
        "profundo": [rf"^gemini-{VER}-pro(?:-preview)?$", rf"^gemini-{VER}-flash$"],
        "rapido": [rf"^gemini-{VER}-flash$", rf"^gemini-{VER}-flash-lite$"],
        "extra": [rf"^gemini-{VER}-flash-lite(?:-preview)?$"],
        "fijos_profundo": ["gemini-3.1-pro-preview", "gemini-3.8-flash", "gemini-3.5-flash-lite"],
        "fijos_rapido": ["gemini-3.8-flash", "gemini-3.5-flash-lite"],
    },
    "xai": {
        "nombre": "Grok (xAI)", "env": ["XAI_API_KEY"], "base": "https://api.x.ai/v1", "gratis": False,
        "web": "https://console.x.ai", "razona": True,
        "profundo": [rf"^grok-{VER}$", rf"^grok-{VER}-latest$"],
        "rapido": [rf"^grok-{VER}-fast(?:-[a-z-]+)?$", rf"^grok-{VER}-mini$", rf"^grok-{VER}$"],
        "fijos_profundo": ["grok-4"], "fijos_rapido": ["grok-4-fast", "grok-4"],
    },
    "deepseek": {
        "nombre": "DeepSeek", "env": ["DEEPSEEK_API_KEY"], "base": "https://api.deepseek.com", "gratis": False,
        "web": "https://platform.deepseek.com",
        "profundo": [rf"^deepseek-v{VER}-pro$", r"^deepseek-pro$", r"^deepseek-flash$"],
        "rapido": [r"^deepseek-flash$", rf"^deepseek-v{VER}-flash$"],
        "fijos_profundo": ["deepseek-v4-pro", "deepseek-flash"], "fijos_rapido": ["deepseek-flash", "deepseek-v4-flash"],
    },
    "mistral": {
        "nombre": "Mistral", "env": ["MISTRAL_API_KEY"], "base": "https://api.mistral.ai/v1", "gratis": True,
        "web": "https://console.mistral.ai",
        "profundo": [], "rapido": [],
        "fijos_profundo": ["mistral-large-latest", "mistral-medium-latest"],
        "fijos_rapido": ["mistral-medium-latest", "mistral-small-latest"],
    },
    "openrouter": {
        # Por defecto usa SOLO modelos gratis (":free"): no cobra nada aunque no tengas saldo.
        # Si cargaste crédito y querés los pagos, poné OPENROUTER_SOLO_GRATIS=no.
        "nombre": "OpenRouter (modelos gratis)", "env": ["OPENROUTER_API_KEY"], "gratis": True,
        "base": "https://openrouter.ai/api/v1", "web": "https://openrouter.ai/keys",
        "profundo": [r"^openai/gpt-oss-120b:free$", r"^deepseek/deepseek-.*:free$", r"^qwen/qwen3-.*:free$",
                     r"^moonshotai/kimi-.*:free$", r"^meta-llama/llama-.*70b.*:free$", r"^google/gemma-.*:free$",
                     r"^[a-z0-9-]+/.+:free$"],
        "rapido": [r"^openai/gpt-oss-20b:free$", r"^openai/gpt-oss-120b:free$", r"^qwen/qwen3-.*:free$",
                   r"^meta-llama/llama-.*:free$", r"^google/gemma-.*:free$", r"^[a-z0-9-]+/.+:free$"],
        "fijos_profundo": ["openai/gpt-oss-120b:free", "deepseek/deepseek-r1:free"],
        "fijos_rapido": ["openai/gpt-oss-20b:free", "openai/gpt-oss-120b:free"],
    },
    "groq": {
        "nombre": "Groq (modelos abiertos, muy rápido)", "env": ["GROQ_API_KEY"], "gratis": True,
        "base": "https://api.groq.com/openai/v1", "web": "https://console.groq.com/keys",
        "profundo": [], "rapido": [],
        "fijos_profundo": ["openai/gpt-oss-120b", "moonshotai/kimi-k2-instruct-0905", "qwen/qwen3-32b",
                           "llama-3.3-70b-versatile"],
        "fijos_rapido": ["openai/gpt-oss-20b", "openai/gpt-oss-120b", "llama-3.1-8b-instant"],
    },
    "ollama": {
        "nombre": "Ollama (local, en tu compu)", "env": [], "gratis": True, "base": None, "web": "https://ollama.com",
        "profundo": [], "rapido": [], "fijos_profundo": ["qwen3", "llama3.1"], "fijos_rapido": ["qwen3", "llama3.1"],
    },
}

# orden de preferencia para "automático"
GEMINI_NATIVO = "https://generativelanguage.googleapis.com/v1beta"


class ErrorHTTP(Exception):
    def __init__(self, status_code, message, response=None):
        super().__init__(message)
        self.status_code, self.message, self.response = status_code, message, response


ORDEN_AUTO = ["anthropic", "openai", "gemini", "xai", "deepseek", "mistral", "openrouter", "groq", "ollama"]

_CACHE_MODELOS: dict[str, tuple[float, list]] = {}
_AGOTADOS: dict[tuple, float] = {}   # (proveedor, modelo) -> hasta cuándo no usarlo
_LOCK = threading.Lock()


class ErrorProveedor(Exception):
    """El proveedor entero no sirve (clave inválida, sin crédito, caído)."""


class ErrorModelo(Exception):
    """Este modelo puntual no sirve: probar el siguiente."""


def _clave(prov: str) -> str:
    for v in PROVEEDORES[prov]["env"]:
        if os.getenv(v):
            return os.getenv(v)
    return ""


def _ollama_url() -> str:
    return os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")


def configurado(prov: str) -> bool:
    if prov == "mock":
        return True
    if prov == "ollama":
        return bool(os.getenv("OLLAMA_URL") or os.getenv("TA_OLLAMA"))
    return bool(_clave(prov))


def disponibles() -> list[dict]:
    """Proveedores con clave cargada, en orden de preferencia (para la página)."""
    out = []
    for p in ORDEN_AUTO:
        if configurado(p):
            out.append({"id": p, "nombre": PROVEEDORES[p]["nombre"], "gratis": PROVEEDORES[p]["gratis"]})
    return out


# ----------------------------------------------------------------- modelos

def listar_modelos(prov: str) -> list:
    """IDs de modelos que el proveedor ofrece hoy (cacheado 6 h). [] si no se pudo."""
    with _LOCK:
        c = _CACHE_MODELOS.get(prov)
        if c and time.time() - c[0] < 6 * 3600:
            return c[1]
    ids = []
    try:
        if prov == "anthropic":
            r = requests.get("https://api.anthropic.com/v1/models?limit=1000", timeout=15,
                             headers={"x-api-key": _clave(prov), "anthropic-version": "2023-06-01"})
            r.raise_for_status()
            ids = [m["id"] for m in r.json().get("data", [])]
        elif prov == "gemini":
            r = requests.get(GEMINI_NATIVO + "/models?pageSize=1000", timeout=15,
                             headers={"x-goog-api-key": _clave(prov)})
            r.raise_for_status()
            ids = [m["name"].replace("models/", "") for m in r.json().get("models", [])
                   if "generateContent" in m.get("supportedGenerationMethods", ["generateContent"])]
        elif prov == "ollama":
            r = requests.get(_ollama_url() + "/api/tags", timeout=5)
            r.raise_for_status()
            ids = [m["name"] for m in r.json().get("models", [])]
        elif not PROVEEDORES[prov].get("sin_lista"):
            r = requests.get(_base(prov).rstrip("/") + "/models", timeout=15,
                             headers={"Authorization": f"Bearer {_clave(prov)}"})
            r.raise_for_status()
            ids = [m.get("id", "").replace("models/", "") for m in r.json().get("data", [])]
    except Exception as e:  # noqa: BLE001
        print(f"[llm] no pude listar modelos de {prov}: {e}")
        ids = []
    with _LOCK:
        _CACHE_MODELOS[prov] = (time.time(), ids)
    return ids


def _version(m: re.Match) -> tuple:
    g = m.group(1) if m.groups() else ""
    return tuple(int(x) for x in re.split(r"[.-]", g) if x.isdigit()) if g else (0,)


def candidatos(prov: str, profundo: bool) -> list:
    """Modelos a probar, del mejor al peor."""
    p = PROVEEDORES[prov]
    tipo = "PROFUNDO" if profundo else "RAPIDO"
    forzado = os.getenv(f"{prov.upper()}_MODELO_{tipo}") or os.getenv(f"TA_MODELO_{tipo}")
    economica = CONFIG.get("calidad") == "economica"
    familias = p["rapido"] if (economica or not profundo) else p["profundo"]
    fijos = p["fijos_rapido"] if (economica or not profundo) else p["fijos_profundo"]
    if economica and not profundo:
        familias, fijos = list(reversed(p["rapido"])), list(reversed(p["fijos_rapido"]))
    # reemplazos: el resto de las familias del proveedor (ej. Flash-Lite si se agotó Pro y Flash)
    otras = p["profundo"] + p["rapido"] + p.get("extra", [])
    familias = familias + [f for f in otras if f not in familias]
    fijos = fijos + [f for f in p["fijos_profundo"] + p["fijos_rapido"] if f not in fijos]
    hay = listar_modelos(prov)
    por_familia = []
    for fam in familias:
        rx = re.compile(fam)
        enc = [(m, rx.match(m)) for m in hay]
        por_familia.append([m for m, _ in sorted([(m, mt) for m, mt in enc if mt],
                                                 key=lambda x: _version(x[1]), reverse=True)])
    lista = []
    # 1º la versión más nueva de cada familia (en orden de preferencia), después las anteriores
    for grupo in por_familia:
        if grupo and grupo[0] not in lista:
            lista.append(grupo[0])
    for grupo in por_familia:
        lista += [m for m in grupo[1:] if m not in lista]
    if hay:
        lista += [f for f in fijos if f in hay and f not in lista]
        if prov == "ollama" and not lista:
            lista = hay[:3]
    else:
        lista += [f for f in fijos if f not in lista]
    if prov == "openrouter" and os.getenv("OPENROUTER_SOLO_GRATIS", "si").lower() in ("no", "false", "0"):
        lista = ["openrouter/auto"]
    if forzado:
        lista = [forzado] + [m for m in lista if m != forzado]
    ahora = time.time()
    disponibles_ya = [m for m in lista if _AGOTADOS.get((prov, m), 0) < ahora]
    return (disponibles_ya or lista)[:8]


def _base(prov: str):
    if prov == "ollama":
        return _ollama_url() + "/v1"
    return PROVEEDORES[prov]["base"]


# ----------------------------------------------------------------- cliente

# Modelos chicos: sirven para resumir datos, no para debatir y decidir
# (los modelos gratis de OpenRouter y Groq no cuentan: se saturan y cada consulta tardaba minutos)
SIN_GRANDES = {"openrouter", "groq", "ollama"}
_LIMITE = threading.local()       # segundos de espera de la consulta en curso (por hilo)
_SIN_GRANDE_HASTA: dict = {}      # proveedor -> hasta cuándo no volver a buscarle un modelo grande
BASICO = re.compile(r"lite|small|(?<!ge)mini\b|nano|instant|(?<!\d)(?:8|20|32)b\b", re.I)


class LLM:
    def __init__(self, proveedor: str | None = None, respaldo: bool | None = None, intentos: int = 5):
        pedido = proveedor or CONFIG["proveedor"] or "auto"
        self.intentos = intentos
        respaldo = CONFIG.get("respaldo_automatico", True) if respaldo is None else respaldo
        self.llamadas = 0
        self.tokens = 0
        self.usados: Counter = Counter()
        self._clientes = {}
        if pedido == "mock":
            self.cadena = ["mock"]
        elif pedido == "auto":
            self.cadena = [p for p in ORDEN_AUTO if configurado(p)]
            if not self.cadena:
                raise RuntimeError("No hay ninguna IA configurada. Cargá al menos una clave "
                                   "(ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY, GROQ_API_KEY, …).")
        else:
            if pedido not in PROVEEDORES:
                raise RuntimeError(f"Proveedor desconocido: {pedido}")
            if not configurado(pedido):
                env = " o ".join(PROVEEDORES[pedido]["env"]) or "OLLAMA_URL"
                raise RuntimeError(f"Falta la variable de entorno {env} para el proveedor {pedido}")
            self.cadena = [pedido]
            if respaldo:
                self.cadena += [p for p in ORDEN_AUTO if p != pedido and configurado(p)]
        self.proveedor = self.cadena[0]
        # en automático, para decidir se prefiere un modelo grande de otra IA antes que el chico de la primera
        self.evitar_basicos = pedido == "auto" and os.getenv("TA_EVITAR_BASICOS", "si").lower() not in ("no", "0", "false")
        self._muertos: set = set()          # proveedores que fallaron del todo
        self._errores_modelo: list = []     # para explicar bien si todo falla
        self._modelo_ok: dict = {}          # (prov, profundo) -> modelo que anduvo

    # --- descripción para mostrar
    def descripcion(self) -> str:
        if self.proveedor == "mock":
            return "Modo prueba (sin IA)"
        if not self.usados:
            return PROVEEDORES[self.proveedor]["nombre"]
        partes = {}
        for (prov, mod), n in self.usados.most_common():
            partes.setdefault(PROVEEDORES[prov]["nombre"], []).append(mod)
        return " · ".join(f"{k}: {', '.join(dict.fromkeys(v))}" for k, v in partes.items())

    def modelos_usados(self) -> list:
        return [{"proveedor": p, "nombre": PROVEEDORES[p]["nombre"], "modelo": m, "llamadas": n}
                for (p, m), n in self.usados.most_common()]

    # --- llamada pública
    def chat(self, sistema: str, usuario: str, profundo: bool = False, mock=None) -> str:
        self.llamadas += 1
        if self.cadena == ["mock"]:
            return mock(usuario) if callable(mock) else (mock or "[mock] sin análisis")
        errores = []
        if profundo and self.evitar_basicos:
            for prov in self.cadena:
                if prov not in self._muertos and prov not in SIN_GRANDES and _SIN_GRANDE_HASTA.get(prov, 0) < time.time():
                    try:
                        return self._chat_proveedor(prov, sistema, usuario, True, solo_grandes=True)
                    except ErrorProveedor as e:      # no se descarta: todavía le quedan los modelos chicos
                        _SIN_GRANDE_HASTA[prov] = time.time() + 3600
                        print(f"[llm] {prov}: sin modelo grande disponible ({str(e)[:100]})")
        for prov in self.cadena:
            if prov in self._muertos:
                continue
            try:
                return self._chat_proveedor(prov, sistema, usuario, profundo)
            except ErrorProveedor as e:
                self._muertos.add(prov)
                errores.append(f"{PROVEEDORES[prov]['nombre']}: {e}")
                print(f"[llm] {prov} descartado: {e}")
        texto = " ".join(errores + self._errores_modelo).lower()
        nombres = ", ".join(PROVEEDORES[p]["nombre"] for p in self.cadena)
        if any(x in texto for x in ("quota", "limit: 0", "per day", "exceeded", "rate limit")):
            raise RuntimeError(
                f"Se agotó el cupo gratis de {nombres} por ahora. Los cupos diarios gratis se renuevan "
                "una vez por día (Gemini: a las 5 de la mañana, hora argentina). Mientras tanto, cargá otra IA "
                "gratis en ⚙️ IA (por ejemplo Groq) y el análisis va a seguir con esa.")
        # el detalle técnico queda en el registro del servidor: trae datos internos de la cuenta y a quien usa la página no le dice nada
        raise RuntimeError("Las IA gratuitas no pudieron responder ahora. Probá de nuevo en unos minutos.")

    def _chat_proveedor(self, prov, sistema, usuario, profundo, solo_grandes: bool = False) -> str:
        clave = (prov, profundo)
        lista = candidatos(prov, profundo)
        if clave in self._modelo_ok:
            lista = [self._modelo_ok[clave]] + [m for m in lista if m != self._modelo_ok[clave]]
        if solo_grandes:
            ahora = time.time()
            lista = [m for m in lista if not BASICO.search(m) and _AGOTADOS.get((prov, m), 0) < ahora]
        if not lista:
            raise ErrorProveedor("no hay modelos disponibles")
        ultimo = None
        for modelo in lista:
            try:
                _LIMITE.seg = 60 if solo_grandes else 240      # al modelo grande se lo espera poco: si está saturado, se sigue
                try:
                    texto = self._con_reintentos(prov, modelo, sistema, usuario, profundo, *([2] if solo_grandes else []))
                finally:
                    _LIMITE.seg = 240
                self._modelo_ok[clave] = modelo
                self.usados[(prov, modelo)] += 1
                return texto
            except ErrorModelo as e:
                ultimo = e
                txt = str(e).lower()
                self._errores_modelo.append(txt)
                if "limit: 0" in txt or "per day" in txt or "quota" in txt:
                    _AGOTADOS[(prov, modelo)] = time.time() + 6 * 3600   # sin cupo: no lo reintento por 6 h
                elif any(x in txt for x in ("no longer", "not found", "deprecat", "decommission", "not available")):
                    _AGOTADOS[(prov, modelo)] = time.time() + 7 * 24 * 3600   # retirado
                elif solo_grandes:
                    _AGOTADOS[(prov, modelo)] = time.time() + 900      # saturado: no se lo busca de nuevo por 15 minutos
                print(f"[llm] {prov}/{modelo} no sirve ({str(e)[:150]}); pruebo el siguiente")
        raise ErrorProveedor(f"ningún modelo respondió ({ultimo})")

    def _con_reintentos(self, prov, modelo, sistema, usuario, profundo, intentos: int | None = None) -> str:
        intentos = intentos or self.intentos
        for n in range(intentos):
            try:
                return self._llamar(prov, modelo, sistema, usuario, profundo)
            except (ErrorModelo, ErrorProveedor):
                raise
            except Exception as e:  # noqa: BLE001
                corto = _acortar(sistema, usuario, _msg(e)) if n < intentos - 1 else None
                if corto:
                    print(f"[llm] {prov}/{modelo}: pedido muy largo, de {len(usuario)} a {len(corto)} letras")
                    usuario = corto
                    continue
                tipo, espera = _clasificar(e)
                if tipo == "proveedor":
                    raise ErrorProveedor(_msg(e))
                if tipo == "modelo":
                    raise ErrorModelo(_msg(e))
                if n == intentos - 1:
                    raise ErrorModelo(f"sigue fallando: {_msg(e)}")
                espera = min(60, espera) if espera else min(45, 2 ** (n + 1)) + random.random()
                print(f"[llm] {prov}/{modelo}: {_msg(e)[:120]} → reintento en {espera:.0f}s")
                time.sleep(espera)
        raise ErrorModelo("sin respuesta")

    # --- llamada concreta
    def _cliente(self, prov):
        if prov not in self._clientes:
            if prov == "anthropic":
                import anthropic
                self._clientes[prov] = anthropic.Anthropic(api_key=_clave(prov), max_retries=0, timeout=180)
            else:
                from openai import OpenAI
                kw = {"api_key": _clave(prov) or "ollama", "max_retries": 0, "timeout": 240}
                if _base(prov):
                    kw["base_url"] = _base(prov)
                if prov == "openrouter":
                    kw["default_headers"] = {"X-Title": "TradingAgents-AR"}
                self._clientes[prov] = OpenAI(**kw)
        return self._clientes[prov]

    def _llamar(self, prov, modelo, sistema, usuario, profundo) -> str:
        temp = CONFIG["temperatura"]
        cli = self._cliente(prov)
        if prov == "anthropic":
            r = cli.messages.create(model=modelo, max_tokens=4096 if profundo else 2500, temperature=temp,
                                    system=sistema, messages=[{"role": "user", "content": usuario}])
            if getattr(r, "usage", None):
                self.tokens += (r.usage.input_tokens or 0) + (r.usage.output_tokens or 0)
            return "".join(getattr(b, "text", "") for b in r.content)
        if prov == "gemini":
            return self._gemini(modelo, sistema, usuario, profundo, temp)
        params = {"model": modelo, "temperature": temp, "timeout": getattr(_LIMITE, "seg", 240),
                  "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": usuario}]}
        if profundo and PROVEEDORES[prov].get("razona") and CONFIG.get("esfuerzo_razonamiento"):
            params["reasoning_effort"] = CONFIG["esfuerzo_razonamiento"]
        for _ in range(4):  # saca parámetros que el modelo no acepta y reintenta
            try:
                r = cli.chat.completions.create(**params)
                break
            except Exception as e:  # noqa: BLE001
                m = _msg(e).lower()
                quitado = False
                for p in ("reasoning_effort", "temperature"):
                    if p in params and (p in m or (p == "reasoning_effort" and "reasoning" in m)) and \
                            any(x in m for x in ("unsupported", "not support", "unrecognized", "invalid", "only the default", "does not")):
                        params.pop(p)
                        quitado = True
                        break
                if not quitado:
                    raise
        else:
            raise ErrorModelo("parámetros incompatibles")
        if getattr(r, "usage", None):
            self.tokens += (r.usage.total_tokens or 0)
        texto = (r.choices[0].message.content or "") if r.choices else ""
        # algunos modelos abiertos devuelven <think>…</think>: lo sacamos
        texto = re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()
        if not texto:
            raise ErrorModelo("respuesta vacía")
        return texto


def _gemini_llamar(self, modelo, sistema, usuario, profundo, temp) -> str:
    """API nativa de Gemini (acepta claves AIza… y las nuevas AQ.…)."""
    cuerpo = {"systemInstruction": {"parts": [{"text": sistema}]},
              "contents": [{"role": "user", "parts": [{"text": usuario}]}],
              "generationConfig": {"temperature": temp}}
    esfuerzo = CONFIG.get("esfuerzo_razonamiento")
    if profundo and esfuerzo:
        cuerpo["generationConfig"]["thinkingConfig"] = {"thinkingLevel": esfuerzo}
    url = f"{GEMINI_NATIVO}/models/{modelo}:generateContent"
    for _ in range(3):
        r = requests.post(url, json=cuerpo, timeout=getattr(_LIMITE, "seg", 240),
                          headers={"x-goog-api-key": _clave("gemini"), "content-type": "application/json"})
        if r.status_code == 400 and "thinking" in r.text.lower() and "thinkingConfig" in cuerpo["generationConfig"]:
            cuerpo["generationConfig"].pop("thinkingConfig")   # modelo sin ese parámetro: lo saco
            continue
        break
    if r.status_code != 200:
        try:
            det = r.json().get("error", {})
            msg = det.get("message", "") + " " + json.dumps(det.get("details", []))
        except Exception:  # noqa: BLE001
            msg = r.text[:500]
        raise ErrorHTTP(r.status_code, msg.strip(), r)
    j = r.json()
    u = j.get("usageMetadata") or {}
    self.tokens += u.get("totalTokenCount", 0) or 0
    cands = j.get("candidates") or []
    if not cands:
        raise ErrorModelo("Gemini no devolvió respuesta (" + str(j.get("promptFeedback", ""))[:120] + ")")
    partes = (cands[0].get("content") or {}).get("parts") or []
    texto = "".join(p.get("text", "") for p in partes if not p.get("thought"))
    if not texto.strip():
        raise ErrorModelo("respuesta vacía de Gemini")
    return texto.strip()


LLM._gemini = _gemini_llamar


def _msg(e) -> str:
    return str(getattr(e, "message", None) or e)


def _acortar(sistema: str, usuario: str, error: str) -> str | None:
    """Si el modelo gratis rechazó el pedido por largo (Groq: 8.000 tokens por minuto), el mismo pedido sin una parte del medio: el
    principio trae el activo y sus números, y el final, lo último que se dijo. None si el error es otro o ya no se puede acortar."""
    m = error.lower()
    if not ("too large" in m or "context_length" in m or ("context" in m and "length" in m) or "reduce your message" in m):
        return None
    x = re.search(r"limit:? (\d+),? requested:? (\d+)", m)
    f = min(.8, int(x[1]) / int(x[2]) * .85) if x and int(x[2]) else .6
    largo = int((len(sistema) + len(usuario)) * f) - len(sistema)
    if largo < 1500 or largo >= len(usuario):
        return None
    return usuario[:int(largo * .45)] + "\n\n[... se recortó una parte para que entre ...]\n\n" + usuario[-int(largo * .5):]


def _clasificar(e) -> tuple[str, float | None]:
    """('temporal'|'modelo'|'proveedor', segundos_de_espera)."""
    st = getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)
    m = _msg(e).lower()
    espera = None
    resp = getattr(e, "response", None)
    try:
        ra = resp.headers.get("retry-after") if resp is not None else None
        espera = min(60.0, float(ra)) if ra else None
    except Exception:  # noqa: BLE001
        espera = None
    mt = re.search(r"retrydelay\W+(\d+)s", m) or re.search(r"retry in ([\d.]+)s", m)
    if mt and not espera:
        espera = float(mt.group(1)) + 1
    if st == 429:
        # cupo diario agotado, o modelo no incluido en el plan gratuito (limit: 0) -> otro modelo
        if "limit: 0" in m or "per day" in m or "perday" in m or "daily" in m or (espera and espera > 120):
            return "modelo", None
        if "insufficient_quota" in m or "credit balance" in m:
            return "proveedor", None
        return "temporal", espera
    if st in (401, 403) or "invalid api key" in m or "incorrect api key" in m or "unauthorized" in m:
        return "proveedor", None
    if st == 402 or "insufficient" in m or "credit balance" in m:
        return "proveedor", None
    if st == 404 or ("model" in m and any(x in m for x in ("not found", "does not exist", "decommission",
                                                            "deprecated", "no longer", "not available",
                                                            "invalid model", "not supported", "unknown model"))):
        return "modelo", None
    if st is None or st >= 500 or st == 408 or "timeout" in m or "timed out" in m or "connection" in m or "overloaded" in m:
        return "temporal", espera
    if st == 400 and "context" in m and "length" in m:
        return "modelo", None
    return "modelo", None


def extraer_json(texto: str) -> dict:
    """Saca el primer bloque JSON de una respuesta (con o sin ```json)."""
    m = re.search(r"```json\s*(\{.*?\})\s*```", texto, re.S) or re.search(r"(\{.*\})", texto, re.S)
    if not m:
        return {}
    try:
        return json.loads(m.group(1), strict=False)       # algunos modelos cortan renglones dentro de un texto
    except json.JSONDecodeError:
        return {}


# ----------------------------------------------------------------- administración (panel de la página)

def mascara(clave: str) -> str:
    if not clave:
        return ""
    return clave[:5] + "…" + clave[-4:] if len(clave) > 12 else "••••"


def estado_proveedores() -> list:
    out = []
    for p in ORDEN_AUTO:
        d = PROVEEDORES[p]
        cl = _clave(p) if p != "ollama" else os.getenv("OLLAMA_URL", "")
        out.append({"id": p, "nombre": d["nombre"], "gratis": d["gratis"], "web": d["web"],
                    "variable": (d["env"] or ["OLLAMA_URL"])[0], "configurado": configurado(p),
                    "mascara": mascara(cl) if p != "ollama" else cl})
    return out


def olvidar_modelos(prov: str | None = None):
    with _LOCK:
        if prov:
            _CACHE_MODELOS.pop(prov, None)
        else:
            _CACHE_MODELOS.clear()


def probar(prov: str) -> dict:
    """Llamada mínima para verificar la clave. Devuelve modelos elegidos o el error."""
    if not configurado(prov):
        return {"ok": False, "error": "No hay clave cargada."}
    olvidar_modelos(prov)
    try:
        prof, rap = candidatos(prov, True), candidatos(prov, False)
        c = LLM(prov, respaldo=False, intentos=2)
        t0 = time.time()
        txt = c.chat("Respondé únicamente con la palabra OK.", "¿Funcionás? Respondé OK.", profundo=False)
        usado = c.modelos_usados()
        return {"ok": True, "respuesta": txt[:40], "segundos": round(time.time() - t0, 1),
                "modelo_rapido": usado[0]["modelo"] if usado else (rap[0] if rap else None),
                "modelo_profundo": prof[0] if prof else None,
                "modelos_disponibles": len(listar_modelos(prov))}
    except Exception as e:  # noqa: BLE001
        m = _msg(e)
        if "Ninguna IA pudo responder" in m:
            m = m.split(": ", 2)[-1]
        return {"ok": False, "error": m[:300]}
