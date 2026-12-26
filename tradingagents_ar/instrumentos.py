"""Definición de instrumentos del mercado argentino.

Cinco tipos:
  - "cedear": se opera en BYMA en pesos (ticker.BA), el subyacente cotiza en EE.UU.
  - "local":  acción argentina en BYMA (ticker.BA), opcionalmente con ADR en NY.
  - "futuro": contrato de MATba-Rofex (hoy A3 Mercados), vía Primary API / pyRofex.
  - "bono": bono o letra argentina (soberano en dólares, CER o tasa fija en pesos); se analiza por su tasa.
  - "exterior": acción, ETF o cripto que cotiza afuera (EE.UU., Brasil, Europa, Japón); se analiza en su moneda
    con el símbolo de Yahoo Finance (PLTR, BTC-USD, PETR4.SA, SAP.DE, 7203.T).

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

    @property
    def es_exterior(self):
        return self.tipo == "exterior"

    @property
    def es_bono(self):
        return self.tipo == "bono"

    @property
    def moneda(self) -> str:
        if self.tipo == "bono":
            from .bonos import SOBERANOS
            return "USD" if self.ticker in SOBERANOS else "ARS"
        if self.tipo == "futuro":
            from .datos.rofex import en_dolares
            return "USD" if en_dolares(self.ticker) else "ARS"
        if self.tipo != "exterior":
            return "ARS"
        return moneda_exterior(self.ticker)


SUFIJOS_MONEDA = {".SA": "BRL", ".T": "JPY", ".DE": "EUR", ".PA": "EUR", ".AS": "EUR", ".MI": "EUR", ".MC": "EUR",
                  ".BR": "EUR", ".HE": "EUR", ".IR": "EUR", ".L": "GBP", ".SW": "CHF", ".TO": "CAD", ".MX": "MXN"}
MERCADOS = {"BRL": "Brasil (B3)", "JPY": "Japón (Tokio)", "EUR": "Europa", "GBP": "Londres", "CHF": "Suiza",
            "CAD": "Canadá", "MXN": "México", "USD": "EE.UU."}


SIMBOLOS = {"ARS": "$", "USD": "US$", "BRL": "R$", "EUR": "€", "JPY": "¥", "GBP": "£", "CHF": "CHF", "CAD": "C$",
            "MXN": "MX$"}
NOMBRE_MONEDA = {"ARS": "pesos", "USD": "dólares", "BRL": "reales", "EUR": "euros", "JPY": "yenes", "GBP": "libras",
                 "CHF": "francos suizos", "CAD": "dólares canadienses", "MXN": "pesos mexicanos"}


def moneda_de(ticker: str, tipo: str | None) -> str:
    if tipo == "bono":
        from .bonos import SOBERANOS
        return "USD" if ticker.upper() in SOBERANOS else "ARS"
    return moneda_exterior(ticker) if tipo == "exterior" else "ARS"


def moneda_exterior(simbolo: str) -> str:
    for suf, mon in SUFIJOS_MONEDA.items():
        if simbolo.upper().endswith(suf):
            return mon
    return "USD"


_NOMBRES_EXT: dict = {}


def nombre_exterior(simbolo: str) -> str:
    """Nombre de la empresa o la cripto según las listas de los mapas de calor (si no está, el símbolo)."""
    if not _NOMBRES_EXT:
        try:
            import json
            import os
            from .datos import indices_mundo as I
            ruta = os.path.join(os.path.dirname(__file__), "datos", "sp500.json")
            for s, n, _ in json.load(open(ruta, encoding="utf-8")):
                _NOMBRES_EXT[s.replace(".", "-").upper()] = n
            for s, (n, _) in I.NDX_FUERA_SP500.items():
                _NOMBRES_EXT[s.upper()] = n
            for lista in (I.BRASIL, I.EUROPA, I.JAPON, I.CRIPTO, I.ETFS):
                for fila in lista:
                    _NOMBRES_EXT[fila[1].upper()] = fila[2]
        except Exception:  # noqa: BLE001
            pass
    return _NOMBRES_EXT.get(simbolo.upper(), simbolo.upper())


def simbolo_exterior(t: str) -> str:
    """Normaliza lo que escribe el usuario: BTC -> BTC-USD (si es una cripto conocida), BRK.B -> BRK-B."""
    t = t.upper().strip()
    if "-" not in t and "." not in t:
        try:
            from .datos import indices_mundo as I
            criptos = {fila[1].split("-")[0].upper(): fila[1].upper() for fila in I.CRIPTO}
            if t in criptos and t not in {s.replace(".", "-") for s in _sp500_simbolos()}:
                return criptos[t]
        except Exception:  # noqa: BLE001
            pass
    if t.count(".") == 1 and t.split(".")[1] in ("A", "B", "C") and not t[0].isdigit():   # BRK.B, BF.B (clases)
        return t.replace(".", "-")
    return t


def _sp500_simbolos() -> list[str]:
    import json
    import os
    try:
        return [s for s, _, _ in json.load(open(os.path.join(os.path.dirname(__file__), "datos", "sp500.json"),
                                                encoding="utf-8"))]
    except Exception:  # noqa: BLE001
        return []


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
    if tipo == "bono":
        from .renta_fija import base
        from .bonos import SOBERANOS
        b = base(ticker)
        nombre = SOBERANOS[b][2] if b in SOBERANOS else ("bonos CER Argentina" if b.startswith(("TZX", "TX", "X", "DIC", "PAR", "CUAP"))
                                                       else "LECAP tasa fija Tesoro Argentina")
        return Instrumento(b, "bono", None, None, None, nombre)
    if tipo == "exterior":
        sim = simbolo_exterior(ticker.upper().strip())
        return Instrumento(sim, "exterior", sim, None, None, nombre_exterior(sim))
    if "/" in t or tipo == "futuro":
        sub = t.split("/")[0]
        nombre = {"DLR": "dólar futuro Argentina", "GGAL": "futuro Galicia",
                  "YPFD": "futuro YPF", "SOJ.ROS": "soja Rosario", "MAI.ROS": "maíz Rosario",
                  "TRI.ROS": "trigo Rosario", "ORO": "oro", "WTI": "petróleo WTI", "PAMP": "futuro Pampa Energía", "TXAR": "futuro Ternium Argentina",
                  "BTC": "bitcoin", "RFX20": "índice de acciones argentinas", "SOY.CME": "soja Chicago", "CRN.CME": "maíz Chicago", "SOJ.MIN": "soja Rosario",
                  "MAI.MIN": "maíz Rosario", "TRI.MIN": "trigo Rosario", "AL30": "bono AL30", "AL30D": "bono AL30"}.get(sub, sub)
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


# ------------------------------------------------------------------ para el análisis con agentes
# resolver() queda como estaba porque lo usan la cartera y el motor cuantitativo. El análisis necesita algo más: que
# todos los CEDEARs (no solo los 20 de la lista) se comparen con su papel de Nueva York.

NOMBRES_CEDEAR = {"BABA": "Alibaba", "JD": "JD.com", "NIO": "NIO", "XPEV": "XPeng", "LI": "Li Auto", "BIDU": "Baidu",
                  "GLOB": "Globant", "PBR": "Petrobras", "VALE": "Vale", "GOLD": "Barrick Gold", "B": "Barrick", "NU": "Nubank",
                  "TSM": "TSMC", "SHEL": "Shell", "BP": "BP", "TM": "Toyota", "STLA": "Stellantis", "SNOW": "Snowflake",
                  "RIVN": "Rivian", "RIO": "Rio Tinto", "BHP": "BHP", "ITUB": "Itaú", "BBD": "Bradesco", "SAN": "Banco Santander",
                  "BCS": "Barclays", "HSBC": "HSBC", "NVO": "Novo Nordisk", "AZN": "AstraZeneca", "SAP": "SAP", "INFY": "Infosys",
                  "SPOT": "Spotify", "SNAP": "Snap", "RBLX": "Roblox", "ASTS": "AST SpaceMobile", "HUT": "Hut 8", "RIOT": "Riot Platforms",
                  "IREN": "IREN", "MARA": "MARA Holdings", "RGTI": "Rigetti", "JMIA": "Jumia", "ARCO": "Arcos Dorados",
                  "DESP": "Despegar", "SATL": "Satellogic", "GPRK": "GeoPark", "LAC": "Lithium Americas", "NG": "NovaGold",
                  "PAAS": "Pan American Silver", "HMY": "Harmony Gold", "RACE": "Ferrari", "XP": "XP Inc", "ADGO": "Adecoagro",
                  "E": "Eni", "TX": "Ternium", "ENPH": "Enphase", "MP": "MP Materials",
                  "ANT": "Anthropic", "SPCX": "SpaceX", "XRX": "Xerox", "TS": "Tenaris", "AGRO": "Adecoagro",
                  "CAAP": "Corporación América Airports", "BAYN.DE": "Bayer", "KOF": "Coca-Cola FEMSA", "PKX": "POSCO",
                  "WB": "Weibo", "NOK": "Nokia", "BBVA": "BBVA", "BG": "Bunge", "AKO-B": "Embotelladora Andina"}
# Ticker en BYMA -> ticker del original, cuando no se llaman igual. Verificado el 23/12/2026 contra los precios: para los 428
# papeles del panel de CEDEARs, precio afuera × CCL / precio en BYMA da un ratio exacto.
EXTERNO_DISTINTO = {"BRKB": "BRK-B", "DISN": "DIS", "BA.C": "BAC", "TXR": "TX", "ADGO": "AGRO", "XROX": "XRX", "WBO": "WB",
                    "BBV": "BBVA", "TEN": "TS", "PKS": "PKX", "TRVV": "TRV", "NOKA": "NOK", "AKO.B": "AKO-B", "BAYN": "BAYN.DE",
                    "KOFM": "KOF", "BNG": "BG"}
EXTERNO_DISTINTO.update({t: t + ".SA" for t in (          # CEDEARs de acciones que cotizan en San Pablo
    "ABEV3 B3SA3 BBAS3 BBDC3 CSNA3 EQTL3 HAPV3 ITUB3 LREN3 MGLU3 NATU3 PETR3 PRIO3 RDOR3 RENT3 SBSP3 SUZB3 TIMS3 VALE3 "
    "VIVT3 WEGE3").split()})
# El inversor escribe el nombre de afuera: BAC (que en BYMA es otra cosa: Boeing en dólares cable) -> BA.C, DIS -> DISN...
ALIAS_BYMA = {e: b for b, e in EXTERNO_DISTINTO.items() if "." not in e and e != "AGRO"}      # AGRO en BYMA es Agrometal
ALIAS_BYMA.update({"BRK.B": "BRKB"})


def _panel(nombre: str) -> dict:
    try:
        from . import mercado_ar
        return mercado_ar._live(nombre) or {}
    except Exception:  # noqa: BLE001
        return {}


def ticker_byma(t: str) -> str:
    """El papel en pesos: AAPLD y AAPLC son Apple liquidada en dólares; DIS se compra como DISN."""
    t = ALIAS_BYMA.get(t, t)
    if t in EXTERNO_DISTINTO or t in CEDEARS or len(t) < 2 or t[-1] not in "CD":
        return t
    p = _panel("arg_cedears")
    for base in (t[:-1], t[:-1].rstrip(".")):
        try:
            if t in p and base in p and 0 < float(p[t]["c"]) < float(p[base]["c"]) / 100:
                return base
        except (KeyError, TypeError, ValueError):
            pass
    return t


def _es_cedear(t: str) -> bool:
    if t in LOCALES_ADR or t in LOCALES_SIN_ADR:
        return False
    if t in CEDEARS or t in EXTERNO_DISTINTO or t in _panel("arg_cedears"):
        return True
    if t in _panel("arg_stocks"):
        return False
    # si el panel de BYMA no responde: las listas propias de la página (mapa de calor y ETFs)
    try:
        from .expectativas import META
        from .mapa_calor import SECTOR_EEUU
        return t in META or t in SECTOR_EEUU
    except Exception:  # noqa: BLE001
        return False


def nombre_fondo(simbolo: str | None) -> str | None:
    """"IBIT, ETF de Bitcoin": un fondo no se llama como lo que copia, porque su precio es otro. None si no es un fondo conocido."""
    from .expectativas import META
    m = META.get(simbolo or "")
    return f"{simbolo}, ETF de {m[0].split(' (')[0]}" if m and m[2] != "acción" else None


def nombre_empresa(simbolo: str) -> str:
    """Nombre propio de la empresa o de lo que replica el ETF (si no se conoce, el símbolo)."""
    from .expectativas import META
    if simbolo in META:
        return META[simbolo][0]
    return NOMBRES.get(simbolo) or NOMBRES_CEDEAR.get(simbolo) or nombre_exterior(simbolo)


def resolver_analisis(ticker: str, tipo: Optional[str] = None) -> Instrumento:
    t = ticker.upper().strip()
    t = ticker_byma(t[:-3] if t.endswith(".BA") else t)
    if tipo in (None, "", "local", "cedear") and "/" not in t and (tipo == "cedear" or _es_cedear(t)):
        if t in LOCALES_ADR or t in LOCALES_SIN_ADR:
            return resolver(t, None)
        ext, ratio = CEDEARS.get(t, (EXTERNO_DISTINTO.get(t, t), None))
        return Instrumento(t, "cedear", f"{t.replace('.', '-')}.BA", ext, ratio, nombre_empresa(ext) if t not in NOMBRES else NOMBRES[t])
    return resolver(ticker, tipo or None)
