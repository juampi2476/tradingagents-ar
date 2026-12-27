"""Flujo de agentes del paper TradingAgents, adaptado a Argentina.

  1. Equipo de analistas (técnico, fundamentos, noticias, macro AR)
  2. Debate alcista vs bajista  -> facilitador escribe el plan de inversión
  3. Trader                     -> propuesta concreta
  4. Debate de riesgo (agresivo / neutral / conservador)
  5. Gestor del fondo           -> decisión final en JSON

En acciones, CEDEARs, fondos, cripto y bonos la decisión NO la toma la IA: sale de un puntaje fijo (puntaje.py, puntaje_bono.py y
evaluacion.py) y los agentes la explican. Los pasos 3 y 5 del paper quedan solo para futuros.

Diferencia con el paper: en vez de que cada analista llame herramientas en modo
ReAct, los datos se bajan antes y se les pasan ya armados. Es más barato (menos
llamadas), más reproducible y evita que el modelo pida datos futuros.
"""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from ..config import CONFIG
from ..instrumentos import LOCALES_ADR, LOCALES_SIN_ADR, Instrumento, nombre_fondo, resolver, resolver_analisis
from ..llm import LLM, extraer_json
from ..datos import ambito, contexto, fundamentales, macro, mercado, noticias, rofex
from ..datos.tiempo import hoy_ar
from . import decision as D
from . import evaluacion as EV
from .niveles import Niveles, avisos
from . import prompts as P_BASE
from . import puntaje as S
from . import puntaje_bono as B

VERSION_ANALISIS = "2026-12-26-contexto-v13"      # cambiarla descarta los análisis del día ya guardados


