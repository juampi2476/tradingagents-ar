"""Pruebas aisladas, sin red ni credenciales reales: unittest."""
import hashlib
import hmac
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from fastapi import FastAPI

from tradingagents_ar import db, pagos_mp as mp

OID = "ORDTST01KS5AJ6HTK2HRQ3XJ3C2JCKP9"
EMAIL = "test@example.invalid"


class PaymentTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enter(patch.dict(os.environ, {"MP_TEST_MODE":"1","RENDER_EXTERNAL_URL":mp.STAGE,
                    "MP_TEST_ALLOWED_EMAIL":EMAIL,"MP_APPLICATION_ID":"123",
                    "MP_TEST_ACCESS_TOKEN":"fake-token","MP_TEST_WEBHOOK_SECRET":"fake-secret",
                    "SQLITE_PATH":temp.name+"/test.sqlite"}))
        self.enter(patch.object(db,"ES_PG",False))
        self.enter(patch.object(db,"_conn_sqlite",None))
        db.iniciar()
        self.addCleanup(db._conn_sqlite.close)
        mp.init()

    def enter(self, mock):
        result = mock.start()
        self.addCleanup(mock.stop)
        return result

    def response(self, row, **kw):
        return dict({"id":OID,"external_reference":row["reference"],"integration_data":{"application_id":"123"},
             "currency":"ARS","country_code":"ARG","type":"online","processing_mode":"manual",
             "total_amount":"1000.00","total_paid_amount":"0.00","status":"created","status_detail":"created",
             "last_updated_date":"2026-12-20T00:00:00.000+00:00",
             "checkout_url":"https://www.mercadopago.com.ar/checkout/v1/redirect?order_id="+OID},**kw)

    def initial(self):
        def req(method, oid=None, **kwargs):
            self.assertEqual(method,"POST")
            self.assertEqual(kwargs["headers"]["X-Idempotency-Key"],kwargs["json"]["external_reference"])
            self.assertEqual(kwargs["json"]["total_amount"],mp.AMOUNT)
            return self.response(mp.local(EMAIL))
        with patch.object(mp,"request",side_effect=req):
            self.assertFalse(mp.create(EMAIL)["active"])
        return mp.local(EMAIL)

    def test_active_only_verified_and_not_extended(self):
        row=self.initial()
        approved=self.response(row,status="processed",status_detail="accredited",total_paid_amount="1000.00",
                          last_updated_date="2026-12-20T00:01:00.000+00:00")
        r=mp.persist(approved,row)
        self.assertTrue(mp.view(r)["active"])
        expiry=r["expires"]
        self.assertEqual(mp.persist(approved,r)["expires"],expiry)
        invalid=self.response(row,status="processed",status_detail="accredited",total_paid_amount="999.00",
                          last_updated_date="2026-12-20T00:02:00.000+00:00")
        r=mp.persist(invalid,r)
        self.assertFalse(mp.view(r)["active"])
        revoked=self.response(row,status="refunded",status_detail="refunded",
                          last_updated_date="2026-12-20T00:03:00.000+00:00")
        r=mp.persist(revoked,r)
        self.assertFalse(mp.view(r)["active"])
        self.assertFalse(mp.view(mp.persist(approved,r))["active"])

    def test_invalid_provider_response(self):
        row=self.initial()
        for changes in [{"id":"ORD01KS5AJ6HTK2HRQ3XJ3C2JCKP9"},{"currency":"USD"},{"country_code":"BRA"},
            {"integration_data":{"application_id":"999"}},{"external_reference":"other"},
            {"total_amount":"900.00"},{"checkout_url":"https://malicious.example/?order_id="+OID},
            {"live_mode":True},{"total_paid_amount":"NaN"}]:
            with self.subTest(changes=changes), self.assertRaises(HTTPException):
                mp.persist(self.response(row,**changes),row)

    def test_real_created_schema(self):
        row=self.initial()
        real=self.response(row)
        del real["status_detail"],real["total_paid_amount"]
        real["checkout_url"] += "&pref_id=example"
        self.assertFalse(mp.view(mp.persist(real,row))["active"])
        real["status"]="processed"
        with self.assertRaises(HTTPException):
            mp.persist(real,row)

    def test_inactive_status(self):
        row=self.initial()
        for i,(status,detail,paid) in enumerate([
            ("processed","accredited","900.00"),("processing","pending","1000.00"),
            ("failed","rejected","0.00"),("processed","partially_refunded","1000.00")],1):
            with self.subTest(status=status,detail=detail):
                r=mp.persist(self.response(row,status=status,status_detail=detail,total_paid_amount=paid,
                             last_updated_date=f"2026-12-20T00:0{i}:00.000+00:00"),row)
                self.assertFalse(mp.view(r)["active"])

    def test_production_disabled(self):
        with patch.dict(os.environ,{"RENDER_EXTERNAL_URL":"https://tradingagents-ar.onrender.com"}):
            self.assertFalse(mp.enabled())
            with self.assertRaises(HTTPException):
                mp.request("GET",OID)

    def test_signature(self):
        ts="1797724800";rid="some-request"; canonical=f"id:{OID};request-id:{rid};ts:{ts};"
        sig=hmac.new(b"fake-secret",canonical.encode(),hashlib.sha256).hexdigest()
        self.assertTrue(mp.signature_ok(OID,rid,f"ts={ts},v1={sig}"))
        lower_case=hmac.new(b"fake-secret",f"id:{OID.lower()};request-id:{rid};ts:{ts};".encode(),hashlib.sha256).hexdigest()
        self.assertTrue(mp.signature_ok(OID,rid,f"ts={ts},v1={lower_case}"))
        self.assertFalse(mp.signature_ok(OID[:-1]+"A",rid,f"ts={ts},v1={lower_case}"))
        self.assertFalse(mp.signature_ok(OID,"wrong",f"ts={ts},v1={lower_case}"))
        self.assertFalse(mp.signature_ok(OID,rid,f"ts={ts},v1={'0'*64}"))
        self.assertFalse(mp.signature_ok(OID,"wrong",f"ts={ts},v1={sig}"))
        self.assertFalse(mp.signature_ok(OID,rid,f"ts={ts},v1={sig},v1={sig}"))

    def test_parallel_creation(self):
        keys=[]
        def req(method, oid=None, **kwargs):
            if method=="POST":
                keys.append(kwargs["headers"]["X-Idempotency-Key"])
            return self.response(mp.local(EMAIL))
        with patch.object(mp,"request",side_effect=req), ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(mp.create,[EMAIL]*20))
        self.assertEqual(len(set(keys)),1)
        self.assertTrue(all(row["checkout"] for row in rows))

    def test_http_permissions(self):
        app = FastAPI()
        mp.register(app,lambda req:req.headers.get("x-test","other"),os.getcwd())
        c=TestClient(app)
        self.assertEqual(c.get("/api/pagos/prueba").status_code,403)
        self.assertEqual(c.post("/api/pagos/prueba",headers={"x-test":EMAIL}).status_code,403)
        self.assertEqual(c.get("/api/pagos/prueba",headers={"x-test":EMAIL}).status_code,200)
        self.assertEqual(c.post("/api/pagos/webhook",json={}).status_code,401)
        with patch.dict(os.environ,{"MP_TEST_MODE":"0"}):
            self.assertEqual(c.get("/api/pagos/prueba",headers={"x-test":EMAIL}).status_code,404)

    def webhook(self, c, event="notification-1", lowercase=False, **changes):
        # El formato oficial de Orders no siempre contiene un id en la raíz.
        ts="1797724800"
        canonical=f"id:{OID.lower() if lowercase else OID};request-id:{event};ts:{ts};"
        sig=hmac.new(b"fake-secret",canonical.encode(),hashlib.sha256).hexdigest()
        body=dict({"action":"order.processed","api_version":"v1","application_id":"123",
                   "type":"order","live_mode":False,
                   "data":{"id":OID,"status":"processed","status_detail":"accredited"}},**changes)
        return c.post(f"/api/pagos/webhook?data.id={OID}&type=order",json=body,
                      headers={"x-request-id":event,"x-signature":f"ts={ts},v1={sig}"})

    def test_webhook_official_schema_and_idempotent_activation(self):
        row=self.initial()
        app=FastAPI()
        mp.register(app,lambda req:req.headers.get("x-test","other"),os.getcwd())
        c=TestClient(app)
        get=lambda:c.get("/api/pagos/prueba",headers={"x-test":EMAIL}).json()
        with patch.object(mp,"request",return_value=self.response(row)):
            # Un JSON que afirma pago aprobado no es suficiente; manda el GET autenticado.
            self.assertEqual(self.webhook(c).status_code,200)
            self.assertFalse(get()["active"])
            self.assertEqual(self.webhook(c).status_code,200)
            self.assertEqual(len(db.ejecutar("SELECT * FROM mp_test_notifications",todos=True)),1)
        approved=self.response(row,status="processed",status_detail="accredited",total_paid_amount="1000.00",
                               last_updated_date="2026-12-20T00:01:00+00:00")
        with patch.object(mp,"request",return_value=approved):
            self.assertEqual(self.webhook(c,"notification-2",lowercase=True).status_code,200)
            self.assertTrue(mp.view(mp.local(EMAIL))["active"])
            expiry=get()["expires"]
            self.assertEqual(self.webhook(c,"notification-3").status_code,200)
            self.assertEqual(get()["expires"],expiry)
        refund=self.response(row,status="refunded",status_detail="refunded",total_paid_amount="0.00",
                             last_updated_date="2026-12-20T00:02:00+00:00")
        with patch.object(mp,"request",return_value=refund):
            self.assertEqual(self.webhook(c,"notification-4",action="order.refunded").status_code,200)
            self.assertFalse(get()["active"])
        with patch.object(mp,"request",return_value=approved):
            self.assertEqual(self.webhook(c,"notification-5").status_code,200)
            self.assertFalse(get()["active"])

    def test_webhook_invalid_payload_and_signature(self):
        self.initial()
        app=FastAPI()
        mp.register(app,lambda req:EMAIL,os.getcwd())
        c=TestClient(app)
        url=f"/api/pagos/webhook?data.id={OID}&type=order"
        with patch.object(mp,"request") as provider:
            self.assertEqual(c.post(url,json={},headers={"x-request-id":"fake","x-signature":"fake"}).status_code,401)
            self.assertEqual(self.webhook(c,live_mode=True).status_code,400)
            self.assertEqual(self.webhook(c,data={"id":"other"}).status_code,400)
            self.assertEqual(self.webhook(c,type="payment").status_code,400)
            provider.assert_not_called()
        self.assertEqual(db.ejecutar("SELECT * FROM mp_test_notifications",todos=True),[])

    def test_webhook_recovers_transient_provider_error(self):
        row=self.initial()
        app=FastAPI()
        mp.register(app,lambda req:EMAIL,os.getcwd())
        c=TestClient(app)
        with patch.object(mp,"request",side_effect=HTTPException(502,"Proveedor no disponible")):
            self.assertEqual(self.webhook(c).status_code,200)
        self.assertFalse(mp.view(mp.local(EMAIL))["active"])
        self.assertEqual(db.ejecutar("SELECT pending FROM mp_test_notifications",uno=True)["pending"],1)
        approved=self.response(row,status="processed",status_detail="accredited",total_paid_amount="1000.00",
                               last_updated_date="2026-12-20T00:01:00+00:00")
        with patch.object(mp,"request",return_value=approved):
            self.assertTrue(c.get("/api/pagos/prueba").json()["active"])
        self.assertEqual(db.ejecutar("SELECT pending FROM mp_test_notifications",uno=True)["pending"],0)


if __name__=="__main__":
    unittest.main()
