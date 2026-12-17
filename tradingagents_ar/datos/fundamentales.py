"""Fundamentos vía Yahoo Finance.

- CEDEAR: se analiza la empresa de EE.UU. (el CEDEAR replica el subyacente).
- Local con ADR: se usa el ADR (los balances en USD son más comparables).
- Local sin ADR: se usa el ticker .BA (cobertura de Yahoo más pobre).

Para no mirar el futuro en un backtest, de los balances trimestrales solo se usan
los períodos cerrados al menos 45 días antes de la fecha de decisión (plazo típico
de publicación). Los múltiplos "actuales" (P/E, etc.) solo se muestran si la
fecha de decisión es de esta semana.
"""
from __future__ import annotations

import pandas as pd

from .cache import cacheado

FILAS = ["Total Revenue", "Gross Profit", "Operating Income", "Net Income", "EBITDA"]


def _info(ticker):
    import yfinance as yf
    return cacheado(f"info|{ticker}", lambda: yf.Ticker(ticker).info, ttl_horas=24) or {}


def _trimestrales(ticker):
    import yfinance as yf
    return cacheado(f"qfin|{ticker}", lambda: yf.Ticker(ticker).quarterly_financials, ttl_horas=24)


def reporte_fundamental(inst, hasta: str) -> str:
    t = pd.Timestamp(hasta)
    tk = inst.yahoo_externo or inst.yahoo_local
    if not tk:
        return "Sin fundamentos (instrumento derivado)."
    out = [f"### Fundamentos ({tk})"]
    try:
        info = _info(tk)
        out.append(f"Empresa: {info.get('longName', tk)} | Sector: {info.get('sector', 's/d')} | "
                   f"Industria: {info.get('industry', 's/d')} | País: {info.get('country', 's/d')}")
        desc = (info.get("longBusinessSummary") or "")[:500]
        if desc:
            out.append(f"Descripción: {desc}...")
        if abs((pd.Timestamp.today().normalize() - t).days) <= 7:
            claves = {"trailingPE": "P/E", "forwardPE": "P/E fwd", "priceToBook": "P/VL",
                      "profitMargins": "Margen neto", "returnOnEquity": "ROE",
                      "debtToEquity": "Deuda/PN", "dividendYield": "Div. yield",
                      "marketCap": "Market cap"}
            mult = [f"{v}: {info[k]:,.2f}" for k, v in claves.items() if isinstance(info.get(k), (int, float))]
            if mult:
                out.append("Múltiplos actuales: " + " | ".join(mult))
    except Exception as e:  # noqa: BLE001
        out.append(f"(no se pudo leer el perfil: {e})")
    try:
        q = _trimestrales(tk)
        if q is not None and not q.empty:
            cols = [c for c in q.columns if pd.Timestamp(c) <= t - pd.Timedelta(days=45)]
            filas = [f for f in FILAS if f in q.index]
            if cols and filas:
                tabla = (q.loc[filas, cols[:4]] / 1e6).round(1)
                tabla.columns = [pd.Timestamp(c).strftime("%Y-%m") for c in tabla.columns]
                out.append("Balances trimestrales publicados (millones, moneda del emisor):\n" + tabla.to_string())
    except Exception as e:  # noqa: BLE001
        out.append(f"(no se pudieron leer balances: {e})")
    if inst.tipo == "cedear":
        out.append("Nota impositiva: los dividendos de CEDEARs tienen retención en el exterior; "
                   "el CEDEAR suma riesgo cambiario (CCL) además del de la empresa.")
    return "\n".join(out) + "\n"