class TradingAgentsAR:
    def __init__(self, proveedor: str | None = None, verbose: bool = True):
        self.llm = LLM(proveedor)
        self.verbose = verbose

    # ------------------------------------------------------------------ datos
    def _datos(self, inst: Instrumento, fecha: str) -> dict:
        """Baja todo a la vez (precios, balances, noticias y macro no dependen entre sí)."""
        from concurrent.futures import ThreadPoolExecutor
        n = CONFIG["max_noticias"]

        ficha = None
        if inst.es_bono:
            from .. import renta_fija
            ficha = renta_fija.ficha(inst.ticker)
            if not ficha:
                raise ValueError(f"No encontré datos de {inst.ticker}: revisá el ticker del bono o la letra.")

        original: dict = {}
        inter = ambito.internacional(inst)        # NVIDIA en Nasdaq o como CEDEAR: los mismos datos, sin nada de la plaza local

        def tecnico_y_precios():
            if inst.es_bono:
                df = renta_fija.historia(inst.ticker)
                if len(df) > 30:
                    tec = mercado.reporte_tecnico(df, f"{inst.ticker}D en BYMA (dólares MEP, cada 100 VN, ajustado por los pagos)")
                else:
                    tec = ("No hay una serie histórica gratuita de precios de este bono: el análisis técnico se hace "
                           "sobre la curva de tasas.\n")
                return df, tec + "\n" + renta_fija.reporte(ficha)
            if inst.es_futuro:
                df = rofex.historico(inst.ticker, fecha, 400)
                tec = mercado.reporte_tecnico(df, f"Futuro {inst.ticker}") if not df.empty else "Sin serie del futuro."
                return df, tec + "\n" + rofex.reporte_futuro(inst, fecha)
            df = mercado.precios(inst.yahoo_local, fecha, 400)

            def con_lo_que_copia(tec):
                detras = contexto.subyacente(inst)
                return tec if not detras else tec + "\n" + mercado.reporte_tecnico(
                    mercado.precios_usd(detras[0], fecha, 400), f"COMPLEMENTO: {detras[1]}, lo que copia el fondo. NO son precios de {contexto.propia(inst)}", 5)
            if inst.es_exterior:
                return df, con_lo_que_copia(mercado.reporte_tecnico(df, f"{_nombre_simbolo(inst.ticker, inst.nombre_busqueda)} ({inst.moneda})"))
            sen, sim, nombre = mercado.senales_de(inst, fecha)
            if not sen.empty:                    # siempre el activo original; de BYMA solo la prima
                original.update(df=sen, simbolo=sim, nombre=nombre)
                if inter:
                    return df, con_lo_que_copia(mercado.reporte_tecnico(sen, f"{_nombre_simbolo(sim, inst.nombre_busqueda)} (USD)"))
                tec = mercado.reporte_tecnico(sen, f"SEÑALES: {nombre}, {sim} (USD)")
                return df, tec + "\n" + mercado.analisis_arbitraje(inst, fecha, solo_prima=True)
            tec = mercado.reporte_tecnico(df, f"{inst.ticker} en BYMA (ARS)")
            if CONFIG["medir_en_ccl"] and not df.empty:
                usd = mercado.serie_en_usd(df, fecha)
                if len(usd) > 30:
                    tec += (f"En USD CCL: último {usd.iloc[-1]:.4f}, retorno 20 ruedas "
                            f"{usd.pct_change(20).iloc[-1] * 100:+.2f}%, 60 ruedas {usd.pct_change(60).iloc[-1] * 100:+.2f}%.\n")
            tec += "\n" + mercado.analisis_arbitraje(inst, fecha)
            return df, tec

        def fundamentos():
            if inst.es_bono:
                return renta_fija.reporte(ficha)
            if inst.es_futuro:
                sub = inst.ticker.split("/")[0]
                ref = resolver(sub) if sub in LOCALES_ADR or sub in LOCALES_SIN_ADR else None
                return fundamentales.reporte_fundamental(ref, fecha) if ref else \
                    "Derivado de tipo de cambio/commodity: ver macro."
            fondo, detras = contexto.propia(inst), contexto.subyacente(inst)
            return "\n".join([fundamentales.reporte_fundamental(inst, fecha),
                              contexto.largo_plazo(fondo, fecha, nombre_fondo(fondo) or (_nombre_simbolo(fondo, inst.nombre_busqueda) if fondo else "")),
                              contexto.largo_plazo(detras[0], fecha, f"{detras[1]}, lo que copia el fondo: NO es la historia de {fondo}") if detras else "",
                              contexto.ficha_fondo(inst, fecha) if inter and _es_fondo(inst) else "",
                              contexto.proximo_balance(fondo, fecha),
                              "" if detras else contexto.contra_sector(fondo, fecha)])

        def macro_del_activo():
            if inter:
                return "\n".join(x for x in (contexto.mundo(fecha), contexto.economia_eeuu(fecha), contexto.mercados_del_activo(inst, fecha),
                                             contexto.argentina_negocio(inst, fecha)) if x)
            return "\n".join([macro.reporte_macro(fecha), contexto.expectativas_rem(fecha), contexto.mundo(fecha)])

        with ThreadPoolExecutor(max_workers=6) as ex:
            f_tec = ex.submit(tecnico_y_precios)
            f_fun = ex.submit(fundamentos)
            f_n1 = (ex.submit(noticias.noticias_activo, renta_fija.NOTICIAS[ficha["tipo"]], fecha, 14, n) if inst.es_bono
                    else ex.submit(noticias.texto_activo, inst, fecha))
            f_n2 = (ex.submit(noticias.noticias_global, fecha, 7, 8, noticias.consulta_global(inst), True) if inter
                    else ex.submit(noticias.noticias_global, fecha, 7, 8))
            f_mac = ex.submit(macro_del_activo)
            f_n3 = None if inter else ex.submit(noticias.noticias_mercado_local, fecha, 7, n)
            df, tec = f_tec.result()
            d = {"df": df, "tecnico": tec, "fundamentos": f_fun.result(),
                 "noticias": f_n1.result() + "\n" + f_n2.result(),
                 "macro": f_mac.result() + "\n" + (f_n3 or f_n2).result(), "contexto": f_mac.result(), "ficha": ficha}
        d["original"], d["entrada_filtrada"] = original, ambito.entrada_limpia(d, inst)
        d["puntaje"] = _puntaje_tecnico(original.get("df", d["df"]))
        return d

    # ------------------------------------------------------------------ flujo
    def decidir(self, ticker: str, fecha: str | None = None, tipo: str | None = None,
                posicion_actual: float | None = None, progreso=None, incluir_paquete: bool = False,
                contexto_usuario: str = "", modo: str = "rapido", plazo: str = S.DEFECTO) -> dict:
        """En acciones, CEDEARs, fondos, cripto y bonos el cartel sale de un puntaje fijo (agentes/puntaje.py) y la IA lo explica; en
        futuros sigue la estimación de la IA con la regla de decision.py.
        progreso: función opcional progreso(etapa, texto) para mostrar avance (página web).
        modo "completo": como el paper (2 rondas de debate, el equipo de riesgo habla por turnos).
        modo "rapido": 1 ronda de debate y los 3 de riesgo opinan a la vez sobre la propuesta.
        En los dos, lo que no depende entre sí corre en paralelo (datos, 4 analistas, gráficos)."""
        from concurrent.futures import ThreadPoolExecutor
        rapido = modo != "completo"
        pool = ThreadPoolExecutor(max_workers=4)
        fecha = fecha or hoy_ar().isoformat()
        inst = _nombre_unico(resolver_analisis(ticker, tipo))
        avisar = progreso or (lambda etapa, texto: None)
        acciones = "LARGO, NEUTRAL o CORTO" if inst.es_futuro else "COMPRAR, MANTENER o VENDER"
        inter, expo = ambito.internacional(inst), ambito.exposicion(inst)
        P = (P_BASE.version("internacional", contexto.clase_de(inst), expo and expo[0]) if inter
             else P_BASE.version("bono" if inst.es_bono else "argentina"))
        limpio = ambito.Filtro(inst)        # segunda barrera: la primera es no darles a los agentes los datos locales
        self._log(f"\n=== {inst.ticker} ({inst.tipo}) al {fecha} ===")
        avisar("datos", "Descargando precios, contexto mundial, noticias y balances" if inter else "Descargando precios, CCL, macro, noticias y balances")
        d = self._datos(inst, fecha)
        leido = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        orig = d["original"]
        if (d["df"] is None or d["df"].empty) and not orig and not inst.es_bono:
            raise ValueError(rofex.sin_precio(inst.ticker, fecha) if inst.es_futuro else f"No encontré precios para {inst.ticker}. Revisá el ticker.")
        sc = d["puntaje"]
        pedido, plazo = plazo, plazo if plazo in S.PLAZOS else S.DEFECTO
        cal = None
        if inst.es_bono:
            avisar("datos", "Calculando el puntaje en cada plazo")
            cal = B.calcular(d["ficha"], d["df"], fecha, *_macro_bono(fecha))
            plazo = B.plazo_valido(cal, pedido)
            P = P_BASE.explicar(P, bono=True)
        elif not inst.es_futuro:
            avisar("datos", "Calculando el puntaje en los seis plazos")
            cal = EV.calcular(inst, d, fecha)
            limpio.diferencia_sector(cal["plazos"][plazo])
            limpio.niveles = Niveles(cal["plazos"][plazo], cal["moneda"])
            P = P_BASE.explicar(P, partes=tuple(x["id"] for x in cal["plazos"][plazo]["partes"]))
        f_paquete = None
        if incluir_paquete:   # los gráficos se arman mientras la IA trabaja
            from ..datos import paquete
            f_paquete = pool.submit(paquete.armar, inst, fecha, d["df"])
        ultimo, atr = _precio_y_atr(d)
        # la posición solo se informa en un backtest; a un usuario se le analiza el activo, no su cartera
        pos = "" if posicion_actual is None else f"Posición actual: {posicion_actual:.0%} del capital. "
        num = (f"Precio de referencia: {ultimo:,.2f} {'USD' if orig else inst.moneda}" + (f"; en un día normal se mueve {atr:,.2f} ({atr / ultimo * 100:.1f}%)"
               if atr and not cal else "") + ". ") if ultimo else ""
        cab = f"Activo: {inst.ticker} ({inst.nombre_busqueda}; {inst.tipo}). Fecha de decisión: {fecha}. {pos}{num}\n\n"
        if orig:
            cab = (f"Se analiza el ACTIVO ORIGINAL: {orig['nombre']} ({orig['simbolo']}), en dólares. En BYMA se compra con el ticker "
                   f"{inst.ticker} ({'CEDEAR' if inst.tipo == 'cedear' else 'acción local; el ADR es el mismo papel en Nueva York'}). Fecha de "
                   f"decisión: {fecha}. {pos}{num}Los precios van SIEMPRE en esos dólares: la página los pasa sola a "
                   "pesos.\n\n")
        if inter:                    # el mismo encabezado para la acción y para su CEDEAR
            mon = "USD" if orig else inst.moneda
            cab = (f"Activo: {_nombre_simbolo(orig['simbolo'] if orig else inst.ticker, inst.nombre_busqueda)}, cotiza en {mon}. "
                   f"Fecha de decisión: {fecha}. {pos}{num}Los precios van en esa moneda.\n\n")
        if contexto_usuario:
            cab += ("## Lo que el inversor anotó sobre este activo\n"
                    f"{contexto_usuario}\nContrastalo con los datos: decí si se sostiene o no. No le des la razón por cortesía.\n\n")

        if cal:
            cab += (B.texto(cal, plazo) if inst.es_bono else S.texto(cal["plazos"][plazo], cal["riesgo"], cal["moneda"]) + avisos(cal["plazos"][plazo])) + (cal["nota"] + "\n" if cal["nota"] else "") + "\n"

        # 1) Analistas
        inf = {}
        nombres_an = {"tecnico": "técnico", "fundamentos": "de fundamentos", "noticias": "de noticias",
                      "macro": "de contexto mundial" if inter else "macro argentino"}
        avisar("analistas", "Los 4 analistas (técnico, fundamentos, noticias y macro) trabajando a la vez")
        # el contexto es la base de los cuatro: sin estos números, los otros tres decían que "faltaban datos"
        ctx = (f"\n\n## {ambito.titulo_contexto(inst)} (lo desarrolla otro analista: usalo para decir si tu lectura va a favor o en "
               "contra, sin repetirlo)\n" + str(d.get("contexto") or "")) if d.get("contexto") else ""
        tareas = {clave: pool.submit(self.llm.chat, sist, cab + datos + (ctx if clave != "macro" else ""), False, f"[mock {clave}] puntaje técnico {sc:+.2f}")
                  for clave, sist, datos in [("tecnico", P.ANALISTA_TECNICO, d["tecnico"]),
                                             ("fundamentos", P.ANALISTA_FUNDAMENTOS, d["fundamentos"]),
                                             ("noticias", P.ANALISTA_NOTICIAS, d["noticias"]),
                                             ("macro", P.ANALISTA_MACRO, d["macro"])]}
        for clave, t in tareas.items():
            inf[clave] = limpio(t.result())          # antes del debate: lo que se cuela acá lo repiten todos los demás
            self._log(f"[analista {clave}] listo")
        informes = "\n\n".join(f"## Informe {k}\n{v}" for k, v in inf.items())

        # 2) Debate de inversión
        historia = ""
        debate = []
        for r in range(1 if rapido else CONFIG["rondas_debate_inversion"]):
            for nombre, sist in [("ALCISTA", P.INVESTIGADOR_ALCISTA), ("BAJISTA", P.INVESTIGADOR_BAJISTA)]:
                avisar("debate", f"Investigador {nombre.lower()} argumentando (ronda {r + 1})")
                msg = self.llm.chat(sist, f"{cab}{informes}\n\n## Debate hasta ahora\n{historia or '(empezás vos)'}",
                                    profundo=True, mock=f"[mock {nombre}]")
                msg = limpio(msg)
                historia += f"\n**{nombre} (ronda {r + 1}):** {msg}\n"
                debate.append({"quien": nombre.lower(), "ronda": r + 1, "texto": msg})
            self._log(f"[debate inversión] ronda {r + 1}")
        avisar("debate", "El moderador resume el debate" if cal else "El facilitador decide quién ganó el debate")
        plan = self.llm.chat(P.FACILITADOR, f"{cab}{informes}\n\n## Debate\n{historia}", profundo=True,
                             mock=f"[mock plan] {'alcista' if sc > 0 else 'bajista'}")
        plan = limpio(plan)

        if cal:
            plan = EV.limpiar(plan)
            inf = {k: EV.limpiar(v, informe=True) for k, v in inf.items()}
            for m in debate:
                m["texto"] = EV.limpiar(m["texto"])
            historia = EV.numeros_ar(historia)

        # 3) Trader (con el puntaje ya calculado, los niveles también son una cuenta: no hace falta otra llamada)
        avisar("trader", "Revisando los niveles de precio" if cal else "El trader arma la operación")
        propuesta = "" if cal else self.llm.chat(P.TRADER.replace("{acciones}", acciones),
                                  f"{cab}{informes}\n\n## Plan de inversión\n{plan}", profundo=True,
                                  mock=f"[mock trader] PROPUESTA FINAL: **{_mock_accion(sc, inst)}**")
        self._log("[trader] propuesta lista")

        # 4) Debate de riesgo
        prop = f"## Propuesta del trader\n{propuesta}\n\n" if propuesta else ""
        hist_r = ""
        debate_r = []
        if rapido:
            avisar("riesgo", "Los analistas de riesgo (agresivo, neutral y conservador) opinando a la vez")
            base_r = f"{cab}{prop}## Informes\n{informes}\n\n## Debate de riesgo hasta ahora\n(opinan los tres a la vez)"
            tr = {perfil: pool.submit(self.llm.chat, sist + " " + P.CONTEXTO_AR, base_r, True, f"[mock riesgo {perfil}]")
                  for perfil, sist in P.RIESGO.items()}
            for perfil, t in tr.items():
                msg = limpio(t.result())
                hist_r += f"\n**{perfil.upper()}:** {msg}\n"
                debate_r.append({"quien": perfil, "ronda": 1, "texto": msg})
        else:
            for r in range(CONFIG["rondas_debate_riesgo"]):
                for perfil, sist in P.RIESGO.items():
                    avisar("riesgo", f"Analista de riesgo {perfil} opinando")
                    msg = self.llm.chat(sist + " " + P.CONTEXTO_AR,
                                        f"{cab}{prop}## Informes\n{informes}\n\n"
                                        f"## Debate de riesgo hasta ahora\n{hist_r or '(empezás vos)'}",
                                        profundo=True, mock=f"[mock riesgo {perfil}]")
                    msg = limpio(msg)
                    hist_r += f"\n**{perfil.upper()}:** {msg}\n"
                    debate_r.append({"quien": perfil, "ronda": r + 1, "texto": msg})
        if cal:
            for m in debate_r:
                m["texto"] = EV.solo_perfil(EV.limpiar(m["texto"]))
            hist_r = "".join(f"\n**{m['quien'].upper()}:** {m['texto']}\n" for m in debate_r)
        self._log("[riesgo] debate listo")

        # 5) Cierre
        if cal:
            avisar("gestor", "Escribiendo el porqué del resultado")
            dec = EV.armar(cal, plazo, self._explicacion(P, cab, informes, plan, hist_r, cal, plazo),
                           filtro=limpio, con_argentina=not inter or bool(expo and expo[0] == "alta"))
            dec["ambito"] = "internacional" if inter else "argentina"
            dec["exposicion_ar"] = {"nivel": expo[0], "porque": expo[1]} if inter and expo else None
            dec["filtrado_entrada"] = d.get("entrada_filtrada", 0)
            dec["filtrado_local"], dec["corregido_sector"] = limpio.quitados, limpio.corregidos
            if inter or orig:
                try:
                    from ..operar import desde_argentina
                    dec["operar"] = desde_argentina(inst, fecha, cal.get("movimientos"))
                except Exception as e:  # noqa: BLE001
                    self._log(f"[operar] {str(e)[:80]}")
            dec["medicion"] = {"simbolo": orig["simbolo"] if orig else inst.yahoo_local, "precio": ultimo, "version": VERSION_ANALISIS}
            dec["atr_pct"] = round(atr / ultimo * 100, 2) if atr and ultimo else None
            if not inst.es_bono:
                try:
                    from ..fuentes import del_analisis
                    ser = orig["df"] if orig else d["df"]
                    from ..aciertos import foto
                    dec["foto"] = foto(ser, dec["medicion"]["simbolo"], "US$" if orig else dec["moneda"], leido)
                    dec["fuentes"] = del_analisis(inst, cal["clase"], ser.index[-1], dec["medicion"]["simbolo"], fecha)
                except Exception as e:  # noqa: BLE001
                    self._log(f"[fuentes] {str(e)[:80]}")
                try:
                    from ..dividendos import importante
                    dec["dividendos"] = importante(inst, dec["precio"], dec["moneda"], dec["clase"], dt.date.fromisoformat(fecha[:10]))
                except Exception as e:  # noqa: BLE001
                    self._log(f"[dividendos] {str(e)[:80]}")
            if orig:
                dec["original"] = {"simbolo": orig["simbolo"], "nombre": orig["nombre"], "moneda": "USD"}
        else:
            dec = self._gestor(P, pool, inst, d, fecha, cab, informes, plan, propuesta, hist_r, posicion_actual, sc, ultimo, atr, avisar)
        self._log(f"[gestor] {dec['decision']} exposición {dec['exposicion']:.0%} — {dec['resumen']}")
        if not dec["contexto"]:
            self._log("[gestor] no devolvió el contexto")
        res = {"ticker": inst.ticker, "tipo": inst.tipo, "fecha": fecha, "decision": dec,
               "informes": inf, "debate_inversion": historia, "plan": plan, "propuesta_trader": propuesta,
               "debate_riesgo": hist_r, "debate": debate, "debate_riesgo_lista": debate_r,
               "llamadas_llm": self.llm.llamadas, "tokens": self.llm.tokens,
               "ia": self.llm.descripcion(), "modelos": self.llm.modelos_usados(), "modo": "rapido" if rapido else "completo"}
        if f_paquete is not None:
            avisar("final", "Armando gráficos e informe")
            res["paquete"] = f_paquete.result()
        pool.shutdown(wait=False)
        return res

    def _explicacion(self, P, cab, informes, plan, hist_r, cal, plazo) -> dict | None:
        """El porqué escrito por la IA. Si no se puede leer, quedan los textos calculados: el cartel no depende de esto."""
        pedido = f"{cab}## Informes\n{informes}\n\n## Debate\n{plan}\n\n## Perfiles de riesgo\n{hist_r}"
        for aviso in ("", "\n\nTu respuesta anterior no se pudo leer. Devolvé solo el bloque json."):
            try:
                j = extraer_json(self.llm.chat(P.RESUMEN, pedido + aviso, profundo=True, mock=lambda _: _mock_explica(cal, plazo)))
            except RuntimeError:        # sin cupo en el último paso: el informe sale igual, con lo calculado
                return None
            if isinstance(j, dict) and (j.get("resumen") or j.get("porque")):
                return j
        return None

    def _gestor(self, P, pool, inst, d, fecha, cab, informes, plan, propuesta, hist_r, posicion_actual, sc, ultimo, atr, avisar) -> dict:
        """Futuros: la IA estima probabilidades y la regla de decision.py decide."""
        avisar("gestor", "El gestor del fondo toma la decisión final")
        pedido = (f"{cab}## Informes\n{informes}\n\n## Plan\n{plan}\n\n## Propuesta del trader\n{propuesta}\n\n"
                  f"## Debate de riesgo\n{hist_r}")
        vara = self._vara(inst, d, fecha)
        pedido += "\n\n" + contexto.texto_vara(vara)
        # se estima varias veces y se promedia: una sola respuesta de la IA cambiaba de una corrida a otra
        n = 1 if posicion_actual is not None or self.llm.cadena == ["mock"] else max(1, int(CONFIG.get("estimaciones_gestor", 3)))
        dec = None
        for intento in range(2):
            aviso = "" if not intento else ("\n\nTu respuesta anterior no se pudo leer. Devolvé solo el bloque json, con 'escenarios' y "
                                            "'escenarios_largo' en números de 0 a 1.")
            fs = [pool.submit(self.llm.chat, P.GESTOR, pedido + aviso, True, lambda _: _mock_json(sc, inst, ultimo)) for _ in range(n)]
            resp, fallo = [], None
            for f in fs:
                try:
                    resp.append(extraer_json(f.result()))
                except RuntimeError as e:        # si una de las tres falla, valen las otras
                    fallo = e
            if not resp:
                raise fallo
            dec = D.combinar(resp, inst, ultimo, atr)
            if dec:
                break
        if not dec:       # mejor avisar que inventar un "mantener"
            raise ValueError("La IA no devolvió una decisión que se pueda leer. Probá de nuevo en unos minutos.")
        v = rofex.vencimiento(inst.ticker) if inst.es_futuro else None
        if v:                   # un contrato que vence en semanas no tiene largo plazo ni un horizonte más allá de esa fecha
            faltan = max(1, (v - pd.Timestamp(fecha).date()).days)
            dec["horizonte_dias"] = min(dec["horizonte_dias"], faltan)
            if faltan < 300:
                dec["largo_plazo"] = {}
                dec.pop("escenarios_largo", None)
                dec.pop("sesgo_largo", None)
        # con esto, dentro de 20 ruedas se puede controlar si acertó
        dec["medicion"] = {"simbolo": inst.yahoo_local, "precio": ultimo, "umbral_pct": vara["umbral"],
                           "ruedas": contexto.RUEDAS_MES, "historia": vara["historia"], "version": VERSION_ANALISIS}
        dec["atr_pct"] = round(atr / ultimo * 100, 2) if atr and ultimo else None
        return dec

    def _vara(self, inst, d: dict, fecha: str) -> dict:
        try:
            df = (d.get("original") or {}).get("df", d.get("df"))
            sim = contexto.serie_de_fondo(inst)[0] or inst.yahoo_local
            larga = None if inst.es_bono or inst.es_futuro or not sim else contexto._cierre(sim, fecha, 365 * 6)
            return contexto.vara(df["Close"] if df is not None and not df.empty else None, larga)
        except Exception:  # noqa: BLE001
            return {"umbral": 3.0, "historia": None}

    def _log(self, s):
        if self.verbose:
            print(s)


