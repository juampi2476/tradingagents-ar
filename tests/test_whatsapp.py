"""Pruebas del módulo de WhatsApp, sin red ni credenciales reales (la API de Meta se simula)."""
import datetime as dt
import hashlib
import hmac
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from tradingagents_ar import db, whatsapp as wa

PHONE_ID = "1111111111"
SECRETO_APP = "secreto-de-prueba"
WA_USUARIO = "5493511234567"
EMAIL = "usuario@example.invalid"


class Respuesta:
    def __init__(self, status=200, cuerpo=None):
        self.status_code = status
        self._j = cuerpo if cuerpo is not None else {"messages": [{"id": "wamid.SALIENTE"}]}
        self.content = json.dumps(self._j).encode()

    def json(self):
        return self._j


class WhatsAppTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._p(patch.dict(os.environ, {"WA_TOKEN": "token-falso", "WA_PHONE_ID": PHONE_ID, "WA_APP_SECRET": SECRETO_APP,
                                        "WA_VERIFY_TOKEN": "verificar-123", "WA_NUMERO": "+54 9 11 5555-0000",
                                        "SQLITE_PATH": tmp.name + "/t.sqlite", "WA_MAX_MES": "90"}))
        self._p(patch.object(db, "ES_PG", False))
        self._p(patch.object(db, "_conn_sqlite", None))
        self._p(patch.object(wa, "_INICIADO", False))
        db.iniciar()
        self.addCleanup(lambda: db._conn_sqlite and db._conn_sqlite.close())
        self.enviados = []
        self._n = 0

        def post(url, json=None, headers=None, **kw):
            self._n += 1
            self.enviados.append({"url": url, "json": json, "headers": headers})
            return Respuesta(200, {"messages": [{"id": f"wamid.OUT{self._n}"}]})
        self.post = self._p(patch.object(wa.requests, "post", side_effect=post))
        self.pedidos = []
        self.ctx = wa.Contexto(lambda: "https://ejemplo.invalid/",
                               analizar=lambda e, t: (self.pedidos.append((e, t)) or True, f"Empecé {t}"),
                               ultimo_analisis=lambda e, t: ({"id": "abc", "fecha": "2026-12-18", "decision": "MANTENER",
                                                              "exposicion": 0.4, "resumen": "Resumen de prueba"}
                                                             if t == "AAPL" else None),
                               cartera_quant=lambda e: "Cartera de prueba",
                               seguidos=lambda e: ["AAPL", "GGAL"])
        app = FastAPI()

        def sesion(req: Request):
            e = req.headers.get("x-email")
            if not e:
                raise HTTPException(401, "Entrá.")
            return e
        wa.register(app, sesion, lambda: self.ctx)
        self.cli = TestClient(app)

    def _p(self, mock):
        r = mock.start()
        self.addCleanup(mock.stop)
        return r

    # --------------------------------------------------------- utilidades
    def _payload(self, mensajes=None, estados=None, phone_id=PHONE_ID):
        return {"object": "whatsapp_business_account", "entry": [{"id": "WABA", "changes": [{"field": "messages", "value": {
            "messaging_product": "whatsapp", "metadata": {"display_phone_number": "5491155550000", "phone_number_id": phone_id},
            "messages": mensajes or [], "statuses": estados or []}}]}]}

    def _texto(self, cuerpo, wamid="wamid.IN1", de=WA_USUARIO):
        return {"from": de, "id": wamid, "timestamp": "1", "type": "text", "text": {"body": cuerpo}}

    def _webhook(self, payload, firma=True):
        cuerpo = json.dumps(payload).encode()
        h = {"content-type": "application/json"}
        if firma:
            h["x-hub-signature-256"] = "sha256=" + hmac.new(SECRETO_APP.encode(), cuerpo, hashlib.sha256).hexdigest()
        return self.cli.post("/api/whatsapp/webhook", content=cuerpo, headers=h)

    def _vincular(self):
        cod = self.cli.post("/api/whatsapp/vincular", headers={"x-email": EMAIL}).json()["codigo"]
        self.assertEqual(self._webhook(self._payload([self._texto(f"alta {cod}")])).status_code, 200)
        return cod

    def test_planes_y_pago_whatsapp_solo_si_vinculado_y_habilitado(self):
        from tradingagents_ar import suscripciones as sus
        with patch.object(sus, "cobro_habilitado", return_value=False), patch.object(sus, "crear") as crear:
            resp=wa.responder("PAGAR INVESTOR", WA_USUARIO, {"email":EMAIL}, self.ctx)
            self.assertIn("todavía no", resp)
            crear.assert_not_called()
        with patch.object(sus, "cobro_habilitado", return_value=True), patch.object(sus, "piloto", return_value=True), patch.object(sus, "crear", return_value={"monto":5900,"fundador":True,"init_point":"https://www.mercadopago.com.ar/subscriptions/checkout"}) as crear:
            self.assertIn("Conectar", wa.responder("PAGAR INVESTOR", WA_USUARIO, None, self.ctx))
            crear.assert_not_called()
            self.assertIn("PAGAR INVESTOR", wa.responder("PLANES",WA_USUARIO,{"email":EMAIL},self.ctx))
            crear.assert_not_called()
            msg=wa.responder("PAGAR INVESTOR",WA_USUARIO,{"email":EMAIL},self.ctx)
            crear.assert_called_once_with(EMAIL,"investor")
            self.assertIn("PILOTO DE PRUEBA",msg)
            self.assertIn("https://www.mercadopago.com.ar/",msg)
            self.assertIn("5.900",msg)
            self.assertNotIn(EMAIL,msg)

    def test_comandos_de_pago_con_minusculas_y_formato_whatsapp(self):
        from tradingagents_ar import suscripciones as sus
        self._vincular()
        resultado = {"monto":5900,"fundador":True,"init_point":"https://www.mercadopago.com.ar/subscriptions/checkout"}
        with patch.object(sus, "cobro_habilitado", return_value=True), patch.object(sus, "piloto", return_value=True), patch.object(sus, "crear", return_value=resultado) as crear:
            for i, comando in enumerate(("planes", "Planes", "\u200bplanes\u2060", "*planes*", "`planes`")):
                with self.subTest(comando=comando):
                    self._webhook(self._payload([self._texto(comando, wamid=f"wamid.PL{i}")]))
                    self.assertIn("PILOTO DE PRUEBA", self.enviados[-1]["json"]["text"]["body"])
            crear.assert_not_called()
            for i, comando in enumerate(("pagar investor", "Pagar Investor", "  pagar\u00a0investor  ", "\u200epagar\u200b investor\u200f", "`pagar investor`", "*PAGAR INVESTOR*", "**Pagar Investor**", "«pagar investor»")):
                with self.subTest(comando=comando):
                    self._webhook(self._payload([self._texto(comando, wamid=f"wamid.PG{i}")]))
                    msg = self.enviados[-1]["json"]["text"]["body"]
                    self.assertIn("https://www.mercadopago.com.ar/", msg)
                    self.assertEqual(crear.call_args.args, (EMAIL, "investor"))
            self.assertEqual(crear.call_count, 8)
            self._webhook(self._payload([self._texto("pagar quant pro", wamid="wamid.QP")] ))
            self.assertEqual(crear.call_args.args, (EMAIL, "quantpro"))
            self._webhook(self._payload([self._texto("no pagar investor", wamid="wamid.NO")] ))
            self.assertEqual(crear.call_count, 9)
            self.assertIn("No entendí", self.enviados[-1]["json"]["text"]["body"])

    # --------------------------------------------------------- webhook y firma
    def test_verificacion_del_webhook(self):
        ok = self.cli.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verificar-123",
                                                           "hub.challenge": "1234"})
        self.assertEqual((ok.status_code, ok.text), (200, "1234"))
        mal = self.cli.get("/api/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "otro",
                                                            "hub.challenge": "1234"})
        self.assertEqual(mal.status_code, 403)

    def test_firma_invalida_se_rechaza_y_no_procesa(self):
        r = self.cli.post("/api/whatsapp/webhook", content=b'{"object":"whatsapp_business_account"}',
                          headers={"x-hub-signature-256": "sha256=" + "0" * 64})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(self._webhook(self._payload([self._texto("hola")]), firma=False).status_code, 401)
        self.assertEqual(self.enviados, [])

    def test_sin_configuracion_no_hay_webhook(self):
        with patch.dict(os.environ, {"WA_TOKEN": ""}):
            self.assertEqual(self._webhook(self._payload([self._texto("hola")])).status_code, 404)
            self.assertEqual(self.cli.post("/api/whatsapp/vincular", headers={"x-email": EMAIL}).status_code, 503)

    # --------------------------------------------------------- vinculación y baja
    def test_vinculacion_por_codigo(self):
        r = self.cli.post("/api/whatsapp/vincular", headers={"x-email": EMAIL}).json()
        self.assertEqual(len(r["codigo"]), 6)
        self.assertTrue(r["enlace"].startswith("https://wa.me/5491155550000?text=ALTA%20"))
        self._webhook(self._payload([self._texto(f"ALTA {r['codigo']}")]))
        est = self.cli.get("/api/whatsapp", headers={"x-email": EMAIL}).json()
        self.assertTrue(est["vinculado"])
        self.assertNotIn("1234567", est["numero"][:-4])         # el número nunca se muestra completo
        self.assertIn("vinculado", self.enviados[-1]["json"]["text"]["body"])
        self.assertEqual(self.enviados[-1]["json"]["to"], WA_USUARIO)
        self.assertEqual(self.enviados[-1]["headers"]["Authorization"], "Bearer token-falso")

    def test_codigo_vencido_o_equivocado_no_vincula(self):
        cod = self.cli.post("/api/whatsapp/vincular", headers={"x-email": EMAIL}).json()["codigo"]
        db.ejecutar("UPDATE wa_vinculos SET codigo_expira=? WHERE email=?",
                    ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=1)).isoformat(), EMAIL))
        self._webhook(self._payload([self._texto(f"ALTA {cod}")]))
        self.assertFalse(wa.estado(EMAIL)["vinculado"])
        self._webhook(self._payload([self._texto("ALTA ZZZZZZ", wamid="wamid.IN2")]))
        self.assertFalse(wa.estado(EMAIL)["vinculado"])
        self.assertIn("no sirve", self.enviados[-1]["json"]["text"]["body"])

    def test_mensaje_repetido_se_atiende_una_vez(self):
        self._vincular()
        n = len(self.enviados)
        p = self._payload([self._texto("AYUDA", wamid="wamid.REP")])
        self._webhook(p)
        self._webhook(p)
        self.assertEqual(len(self.enviados), n + 1)

    def test_baja_por_whatsapp_corta_los_avisos(self):
        self._vincular()
        self._webhook(self._payload([self._texto("baja", wamid="wamid.B")]))
        self.assertTrue(wa.estado(EMAIL)["baja"])
        n = len(self.enviados)
        self.assertIsNone(wa.aviso_analisis(EMAIL, self._analisis(), "https://x/"))
        self.assertEqual(len(self.enviados), n)

    def test_un_numero_va_con_una_sola_cuenta(self):
        self._vincular()
        otro = "otra@example.invalid"
        cod = self.cli.post("/api/whatsapp/vincular", headers={"x-email": otro}).json()["codigo"]
        self._webhook(self._payload([self._texto(f"ALTA {cod}", wamid="wamid.OTRO")]))
        self.assertTrue(wa.estado(otro)["vinculado"])
        self.assertFalse(wa.estado(EMAIL)["vinculado"])

    def test_eventos_de_otro_numero_se_ignoran(self):
        self._webhook(self._payload([self._texto("AYUDA")], phone_id="999"))
        self.assertEqual(self.enviados, [])

    # --------------------------------------------------------- avisos
    def _analisis(self):
        return {"ticker": "AAPL", "decision": {"decision": "MANTENER", "exposicion": 0.4, "confianza": 0.7,
                                               "stop_loss_pct": 8.0, "take_profit_pct": 15.0, "horizonte_dias": 30,
                                               "resumen": "Línea 1\nLínea 2"}}

    def test_aviso_con_ventana_abierta_va_como_texto(self):
        self._vincular()
        ok, _ = wa.aviso_analisis(EMAIL, self._analisis(), "https://x/?r=1")
        self.assertTrue(ok)
        self.assertEqual(self.enviados[-1]["json"]["type"], "text")

    def test_aviso_fuera_de_ventana_usa_plantilla_sin_saltos(self):
        self._vincular()
        db.ejecutar("UPDATE wa_vinculos SET ultimo_entrante=? WHERE email=?",
                    ((dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=30)).isoformat(), EMAIL))
        res = {"perfil": {"nombre": "Moderado", "id": "moderado"}, "fecha_señal": "2026-11-30", "modelo": {
            "nueva": False, "resumen": {"retorno": 4.25, "sp500": 3.1},
            "ordenes": [{"accion": "comprar", "ticker": "GLD", "monto_usd": 1430.4},
                        {"accion": "vender", "ticker": "SPY", "monto_usd": 450}]}}
        ok, _ = wa.aviso_quant(EMAIL, res, "https://x/?v=quant", "texto\nlargo")
        self.assertTrue(ok)
        t = self.enviados[-1]["json"]["template"]
        self.assertEqual(t["name"], "ta_cartera_modelo")
        self.assertEqual(t["language"]["code"], "es_AR")
        vars_ = [p["text"] for p in t["components"][0]["parameters"]]
        self.assertEqual(vars_[0:2], ["Moderada", "30/11/2026"])
        self.assertIn("VENDE SPY US$ 450, COMPRA GLD US$ 1.430", vars_[2])
        self.assertIn("+4,2% contra +3,1%", vars_[2])
        self.assertTrue(all("\n" not in v and "\t" not in v and "    " not in v for v in vars_))

    def test_preferencias_de_avisos(self):
        self._vincular()
        self.cli.post("/api/whatsapp/avisos", json={"semanal": False}, headers={"x-email": EMAIL})
        est = wa.estado(EMAIL)
        self.assertEqual(est["avisos"], {"quant": True, "semanal": False, "analisis": True})
        self.assertIsNone(wa.aviso_semanal(EMAIL, [{"ticker": "AAPL", **self._analisis()}], "https://x/"))

    def test_tope_mensual_por_usuario(self):
        self._vincular()
        with patch.dict(os.environ, {"WA_MAX_MES": "1"}):
            ok, det = wa.aviso_analisis(EMAIL, self._analisis(), "https://x/")
        self.assertFalse(ok)
        self.assertIn("tope", det)

    def test_estados_de_entrega_se_registran(self):
        self._vincular()
        wamid = self.enviados[-1] and f"wamid.OUT{self._n}"
        self._webhook(self._payload(estados=[{"id": wamid, "status": "delivered", "recipient_id": WA_USUARIO}]))
        self.assertEqual(db.ejecutar("SELECT estado FROM wa_mensajes WHERE wamid=?", (wamid,), uno=True)["estado"],
                         "delivered")

    def test_error_de_meta_no_expone_el_token(self):
        self._vincular()
        self.post.side_effect = lambda *a, **k: Respuesta(400, {"error": {"code": 131047, "message": "Re-engagement message"}})
        db.ejecutar("UPDATE wa_vinculos SET ultimo_entrante=NULL WHERE email=?", (EMAIL,))
        ok, det = wa.aviso_analisis(EMAIL, self._analisis(), "https://x/")
        self.assertFalse(ok)
        self.assertIn("131047", det)
        self.assertNotIn("token-falso", det)

    # --------------------------------------------------------- bot
    def test_comandos_del_bot(self):
        self._vincular()

        def preguntar(texto, i=[0]):
            i[0] += 1
            self._webhook(self._payload([self._texto(texto, wamid=f"wamid.Q{i[0]}")]))
            return self.enviados[-1]["json"]["text"]["body"]
        self.assertIn("ANALIZAR", preguntar("hola"))
        self.assertIn("MANTENER", preguntar("aapl"))
        self.assertIn("ANALIZAR MSFT", preguntar("MSFT"))
        self.assertEqual(preguntar("analizar ggal"), "Empecé GGAL")
        self.assertEqual(self.pedidos, [(EMAIL, "GGAL")])
        self.assertEqual(preguntar("cartera"), "Cartera de prueba")
        self.assertIn("Mi cartera hoy", preguntar("portafolio"))      # sin cartera cargada
        self.ctx.portafolio = lambda e: "Portafolio de prueba"
        self.assertEqual(preguntar("Portafolio"), "Portafolio de prueba")
        self.assertIn("PORTAFOLIO", preguntar("menu"))
        self.assertIn("AAPL, GGAL", preguntar("seguidos"))
        self.assertIn("No entendí", preguntar("¿qué hago con mi vida?"))

    def test_vinculo_existente_sin_quantpro_no_permita_herramientas_ni_avisos(self):
        from tradingagents_ar import suscripciones as sus
        self._vincular()
        enviados = len(self.enviados)
        with patch.object(sus, "alcanza", return_value=False), patch.object(sus, "cobro_habilitado", return_value=True):
            for i, texto in enumerate(("cartera", "portafolio", "analizar aapl", "seguidos", "aapl")):
                self._webhook(self._payload([self._texto(texto, wamid=f"wamid.VENC{i}")]))
                self.assertIn("Tu plan actual", self.enviados[-1]["json"]["text"]["body"])
            self.assertEqual(self.pedidos, [])
            self.assertIsNone(wa.avisar(EMAIL, "quant", "ta_cartera_modelo", [], "No debe enviarse"))
            self.assertEqual(len(self.enviados), enviados + 5)
            self._webhook(self._payload([self._texto("planes", wamid="wamid.VENCPLAN")]))
            self.assertIn("PAGAR QUANT PRO", self.enviados[-1]["json"]["text"]["body"])

    def test_usuario_sin_vincular_recibe_instrucciones(self):
        self._webhook(self._payload([self._texto("AAPL", de="5491100000000")]))
        cuerpo = self.enviados[-1]["json"]["text"]["body"]
        self.assertIn("Conectar", cuerpo)
        self.assertEqual(self.pedidos, [])


    def test_formato_argentino_con_15_se_prueba_y_se_recuerda(self):
        # Meta identifica al usuario como 549…, pero el número de prueba solo le puede mandar a 54 + característica + 15 + número
        def post(url, json=None, headers=None, **kw):
            self._n += 1
            self.enviados.append({"url": url, "json": json, "headers": headers})
            if json["to"] != "54351151234567":
                return Respuesta(400, {"error": {"code": 131030, "message": "Recipient phone number not in allowed list"}})
            return Respuesta(200, {"messages": [{"id": f"wamid.OUT{self._n}"}]})
        self.post.side_effect = post
        self._vincular()
        self.assertTrue(wa.estado(EMAIL)["vinculado"])
        self.assertEqual(self.enviados[-1]["json"]["to"], "54351151234567")
        self.assertIn("vinculado", self.enviados[-1]["json"]["text"]["body"])
        n = len(self.enviados)
        ok, _ = wa.aviso_analisis(EMAIL, self._analisis(), "https://x/")
        self.assertTrue(ok)
        self.assertEqual(len(self.enviados), n + 1)          # ya va directo al formato que funcionó
        self.assertEqual(self.enviados[-1]["json"]["to"], "54351151234567")

    def test_texto_portafolio(self):
        v = {"fecha": "2026-12-20", "ccl": 1500.0, "total_ars": 1_500_000.0, "total_usd": 1000.0, "efectivo_ars": 150_000.0,
             "sin_precio": ["AL30"], "posiciones": [
                 {"ticker": "GGAL", "valor_ars": 900_000.0, "peso": 0.6, "ganancia_pct": 12.34},
                 {"ticker": "AAPL", "valor_ars": 450_000.0, "peso": 0.3}]}
        t = wa.texto_portafolio(v, "https://x/")
        for pedazo in ("$ 1.500.000 · US$ 1.000", "*GGAL*: 60% · $ 900.000 · +12,3% desde la compra", "*AAPL*: 30%",
                       "Efectivo: $ 150.000", "AL30", "https://x/?v=portafolio"):
            self.assertIn(pedazo, t)

    def test_consulta_a_una_persona_y_respuesta_del_administrador(self):
        with patch.dict(os.environ, {"WA_ADMIN_EMAIL": EMAIL}), \
             patch("tradingagents_ar.notificar.enviar_html", return_value=(True, "ok")) as mail:
            self._vincular()                                   # el administrador vincula su número
            admin_wa = self.enviados[-1]["json"]["to"]
            otro = "5491199998888"
            r = wa.responder("PERSONA ¿cómo cambio de plan?", otro, None, self.ctx)
            self.assertIn("persona del equipo", r)
            aviso = self.enviados[-1]["json"]
            self.assertEqual(aviso["to"], admin_wa)
            self.assertIn("¿cómo cambio de plan?", aviso["text"]["body"])
            self.assertNotIn("99998888", aviso["text"]["body"])          # el número del cliente va enmascarado
            mail.assert_called_once()
            codigo = __import__("re").search(r"Consulta ([0-9A-F]{4})", aviso["text"]["body"]).group(1)
            # un tercero no puede usar RESPONDER
            self.assertNotIn("Respuesta enviada", wa.responder(f"RESPONDER {codigo} hola", otro, None, self.ctx) or "")
            adm = wa._admin_wa()
            r = wa.responder(f"RESPONDER {codigo} Desde Mi plan, tocando el plan nuevo.", adm, wa._vinculo_por_wa(adm), self.ctx)
            self.assertIn("Respuesta enviada", r)
            self.assertEqual(self.enviados[-1]["json"]["to"], otro)
            self.assertIn("Desde Mi plan", self.enviados[-1]["json"]["text"]["body"])
        self.assertIn("PERSONA", wa.responder("PERSONA", otro, None, self.ctx))

    def test_variantes_argentinas(self):
        # 549 + característica (3, 2 o 4 dígitos) + número  →  54 + característica + 15 + número
        self.assertEqual(wa._variantes_ar("5493511234567"), ["54351151234567", "54351511234567", "54351115234567"])
        self.assertEqual(wa._variantes_ar("5491112345678"), ["54111152345678", "54111512345678", "54111215345678"])
        self.assertEqual(wa._variantes_ar("15551234567"), [])

if __name__ == "__main__":
    unittest.main()
