"""Laboratorio independiente: objetivo de exceso de retorno frente a SPY.
No altera el modelo 1/N ni envía señales. Parámetros fijados antes del ensayo.
Carteras long-only, 100 % patrimonio como máximo; cripto spot opcional.
"""
from __future__ import annotations

import math
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from . import quant as q

VERSION = "alpha-spy-riesgo-v5-diversificado-2026-12-21"
VOL_MAX = dict(conservador=.14, moderado=.20, agresivo=.24, muy_agresivo=.32)
ACTIVOS_SPOT = frozenset(q.CEDEARS_Q) | frozenset(q.LOCALES_Q) | frozenset(q.CRIPTO_Q)
# Taxonomía operativa estática de instrumentos directos, NO GICS ni look-through.
# Los ETF amplios son una categoría no sectorial: se mantienen topes individuales.
# QQQ y SMH se incluyen prudentemente en tecnología; SMH también en semis.
SECTORES = {
    "Tecnología y crecimiento digital": frozenset("AAPL MSFT GOOGL AMZN TSLA NVDA META NFLX AMD AVGO INTC QCOM ORCL CRM ADBE CSCO IBM TSM MELI BABA SHOP UBER QQQ SMH".split()),
    "Finanzas": frozenset("PYPL V MA JPM BAC GS C WFC BRKB XLF GGAL BMA BBAR SUPV".split()),
    "Consumo y comercio": frozenset("KO PEP PG WMT COST MCD NKE SBUX DIS HD".split()),
    "Salud": frozenset("JNJ PFE MRK ABBV LLY UNH".split()),
    "Energía y servicios públicos": frozenset("XOM CVX PBR XLE YPFD PAMP TGSU2 CEPU EDN VIST".split()),
    "Industria y materiales": frozenset("VALE CAT BA GE LOMA CRES".split()),
    "Telecomunicaciones": frozenset("T VZ TECO2".split()),
    "Inmuebles": frozenset({"IRSA"}),
    "Metales": frozenset({"GLD","SLV"}),
}
AMPLIOS = frozenset("SPY DIA IWM EEM EWZ".split())
SEMIS = frozenset("NVDA AMD AVGO INTC QCOM TSM SMH".split())
ARGENTINA = frozenset(q.LOCALES_Q)
SECTOR_MAX = dict(conservador=.20,moderado=.25,agresivo=.30,muy_agresivo=.35)
# Subgrupos de alta correlación: límites comunes a todos los componentes,
# definidos antes de observar el ensayo v5. Semis y Argentina son solapados.
SUBGRUPO_MAX = dict(conservador=.10,moderado=.15,agresivo=.20,muy_agresivo=.25)
if frozenset().union(*SECTORES.values(),AMPLIOS,q.CRIPTO) != ACTIVOS_SPOT:
    raise RuntimeError("Clasificación del universo spot incompleta.")
if sum(len(v) for v in SECTORES.values())+len(AMPLIOS)+len(q.CRIPTO)!=len(ACTIVOS_SPOT):
    raise RuntimeError("Clasificación sectorial base duplicada.")
WINDOW = 60
PRIOR_MONTHS = 60
ERP = .05
SLEEVE_CAP = .35
ACTIVE_RISK_PENALTY = 1.0
HOLDING_MONTHS = 3  # señales de varios meses; la comisión marginal se amortiza al pronosticar


def _psd(c):
    c = (c + c.T) / 2
    e, u = np.linalg.eigh(c)
    return (u * np.maximum(e, 0)) @ u.T


def _profile(pid, universo):
    p = dict(q.PERFILES[pid])
    p["vol_obj"] = VOL_MAX[pid]
    p["sector_max"] = SECTOR_MAX[pid]
    p["subgrupo_max"] = SUBGRUPO_MAX[pid]
    if universo == "sin_cripto":
        p["cripto_max"] = 0.
    p["desc"] = (f"Se compara con el SPY sin apalancamiento; volatilidad ex ante máxima "
                 f"{100*p['vol_obj']:.0f} % anual, cripto spot hasta {100*p['cripto_max']:.0f} %.")
    return p


