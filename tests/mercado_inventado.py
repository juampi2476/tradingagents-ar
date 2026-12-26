"""Un mercado inventado y fijo para probar «Chequeá el dato»: se conocen todos los números, así cada etiqueta se puede controlar a mano.
Precios: entre dos fechas de la tabla se mueven en línea recta, solo en días hábiles. Último cierre: jueves 24/12/2026. Hoy: sábado 26/12/2026."""
import datetime as dt

import numpy as np
import pandas as pd

from tradingagents_ar.comprobar import Activo

HOY = dt.date(2026, 12, 26)
PUNTOS = {
    # 1 día +2% · 7 días +1% · 30 días +2% · mes +1,5% · año (ytd) -9,3% · 2025 +12,5% · máximo 500 (30/06/2026)
    ("TSLA", "USD"): {"2016-01-04": 20, "2020-01-02": 100, "2023-12-29": 250, "2024-12-31": 400, "2025-06-30": 300, "2025-12-31": 450, "2026-03-31": 360, "2026-06-30": 500, "2026-09-24": 420, "2026-11-24": 400,
                      "2026-11-30": 402, "2026-12-17": 404, "2026-12-23": 400, "2026-12-24": 408},
    # 1 día 0% · 30 días +4% · año +30% · 2025 +25% · en su máximo histórico
    ("AAPL", "USD"): {"2016-01-04": 25, "2023-12-29": 150, "2024-12-31": 160, "2025-12-31": 200, "2026-11-24": 250, "2026-12-23": 260, "2026-12-24": 260},
    # 30 días +1,4% · año -21,1% · 2025 +50% · máximo 240 (15/10/2026): hoy -40,8%
    ("NVDA", "USD"): {"2016-01-04": 1, "2024-12-31": 120, "2025-12-31": 180, "2026-10-15": 240, "2026-11-24": 140, "2026-12-23": 141, "2026-12-24": 142},
    ("MSFT", "USD"): {"2016-01-04": 50, "2024-12-31": 420, "2025-12-31": 480, "2026-11-24": 500, "2026-12-24": 504},                     # año +5% · 30 días +0,8%
    ("KO", "USD"): {"2016-01-04": 42, "2024-12-31": 62, "2025-12-31": 68, "2026-11-24": 71, "2026-12-24": 70},                         # año +2,9% · 30 días -1,4%
    ("SNAP", "USD"): {"2017-03-02": 24, "2021-09-24": 83, "2024-12-31": 11, "2025-12-31": 8, "2026-11-24": 7, "2026-12-24": 6},          # año -25% · 30 días -14,3%
    ("GGAL", "USD"): {"2016-01-04": 27, "2024-12-31": 62, "2025-12-31": 53, "2026-11-24": 33, "2026-12-24": 32},                        # 30 días -3% · año -39,6%
    ("GGAL", "ARS"): {"2016-01-04": 38, "2024-12-31": 7300, "2025-12-31": 7950, "2026-11-24": 5300, "2026-12-24": 5618},                 # 30 días +6% · año -29,3%
    ("AAPL", "ARS"): {"2016-01-04": 35, "2025-12-31": 15000, "2026-11-24": 21000, "2026-12-24": 22750},                                 # año +51,7%
    ("BTC-USD", "USD"): {"2016-01-01": 430, "2024-12-31": 93000, "2025-10-06": 124000, "2025-12-31": 87000, "2026-11-26": 50000, "2026-12-26": 49500},       # año -43,1% · máximo 124.000
    ("^GSPC", "USD"): {"2016-01-04": 2000, "2024-12-31": 5880, "2025-12-31": 6880, "2026-11-24": 7180, "2026-12-24": 7430},               # año +8% · 30 días +3,5%
    ("RIESGO_PAIS", ""): {"2016-01-04": 450, "2025-12-31": 570, "2026-11-26": 1067, "2026-12-26": 791},                                 # 30 días -25,9%
    ("DOLAR_blue", "ARS"): {"2016-01-04": 14, "2025-12-31": 1500, "2026-11-26": 1700, "2026-12-26": 1720},                              # año +14,7%
}
_F = pd.Timestamp
CUENTAS = {
    "AAPL": dict(ventas=100e9, ventas_hace_un_ano=92e9, ganancia=28e9, ganancia_hace_un_ano=25e9, ventas_12m=410e9, ganancia_12m=105e9, operativo_12m=130e9, ventas_anual=400e9, ventas_anual_previa=385e9, ganancia_anual=100e9,
                 ganancia_anual_previa=95e9, deuda=110e9, caja=60e9, capitalizacion=3.9e12, pe=35.0, pe_historico=28.0),
    "NVDA": dict(ventas=115e9, ventas_hace_un_ano=57e9, ganancia=72e9, ganancia_hace_un_ano=32e9, ventas_12m=380e9, ganancia_12m=237e9, operativo_12m=250e9, ventas_anual=216e9, ventas_anual_previa=130e9, ganancia_anual=120e9,
                 ganancia_anual_previa=73e9, deuda=11e9, caja=60e9, capitalizacion=3.45e12, pe=15.0, pe_historico=45.0),
    "TSLA": dict(ventas=25e9, ventas_hace_un_ano=28e9, ganancia=1.2e9, ganancia_hace_un_ano=1.5e9, ventas_12m=98e9, ganancia_12m=4.0e9, operativo_12m=5e9, ventas_anual=95e9, ventas_anual_previa=97e9, ganancia_anual=3.8e9,
                 ganancia_anual_previa=7.1e9, deuda=14e9, caja=41e9, capitalizacion=1.3e12, pe=325.0, pe_historico=130.0),
    "MSFT": dict(ventas=82e9, ventas_hace_un_ano=70e9, ganancia=30e9, ganancia_hace_un_ano=25e9, ventas_12m=310e9, ganancia_12m=112e9, operativo_12m=140e9, ventas_anual=282e9, ventas_anual_previa=245e9, ganancia_anual=102e9,
                 ganancia_anual_previa=88e9, deuda=60e9, caja=95e9, capitalizacion=3.7e12, pe=33.0, pe_historico=33.3),
    "KO": dict(ventas=12.4e9, ventas_hace_un_ano=11.9e9, ganancia=3.0e9, ganancia_hace_un_ano=2.9e9, ventas_12m=48e9, ganancia_12m=12e9, operativo_12m=14e9, deuda=45e9, caja=15e9, capitalizacion=3.0e11, pe=25.0, pe_historico=24.0),
    "SNAP": dict(ventas=1.6e9, ventas_hace_un_ano=1.5e9, ganancia=-0.1e9, ganancia_hace_un_ano=-0.15e9, ventas_12m=6.0e9, ganancia_12m=-0.5e9, operativo_12m=-0.6e9, deuda=3.6e9, caja=2.9e9, capitalizacion=1.0e10),
    "GGAL": dict(ventas=2e12, ventas_hace_un_ano=1.8e12, ganancia=1e11, ganancia_hace_un_ano=2e11, ventas_12m=8e12, ganancia_12m=5e11, banco=True, moneda="ARS")}
