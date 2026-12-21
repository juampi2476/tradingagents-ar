"""Pruebas del asistente de consultas (sin red ni IA real)."""
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tradingagents_ar import asistente, db


class AsistenteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for p in (patch.dict(os.environ, {"SQLITE_PATH": tmp.name + "/t.sqlite"}), patch.object(db, "ES_PG", False),
                  patch.object(db, "_conn_sqlite", None)):
            p.start()
            self.addCleanup(p.stop)
        db.iniciar()
        self.addCleanup(lambda: db._conn_sqlite and db._conn_sqlite.close())
        p = patch.object(asistente, "link_persona", lambda c="": "https://wa.me/15550000000?text=PERSONA")
        p.start()
        self.addCleanup(p.stop)
        app = FastAPI()
        asistente.register(app)
        self.cli = TestClient(app)

    def preguntar(self, **cuerpo):
        r = self.cli.post("/api/asistente", json=cuerpo)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def test_inicio(self):
        j = self.cli.get("/api/asistente").json()
        self.assertIn("asistente", j["saludo"])
        self.assertEqual([b["id"] for b in j["botones"]], ["planes", "como", "quant", "persona"])

    def test_preguntas_frecuentes(self):
        casos = {"¿Cuánto sale el plan Investor?": "planes", "como cancelo la suscripcion": "baja",
                 "Aceptan Mercado Pago?": "pago", "qué es el analista quant": "quant",
                 "no me llega el código para entrar": "cuenta", "quiero que me devuelvan la plata, me arrepentí": "arrepentimiento",
                 "¿Qué acción me conviene comprar?": "asesoramiento"}
        for texto, tema in casos.items():
            with self.subTest(texto=texto):
                j = self.preguntar(mensaje=texto)
                self.assertEqual((j["origen"], j.get("tema")), ("faq", tema))

    def test_botones(self):
        self.assertIn("$7.900", self.preguntar(boton="planes")["respuesta"])
        j = self.preguntar(boton="persona")
        self.assertEqual(j["origen"], "persona")
        self.assertTrue(j["persona"].startswith("https://wa.me/"))
        self.assertEqual(self.cli.post("/api/asistente", json={"boton": "x"}).status_code, 400)
        for t in ("quiero hablar con una persona", "Necesito contactar a alguien del equipo", "humano"):
            self.assertEqual(self.preguntar(mensaje=t)["origen"], "persona", t)

    def test_sin_faq_usa_ia_y_puede_derivar(self):
        with patch.object(asistente, "_preguntar_ia", return_value="Un CEDEAR es un certificado que representa acciones del exterior."):
            j = self.preguntar(mensaje="¿qué significa la sigla del certificado ese?")
        self.assertEqual(j["origen"], "ia")
        self.assertIsNone(j["persona"])
        with patch.object(asistente, "_preguntar_ia", return_value="Eso lo tiene que ver una persona. [DERIVAR]"):
            j = self.preguntar(mensaje="me aparece un error raro en la pantalla negra")
        self.assertNotIn("[DERIVAR]", j["respuesta"])
        self.assertTrue(j["persona"])

    def test_sin_ia_deriva(self):
        with patch.object(asistente, "_preguntar_ia", return_value=None):
            j = self.preguntar(mensaje="xyzzy plugh")
        self.assertEqual(j["origen"], "sin_respuesta")
        self.assertTrue(j["persona"])

    def test_mensaje_vacio_y_largo(self):
        self.assertEqual(self.cli.post("/api/asistente", json={"mensaje": "  "}).status_code, 400)
        with patch.object(asistente, "_preguntar_ia", return_value="ok") as m:
            self.preguntar(mensaje="z" * 5000)
        self.assertLessEqual(len(m.call_args[0][0]), asistente.MAX_MENSAJE)

    def test_limite_por_ip(self):
        with patch.object(asistente, "_preguntar_ia", return_value=None):
            for _ in range(40):
                self.cli.post("/api/asistente", json={"mensaje": "planes"})
            self.assertEqual(self.cli.post("/api/asistente", json={"mensaje": "planes"}).status_code, 429)


if __name__ == "__main__":
    unittest.main()