def _group_arrays(cols,p):
    """Matriz de exposición directa. ETF diversificados sin look-through.
    Los dos subgrupos pueden solaparse con sectores principales.
    """
    groups={**SECTORES,"Semiconductores":SEMIS,"Argentina (acciones locales)":ARGENTINA}
    names=list(groups)
    G=np.array([[float(t in members) for t in cols] for members in groups.values()])
    caps=np.array([p["subgrupo_max"] if name in ("Semiconductores","Argentina (acciones locales)") else p["sector_max"] for name in names])
    return names,G,caps


def _estimate_alpha(h: pd.DataFrame, market: pd.Series, cash: pd.Series, regime: pd.Series, now: bool):
    """Estimación regularizada del alfa mensual de cada manga: regresión ponderada
    por régimen (2x mismo régimen), con intercepto contraído a cero. Solo hechos
    conocidos al cierre. Sin 24 meses completos, alfa=0.
    """
    out = np.zeros(h.shape[1])
    for k, name in enumerate(h.columns):
        data = pd.concat([h[name]-cash, market-cash, regime], axis=1).dropna()
        if len(data) < 24:
            continue
        x, y = data.iloc[:, 1].to_numpy(), data.iloc[:, 0].to_numpy()
        a = np.where(data.iloc[:, 2].to_numpy() == now, 2., 1.)
        mx, my = np.average(x, weights=a), np.average(y, weights=a)
        var = np.average((x-mx)**2, weights=a)
        if var <= 1e-12:
            continue
        beta = np.average((x-mx)*(y-my), weights=a)/var
        n_eff = a.sum()**2 / (a@a)
        out[k] = (my-beta*mx)*n_eff/(n_eff+PRIOR_MONTHS)
    return out


def _context(diario, S, W, est):
    # La lista cerrada de activos spot impide inyectar activos sintéticos
    # o apalancados aunque el proveedor devolviera una columna inesperada.
    if not set(diario.columns) <= ACTIVOS_SPOT:
        raise ValueError("Universo contiene activos no autorizados para este laboratorio.")
    d = diario.copy()
    cols = list(d.columns)
    marr = d.resample("ME").last()
    R = marr.pct_change(fill_method=None).replace([np.inf,-np.inf], np.nan)
    names = [n for n in q.SATELITES if n in W] + [q.NUCLEO, "spy_directo"]
    hist = pd.DataFrame({n: est[n]["bruto"] for n in names if n in est})
    hist["spy_directo"] = R[q.BENCH].reindex(hist.index)
    # En las filas de retornos de t+1 el régimen se determina en t.
    state = S["r12"][q.BENCH] > S["rf_anual"]
    regimes = state.shift(1).reindex(hist.index)
    rf_real = est[q.NUCLEO]["rf"].reindex(hist.index)
    return dict(d=d, cols=cols, R=R, W=W, S=S, names=names,hist=hist, regime=regimes,
                state=state, rf_real=rf_real, daily=q._habiles(d).pct_change(fill_method=None).replace([np.inf,-np.inf],np.nan))


def _risk_arrays(ctx, f):
    cols = ctx["cols"]
    raw = q._cov_ventana(ctx["daily"], f, list(range(len(cols))))
    C = _psd(np.nan_to_num(raw, nan=0., posinf=0., neginf=0.))
    b = np.zeros(len(cols)); b[cols.index(q.BENCH)] = 1.
    return C, b


def _sleeves(ctx, f, p):
    cols, W = ctx["cols"], ctx["W"]
    orig = ctx["S"]["precio"].columns
    price = ctx["d"].loc[:f].tail(9).ffill().iloc[-1].reindex(cols)
    valid = np.isfinite(price.to_numpy()) & (price.to_numpy()>0)
    A = []
    for n in ctx["names"]:
        w = np.zeros(len(cols))
        if n in W:
            w[:len(orig)] = W[n][f].reindex(orig).fillna(0).to_numpy()
        elif n == "spy_directo":
            w[cols.index(q.BENCH)] = 1
        w[~valid] = 0.
        A.append(w)
    return np.stack(A, axis=1)


