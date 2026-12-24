/* La mesa de análisis en miniatura: 13 personajes en 6 salas. No inventa nada: se mueve con los avisos que ya manda el servidor
   (etapa + texto). of.evento("debate", "Investigador alcista argumentando") · of.fin("MANTENER") · of.seguir() */
"use strict";
function crearOficina(cv, op = {}) {
  const cx = cv.getContext("2d"), quieto = matchMedia("(prefers-reduced-motion:reduce)").matches, TAU = Math.PI * 2;
  const SALAS = {
    datos:     { n: "DATOS",     r: [0, 5.2, 5, 10], c: "#17395c", l: "#5cc8ff" },
    analistas: { n: "ANALISTAS", r: [5, 5.2, 10.4, 10], c: "#28307a", l: "#9aa6ff" },
    debate:    { n: "DEBATE",    r: [10.4, 5.2, 15.4, 10], c: "#512050", l: "#ff9bd2" },
    trader:    { n: "TRADER",    r: [10.4, 0, 15.4, 5.2], c: "#114a46", l: "#5cf0cf" },
    riesgo:    { n: "RIESGO",    r: [5, 0, 10.4, 5.2], c: "#54380f", l: "#ffcb66" },
    gestor:    { n: "GESTOR",    r: [0, 0, 5, 5.2], c: "#3a2580", l: "#c8b5ff" } };
  // [id, nombre, sala, x, y, remera, pelo, peinado, qué hace]
  const G = [
    ["robot", "Buscador", "datos", 1.5, 7.2, "#5cc8ff", "", "robot", "Baja los precios, los balances, las noticias y los datos de la Argentina."],
    ["calculo", "Cálculo", "datos", 3.2, 8.6, "#3d86c6", "#2a1a12", "rulos", "Hace las cuentas del puntaje. Es siempre la misma cuenta: acá la IA no opina."],
    ["tecnico", "Técnico", "analistas", 6.0, 6.6, "#6d7dff", "#3b2417", "corto", "Mira el gráfico: tendencia, promedios y qué tan rápido viene el precio."],
    ["fundamentos", "Fundamentos", "analistas", 8.4, 6.6, "#f59e0b", "#141014", "largo", "Lee los balances: cuánto vende, cuánto gana y cuánto debe la empresa."],
    ["noticias", "Noticias", "analistas", 6.0, 8.8, "#ec4899", "#a4552a", "rodete", "Lee las noticias de los últimos días y separa lo que puede mover el precio."],
    ["macro", "Macro", "analistas", 8.4, 8.8, "#22b8a6", "#8d9097", "corto", "Mira el dólar, la inflación, el riesgo país y las tasas de Estados Unidos."],
    ["alcista", "Alcista", "debate", 11.7, 7.4, "#22c55e", "#2a1a12", "largo", "Busca los mejores argumentos a favor."],
    ["bajista", "Bajista", "debate", 13.7, 7.4, "#f43f5e", "#c0703a", "corto", "Busca los mejores argumentos en contra."],
    ["trader", "Trader", "trader", 12.6, 2.4, "#14b8a6", "#1c1c26", "gorra", "Revisa los precios: dónde entrar, dónde salir y si la cuenta cierra."],
    ["agresivo", "Agresivo", "riesgo", 6.0, 2.0, "#fb7185", "#3b2417", "rulos", "Lee el resultado como alguien que se banca que suba y baje fuerte."],
    ["neutral", "Neutral", "riesgo", 7.6, 3.2, "#eab308", "#141014", "rodete", "Busca el punto medio entre ganar más y perder menos."],
    ["conservador", "Conservador", "riesgo", 9.2, 2.0, "#94a3b8", "#c9ccd6", "corto", "Lee el resultado como alguien que no quiere sustos."],
    ["gestor", "Gestor", "gestor", 2.5, 2.4, "#232845", "#dfe2ea", "corto", "Junta todo y te explica el resultado en palabras simples."],
  ].map(([id, n, sala, x, y, col, pelo, est, que], i) => ({ id, n, sala, x, y, col, pelo, est, que, i, act: 0, meta: 0, dijo: "", hecho: 0 }));
  const P = Object.fromEntries(G.map((g) => [g.id, g]));
  let W = 1, H = 1, dpr = 1, t = 0, prev = 0, etapa = "", papeles = [], globos = [], sello = "", selloT = 0, libre = 0, elegido = null, viva = true;
  const cam = { x: 7.7, y: 5, z: 1, tx: 7.7, ty: 5, tz: 1 };
  const TX = 34, TY = 17, TZ = 30;
  const pr = (x, y, z = 0) => { const k = cam.z, a = (cam.x - cam.y) * TX, b = (cam.x + cam.y) * TY; return [((x - y) * TX - a) * k + W / 2, ((x + y) * TY - z * TZ - b) * k + H / 2]; };
  const todo = () => Math.min(W / 910, H / 560);
  const cerca = () => Math.max(todo() * 1.35, Math.min(W / 330, H / 330, 2.1));
  const osc = (hex, f) => { const n = parseInt(hex.slice(1), 16), g = (s) => Math.max(0, Math.min(255, Math.round(((n >> s) & 255) * f))); return `rgb(${g(16)},${g(8)},${g(0)})`; };
  const pol = (ps, c, borde, w) => { cx.beginPath(); ps.forEach((p, i) => cx[i ? "lineTo" : "moveTo"](p[0], p[1])); cx.closePath(); if (c) { cx.fillStyle = c; cx.fill(); } if (borde) { cx.strokeStyle = borde; cx.lineWidth = w; cx.stroke(); } };
  const caja = (x, y, z, w, d, h, c, c2, c3) => { pol([pr(x, y + d, z), pr(x + w, y + d, z), pr(x + w, y + d, z + h), pr(x, y + d, z + h)], c2 || osc(c, .72)); pol([pr(x + w, y, z), pr(x + w, y + d, z), pr(x + w, y + d, z + h), pr(x + w, y, z + h)], c3 || osc(c, .52)); pol([pr(x, y, z + h), pr(x + w, y, z + h), pr(x + w, y + d, z + h), pr(x, y + d, z + h)], c); };
  const suelo = (r, c) => pol([pr(r[0], r[1]), pr(r[2], r[1]), pr(r[2], r[3]), pr(r[0], r[3])], c);
  const enPlano = (x, y, z, ux, uy, fn) => { const o = pr(x, y, z), a = pr(x + ux[0], y + ux[1], z + ux[2]), b = pr(x + uy[0], y + uy[1], z + uy[2]); cx.save(); cx.transform(a[0] - o[0], a[1] - o[1], b[0] - o[0], b[1] - o[1], o[0], o[1]); fn(); cx.restore(); };
  const px = (n) => n * cam.z;
  const red = (x, y, w, h, r) => { cx.beginPath(); cx.roundRect(x, y, w, h, r); };

  function paredes() {
    const h = 3.3;
    pol([pr(0, 0), pr(15.4, 0), pr(15.4, 0, h), pr(0, 0, h)], "#161d3d"); pol([pr(0, 0), pr(0, 10), pr(0, 10, h), pr(0, 0, h)], "#1b2348");
    pol([pr(0, 0, h), pr(15.4, 0, h), pr(15.4, -.25, h), pr(-.25, -.25, h), pr(-.25, 10, h), pr(0, 10, h)], "#39447c");
    // ventana a la izquierda: Buenos Aires de noche
    enPlano(0, 9.2, 2.8, [0, -1, 0], [0, 0, -1], () => { cx.fillStyle = "#0b1030"; cx.fillRect(0, 0, 3.6, 1.75); cx.fillStyle = "#f5e9b8"; cx.beginPath(); cx.arc(.6, .4, .17, 0, TAU); cx.fill();
      cx.fillStyle = "#27316b"; [[0, .9, .5], [.55, .65, .4], [1, 1, .5], [2.2, .75, .45], [2.7, 1.05, .4], [3.1, .6, .5]].forEach(([a, b, c]) => cx.fillRect(a, 1.75 - (1.75 - b), c, 1.75 - b));
      cx.fillStyle = "#8f9ae0"; cx.beginPath(); cx.moveTo(1.72, 1.75); cx.lineTo(1.78, .4); cx.lineTo(1.86, .22); cx.lineTo(1.94, .4); cx.lineTo(2, 1.75); cx.fill();       // el Obelisco
      cx.fillStyle = "#ffd97a"; for (let i = 0; i < 16; i++) if ((i * 7 + (t | 0) % 9) % 5) cx.fillRect([.1, .3, .65, .8, 1.1, 1.3, 2.3, 2.5, 2.8, 2.95, 3.2, 3.4][i % 12], 1.12 + (i % 3) * .2, .07, .09);
      cx.strokeStyle = "#4b5796"; cx.lineWidth = .08; cx.strokeRect(0, 0, 3.6, 1.75); cx.beginPath(); cx.moveTo(1.2, 0); cx.lineTo(1.2, 1.75); cx.moveTo(2.4, 0); cx.lineTo(2.4, 1.75); cx.stroke(); });
    // pantallas de la pared derecha
    enPlano(10.9, 0, 2.85, [1, 0, 0], [0, 0, -1], () => { cx.fillStyle = "#070b1d"; cx.fillRect(0, 0, 4, 1.7); cx.strokeStyle = etapa === "trader" ? "#5cf0cf" : "#3aa18e"; cx.lineWidth = .06; cx.beginPath(); for (let i = 0; i <= 40; i++) { const u = i + t * 2.2, y = .85 + .3 * Math.sin(u * .33) + .16 * Math.sin(u * .9) + .08 * Math.sin(u * 2.1); cx[i ? "lineTo" : "moveTo"](.15 + i * .0925, y); } cx.stroke(); cx.strokeStyle = "#1c2750"; cx.lineWidth = .02; [.45, .85, 1.25].forEach((y) => { cx.beginPath(); cx.moveTo(.1, y); cx.lineTo(3.9, y); cx.stroke(); }); });
    enPlano(6.1, 0, 2.75, [1, 0, 0], [0, 0, -1], () => { cx.fillStyle = "#070b1d"; cx.fillRect(0, 0, 3.1, 1.5); [.55, .8, .35, .95, .62, .42, .75].forEach((v, i) => { const h = 1.15 * Math.min(1, v + .1 * Math.sin(t * 1.4 + i)); cx.fillStyle = etapa === "riesgo" ? "#ffcb66" : "#9a7a3b"; cx.fillRect(.25 + i * .38, 1.35 - h, .24, h); }); });
    enPlano(1, 0, 2.45, [1, 0, 0], [0, 0, -1], () => { cx.font = "800 .56px Inter,system-ui,sans-serif"; cx.fillStyle = "#e9ecff"; cx.fillText("Trading", 0, 0); cx.fillStyle = "#8b9bff"; cx.fillText("Agents", 0, .6); });
  }
  function pisos() {
    for (const [k, s] of Object.entries(SALAS)) { suelo(s.r, s.c); const on = etapa === k;
      if (on) { const a = .16 + .07 * Math.sin(t * 3.2); cx.globalAlpha = a; suelo(s.r, s.l); cx.globalAlpha = 1; }
      enPlano(s.r[0] + .25, s.r[3] - .28, 0, [1, 0, 0], [0, 1, 0], () => { cx.font = "800 .62px Inter,system-ui,sans-serif"; cx.fillStyle = s.l; cx.globalAlpha = on ? .95 : .38; cx.fillText(s.n, 0, 0); cx.globalAlpha = 1; });
      pol([pr(s.r[0], s.r[1]), pr(s.r[2], s.r[1]), pr(s.r[2], s.r[3]), pr(s.r[0], s.r[3])], null, on ? s.l : "rgba(255,255,255,.07)", on ? px(2.2) : 1); }
    pol([pr(0, 10), pr(15.4, 10), pr(15.4, 10, -.35), pr(0, 10, -.35)], "#0d1230"); pol([pr(15.4, 0), pr(15.4, 10), pr(15.4, 10, -.35), pr(15.4, 0, -.35)], "#0a0e27");
  }
  const mesa = (g) => { const { x, y } = g, a = g.act; caja(x + .55, y - .72, 0, .62, 1.44, .74, "#8a6a52"); caja(x + .72, y - .34, .74, .08, .68, .5, "#2b3466", null, "#1c234a");
    if (a > .05) { cx.globalAlpha = a * .5; const p = pr(x + .62, y, 1.05); const q = cx.createRadialGradient(p[0], p[1], 0, p[0], p[1], px(30)); q.addColorStop(0, SALAS[g.sala].l); q.addColorStop(1, "transparent"); cx.fillStyle = q; cx.fillRect(p[0] - px(30), p[1] - px(30), px(60), px(60)); cx.globalAlpha = 1; }
    caja(x + .78, y + .42, .74, .2, .2, .04 + .03 * (g.hecho ? 3 : 1), "#f3f0e4"); };
  function persona(g) {
    const a = g.act, m = quieto ? 0 : 1, b = m * (a * .05 * Math.abs(Math.sin(t * 7 + g.i)) + .02 * Math.sin(t * 2 + g.i * 1.7)), c = pr(g.x, g.y, 0), s = cam.z;
    cx.fillStyle = "rgba(4,7,25,.38)"; cx.beginPath(); cx.ellipse(c[0], c[1], 17 * s, 8.5 * s, 0, 0, TAU); cx.fill();
    if (a > .05) { cx.globalAlpha = a; const e = .62; pol([pr(g.x - e, g.y - e), pr(g.x + e + .75, g.y - e - .3), pr(g.x + e + .75, g.y + e + .3), pr(g.x - e, g.y + e)], null, "#fff", 2 * s); cx.globalAlpha = 1; }
    const [X, Y] = pr(g.x, g.y, .5 + b), cab = Y - 37 * s;
    if (g.est === "robot") { cx.fillStyle = "#7f93b8"; red(X - 11 * s, Y - 22 * s, 22 * s, 32 * s, 6 * s); cx.fill(); cx.fillStyle = "#c9d8f2"; red(X - 13 * s, cab - 9 * s, 26 * s, 21 * s, 7 * s); cx.fill(); cx.fillStyle = "#101738"; red(X - 9 * s, cab - 4 * s, 19 * s, 11 * s, 4 * s); cx.fill(); cx.fillStyle = "#5cf0ff"; const p = (t * .8) % 3 < .12 ? 1 : 3.2; [-3, 5].forEach((d) => { cx.beginPath(); cx.ellipse(X + d * s, cab + 1.6 * s, 2.2 * s, p * .7 * s, 0, 0, TAU); cx.fill(); }); cx.strokeStyle = "#c9d8f2"; cx.lineWidth = 2 * s; cx.beginPath(); cx.moveTo(X, cab - 9 * s); cx.lineTo(X, cab - 16 * s); cx.stroke(); cx.fillStyle = a > .4 ? "#ff6b8b" : "#8fa0c4"; cx.beginPath(); cx.arc(X, cab - 17 * s, 2.8 * s, 0, TAU); cx.fill(); return; }
    if (g.est === "largo") { cx.fillStyle = g.pelo; red(X - 14.5 * s, cab - 10 * s, 28 * s, 30 * s, 10 * s); cx.fill(); }
    cx.fillStyle = osc(g.col, .72); red(X - 14 * s, Y - 22 * s, 28 * s, 34 * s, 11 * s); cx.fill(); cx.fillStyle = g.col; red(X - 14 * s, Y - 23 * s, 25 * s, 34 * s, 11 * s); cx.fill();
    if (g.id === "gestor") { cx.fillStyle = "#fff"; pol([[X - 4 * s, Y - 22 * s], [X + 5 * s, Y - 22 * s], [X + 1 * s, Y - 8 * s]], "#fff"); pol([[X - 1 * s, Y - 21 * s], [X + 2.4 * s, Y - 21 * s], [X + 1 * s, Y - 9 * s]], "#d4213d"); }
    const piel = ["#f0bd98", "#d99a6c", "#e8ab82", "#b9784d"][g.i % 4];
    if (g.est === "rodete") { cx.fillStyle = g.pelo; cx.beginPath(); cx.arc(X - 2 * s, cab - 15 * s, 6 * s, 0, TAU); cx.fill(); }
    cx.fillStyle = piel; cx.beginPath(); cx.arc(X, cab, 12 * s, 0, TAU); cx.fill();
    cx.fillStyle = g.pelo;
    if (g.est === "rulos") [[-9, -5], [-6, -10], [0, -12], [6, -10], [9.5, -5]].forEach(([u, v]) => { cx.beginPath(); cx.arc(X + u * s, cab + v * s, 5 * s, 0, TAU); cx.fill(); });
    else if (g.est === "gorra") { cx.fillStyle = "#3451d1"; cx.beginPath(); cx.arc(X, cab - 2 * s, 12.4 * s, Math.PI, 0); cx.fill(); red(X + 1 * s, cab - 4 * s, 17 * s, 4 * s, 2 * s); cx.fill(); }
    else { cx.beginPath(); cx.arc(X, cab - .5 * s, 12.4 * s, Math.PI * 1.02, -.12); cx.quadraticCurveTo(X + 4 * s, cab - 7 * s, X - 5 * s, cab - 5 * s); cx.closePath(); cx.fill(); }
    const cie = (t * .9 + g.i * .7) % 3.4 < .12; cx.fillStyle = "#1a1530"; [-1, 7].forEach((d) => { cx.beginPath(); cx.ellipse(X + d * s, cab + 1.5 * s, 1.5 * s, (cie ? .3 : 2.1) * s, 0, 0, TAU); cx.fill(); });
    if (g.est === "rodete" || g.id === "conservador") { cx.strokeStyle = "#1a1530"; cx.lineWidth = 1.1 * s; [-1, 7].forEach((d) => { cx.beginPath(); cx.arc(X + d * s, cab + 1.5 * s, 3.6 * s, 0, TAU); cx.stroke(); }); }
    const ab = a > .5 && m ? 1.2 + 1.6 * Math.abs(Math.sin(t * 9 + g.i)) : .5; cx.fillStyle = "#7c2f35"; cx.beginPath(); cx.ellipse(X + 3 * s, cab + 6.8 * s, 2.6 * s, ab * s, 0, 0, TAU); cx.fill();
  }
  function objetos() {
    const L = G.flatMap((g) => g.sala === "debate" ? [[g.x + g.y, () => persona(g)]] : [[g.x + g.y, () => persona(g)], [g.x + g.y + .9, () => mesa(g)]]);
    L.push([12.75 + 8.6, () => { caja(11.7, 8.15, 0, 2.1, .8, .72, "#b48a63"); caja(12.1, 8.4, .72, .22, .3, .04, "#f3f0e4"); caja(13.1, 8.4, .72, .22, .3, .04, "#f3f0e4"); }]);
    [[.6, 6.1], [.6, 6.95], [.6, 7.8]].forEach(([x, y], i) => L.push([x + y, () => { caja(x - .4, y - .35, 0, .7, .7, 2.1, "#2a4a78"); for (let k = 0; k < 5; k++) { const q = pr(x + .3, y - .12 + (k % 2) * .24, .45 + k * .32); cx.fillStyle = (Math.sin(t * (etapa === "datos" ? 9 : 2) + k * 2 + i * 3) > 0) ? "#5cf0ff" : "#1d3f63"; cx.fillRect(q[0] - px(2), q[1], px(3.4), px(3.4)); } }]));
    [[4.4, 9.2], [10.1, .6], [14.9, 5.7], [.55, 4.6], [14.8, 9.4]].forEach(([x, y]) => L.push([x + y, () => { caja(x - .2, y - .2, 0, .4, .4, .4, "#b9694a"); const q = pr(x, y, .5); ["#2f8f5b", "#3fb873", "#57d08c"].forEach((c, i) => { cx.fillStyle = c; cx.beginPath(); cx.ellipse(q[0] + px([-5, 5, 0][i]), q[1] - px([8, 9, 17][i]), px(8), px(11), [-.4, .4, 0][i], 0, TAU); cx.fill(); }); }]));
    L.push([3.3, () => { caja(3.9, .35, 0, .8, .5, 2.2, "#5a3c78"); ["#ff9bd2", "#ffcb66", "#5cf0cf", "#9aa6ff"].forEach((c, i) => caja(4 + i * .15, .82, 1.3, .1, .05, .5, c)); }]);
    L.sort((a, b) => a[0] - b[0]).forEach((o) => o[1]());
  }
  function etiquetas() {
    const z = cam.z / todo(), chico = z < 1.2 && W < 620, f = Math.max(11, Math.min(15, 9.5 * cam.z));
    G.forEach((g) => { if (chico && g.act < .3) return; const [X, Y0] = pr(g.x, g.y, .5), Y = Y0 - px(g.est === "robot" ? 62 : 61); cx.font = `700 ${f}px Inter,system-ui,sans-serif`; const w = cx.measureText(g.n).width + f * 2.1, h = f * 1.75; g.caja = [X - w / 2, Y - h / 2, w, h];
      cx.globalAlpha = .45 + .55 * Math.max(g.act, g.hecho ? .6 : 0, elegido === g ? 1 : 0, etapa ? 0 : .5); cx.fillStyle = g.act > .4 ? "#fff" : "rgba(10,14,38,.88)"; red(...g.caja, h / 2); cx.fill(); cx.fillStyle = g.act > .4 ? "#111733" : "#dfe4ff"; cx.textAlign = "left"; cx.textBaseline = "middle"; cx.fillText(g.n, X - w / 2 + f * 1.45, Y + .5); cx.fillStyle = g.act > .4 ? "#6366f1" : g.hecho ? "#34d399" : "#7a86b8"; cx.beginPath(); cx.arc(X - w / 2 + f * .85, Y, f * .27, 0, TAU); cx.fill(); cx.globalAlpha = 1; });
    cx.textAlign = "left"; cx.textBaseline = "alphabetic";
  }
  const cortar = (txt, ancho) => { const o = []; let l = ""; for (const p of txt.split(" ")) { if (cx.measureText(l + " " + p).width > ancho && l) { o.push(l); l = p; } else l = l ? l + " " + p : p; } o.push(l); return o; };
  function dibGlobos() {
    globos.forEach((b) => { const v = Math.min(1, (t - b.t0) * 5, (b.t1 - t) * 4); if (v <= 0) return; const g = P[b.id], f = W < 620 ? 15 : 17, an = Math.min(W * .62, 280), [X, Y0] = pr(g.x, g.y, .5), Y = Y0 - px(61) - f * 1.4; cx.font = `700 ${f}px Inter,system-ui,sans-serif`;
      const ls = cortar(b.txt, an), w = Math.max(...ls.map((l) => cx.measureText(l).width)) + 28, h = ls.length * f * 1.28 + 20, x = Math.max(8, Math.min(W - w - 8, X - w / 2)), y = Math.max(8, Y - h - 8); cx.save(); cx.globalAlpha = v; cx.translate(0, (1 - v) * 10);
      cx.fillStyle = b.col || "#fff"; pol([[X - 8, y + h - 2], [X + 8, y + h - 2], [X, y + h + 10]], b.col || "#fff"); red(x, y, w, h, 14); cx.fill(); cx.fillStyle = b.col ? "#fff" : "#141a38"; ls.forEach((l, i) => cx.fillText(l, x + 14, y + 10 + f * (1 + i * 1.28))); cx.restore(); });
  }
  function dibPapeles() { papeles.forEach((p) => { const u = Math.min(1, Math.max(0, (t - p.t0) / 1.1)); if (u <= 0 || u >= 1) return; const e = u * u * (3 - 2 * u), a = P[p.de], b = P[p.a], q = pr(a.x + (b.x - a.x) * e, a.y + (b.y - a.y) * e, 1.6 + 2.6 * Math.sin(Math.PI * e)), s = cam.z; cx.save(); cx.translate(q[0], q[1]); cx.rotate(Math.sin(t * 6 + p.t0 * 9) * .3); cx.fillStyle = "#fffdf2"; cx.shadowColor = "rgba(150,170,255,.9)"; cx.shadowBlur = 14 * s; cx.fillRect(-8 * s, -10 * s, 16 * s, 20 * s); cx.shadowBlur = 0; cx.fillStyle = "#aab3d6"; [-5, -1, 3].forEach((y) => cx.fillRect(-5 * s, y * s, 10 * s, 1.6 * s)); cx.restore(); }); papeles = papeles.filter((p) => t < p.t0 + 1.2); }
  function dibSello() { if (!sello) return; const v = Math.min(1, (t - selloT) * 3.5); if (v <= 0) return; const g = P.gestor, f = Math.min(40, W / 12) * (W < 620 && cam.z < .7 ? .62 : 1), [X, Y0] = pr(g.x + .6, g.y, .5), Y = Y0 - px(100), c = { COMPRAR: "#16a34a", VENDER: "#e11d48", MANTENER: "#d97706" }[sello] || "#6366f1"; cx.save(); cx.font = `900 ${f}px Inter,system-ui,sans-serif`; const w = cx.measureText(sello).width + f * 1.3; cx.translate(Math.max(w / 2 + 8, Math.min(W - w / 2 - 8, X)), Math.max(f * 1.1, Y)); const e = 1 + (1 - v) * 1.4; cx.scale(e, e); cx.globalAlpha = v; cx.rotate(-.05); cx.fillStyle = c; red(-w / 2, -f * .85, w, f * 1.7, f * .4); cx.fill(); cx.fillStyle = "#fff"; cx.textAlign = "center"; cx.textBaseline = "middle"; cx.fillText(sello, 0, f * .06); cx.restore(); }

  function dib() { cx.setTransform(dpr, 0, 0, dpr, 0, 0); cx.clearRect(0, 0, W, H); paredes(); pisos(); objetos(); dibPapeles(); etiquetas(); dibGlobos(); dibSello(); }
  function paso(dt) { t += dt; const k = quieto ? 1 : 1 - Math.exp(-dt * 3); if (!libre) { cam.x += (cam.tx - cam.x) * k; cam.y += (cam.ty - cam.y) * k; cam.z += (cam.tz - cam.z) * k; } G.forEach((g) => (g.act += (g.meta - g.act) * Math.min(1, dt * 7))); globos = globos.filter((b) => b.t1 > t); }
  function cuadro(ms) { if (!viva) return; const dt = Math.min(.05, (ms - prev) / 1000 || 0); prev = ms; if (cv.offsetParent && !document.hidden && !op.manual) { paso(dt); dib(); } requestAnimationFrame(cuadro); }
  const ir = (x, y, z) => { cam.tx = x; cam.ty = y; cam.tz = z; };
  const irSala = (k) => { const r = SALAS[k].r; ir((r[0] + r[2]) / 2 - .9, (r[1] + r[3]) / 2 - .9, cerca()); };
  const general = () => ir(6.9, 4.2, todo());
  function medir() { const b = cv.getBoundingClientRect(); dpr = Math.min(2, op.dpr || devicePixelRatio || 1); W = b.width || 1; H = b.height || 1; cv.width = W * dpr; cv.height = H * dpr; if (etapa && SALAS[etapa]) irSala(etapa); else { general(); if (t < .1) { cam.x = cam.tx; cam.y = cam.ty; cam.z = cam.tz; } } dib(); }

  const QUIEN = [[/alcista/i, ["alcista"]], [/bajista/i, ["bajista"]], [/agresivo, neutral/i, ["agresivo", "neutral", "conservador"]], [/agresivo/i, ["agresivo"]], [/conservador/i, ["conservador"]], [/riesgo neutral/i, ["neutral"]], [/puntaje/i, ["calculo"]]];
  const DEF = { datos: ["robot"], analistas: ["tecnico", "fundamentos", "noticias", "macro"], debate: ["alcista", "bajista"], trader: ["trader"], riesgo: ["agresivo", "neutral", "conservador"], gestor: ["gestor"], final: ["gestor"] };
  const api = {
    agentes: G, salas: SALAS,
    decir(id, txt, seg = 2.6, col) { globos = globos.filter((b) => b.id !== id); globos.push({ id, txt, col, t0: t, t1: t + seg }); P[id].dijo = txt; },
    activar(ids) { G.forEach((g) => { if (g.meta && !ids.includes(g.id)) g.hecho = 1; g.meta = ids.includes(g.id) ? 1 : 0; }); },
    evento(e, txt = "", ids) { const nueva = e !== etapa && SALAS[e]; ids = ids || (QUIEN.find(([r]) => r.test(txt)) || [0, DEF[e] || []])[1]; if (nueva) { const de = G.filter((g) => g.sala === etapa), a = G.filter((g) => g.sala === e); if (de.length) a.forEach((g, i) => papeles.push({ de: de[i % de.length].id, a: g.id, t0: t + i * .12 })); etapa = e; libre = 0; irSala(e); globos = globos.filter((b) => P[b.id].sala === e); } api.activar(ids); },
    fin(dec) { globos = []; G.forEach((g) => { g.meta = 0; g.hecho = 1; }); P.gestor.meta = 1; sello = dec; selloT = t; },
    ver() { etapa = ""; libre = 0; general(); }, reiniciar() { G.forEach((g) => { g.meta = g.act = g.hecho = 0; g.dijo = ""; }); globos = []; papeles = []; sello = ""; etapa = ""; libre = 0; general(); },
    foco(id) { elegido = P[id] || null; if (elegido) { libre = 0; ir(elegido.x - .7, elegido.y - .7, cerca()); } }, seguir() { libre = 0; elegido = null; if (etapa) irSala(etapa); else general(); },
    paso(dt) { paso(dt); dib(); }, medir, get etapa() { return etapa; }, destruir() { viva = false; ro.disconnect(); } };
  // mover con el dedo o el mouse, acercar con dos dedos, tocar a alguien
  const pts = new Map(); let mov = 0, dist = 0;
  cv.addEventListener("pointerdown", (e) => { cv.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]); mov = 0; dist = 0; });
  cv.addEventListener("pointermove", (e) => { const p = pts.get(e.pointerId); if (!p) return; const dx = e.clientX - p[0], dy = e.clientY - p[1]; pts.set(e.pointerId, [e.clientX, e.clientY]); mov += Math.abs(dx) + Math.abs(dy); if (mov < 6) return; libre = 1;
    if (pts.size === 2) { const [a, b] = [...pts.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1]); if (dist) cam.z = Math.max(todo() * .8, Math.min(3, cam.z * d / dist)); dist = d; return; }
    const u = dx / cam.z / TX, v = dy / cam.z / TY; cam.x = Math.max(0, Math.min(15, cam.x - (u + v) / 2)); cam.y = Math.max(0, Math.min(10, cam.y - (v - u) / 2)); });
  const sube = (e) => { if (!pts.delete(e.pointerId) || mov >= 6 || e.type === "pointercancel") return; const b = cv.getBoundingClientRect(), X = e.clientX - b.left, Y = e.clientY - b.top; let m = null, d = 46 * Math.max(.7, cam.z); G.forEach((g) => { const p = pr(g.x, g.y, 1.1), q = Math.hypot(p[0] - X, p[1] - Y); if (q < d) { d = q; m = g; } }); op.tocar && op.tocar(m); };
  cv.addEventListener("pointerup", sube); cv.addEventListener("pointercancel", sube);
  const ro = new ResizeObserver(medir); ro.observe(cv); medir(); requestAnimationFrame(cuadro);
  return api;
}
