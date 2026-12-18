"""Baja de Render los últimos eventos y registros del servidor y los guarda en diagnostico.txt.
Usa la clave de Render que ya está guardada en tu Mac (~/.tradingagents_ar.env); no la muestra."""
import os
import re

import requests

CARPETA = os.path.dirname(os.path.abspath(__file__))
claves = {}
for linea in open(os.path.expanduser("~/.tradingagents_ar.env"), encoding="utf-8"):
    if "=" in linea:
        k, v = linea.strip().split("=", 1)
        claves[k] = v.strip().strip('"')
tok = claves["RENDER_API_KEY"]
H = {"Authorization": f"Bearer {tok}", "Accept": "application/json"}
txt = open(os.path.join(CARPETA, "MI_PAGINA.txt"), encoding="utf-8").read()
sid = re.search(r"(srv-[a-z0-9]+)", txt).group(1)
out = []

ev = requests.get(f"https://api.render.com/v1/services/{sid}/events?limit=15", headers=H, timeout=30)
out.append(f"== EVENTOS ({ev.status_code})")
try:
    for e in ev.json():
        e = e.get("event", e)
        out.append(f"{e.get('timestamp')}  {e.get('type')}  {str(e.get('details'))[:300]}")
except Exception as err:  # noqa: BLE001
    out.append(ev.text[:2000] + str(err))

dep = requests.get(f"https://api.render.com/v1/services/{sid}/deploys?limit=3", headers=H, timeout=30)
out.append(f"\n== DESPLIEGUES ({dep.status_code})")
try:
    for d in dep.json():
        d = d.get("deploy", d)
        out.append(f"{d.get('createdAt')}  {d.get('status')}  {(d.get('commit') or {}).get('message', '')[:80]}")
except Exception as err:  # noqa: BLE001
    out.append(dep.text[:2000] + str(err))

sv = requests.get(f"https://api.render.com/v1/services/{sid}", headers=H, timeout=30).json()
ow = sv.get("ownerId")
det = sv.get("serviceDetails") or {}
out.append(f"\n== SERVICIO: suspended={sv.get('suspended')} suspenders={sv.get('suspenders')} plan={det.get('plan')} "
           f"region={det.get('region')} updatedAt={sv.get('updatedAt')}")
for desde in ("2026-12-18T16:58:00Z", "2026-12-18T17:04:30Z"):
    r2 = requests.get("https://api.render.com/v1/logs", headers=H, timeout=60,
                      params={"ownerId": ow, "resource": sid, "limit": 100, "direction": "forward", "startTime": desde})
    out.append(f"\n== REGISTROS desde {desde} sin /salud ({r2.status_code})")
    try:
        for l in r2.json().get("logs", []):
            m = l.get("message", "")
            if "/salud" not in m:
                out.append(f"{l.get('timestamp', '')[:19]}  {m[:500]}")
    except Exception as err:  # noqa: BLE001
        out.append(r2.text[:1000] + str(err))
lg = requests.get("https://api.render.com/v1/logs", headers=H, timeout=60,
                  params={"ownerId": ow, "resource": sid, "limit": 200, "direction": "backward"})
out.append(f"\n== REGISTROS ({lg.status_code})")
try:
    for l in reversed(lg.json().get("logs", [])):
        out.append(f"{l.get('timestamp', '')[:19]}  {l.get('message', '')[:400]}")
except Exception as err:  # noqa: BLE001
    out.append(lg.text[:2000] + str(err))

for i, linea in enumerate(out):        # por las dudas, que no quede ninguna clave en el archivo
    for v in claves.values():
        if len(v) > 8:
            linea = linea.replace(v, "***")
    out[i] = linea
open(os.path.join(CARPETA, "diagnostico.txt"), "w", encoding="utf-8").write("\n".join(out))
print("Listo: diagnostico.txt")