def _asset_forecast(ctx, f, C, b):
    """Una sola estimación por activo para todas las mangas y la cartera previa.
    Regresión ponderada por régimen con contracción; no utiliza retornos futuros.
    El alfa de SPY es cero por construcción.
    """
    H = ctx["R"].loc[:f].tail(WINDOW)
    cash = ctx["rf_real"].reindex(H.index).to_numpy(float)
    market = H[q.BENCH].to_numpy(float) - cash
    Y = H.to_numpy(float) - cash[:,None]
    regime = ctx["regime"].reindex(H.index)
    valid = np.isfinite(Y) & np.isfinite(market[:,None]) & regime.notna().to_numpy()[:,None]
    a = np.where(regime.to_numpy()==bool(ctx["state"].loc[f]),2.,1.)[:,None]*valid
    y = np.where(valid,Y,0.); x = np.where(valid,market[:,None],0.)
    den = np.maximum(a.sum(axis=0),1.)
    mx = (a*x).sum(0)/den; my = (a*y).sum(0)/den
    vx = (a*(x-mx)**2).sum(0)/den
    co = (a*(x-mx)*(y-my)).sum(0)/den
    beta = np.divide(co,vx,out=np.zeros_like(co),where=vx>1e-12)
    ne = a.sum(0)**2/np.maximum((a*a).sum(0),1.)
    alphas = np.where((valid.sum(0)>=24)&(vx>1e-12),(my-beta*mx)*ne/(ne+PRIOR_MONTHS),0.)
    alphas[ctx["cols"].index(q.BENCH)] = 0.
    current_beta = C@b/max(float(b@C@b),1e-9)
    return current_beta*((1+ERP)**(1/12)-1) + alphas


def _aim(ctx, f, p, prev, costo):
    cols = ctx["cols"]
    A = _sleeves(ctx, f, p)
    # El incumbente es una manga adicional; se puede conservar hasta el 100 %.
    # No se fuerza liquidar cada mes activos ausentes de las nuevas señales.
    incumbent = np.clip(np.asarray(prev,float),0,None)
    price = ctx["d"].loc[:f].tail(9).ffill().iloc[-1].reindex(cols).to_numpy(float)
    incumbent = np.where(np.isfinite(price)&(price>0),incumbent,0.)
    A = np.column_stack([A,incumbent])
    names = ctx["names"]+["incumbente"]
    C, b = _risk_arrays(ctx, f)
    mu = _asset_forecast(ctx, f, C, b)
    bench_i = cols.index(q.BENCH)
    top = np.full(len(cols),p["max_activo"]); top[bench_i] = p["max_indice"]
    cry = np.array([float(c in q.CRIPTO) for c in cols])
    _,G,gmax = _group_arrays(cols,p)
    GA = G@A
    cov = A.T@C@A/12
    cross = A.T@C@b/12
    sleeve_mu = A.T@mu
    # Aproximación convexa al costo marginal, amortizado en el horizonte
    # de persistencia ya fijado en v3. Se compara luego el costo REAL.
    def loss(x):
        dw = A@x-prev
        return float(-sleeve_mu@x+costo/HOLDING_MONTHS*(np.sqrt(dw*dw+1e-10)-1e-5).sum()
                     + ACTIVE_RISK_PENALTY/2*(x@cov@x-2*cross@x))
    def jac(x):
        dw = A@x-prev
        return -sleeve_mu+costo/HOLDING_MONTHS*A.T@(dw/np.sqrt(dw*dw+1e-10))+ACTIVE_RISK_PENALTY*(cov@x-cross)
    M = A.T@C@A
    con = [{"type":"ineq","fun":lambda x: 1-x.sum(), "jac":lambda x:-np.ones(len(x))},
           {"type":"ineq","fun":lambda x: top-A@x, "jac":lambda x:-A},
           {"type":"ineq","fun":lambda x:p["cripto_max"]-cry@A@x, "jac":lambda x:-cry@A},
           {"type":"ineq","fun":lambda x:gmax-GA@x, "jac":lambda x:-GA},
           {"type":"ineq","fun":lambda x:p["vol_obj"]**2-x@M@x, "jac":lambda x:-2*M@x}]
    bounds = [(0.,(1. if n=="incumbente" else p["max_indice"] if n=="spy_directo" else SLEEVE_CAP))
              if np.any(A[:,i]>0) else (0.,0.) for i,n in enumerate(names)]
    res = minimize(loss, np.zeros(len(names)), jac=jac, bounds=bounds,constraints=con,method="SLSQP",
                   options={"maxiter":150,"ftol":1e-10})
    x = res.x
    ok = bool(res.success and np.isfinite(x).all() and all(np.min(c["fun"](x))>=-1e-7 for c in con))
    if not ok:
        return incumbent, False, mu, C, b
    target = A@x
    ordinary = np.array([t not in q.CRIPTO and t != q.BENCH for t in cols])
    small = np.where(ordinary,target,0.)
    small = q._concentrar(small,None,minimo=q.PESO_MINIMO,base=1.,tickers=cols)
    target[ordinary] = small[ordinary]
    return np.minimum(target,top), True, mu, C, b