# ---------------------------------------------------------------- utilidades

def _nombre_simbolo(sim: str, nombre: str) -> str:
    """"NVIDIA (NVDA)": igual para la acción que para su CEDEAR."""
    from ..instrumentos import nombre_empresa
    n = nombre_empresa(sim)
    n = n if n.upper() != sim.upper() else (nombre or sim)
    return n if n.upper() == sim.upper() else f"{n} ({sim})"


def _nombre_unico(inst: Instrumento) -> Instrumento:
    """El mismo nombre para la acción y para su CEDEAR ("Apple", no "Apple Inc." en uno solo): si no, los agentes leían pedidos distintos."""
    if not ambito.internacional(inst):
        return inst
    from dataclasses import replace
    from ..instrumentos import nombre_empresa
    sim = inst.yahoo_externo or inst.ticker
    n = nombre_empresa(sim)
    return replace(inst, nombre_busqueda=n) if n and n.upper() != sim.upper() else inst


def _es_fondo(inst) -> bool:
    p = fundamentales.perfil(inst)
    return bool(p.get("etf")) and not str(p.get("ticker") or "").endswith("-USD")


def _macro_bono(fecha: str) -> tuple[dict | None, float | None]:
    """Riesgo país (nivel y cambio de un mes) y tasa de EE.UU. a 10 años. Lo que no se pudo bajar no entra en el puntaje."""
    rp = tasa = None
    try:
        s, h = macro.riesgo_pais(), pd.Timestamp(fecha)
        hoy, antes = macro._ultimo(s, h), macro._ultimo(s, h, 30)
        if hoy and antes:
            rp = {"nivel": hoy, "cambio": (hoy / antes - 1) * 100}
    except Exception:  # noqa: BLE001
        pass
    try:
        t = contexto._cierre("^TNX", fecha)
        tasa = float(t.iloc[-1]) if len(t) else None
    except Exception:  # noqa: BLE001
        pass
    return rp, tasa


