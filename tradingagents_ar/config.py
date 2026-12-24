"""Configuración de TradingAgents-AR.

Todo lo que querés tocar está acá. Las claves (API del LLM, Gmail, reMarkets)
se leen de variables de entorno para no dejarlas escritas en el código.
"""
import os

# Claves guardadas localmente (solo para correr en tu compu). Formato: NOMBRE=valor, una por línea.
# En Hugging Face no se usa: ahí las claves van en "Variables and secrets".
_ARCHIVO_CLAVES = os.path.expanduser("~/.tradingagents_ar.env")
if os.path.exists(_ARCHIVO_CLAVES):
    with open(_ARCHIVO_CLAVES, encoding="utf-8") as _f:
        for _linea in _f:
            if "=" in _linea and not _linea.strip().startswith("#"):
                _k, _v = _linea.strip().split("=", 1)
                if _v.strip() and not os.environ.get(_k.strip()):   # una variable vacía no tapa la guardada
                    os.environ[_k.strip()] = _v.strip()

CONFIG = {
    # ---------------- IA ----------------
    # "auto" (la mejor que tengas configurada), "anthropic", "openai", "gemini", "xai",
    # "deepseek", "mistral", "openrouter", "groq", "ollama" o "mock" (sin IA, para probar).
    # Los modelos se eligen solos (el mejor disponible de cada proveedor); ver llm.py.
    "proveedor": os.getenv("TA_PROVEEDOR", "auto"),
    # "maxima": el modelo más potente para debatir/decidir. "economica": modelos rápidos y baratos.
    "calidad": os.getenv("TA_CALIDAD", "maxima"),
    # Esfuerzo de razonamiento para los modelos que lo soportan (OpenAI, Gemini, Grok): low/medium/high
    "esfuerzo_razonamiento": os.getenv("TA_ESFUERZO", "medium"),
    # Si una IA falla del todo (clave mala, sin crédito), usar otra configurada
    "respaldo_automatico": True,
    "temperatura": 0.2,
    # cuántas veces estima el gestor (se promedian). Más = más estable y más consumo de IA
    "estimaciones_gestor": int(os.getenv("TA_ESTIMACIONES", "3")),

    # ---------------- Debates ----------------
    "rondas_debate_inversion": 2,   # alcista vs bajista
    "rondas_debate_riesgo": 1,      # agresivo / neutral / conservador

    # ---------------- Mercado ----------------
    # Costos por operación (ida) en BYMA. Ajustalos a tu broker.
    "comision_broker": 0.005,       # 0,50 %
    "derechos_mercado": 0.0008,     # ~0,08 % (BYMA + Caja de Valores, aprox.)
    "iva_sobre_comision": 0.21,
    # activos del exterior (broker de EE.UU. o exchange cripto): sin derechos de BYMA ni IVA argentino
    "costo_exterior_acciones": 0.001,   # ~0,10 % por operación (comisión + spread de un broker internacional)
    "costo_exterior_cripto": 0.002,     # ~0,20 % (comisión de exchange + spread)
    # Futuros MATba-Rofex: costo por contrato en pesos (comisión + derechos, aprox.)
    "costo_por_contrato_futuro": 600.0,
    "tamano_contrato_dlr": 1000,    # DLR = USD 1.000 por contrato

    # Rendimiento del efectivo no invertido (caución en pesos, TNA). 0 = no rinde.
    # Poné la TNA de caución del período que testeás (en 2024 fue muy distinta a 2026).
    "tasa_caucion_tna": 0.0,

    # Medir resultados también en dólares CCL (en pesos todo "gana" por inflación)
    "medir_en_ccl": True,

    # ---------------- Noticias ----------------
    "max_noticias": 12,

    # ---------------- Mail (Gmail) ----------------
    # Usá una "contraseña de aplicación" de Google, no tu contraseña normal.
    "gmail_usuario": os.getenv("GMAIL_USUARIO", ""),
    "gmail_app_password": os.getenv("GMAIL_APP_PASSWORD", ""),
    "mail_destino": os.getenv("MAIL_DESTINO", ""),

    # ---------------- MATba-Rofex (Primary API) ----------------
    # reMarkets es el entorno demo gratuito: https://remarkets.primary.ventures
    "rofex_usuario": os.getenv("ROFEX_USUARIO", ""),
    "rofex_password": os.getenv("ROFEX_PASSWORD", ""),
    "rofex_cuenta": os.getenv("ROFEX_CUENTA", ""),
    "rofex_entorno": os.getenv("ROFEX_ENTORNO", "REMARKET"),  # o "LIVE"

    # Carpeta de caché (para no pagar dos veces la misma llamada en backtests)
    "cache_dir": os.path.expanduser("~/.tradingagents_ar_cache"),
}
