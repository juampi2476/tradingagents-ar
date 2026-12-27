"use strict";
const V = { verdadero: "si", parcial: "medio", falso: "no", "no verificable": "duda", aclarar: "duda" }, NOMBRE = { verdadero: "Verdadero", parcial: "Parcialmente verdadero", falso: "Falso", "no verificable": "No verificable", aclarar: "Falta un dato" };
const fp = $("#fp"), dato = $("#dato"); let R = null;
document.querySelectorAll(".ej button").forEach((b) => b.onclick = () => { dato.value = b.textContent; fp.requestSubmit(); });
const punto = (p, i) => `<article class="punto"><h3>“${esc(p.dice)}”</h3><p class="est"><span class="${V[p.estado]}">${NOMBRE[p.estado]}</span> <small>${esc(p.tipo)}</small></p><p>${esc(p.explica)}</p>
${p.opciones ? `<div class="ej opc" role="group" aria-label="Elegí una opción">${p.opciones.map((o, k) => `<button type="button" data-i="${i}" data-k="${k}">${esc(o.boton)}</button>`).join("")}</div>` : ""}
${p.datos.length ? `<ul class="datos">${p.datos.map((d) => `<li>${esc(d.texto)}<small>${d.link ? `<a href="${esc(d.link)}" target="_blank" rel="noopener nofollow">${esc(d.fuente)}</a>` : esc(d.fuente)}${d.fecha ? ", " + esc(d.fecha) : ""}</small></li>`).join("")}</ul>` : ""}
${p.calculo || p.regla || p.limites.length ? `<details><summary>Ver la cuenta</summary>${p.afirma ? `<p><b>Qué revisamos:</b> ${esc(p.afirma)}.</p>` : ""}${p.calculo ? `<p><b>Cuenta:</b> ${esc(p.calculo)}</p>` : ""}${p.regla ? `<p><b>Qué aceptamos:</b> ${esc(p.regla)}</p>` : ""}${p.limites.length ? `<p><b>A tener en cuenta:</b></p><ul>${p.limites.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}</details>` : ""}
${p.valuacion ? `<div class="ancho"><table class="val">${p.valuacion.filas.map(([a, b]) => `<tr><td>${esc(a)}</td><td>${esc(b)}</td></tr>`).join("")}</table></div><p class="nota">${p.valuacion.fecha ? "Balance cerrado el " + esc(p.valuacion.fecha) + ". " : ""}${p.valuacion.ojo.map(esc).join(" ")}</p>` : ""}</article>`;
const mostrar = (j) => {
  R = j; const firme = j.veredicto !== "aclarar";
  $("#rp").innerHTML = `<div class="card sello">${j.nombre ? `<small>${esc(j.nombre)}</small>` : ""}<b class="${V[j.veredicto]}">${esc(j.titulo)}</b><p>${esc(j.frase)}</p><small>Revisado el ${esc(j.revisado)}</small></div>
<div class="card">${j.puntos.map(punto).join("")}</div>${j.notas.length ? `<div class="card"><h2>Últimas noticias</h2><ul>${j.notas.map((n) => `<li><a href="${esc(n.link)}" target="_blank" rel="noopener nofollow">${esc(n.titulo)}</a> <small class="mut">${esc(n.fuente)}, ${diaL(n.fecha)}</small></li>`).join("")}</ul><p class="nota">Son noticias del activo. No confirman el dato por sí solas.</p></div>` : ""}
<div class="cta">${j.analizar ? `<a class="btn" href="/?v=analizar&t=${encodeURIComponent(j.analizar)}&de=chequeo">Ver el análisis completo de ${esc(j.nombre)}</a>` : ""}${firme ? '<button class="btn2" type="button" id="img">Descargar imagen</button>' : ""}<button class="btn2" type="button" data-compartir="${esc(`Me pasaron un dato${j.nombre ? " de " + j.nombre : ""} y lo revisé: ${j.titulo.toLowerCase()}. ¿Chequeaste el tuyo?`)}">Compartir</button></div>`;
  document.querySelectorAll(".opc button").forEach((b) => b.onclick = () => { const p = R.puntos[b.dataset.i], a = p.opciones[b.dataset.k].agrega, t = dato.value.trim().replace(/\s+/g, " "); dato.value = (t.includes(p.dice) ? t.replace(p.dice, () => p.dice + " " + a) : t + " " + a).slice(0, 400); fp.requestSubmit(); });
  if ($("#img")) $("#img").onclick = tarjeta;
  $("#rp").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth", block: "start" }); $("#rp").focus({ preventScroll: true });
};
// Solo lleva la afirmación reescrita por la página y el dato comprobado: nada de lo que escribió la persona.
const tarjeta = () => { const orden = ["falso", "parcial", "verdadero", "no verificable", "aclarar"], p = [...R.puntos].sort((a, b) => orden.indexOf(a.estado) - orden.indexOf(b.estado))[0];
  return imagen("chequea-el-dato", ({ t, parrafo, x, ancho, color, H }) => {
    t("CHEQUEÁ EL DATO", x, 230, 26, 700, color.mut); let y = parrafo(p.afirma, x, 310, ancho, 62, 800, "#e6e9f5", 4, 40);
    y = parrafo(NOMBRE[p.estado], x, y + 80, ancho, 104, 900, color[V[p.estado]], 2, 60); y = parrafo(p.explica.replace(/ Abajo están.*$/, ""), x, y + 30, ancho, 42, 500, "#e6e9f5", 6, 30);
    y += 34; for (const d of p.datos.slice(0, 2)) y = parrafo(d.texto, x, y, ancho, 30, 400, color.mut, 2, 24); if (p.datos[0]) parrafo("Fuente: " + p.datos[0].fuente, x, y + 6, ancho, 26, 400, color.mut, 2, 22);
    t("Revisado el " + R.revisado, x, H - 160, 28, 400, color.mut); t("tradingagents-ar.onrender.com/chequea-el-dato", x, H - 104, 32, 700, "#22d3ee"); t("Información general. No es asesoramiento financiero.", x, H - 58, 24, 400, color.mut); }); };
fp.onsubmit = async (e) => {
  e.preventDefault(); const texto = dato.value.trim(), b = $("#bp"); $("#ep").textContent = ""; if (texto.length < 8) { $("#ep").textContent = "Contame un poco más: qué te dijeron y de qué empresa."; return; }
  b.disabled = true; b.innerHTML = '<i class="spin"></i>Buscando los números…'; $("#rp").innerHTML = "";
  try {
    const r = await fetch("/api/chequeo", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ texto }) }), j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : "No pudimos revisarlo ahora. Probá en unos minutos.");
    mostrar(j);
  } catch (x) { $("#ep").textContent = x instanceof TypeError ? "No pudimos conectarnos. Fijate si tenés internet y probá de nuevo." : x.message; } finally { b.disabled = false; b.textContent = "Revisar el dato"; }
};