def _precio_y_atr(d: dict) -> tuple[float | None, float | None]:
    """Último precio y lo que se mueve en un día normal, de los mismos datos que leen los agentes."""
    df = (d.get("original") or {}).get("df", d.get("df"))
    if df is None or df.empty:
        p = D.numero((d.get("ficha") or {}).get("precio"))
        return p, None
    atr = float(mercado.indicadores(df)["atr_14"].iloc[-1]) if len(df) >= 30 else None
    return float(df["Close"].iloc[-1]), atr if atr and atr == atr else None


def _puntaje_tecnico(df: pd.DataFrame) -> float:
    """Puntaje simple -1..+1 (solo lo usa el modo mock, para probar sin LLM)."""
    if df is None or len(df) < 60:
        return 0.0
    d = mercado.indicadores(df).iloc[-1]
    s = 0.0
    s += 0.4 if d.macd_hist > 0 else -0.4
    s += 0.3 if d.Close > d.sma_50 else -0.3
    if d.rsi_14 > 70:
        s -= 0.3
    elif d.rsi_14 < 30:
        s += 0.3
    return float(np.clip(s, -1, 1))


def _mock_accion(sc, inst):
    if inst.es_futuro:
        return "LARGO" if sc > 0.2 else "CORTO" if sc < -0.2 else "NEUTRAL"
    return "COMPRAR" if sc > 0.2 else "VENDER" if sc < -0.2 else "MANTENER"


