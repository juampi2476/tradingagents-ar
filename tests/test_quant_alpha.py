import datetime as dt
import json
import os
import pathlib
import unittest
import threading
import time
from unittest.mock import patch
import numpy as np
import pandas as pd
from tradingagents_ar import quant as q, quant_alpha as a

ROOT=pathlib.Path(__file__).resolve().parents[1]
DATA=ROOT.parent/"audit_sexta/proyecto/datos"

class AlphaMath(unittest.TestCase):
    def test_spot_whitelist_rejects_synthetic(self):
        with self.assertRaises(ValueError):
            a._context(pd.DataFrame({"SPY":[100.], "BTC_2X_SIM":[100.]}),None,None,None)
    def test_profile_caps(self):
        self.assertEqual(list(a.VOL_MAX.values()),[.14,.20,.24,.32])
        for pid in q.PERFILES:
            self.assertEqual(a._profile(pid,"sin_cripto")["cripto_max"],0)
            self.assertEqual(a._profile(pid,"con_cripto")["cripto_max"],q.PERFILES[pid]["cripto_max"])
            self.assertNotIn("lev_max",a._profile(pid,"con_cripto"))
    def test_fully_invested_budget_including_costs(self):
        f=pd.Timestamp("2020-12-31")
        ctx={"cols":["SPY","IBIT","AAPL"]}
        p=a._profile("muy_agresivo","con_cripto")
        with patch.object(a,"_risk_arrays",return_value=(np.eye(3)*.01,np.array([1.,0.,0.]))):
            w,turn,c,v=a.execute(ctx,f,p,np.zeros(3),np.ones(3),.03)
        self.assertTrue((w>=0).all())
        self.assertLessEqual(w.sum()+c,1+1e-9)
        self.assertLessEqual(w[1]/(1-c),p["cripto_max"]+1e-9)
    def test_asset_forecast_matches_scalar_regression_with_missing(self):
        rng=np.random.default_rng(23)
        idx=pd.date_range("2010-01-31",periods=80,freq="ME")
        r=pd.DataFrame(rng.normal(.008,.04,(80,3)),index=idx,columns=["SPY","AAPL","KO"])
        r.iloc[25:34,1]=np.nan
        rf=pd.Series(.002,index=idx);reg=pd.Series(np.arange(80)%2==0,index=idx)
        ctx={"R":r,"cols":list(r.columns),"rf_real":rf,"regime":reg,"state":reg}
        c=np.eye(3)*.02;b=np.array([1.,0.,0.])
        f=idx[-1]
        mu=a._asset_forecast(ctx,f,c,b)
        ref=a._estimate_alpha(r.tail(a.WINDOW),r.SPY.tail(a.WINDOW),rf.tail(a.WINDOW),reg.tail(a.WINDOW),bool(reg.loc[f]))
        np.testing.assert_allclose(mu,ref+b*((1+a.ERP)**(1/12)-1),atol=1e-12)

    def test_cost_gate_rejects_unprofitable_trade(self):
        f=pd.Timestamp("2020-12-31"); p=a._profile("moderado","sin_cripto")
        prev=np.array([.50,.10]); target=np.array([.50,.0])
        ctx={"cols":["SPY","AAPL"],"S":{"rf_m":pd.Series(.002,index=[f])}}
        C=np.zeros((2,2));b=np.array([1.,0.]);mu=np.zeros(2)
        with patch.object(a,"_aim",return_value=(target,True,mu,C,b)),patch.object(a,"_risk_arrays",return_value=(C,b)):
            (w,turn,c,v),ok,hold=a.choose_trade(ctx,f,p,prev,.03)
        self.assertTrue(ok and hold)
        np.testing.assert_allclose(w,prev)
        self.assertAlmostEqual(c,0.)

    def test_hold_path_still_repairs_volatility_and_cripto(self):
        f=pd.Timestamp("2020-12-31"); p=a._profile("conservador","sin_cripto")
        prev=np.array([.80,.10]);target=prev.copy()
        ctx={"cols":["SPY","IBIT"],"S":{"rf_m":pd.Series(.002,index=[f])}}
        C=np.diag([.36,.8]);b=np.array([1.,0.]);mu=np.zeros(2)
        with patch.object(a,"_aim",return_value=(target,False,mu,C,b)),patch.object(a,"_risk_arrays",return_value=(C,b)):
            (w,turn,c,v),ok,hold=a.choose_trade(ctx,f,p,prev,.03)
        self.assertFalse(ok);self.assertTrue(hold)
        self.assertLessEqual(v,p["vol_obj"]+1e-9)
        self.assertEqual(w[1],0.)
        self.assertLessEqual(w.sum()+c,1+1e-9)

    def test_group_limits_repair_with_band_and_costs(self):
        f=pd.Timestamp("2020-12-31")
        ctx={"cols":["SPY","NVDA","AMD","MSFT","GGAL","BMA","KO"]}
        p=a._profile("agresivo","sin_cripto")
        prev=np.array([.15,.16,.16,.14,.15,.15,.09])
        with patch.object(a,"_risk_arrays",return_value=(np.eye(7)*.01,np.eye(7)[0])):
            w,turn,c,v=a.execute(ctx,f,p,prev,prev,.03)
        x=w/(1-c); names,G,caps=a._group_arrays(ctx["cols"],p)
        self.assertTrue(np.all(G@x<=caps+1e-8))
        self.assertLessEqual(x[1]+x[2],p["subgrupo_max"]+1e-8)
        self.assertLessEqual(x[4]+x[5],p["subgrupo_max"]+1e-8)
        self.assertAlmostEqual(c,q.COSTO*np.abs(w-prev).sum(),places=12)
        self.assertLessEqual(w.sum()+c,1+1e-9)

    def test_random_groups_and_budget_stress(self):
        rng=np.random.default_rng(512)
        cols=sorted(a.ACTIVOS_SPOT)
        n=len(cols); f=pd.Timestamp("2020-12-31");ctx={"cols":cols}
        b=np.zeros(n);b[cols.index(q.BENCH)]=1
        C=np.diag(np.linspace(.02,.5,n))
        for pid in q.PERFILES:
            p=a._profile(pid,"con_cripto")
            names,G,caps=a._group_arrays(cols,p)
            with patch.object(a,"_risk_arrays",return_value=(C,b)):
                for _ in range(250):
                    # Concentrated incumbents with drift; raw targets may exceed
                    # budget, groups, and per-asset bounds.
                    prev=rng.dirichlet(np.full(n,.1))*rng.uniform(.15,1)
                    target=rng.dirichlet(np.full(n,.1))*rng.uniform(.1,2)
                    w,turn,c,v=a.execute(ctx,f,p,prev,target,.03,costo=q.COSTO*1.5)
                    x=w/(1-c)
                    self.assertTrue(np.all(G@x<=caps+1e-8))
                    self.assertTrue(np.all(x>=0))
                    self.assertLessEqual(w.sum()+c,1+1e-8)
                    self.assertLessEqual(v,p["vol_obj"]+1e-8)
                    self.assertAlmostEqual(c,q.COSTO*1.5*np.abs(w-prev).sum(),places=12)

    def test_alpha_history_no_future(self):
        if not DATA.exists(): self.skipTest("Fotografía congelada no incluida en el servidor.")
        d=pd.read_csv(DATA/"precios_diarios_usd.csv",index_col=0,parse_dates=True)
        rf=pd.read_csv(DATA/"tasa_libre_tbill_3m.csv",index_col=0,parse_dates=True).iloc[:,0]
        fac=pd.read_csv(DATA/"factores_mensuales_etf.csv",index_col=0,parse_dates=True)
        def ctx(d,rf,fac):
            S=q.señales(d,rf,fac); W=q.objetivos(S,list(q.ESTRATEGIAS),d.columns,q.DESDE_MESES)
            est=q.estrategias_bt(S,W,d.columns,.03,q.DESDE_MESES)
            return a._context(d,S,W,est)
        complete=ctx(d,rf,fac)
        for f in [pd.Timestamp("2020-12-31"),pd.Timestamp("2024-12-31")]:
            truncated=ctx(d.loc[:f],rf.loc[:f],fac.loc[:f])
            profile=a._profile("muy_agresivo","con_cripto")
            prev=np.zeros(len(complete["cols"]))
            x,ok=a.objective(complete,f,profile,prev); y,ok2=a.objective(truncated,f,profile,prev)
            self.assertTrue(ok and ok2)
            np.testing.assert_allclose(x,y,atol=5e-7,rtol=1e-5)
    def test_all_frozen_weights(self):
        fs=list((ROOT/"results").glob("*.json"))
        if not fs: self.skipTest("Ensayo congelado no incluido.")
        self.assertEqual(len(fs),8)
        for path in fs:
            j=json.loads(path.read_text());p=j["perfil"]
            with self.subTest(path=path.name):
                for x in j["historial"]:
                    w=x["pesos"]
                    self.assertLessEqual(sum(w.values()),1+1e-7)
                    self.assertGreaterEqual(x["liquidez"],-1e-7)
                    self.assertLessEqual(x["vol_ex_ante"],p["vol_obj"]+1e-7)
                    self.assertTrue(set(w)<=a.ACTIVOS_SPOT)
                    self.assertTrue(all(v>=0 for v in w.values()))
                    self.assertEqual(j["version"],a.VERSION)
                    self.assertFalse(j["supuestos"]["apalancamiento"]); self.assertIsInstance(x["conservar_por_costos"],bool)
                    names,G,caps=a._group_arrays(list(w),p)
                    weights=np.array(list(w.values()))
                    self.assertTrue(np.all(G@weights<=caps+1e-8))
                    for name,computed in zip(names,G@weights):
                        self.assertAlmostEqual(x["grupos"][name],computed,places=9)
                    self.assertLessEqual(sum(w.get(k,0) for k in q.CRIPTO),p["cripto_max"]+1e-7)
                    for k,v in w.items():
                        self.assertGreaterEqual(v,q.PESO_MINIMO-1e-7)
                        self.assertLessEqual(v,p["max_indice" if k==q.BENCH else "max_activo"]+1e-7)
                    if j["universo_efectivo"]=="sin_cripto":
                        self.assertFalse(set(w)&(q.CRIPTO))

    def test_conservador_excludes_crypto_from_signals(self):
        root=ROOT/"results"
        if not root.exists(): self.skipTest("Ensayo congelado no incluido.")
        with_crypto=json.loads((root/"con_cripto_conservador.json").read_text())
        without_crypto=json.loads((root/"sin_cripto_conservador.json").read_text())
        self.assertEqual(with_crypto["universo_efectivo"],"sin_cripto")
        self.assertEqual(with_crypto["historial"],without_crypto["historial"])
        self.assertEqual(with_crypto["metricas"],without_crypto["metricas"])


class AlphaHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getenv("DATABASE_URL")!="sqlite-local" or not os.getenv("SQLITE_PATH") or os.getenv("TA_SIN_PRECALENTAR")!="1":
            raise unittest.SkipTest("Requiere SQLite aislada.")
        import app as A
        from fastapi.testclient import TestClient
        from tradingagents_ar import suscripciones as S
        cls.A=A;cls.S=S;cls.cli=TestClient(A.app)
    def setUp(self):
        with self.A._ALPHA_LOCK:
            self.assertIsNone(self.A._ALPHA_INFLIGHT)
            self.A._ALPHA_STATE.clear()

    def _headers(self,plan):
        from uuid import uuid4
        A,S=self.A,self.S
        em=uuid4().hex+"@example.invalid";S._asegurar(em)
        S._actualizar(em,prueba_hasta=S._iso(S._ahora()-dt.timedelta(days=1)),plan_pagado=plan if plan!="free" else None,pagado_hasta=S._iso(S._ahora()+dt.timedelta(days=10)) if plan!="free" else None)
        return {"x-sesion":A.db.crear_sesion(em)},em

    def _wait(self,headers,req):
        for _ in range(300):
            r=self.cli.post("/api/quant/alpha",headers=headers,json=req)
            if r.status_code!=202:return r
            time.sleep(.01)
        self.fail("No terminó el trabajo local.")

    def test_auth_plan_and_invalid_params(self):
        A=self.A
        with patch.dict(os.environ,{"SUSCRIPCIONES_ACTIVAS":"1","ALFA_LAB_HABILITADO":"1"}):
            req={"perfil":"muy_agresivo","universo":"con_cripto"}
            self.assertEqual(self.cli.post("/api/quant/alpha",json=req).status_code,401)
            free,_=self._headers("free")
            self.assertEqual(self.cli.post("/api/quant/alpha",headers=free,json=req).status_code,402)
            h,em=self._headers("quantpro")
            before=A.db.leer_quant_config(em)
            self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json={**req,"perfil":"x"}).status_code,400)
            self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json={**req,"universo":"x"}).status_code,400)
            self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json={**req,"perfil":{}}).status_code,422)
            ready={"version":a.VERSION,"historial":[1],"perfil":{"id":"muy_agresivo"},"universo":"con_cripto","supuestos":{"apalancamiento":False}}
            started=threading.Event();finish=threading.Event()
            def blocked(*args,**kwargs):
                started.set()
                if not finish.wait(5):raise RuntimeError("test timeout")
                return ready
            with patch.object(A.quant_alpha,"analizar",side_effect=blocked) as run,patch.object(A,"cacheado",side_effect=lambda k,fn,**kw:fn()):
                rr=self.cli.post("/api/quant/alpha",headers=h,json=req)
                self.assertEqual(rr.status_code,202)
                try:
                    self.assertTrue(started.wait(2))
                    self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json=req).status_code,202)
                    self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json={**req,"perfil":"agresivo"}).status_code,429)
                    self.assertEqual(self.cli.post("/api/quant/alpha",headers=free,json=req).status_code,402)
                    self.assertEqual(self.cli.post("/api/quant/alpha",json=req).status_code,401)
                finally: finish.set()
                rr=self._wait(h,req)
                self.assertEqual(rr.status_code,200)
                self.assertNotIn("historial",rr.json())
                self.assertEqual(rr.headers["cache-control"],"no-store")
                self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json=req).json(),rr.json())
                run.assert_called_once()
            self.assertEqual(A.db.leer_quant_config(em),before)

    def test_failure_cooldown_and_flag(self):
        A=self.A
        with patch.dict(os.environ,{"SUSCRIPCIONES_ACTIVAS":"1","ALFA_LAB_HABILITADO":"1"}):
            h,_=self._headers("quantpro");req={"perfil":"moderado","universo":"sin_cripto"}
            with patch.object(A.quant_alpha,"analizar",side_effect=RuntimeError("Secreto_de_prueba_NO_EXPOSICION")) as run,patch.object(A,"cacheado",side_effect=lambda k,fn,**kw:fn()):
                self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json=req).status_code,202)
                rr=self._wait(h,req)
                self.assertEqual(rr.status_code,503)
                self.assertNotIn("Secreto_de_prueba",rr.text)
                self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json=req).status_code,503)
                run.assert_called_once()
            with patch.dict(os.environ,{"ALFA_LAB_HABILITADO":"0"}):
                self.assertFalse(self.cli.get("/api/config").json()["alfa_experimental"])
                self.assertEqual(self.cli.post("/api/quant/alpha",headers=h,json=req).status_code,503)

    def test_page(self):
        r=self.cli.get("/static/quant-alpha.html")
        self.assertEqual(r.status_code,200)
        self.assertIn("sin apalancamiento",r.text)
        self.assertNotIn("BTC_2X_SIM",r.text)
