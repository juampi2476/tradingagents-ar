"use strict";
const $ = (s) => document.querySelector(s), esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const guardar = (k, v) => { try { v === undefined ? 0 : localStorage.setItem(k, v); return localStorage.getItem(k); } catch { return null; } };
const pct = (x) => { const r = Math.round(x * 10) / 10 || 0; return (r > 0 ? "+" : "") + r.toFixed(1).replace(".", ",") + "%"; }, dia = (s) => s ? s.slice(8, 10) + "/" + s.slice(5, 7) : "";
// De dónde viene: el primer link con el que entró. Solo se cuenta, no se guarda quién es.
(() => { const q = new URLSearchParams(location.search), de = q.get("de") || document.body.dataset.de; if (!guardar("ta_de")) guardar("ta_de", de);
  if (q.has("de")) { q.delete("de"); history.replaceState(null, "", location.pathname + (q.toString() ? "?" + q : "") + location.hash); }
  fetch("/api/visita", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ de }) }).catch(() => {}); })();
async function compartir(texto) { const url = location.origin + location.pathname; try { if (navigator.share) await navigator.share({ text: texto, url }); else { await navigator.clipboard.writeText(texto + " " + url); return true; } } catch { } }
document.addEventListener("click", async (e) => { const b = e.target.closest("[data-compartir]"); if (b && await compartir(b.dataset.compartir)) { const t = b.textContent; b.textContent = "Copiado"; setTimeout(() => b.textContent = t, 1800); } });

const num = (x, d = 2) => Number(x).toLocaleString("es-AR", { minimumFractionDigits: d, maximumFractionDigits: d }), diaL = (s) => s ? s.slice(8, 10) + "/" + s.slice(5, 7) + "/" + s.slice(0, 4) : "";
const CLASE = { COMPRAR: "si", MANTENER: "medio", VENDER: "no" }, cartel = (d) => `<b class="cartel ${CLASE[d] || "medio"}">${esc(d)}</b>`;

// Un gráfico de líneas simple: se puede recorrer con el mouse, el dedo o las flechas. series: [{nombre, color, v: [...]}], todas con las mismas fechas.
function lineas(el, fechas, series, op = {}) {
  if (!el || fechas.length < 2) { if (el) el.innerHTML = '<p class="nota">Todavía no hay datos para dibujar.</p>'; return; }
  const W = Math.max(300, el.clientWidth || 700), H = op.alto || 230, L = 8, R = 62, T = 12, B = 24, fmt = op.fmt || ((v) => num(v));
  const todos = series.flatMap((s) => s.v).filter((v) => v != null); let lo = Math.min(...todos, ...(op.cero != null ? [op.cero] : [])), hi = Math.max(...todos, ...(op.cero != null ? [op.cero] : []));
  const m = (hi - lo || Math.abs(hi) || 1) * .06; lo -= m; hi += m;
  const X = (i) => L + i / (fechas.length - 1) * (W - L - R), Y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
  const marcas = [0, 1, 2, 3].map((k) => lo + m + (hi - lo - 2 * m) * k / 3), ejeX = [0, Math.floor((fechas.length - 1) / 2), fechas.length - 1];
  const camino = (s) => s.v.map((v, i) => v == null ? "" : `${i && s.v[i - 1] != null ? "L" : "M"}${X(i).toFixed(1)} ${Y(v).toFixed(1)}`).join("");
  el.innerHTML = `${series.length > 1 ? `<div class="leyenda">${series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.nombre)}</span>`).join("")}</div>` : ""}