def _mock_explica(cal, plazo):
    return "```json\n" + json.dumps({"resumen": cal["plazos"][plazo]["resumen"], "porque": {k: "Texto de prueba." for k in (*[x["id"] for x in cal["plazos"][plazo]["partes"]], "riesgo")},
                                     "contexto": {k: {"efecto": "neutral", "texto": "prueba"} for k in ("global", "argentina", "activo")},
                                     "mirar": ["Dato de prueba"]}) + "\n```"


def _mock_json(sc, inst, ultimo=None):
    a, u = _mock_accion(sc, inst), ultimo or 100.0
    s = -1 if a == "CORTO" else 1
    arriba, abajo = {"sube": .6, "lateral": .25, "baja": .15}, {"sube": .15, "lateral": .25, "baja": .6}
    return "```json\n" + json.dumps({
        "contexto": {k: {"efecto": "neutral", "texto": "prueba"} for k in ("global", "argentina", "activo")},
        "corto_plazo": {"razon": "prueba"}, "largo_plazo": {"razon": "prueba"},
        **{k: {"COMPRAR": arriba, "LARGO": arriba, "VENDER": abajo, "CORTO": abajo}.get(a, {"sube": .3, "lateral": .4, "baja": .3})
           for k in ("escenarios", "escenarios_largo")},
        "entrada": u, "stop": u * (1 - s * .10), "objetivo": u * (1 + s * .30), "exposicion": round(min(abs(sc), 1), 2),
        "horizonte_dias": 20, "confianza": 0.5,
        "resumen": f"Decisión de prueba (mock) con puntaje técnico {sc:+.2f}."}) + "\n```"