def objective(ctx, f, p, prev, costo=q.COSTO):
    target,ok,_,_,_ = _aim(ctx,f,p,prev,costo)
    return target,ok


def _score_execution(execution, mu, C, b, rf):
    """Utilidad mensual neta estimada a tres meses, con costos reales.
    El costo de entrada se cobra entero en el ledger. Para elegir, se divide
    por tres, y se resta además la pérdida de rendimiento sobre ese capital.
    El efectivo devenga rf; mu son primas sobre efectivo.
    """
    w,_,c,_ = execution
    net = 1-c
    active = w/net-b
    return float(net*rf + mu@w - c/HOLDING_MONTHS
                 - ACTIVE_RISK_PENALTY/24*(active@C@active))


def choose_trade(ctx,f,p,prev,banda,costo=q.COSTO):
    """Comparar operaciones factibles después del mínimo, banda y topes.
    Si conservar (con reparaciones obligatorias) tiene mejor utilidad
    proyectada neta, no se ejecuta el rebalanceo táctico.
    """
    target,ok,mu,C,b = _aim(ctx,f,p,prev,costo)
    hold = execute(ctx,f,p,prev,prev,banda,costo)
    if not ok:
        return hold,False,True
    trade = execute(ctx,f,p,prev,target,banda,costo)
    rf = float(ctx["S"]["rf_m"].loc[f])
    st,sh = _score_execution(trade,mu,C,b,rf),_score_execution(hold,mu,C,b,rf)
    if not np.isfinite(st) or st <= sh + 1e-10:
        return hold,True,True
    return trade,True,False


def execute(ctx, f, p, prev, target, banda, costo=q.COSTO):
    """Motor auditado long-only: topes, riesgo y presupuesto neto de costos."""
    cols = ctx["cols"]
    i = cols.index(q.BENCH)
    cry = np.array([c in q.CRIPTO for c in cols])
    C,_ = _risk_arrays(ctx,f)
    def vol_fn(w):
        val = float(w@C@w)
        if not np.isfinite(val):
            raise ValueError("Varianza no finita.")
        return math.sqrt(max(0.,val))
    _,G,caps = _group_arrays(cols,p)
    def reconcile(obj, band):
        return q.ejecutar(prev,obj,banda=band,costo=costo,maximo=p["max_activo"],
                   max_indice=p["max_indice"],i_b=i,es_cripto=cry,cripto_max=p["cripto_max"],
                   minimo=q.PESO_MINIMO,vol_fn=vol_fn,vol_max=p["vol_obj"])
    w,turn,c = reconcile(target,banda)
    # La banda y el mínimo pueden restaurar un peso que viole el límite del
    # grupo. Reparar los grupos SOBRE patrimonio neto tras la ejecución,
    # reduciendo (no redistribuyendo) solo los miembros del grupo violado.
    # Se contabilizan las comisiones sobre la cartera original, una sola vez.
    for _ in range(500):
        net=1-c
        if net<=0 or not np.isfinite(net) or not np.isfinite(w).all():
            raise ValueError("Presupuesto inválido.")
        amounts=G@w
        excess=amounts-caps*net
        if np.max(excess)<=1e-10: break
        repaired=w.copy()
        for j in np.flatnonzero(excess>1e-10):
            mask=G[j].astype(bool)
            amount=float(repaired[mask].sum())
            if amount>caps[j]*net:
                repaired[mask]*=caps[j]*net/amount*(1-1e-9)
        w,turn,c=reconcile(repaired,0.)
    net = 1-c
    if net <= 0 or not np.isfinite(net) or not np.isfinite(w).all():
        raise ValueError("Presupuesto inválido.")
    norm=w/net
    top=np.full(len(cols),p["max_activo"]); top[i]=p["max_indice"]
    v=float(vol_fn(norm))
    if (np.any(norm<0) or norm.sum()>1+1e-8 or norm[cry].sum()>p["cripto_max"]+1e-8 or
        np.any(norm>top+1e-8) or np.any((norm>0)&(norm<q.PESO_MINIMO-1e-8)) or
        np.any(G@norm>caps+1e-8) or v>p["vol_obj"]+1e-8):
        raise ValueError("Restricción de presupuesto, riesgo o concentración incumplida.")
    return w,turn,c,v