<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" tabindex="0" role="img" aria-label="${esc(op.desc || "")}">${marcas.map((v) => `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" class="gr"/><text x="${W - R + 8}" y="${Y(v) + 4}">${esc(fmt(v, true))}</text>`).join("")}
${op.cero != null ? `<line x1="${L}" x2="${W - R}" y1="${Y(op.cero)}" y2="${Y(op.cero)}" class="cero"/>` : ""}${ejeX.map((i, k) => `<text x="${X(i)}" y="${H - 6}" text-anchor="${["start", "middle", "end"][k]}">${diaL(fechas[i])}</text>`).join("")}
${series.map((s) => `<path d="${camino(s)}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round"/>`).join("")}<line class="cruz" y1="${T}" y2="${H - B}" style="display:none"/></svg><div class="globo" style="display:none"></div>`;
  const svg = el.querySelector("svg"), cruz = el.querySelector(".cruz"), g = el.querySelector(".globo"); let i = fechas.length - 1;
  const ver = () => { cruz.setAttribute("x1", X(i)); cruz.setAttribute("x2", X(i)); cruz.style.display = g.style.display = ""; const e = svg.clientWidth / W;
    g.innerHTML = `<small>${diaL(fechas[i])}</small>${series.map((s) => s.v[i] == null ? "" : `<div>${series.length > 1 ? `<i style="background:${s.color}"></i>${esc(s.nombre)} ` : ""}<b>${esc(fmt(s.v[i]))}</b></div>`).join("")}`;
    g.style.left = Math.max(0, Math.min(X(i) * e + 10, svg.clientWidth - g.offsetWidth)) + "px"; }, fuera = () => cruz.style.display = g.style.display = "none";
  svg.onpointermove = svg.onpointerdown = (e) => { const r = svg.getBoundingClientRect(); i = Math.max(0, Math.min(fechas.length - 1, Math.round(((e.clientX - r.left) * W / r.width - L) / (W - L - R) * (fechas.length - 1)))); ver(); };
  svg.onpointerleave = svg.onblur = fuera; svg.onkeydown = (e) => { const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (d) { e.preventDefault(); i = Math.max(0, Math.min(fechas.length - 1, i + d)); ver(); } };
}

// La imagen para compartir. Solo recibe textos que armó la página: nunca lo que escribió la persona.
async function imagen(archivo, dibujar) {
  try { await document.fonts?.ready; } catch { }
  const W = 1080, H = 1350, cv = document.createElement("canvas"); cv.width = W; cv.height = H; const g = cv.getContext("2d"), F = "Inter, system-ui, -apple-system, sans-serif";
  const f = g.createLinearGradient(0, 0, W, H); f.addColorStop(0, "#070b17"); f.addColorStop(1, "#111933"); g.fillStyle = f; g.fillRect(0, 0, W, H); g.textBaseline = "alphabetic";
  const t = (s, x, y, px, peso = 400, color = "#e6e9f5", alin = "left") => { g.font = `${peso} ${px}px ${F}`; g.fillStyle = color; g.textAlign = alin; g.fillText(s, x, y); };
  // parte en renglones; si no entra en `max`, achica la letra antes que cortar el texto
  const parrafo = (s, x, y, ancho, px, peso, color, max = 4, piso = 24) => { let R; for (;; px -= 2) { g.font = `${peso} ${px}px ${F}`; R = [""]; for (const p of String(s).split(/\s+/)) { const q = (R[R.length - 1] + " " + p).trim(); if (g.measureText(q).width > ancho && R[R.length - 1]) R.push(p); else R[R.length - 1] = q; } if (R.length <= max || px <= piso) break; }
    if (R.length > max) { R = R.slice(0, max); R[max - 1] = R[max - 1].replace(/\s*\S*$/, "…"); } R.forEach((r, i) => t(r, x, y + i * px * 1.28, px, peso, color)); return y + R.length * px * 1.28; };
  g.fillStyle = "#6366f1"; g.beginPath(); g.roundRect(70, 66, 72, 72, 18); g.fill(); t("TA", 106, 114, 32, 800, "#fff", "center"); t("TradingAgents AR", 162, 114, 38, 800);
  dibujar({ g, t, parrafo, W, H, x: 70, ancho: W - 140, color: { si: "#4ade80", no: "#fb7185", medio: "#fbbf24", duda: "#93c5fd", mut: "#aab1cf" } });
  const blob = await new Promise((r) => cv.toBlob(r, "image/png")), arch = new File([blob], archivo + ".png", { type: "image/png" });
  if (matchMedia("(pointer:coarse)").matches && navigator.canShare?.({ files: [arch] })) { try { await navigator.share({ files: [arch] }); return; } catch (e) { if (e.name === "AbortError") return; } }
  const a = document.createElement("a"); a.href = URL.createObjectURL(blob); a.download = arch.name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}
