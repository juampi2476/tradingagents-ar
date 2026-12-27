"use strict";
const caja = $("#ficha");
if (caja) {
  const D = JSON.parse(caja.textContent), RANGOS = [["1 mes", 22], ["3 meses", 64], ["6 meses", 127], ["1 año", 999]];
  const el = $("#graf"); el.insertAdjacentHTML("beforebegin", `<div class="subtabs" role="group" aria-label="Período del gráfico">${RANGOS.map(([n], i) => `<button type="button" data-i="${i}">${n}</button>`).join("")}</div>`);
  const dibujar = (i) => { const s = D.serie.slice(-RANGOS[i][1]), a = s[0][1], b = s[s.length - 1][1], d = b < 5 ? 4 : 2;
    document.querySelectorAll(".subtabs button").forEach((x, k) => { x.classList.toggle("on", k === i); x.setAttribute("aria-pressed", k === i); });
    lineas(el, s.map((x) => x[0]), [{ nombre: D.nombre, color: "#818cf8", v: s.map((x) => x[1]) }], { fmt: (v, eje) => (eje ? "" : D.moneda + " ") + num(v, eje && v > 100 ? 0 : d), desc: `Precio de ${D.nombre} del ${diaL(s[0][0])} al ${diaL(s[s.length - 1][0])}: pasó de ${num(a, d)} a ${num(b, d)}, ${pct((b / a - 1) * 100)}` }); };
  let cual = 3, espera; dibujar(cual); document.querySelectorAll(".subtabs button").forEach((b) => b.onclick = () => dibujar(cual = +b.dataset.i)); let ancho = innerWidth; addEventListener("resize", () => { if (innerWidth !== ancho) { ancho = innerWidth; clearTimeout(espera); espera = setTimeout(() => dibujar(cual), 150); } });
  $("#img").onclick = () => imagen("analisis-" + D.ticker.toLowerCase(), ({ g, t, parrafo, x, ancho, color, H }) => {
    t("ANÁLISIS DEL " + D.fecha, x, 230, 26, 700, color.mut); let y = parrafo(`${D.nombre} (${D.ticker})`, x, 310, ancho, 70, 800, "#e6e9f5", 2, 44);
    t(`${D.precio}, ${D.dato}`, x, y + 6, 28, 400, color.mut); y += 130; t(D.decision, x, y, 96, 900, color[CLASE[D.decision]]); t(`a ${D.plazo}`, x, y + 52, 34, 500); t(`${D.puntaje}`, x + ancho, y, 96, 900, "#e6e9f5", "right"); t("puntaje de 100", x + ancho, y + 52, 28, 400, color.mut, "right");
    y += 90; g.fillStyle = "#26304f"; g.fillRect(x, y, ancho, 10); g.fillStyle = color[CLASE[D.decision]]; g.fillRect(x, y, ancho * D.puntaje / 100, 10); y += 80;
    for (const [n, xs, c] of [["A favor", D.favor, color.si], ["En contra", D.contra, color.no]]) if (xs.length) { t(n, x, y, 30, 700, c); y += 50; for (const s of xs) y = parrafo(s, x, y, ancho, 36, 500, "#e6e9f5", 2, 28) + 14; y += 30; }
    parrafo("Evaluación experimental. No garantiza resultados ni es una recomendación.", x, H - 170, ancho, 26, 400, color.mut, 2); parrafo("tradingagents-ar.onrender.com" + location.pathname, x, H - 84, ancho, 30, 700, "#22d3ee", 2, 24); });
}