for _k in CUENTAS.values():
    _k.setdefault("moneda", "USD"); _k.setdefault("cierre", _F("2026-09-30")); _k.setdefault("cierre_anual", _F("2025-12-31")); _k.setdefault("precio_fecha", _F("2026-12-24"))
DIVIDENDOS = {"AAPL": [("2025-11-10", .25), ("2026-02-09", .25), ("2026-05-11", .26), ("2026-08-10", .26), ("2026-11-09", .27)], "NVDA": [("2026-03-11", .01), ("2026-06-11", .01), ("2026-09-11", .01), ("2026-12-04", .01)],
              "KO": [("2025-11-28", .485), ("2026-03-13", .51), ("2026-06-15", .51), ("2026-09-15", .51), ("2026-12-01", .51)], "TSLA": [], "SNAP": [], "MSFT": [("2026-02-19", .91), ("2026-05-21", .91), ("2026-08-20", .91), ("2026-11-19", .95)], "GGAL": None}
MESES = pd.date_range("2024-01-01", "2026-11-01", freq="MS")
MENSUAL = {"INFLACION_AR": pd.Series([2.0] * 32 + [1.9, 2.2, 1.5], index=pd.date_range("2024-01-31", "2026-11-30", freq="ME")),                       # 12 meses: 26,1%
           "INFLACION_EEUU": pd.Series([300 * 1.037 ** (i / 12) for i in range(35)], index=MESES),                                                      # 12 meses: 3,7% · mes: 0,3%
           "TASA_FED": pd.Series([4.0] * 100 + [4.25] * 60, index=pd.bdate_range(end="2026-12-23", periods=160)),
           "DESEMPLEO_EEUU": pd.Series([4.2] * 34 + [4.0], index=MESES)}


def _serie(p: dict, diaria: bool) -> pd.Series:
    f = pd.to_datetime(list(p))
    idx = pd.date_range(f[0], f[-1], freq="D" if diaria else "B").union(f)
    return pd.Series(np.interp(idx.astype("int64"), f.astype("int64"), list(p.values())), index=idx, dtype=float)


SERIES = {k: _serie(v, k[0] in ("BTC-USD", "RIESGO_PAIS", "DOLAR_blue")) for k, v in PUNTOS.items()}


class Inventado(Activo):
    def cierres(self, moneda=""):
        return SERIES.get((self.ticker, moneda or self.moneda), pd.Series(dtype=float, index=pd.DatetimeIndex([])))

    @property
    def clase(self):
        return {"BTC-USD": "cripto", "GGAL": "argentina"}.get(self.ticker) or super().clase

    def dividendos(self):
        return DIVIDENDOS.get(self.ticker, [])

    def cuentas(self):
        return CUENTAS.get(self.ticker, {})

    def comparables(self):
        return [("AAA", 20.0), ("BBB", 30.0), ("CCC", 40.0)]

    def mensual(self):
        return MENSUAL[self.ticker]


def activo(t):
    return Inventado(t, HOY)