def backtest(ctx, pid, banda=.03, universo="con_cripto", costo=q.COSTO):
    p = _profile(pid,universo)
    S, cols = ctx["S"],ctx["cols"]
    names_g,G,g_caps=_group_arrays(cols,p)
    dates = S["precio"].index
    fin = q.ultimo_mes_cerrado(S)
    prev = np.zeros(len(cols)); rows=[]; weights=[]
    for i in range(q.DESDE_MESES,fin+1):
        f=dates[i]
        (w,turn,c,v),ok,hold=choose_trade(ctx,f,p,prev,banda,costo)
        net=1-c
        norm=w/net
        weights.append(dict(fecha=f.strftime("%Y-%m-%d"), pesos={t:float(z) for t,z in zip(cols,norm) if z>0},
                 liquidez=float(1-norm.sum()), vol_ex_ante=v, costo=c, rotacion=turn, solver_ok=ok, conservar_por_costos=hold,
                 grupos={n:float(g) for n,g in zip(names_g,G@norm)}))
        if i==fin: break
        nxt=dates[i+1]
        actual=ctx["R"].loc[nxt,cols].to_numpy()
        missing=float(w[~np.isfinite(actual)].sum())
        rf=float(S["rf_m"].loc[f])
        r,bruto,prev=q.paso_mes(w,c,actual,rf)
        rows.append((nxt,r,bruto,turn,c,rf,float(w.sum()),missing,v,
                     float(q.volatilidad_ex_ante(ctx["daily"],f,[cols.index(q.BENCH)])(np.ones(1)))))
    bt=pd.DataFrame(rows,columns=["fecha","r","bruto","turn","costo","rf","exp","peso_sin_dato","vol_ex_ante","vol_indice"]).set_index("fecha")
    return bt,weights,p


def _interval(ex, seed=41):
    # Bootstrap estacionario emparejado, intervalo de exceso aritmético anual.
    x=np.asarray(ex,float); n=len(x)
    rng=np.random.default_rng(seed); reps=2000
    ii=rng.integers(n,size=reps); total=x[ii].copy()
    for _ in range(1,n):
        ii=np.where(rng.random(reps)<1/6,rng.integers(n,size=reps),(ii+1)%n)
        total+=x[ii]
    return [float(z) for z in np.quantile(total/n*1200,[.025,.975])]


def _stats(c, bench):
    b=bench.reindex(c.index)
    return {**q.metricas(c["r"],b,float(c.turn.mean()*12),rf=c.rf),
            "exceso_arit_anual":float((c.r-b).mean()*1200),
            "ic95_exceso":_interval(c.r-b),
            "costos_anual":float(c.costo.mean()*1200),
            "meses_supera_spy":float((c.r>b).mean()*100)}


