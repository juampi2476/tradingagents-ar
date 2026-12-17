"""Definición de instrumentos del mercado argentino.

Tres tipos:
  - "cedear": se opera en BYMA en pesos (ticker.BA), el subyacente cotiza en EE.UU.
  - "local":  acción argentina en BYMA (ticker.BA), opcionalmente con ADR en NY.
  - "futuro": contrato de MATba-Rofex (hoy A3 Mercados), vía Primary API / pyRofex.

Los ratios son de referencia y CAMBIAN con splits. El sistema igual infiere el
ratio real del precio (subyacente × CCL / precio local) y avisa si no coincide.
Verificá siempre en byma.com.ar o en tu broker.
"""
from dataclasses import dataclass
from typing import Optional

# CEDEARs: ticker BYMA -> (ticker EE.UU., ratio CEDEARs por acción)
CEDEARS = {
    "AAPL": ("AAPL", 20), "MSFT": ("MSFT", 30), "GOOGL": ("GOOGL", 58),
    "AMZN": ("AMZN", 144), "TSLA": ("TSLA", 15), "NVDA": ("NVDA", 24),
    "META": ("META", 24), "SPY": ("SPY", 60), "QQQ": ("QQQ", 20),
    "KO": ("KO", 5), "MELI": ("MELI", 120), "VIST": ("VIST", 3),
    "AMD": ("AMD", 10), "NFLX": ("NFLX", 48), "DIA": ("DIA", 20),
    "EWZ": ("EWZ", 2), "BRKB": ("BRK-B", 22), "JPM": ("JPM", 5),
    "XOM": ("XOM", 5), "GLD": ("GLD", 50),
}

# Acciones locales con ADR: ticker BYMA -> (ADR, acciones locales por ADR)
LOCALES_ADR = {
    "GGAL": ("GGAL", 10), "YPFD": ("YPF", 1), "PAMP": ("PAM", 25),
    "BMA": ("BMA", 10), "BBAR": ("BBAR", 3), "SUPV": ("SUPV", 5),
    "TGSU2": ("TGS", 5), "CEPU": ("CEPU", 10), "LOMA": ("LOMA", 5),
    "CRES": ("CRESY", 10), "EDN": ("EDN", 20), "TECO2": ("TEO", 5),
    "IRSA": ("IRS", 10),
}

# Locales sin ADR (solo BYMA)
LOCALES_SIN_ADR = ["ALUA", "TXAR", "COME", "BYMA", "VALO", "TRAN", "MIRG", "CVH", "HARG"]


@dataclass
class Instrumento:
    ticker: str                 # como lo escribís vos: "AAPL", "GGAL", "DLR/ENE27"
    tipo: str                   # "cedear" | "local" | "futuro"
    yahoo_local: Optional[str]  # "AAPL.BA"
    yahoo_externo: Optional[str]  # "AAPL" (subyacente o ADR)
    ratio: Optional[float]      # CEDEARs por acción, o acciones locales por ADR
    nombre_busqueda: str        # para noticias

    @property
    def es_futuro(self):
        return self.tipo == "futuro"


NOMBRES = {
    "GGAL": "Grupo Financiero Galicia", "YPFD": "YPF", "PAMP": "Pampa Energía",
    "BMA": "Banco Macro", "BBAR": "BBVA Argentina", "SUPV": "Supervielle",
    "TGSU2": "Transportadora de Gas del Sur", "CEPU": "Central Puerto",
    "LOMA": "Loma Negra", "CRES": "Cresud", "EDN": "Edenor", "TECO2": "Telecom Argentina",
    "IRSA": "IRSA", "ALUA": "Aluar", "TXAR": "Ternium Argentina", "COME": "Sociedad Comercial del Plata",
    "BYMA": "BYMA Bolsas y Mercados Argentinos", "VALO": "Grupo Supervielle Valores",
    "TRAN": "Transener", "MIRG": "Mirgor", "CVH": "Cablevisión Holding", "HARG": "Holcim Argentina",
    "AAPL": "Apple", "MSFT": "Microsoft", "GOOGL": "Alphabet Google", "AMZN": "Amazon",
    "TSLA": "Tesla", "NVDA": "Nvidia", "META": "Meta Platforms", "KO": "Coca-Cola",
    "MELI": "Mercado Libre", "VIST": "Vista Energy", "AMD": "AMD", "NFLX": "Netflix",
}


def resolver(ticker: str, tipo: Optional[str] = None) -> Instrumento:
    """Convierte un ticker escrito a mano en un Instrumento."""
    t = ticker.upper().replace(".BA", "")
    if "/" in t or tipo == "futuro":
        sub = t.split("/")[0]
        nombre = {"DLR": "dólar futuro Argentina", "GGAL": "futuro Galicia",
                  "YPFD": "futuro YPF", "SOJ.ROS": "soja Rosario", "MAI.ROS": "maíz Rosario",
                  "TRI.ROS": "trigo Rosario", "ORO": "oro", "WTI": "petróleo WTI"}.get(sub, sub)
        return Instrumento(t, "futuro", None, None, None, nombre)
    if tipo in (None, "cedear") and t in CEDEARS:
        ext, r = CEDEARS[t]
        return Instrumento(t, "cedear", f"{t}.BA", ext, r, NOMBRES.get(t, t))
    if t in LOCALES_ADR:
        adr, r = LOCALES_ADR[t]
        return Instrumento(t, "local", f"{t}.BA", adr, r, NOMBRES.get(t, t))
    if tipo == "cedear":
        # CEDEAR no listado arriba: asumimos mismo ticker en EE.UU. y ratio a inferir
        return Instrumento(t, "cedear", f"{t}.BA", t, None, NOMBRES.get(t, t))
    return Instrumento(t, "local", f"{t}.BA", None, None, NOMBRES.get(t, t))
