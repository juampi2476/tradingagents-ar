"""Envío de mails.

Dos caminos:
  - Brevo (API HTTP, gratis 300 mails/día): el que funciona en servidores gratuitos,
    que suelen bloquear SMTP. Variables: BREVO_API_KEY, MAIL_REMITENTE (un mail que
    verificaste en Brevo) y opcional MAIL_REMITENTE_NOMBRE.
  - Gmail SMTP: para correrlo en tu Mac. Variables: GMAIL_USUARIO, GMAIL_APP_PASSWORD.
"""
from __future__ import annotations

import os
import smtplib
from email.mime.text import MIMEText

import requests

from .agentes.decision import texto_niveles
from .config import CONFIG


def enviar_html(destino: str, asunto: str, html: str) -> tuple[bool, str]:
    """Devuelve (ok, detalle)."""
    brevo = os.getenv("BREVO_API_KEY", "")
    if brevo:
        remitente = os.getenv("MAIL_REMITENTE", "")
        if not remitente:
            return False, "Falta MAIL_REMITENTE (mail verificado en Brevo)."
        r = requests.post(
            "https://api.brevo.com/v3/smtp/email",
            headers={"api-key": brevo, "content-type": "application/json", "accept": "application/json"},
            json={"sender": {"email": remitente, "name": os.getenv("MAIL_REMITENTE_NOMBRE", "TradingAgents-AR")},
                  "to": [{"email": destino}], "subject": asunto, "htmlContent": html},
            timeout=30,
        )
        if r.status_code in (200, 201, 202):
            return True, "enviado con Brevo"
        return False, f"Brevo respondió {r.status_code}: {r.text[:200]}"
    u, p = CONFIG["gmail_usuario"], CONFIG["gmail_app_password"]
    if u and p:
        msg = MIMEText(html, "html", "utf-8")
        msg["Subject"], msg["From"], msg["To"] = asunto, u, destino
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(u, p)
            s.sendmail(u, [destino], msg.as_string())
        return True, "enviado con Gmail"
    return False, "No hay servicio de mail configurado (BREVO_API_KEY o GMAIL_USUARIO)."


# ---------------------------------------------------------------- compatibilidad con ejecutar_senales.py

def armar_mail(resultados: list[dict]) -> tuple[str, str]:
    lineas, resumen = [], []
    for r in resultados:
        d = r["decision"]
        resumen.append(f"{r['ticker']}: {d['decision']}")
        lineas.append(
            f"<h3>{r['ticker']} ({r['tipo']}) — {d['decision']}</h3>"
            f"<p><b>Exposición:</b> {d['exposicion']:.0%} | <b>Stop:</b> {texto_niveles(d)[0]} | "
            f"<b>Objetivo:</b> {texto_niveles(d)[1]} | <b>Horizonte:</b> {d['horizonte_dias']} días | "
            f"<b>Confianza:</b> {d['confianza']:.0%}</p><p>{d['resumen']}</p>"
            f"<details><summary>Plan de inversión</summary><pre>{r['plan']}</pre></details>"
        )
    asunto = "TradingAgents-AR " + (resultados[0]["fecha"] if resultados else "") + " — " + ", ".join(resumen)
    cuerpo = "<html><body>" + "".join(lineas) + \
        "<hr><small>Señales generadas por un sistema experimental de agentes LLM. " \
        "No es asesoramiento financiero.</small></body></html>"
    return asunto, cuerpo


def enviar(resultados: list[dict]) -> bool:
    dest = CONFIG["mail_destino"] or CONFIG["gmail_usuario"]
    if not dest:
        print("[mail] Falta MAIL_DESTINO / GMAIL_USUARIO: no se envía.")
        return False
    asunto, cuerpo = armar_mail(resultados)
    ok, det = enviar_html(dest, asunto, cuerpo)
    print(f"[mail] {det}")
    return ok