def analizar(hasta, pid, universo="con_cripto", banda=.03, nuc=None):
    if pid not in VOL_MAX: raise ValueError("Perfil desconocido.")
    if universo not in ("con_cripto","sin_cripto"): raise ValueError("Universo desconocido.")
    # Si el perfil no admite cripto, no solo se prohíbe invertir: tampoco
    # se permite que esos activos influyan en las señales y en las mangas.
    universo_efectivo = "sin_cripto" if q.PERFILES[pid]["cripto_max"]==0 else universo
    nuc = q.nucleo(hasta,universo_efectivo,None,banda) if nuc is None else nuc
    if nuc is None: return {"error":"No se pudieron cargar los precios."}
    diario,rf,fac,S,W,est=nuc
    if not set(diario.columns) <= ACTIVOS_SPOT:
        raise ValueError("Universo contiene activos no autorizados para este laboratorio.")
    if universo_efectivo=="sin_cripto" and set(diario.columns)&q.CRIPTO:
        diario=diario.drop(columns=list(q.CRIPTO),errors="ignore")
        S=q.señales(diario,rf,fac)
        W=q.objetivos(S,list(q.ESTRATEGIAS),diario.columns,q.DESDE_MESES)
        est=q.estrategias_bt(S,W,diario.columns,banda,q.DESDE_MESES)
    ctx=_context(diario,S,W,est)
    new,pesos,p=backtest(ctx,pid,banda,universo_efectivo)
    if len(new)<48: return {"error":"Historia insuficiente."}
    bench=ctx["R"][q.BENCH].reindex(new.index)
    if bench.isna().any(): return {"error":"Faltan retornos del benchmark."}
    corte=new.index[-36]
    # Referencia original 1/N, selección de ritmo solo con entrenamiento,
    # exactamente como la versión auditada. No se elige modelo alpha después del ensayo.
    ref_opts=[q.cartera_bt(diario,S,W,est,q.PERFILES[pid],banda,q.DESDE_MESES,"iguales",t) for t in (1.,.5)]
    def ref_sh(c):
        v=q.sharpe_anual((c.r-c.rf).loc[c.index<corte]); return v if v is not None else -9.
    ref=max(ref_opts,key=ref_sh)
    risk=q.benchmark_mismo_riesgo(new,bench)
    f=pesos[-1]
    def block(c, b):
        return {"todo":_stats(c,b),"ultimos_36":_stats(c.loc[c.index>=corte],b)}
    metrics={"alpha":block(new,bench),"referencia":block(ref,bench),
             "spy":{"todo":q.metricas(bench,rf=new.rf),"ultimos_36":q.metricas(bench.loc[bench.index>=corte],rf=new.rf)},
             "spy_liquidez":{"todo":q.metricas(risk,rf=new.rf),"ultimos_36":q.metricas(risk.loc[risk.index>=corte],rf=new.rf)}}
    return dict(version=VERSION,perfil={**p,"id":pid},universo=universo,universo_efectivo=universo_efectivo,fecha_senal=f["fecha"],
                fecha_desde=str(new.index[0].date()),fecha_hasta=str(new.index[-1].date()),fecha_corte=str(corte.date()),
                metricas=metrics,actual=f,historial=pesos,
                activos=[{"ticker":t,"peso":100*z} for t,z in sorted(f["pesos"].items(),key=lambda kv:-kv[1])],
                curva={"fechas":[str(i.date()) for i in new.index],"alpha":(1+new.r).cumprod().tolist(),"referencia":(1+ref.r).cumprod().tolist(),"spy":(1+bench).cumprod().tolist(),"spy_liquidez":(1+risk).cumprod().tolist()},
                diagnostico={"meses_conserva":sum(x["conservar_por_costos"] for x in pesos),"fallos_solver":sum(not x["solver_ok"] for x in pesos),"faltantes_meses":int((new.peso_sin_dato>0).sum()),"rotacion_anual":float(new.turn.mean()*1200),
                             "exposicion_bruta_actual":100*sum(f["pesos"].values()),
                             "cripto_efectiva_actual":100*sum(z for t,z in f["pesos"].items() if t in q.CRIPTO),
                             "max_grupos_observados":{n:max(row["grupos"][n] for row in pesos)*100 for n in f["grupos"]}},
                supuestos={"ventana_meses":WINDOW,"horizonte_costo_meses":HOLDING_MONTHS,"modelo_costos":"Se estima una prima por activo, se admite conservar la cartera existente y se compara utilidad neta sobre operaciones factibles.","prima_mercado":ERP,"costo_lado":q.COSTO,"apalancamiento":False,
                           "validacion":"Retrospectiva; los últimos 36 meses ya se conocían. Sin evidencia prospectiva.",
                           "concentracion":"Topes de exposición directa por grupos de riesgo; combinación aproximada, no desagrega posiciones internas de ETF amplios. La volatilidad realizada puede superar el límite ex ante.",
                           "benchmark_riesgo":"SPY + liquidez sin apalancamiento; puede tener menor riesgo realizado.",
                           "cripto":"Únicamente exposición spot 1:1, si el perfil y universo la permiten. Presupuesto total máximo: 100 % del patrimonio neto."},
                sesgos=q.SESGOS)
