"use strict";
const $ = (s) => document.querySelector(s), esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const guardar = (k, v) => { try { v === undefined ? 0 : localStorage.setItem(k, v); return localStorage.getItem(k); } catch { return null; } };
const pct = (x) => { const r = Math.round(x * 10) / 10 || 0; return (r > 0 ? "+" : "") + r.toFixed(1).replace(".", ",") + "%"; }, dia = (s) => s ? s.slice(8, 10) + "/" + s.slice(5, 7) : "";
// De dónde viene: el primer link con el que entró. Solo se cuenta, no se guarda quién es.
(() => { const q = new URLSearchParams(location.search), de = q.get("de") || document.body.dataset.de; if (!guardar("ta_de")) guardar("ta_de", de);
  if (q.has("de")) { q.delete("de"); history.replaceState(null, "", location.pathname + (q.toString() ? "?" + q : "")); }
  fetch("/api/visita", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ de }) }).catch(() => {}); })();
async function compartir(texto) { const url = location.origin + location.pathname; try { if (navigator.share) await navigator.share({ text: texto, url }); else { await navigator.clipboard.writeText(texto + " " + url); return true; } } catch { } }
document.addEventListener("click", async (e) => { const b = e.target.closest("[data-compartir]"); if (b && await compartir(b.dataset.compartir)) { const t = b.textContent; b.textContent = "Copiado"; setTimeout(() => b.textContent = t, 1800); } });

const fp = $("#fp");
if (fp) {
  const V = { cierto: "si", "a medias": "medio", falso: "no", "nadie sabe": "duda" }, S = { cierto: ["Cierto", "si"], falso: ["Falso", "no"], "no se sabe": ["No se puede confirmar", "duda"] };
  document.querySelectorAll(".ej button").forEach((b) => b.onclick = () => { $("#dato").value = b.textContent; fp.requestSubmit(); });
  fp.onsubmit = async (e) => {
    e.preventDefault(); const texto = $("#dato").value.trim(), b = $("#bp"); $("#ep").textContent = ""; if (texto.length < 8) { $("#ep").textContent = "Contame un poco más: qué te dijeron y de qué empresa."; return; }
    b.disabled = true; b.innerHTML = '<i class="spin"></i>Buscando los números…'; $("#rp").innerHTML = "";
    try {
      const r = await fetch("/api/chequeo", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ texto }) }), j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || "No pudimos revisarlo ahora. Probá en unos minutos.");
      $("#rp").innerHTML = `<div class="card sello"><small>${esc(j.nombre)} (${esc(j.ticker)})</small><b class="${V[j.veredicto]}">${esc(j.titulo)}</b><p>${esc(j.frase)}</p></div>
<div class="card">${j.puntos.map((p) => `<div class="punto"><h3>“${esc(p.dice)}”</h3><span class="est ${S[p.estado][1]}">${S[p.estado][0]}</span><p>${esc(p.explica)}</p>${p.datos.map((d) => `<blockquote>${esc(d)}</blockquote>`).join("")}</div>`).join("")}</div>
<div class="card"><h2>Lo que dicen los números hoy</h2><ul>${j.contexto.map((d) => `<li>${esc(d)}</li>`).join("")}</ul>${j.notas.length ? `<p class="nota">Últimas noticias: ${j.notas.map((n) => `<a href="${esc(n.link)}" target="_blank" rel="noopener nofollow">${esc(n.titulo)}</a>`).join(" · ")}</p>` : ""}</div>
<div class="cta"><a class="btn" href="/?v=analizar&t=${encodeURIComponent(j.ticker)}&de=chequeo">Ver el análisis completo de ${esc(j.nombre)}</a><button class="btn2" type="button" data-compartir="${esc(`Me pasaron un dato de ${j.nombre} y lo revisé: ${j.titulo.toLowerCase()}. ¿Chequeaste el tuyo?`)}">Compartir</button></div>`;
      $("#rp").scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion:reduce)").matches ? "auto" : "smooth", block: "start" });
    } catch (x) { $("#ep").textContent = x.message; } finally { b.disabled = false; b.textContent = "Revisar el dato"; }
  };
}

if ($("#ra")) {
  const C = { COMPRAR: "si", MANTENER: "medio", VENDER: "no" }, car = (d) => `<b class="cartel ${C[d]}">${d}</b>`;
  const ver = async (plazo) => {
    let j; try { j = await (await fetch("/api/aciertos?plazo=" + plazo)).json(); } catch { $("#ra").innerHTML = '<p class="err">No pudimos traer los datos. Probá en unos minutos.</p>'; return; }
    $("#pl").innerHTML = j.plazos.map((p) => `<button type="button" data-p="${p.id}" class="${p.id === j.plazo ? "on" : ""}" aria-pressed="${p.id === j.plazo}">${p.nombre}</button>`).join("");
    document.querySelectorAll("#pl button").forEach((b) => b.onclick = () => ver(b.dataset.p));
    const falta = !j.desde ? "Empezamos a anotar en el próximo cierre de mercado." : !j.cerrados ? `Empezamos el ${dia(j.desde)}. Los primeros resultados a ${j.nombre} aparecen cuando pasen ${j.ruedas} ${j.ruedas === 1 ? "rueda" : "ruedas"} de mercado.` : j.jugados < j.minimo ? `Hay ${j.jugados} carteles de COMPRAR o VENDER con resultado. No mostramos porcentajes descriptivos antes de ${j.minimo} casos. Esto no demuestra eficacia estadística.` : "";
    const nums = falta ? `<div class="card"><p style="margin:0">${falta}</p></div>` : `<div class="nums"><div><b>${Math.round(100 * j.aciertos / j.jugados)}%</b><span>de los COMPRAR y VENDER acertó (${j.aciertos} de ${j.jugados})</span></div>
<div><b>${Math.round(100 * j.referencia_comprar.subieron / j.referencia_comprar.n)}%</b><span>aciertos de comprar siempre en esos mismos casos</span></div></div>`;
    const G = j.por_cartel, tabla = j.cerrados >= j.minimo ? `<div class="card ancho"><h2>Qué hizo el precio según el cartel</h2><table><tr><th>Cartel</th><th>Casos</th><th>Subió</th><th>Promedio</th></tr>${Object.keys(G).filter((k) => G[k].n).map((k) => `<tr><td>${car(k)}</td><td>${G[k].n}</td><td>${Math.round(100 * G[k].subieron / G[k].n)}%</td><td>${pct(G[k].promedio)}</td></tr>`).join("")}<tr><td><b>Todos</b></td><td>${j.todos.n}</td><td>${Math.round(100 * j.todos.subieron / j.todos.n)}%</td><td>${pct(j.todos.promedio)}</td></tr></table></div>` : "";
    const ult = j.ultimos.length ? `<div class="card ancho"><h2>Los últimos resultados</h2><table class="ult"><tr><th>Activo</th><th>Cartel</th><th>Del</th><th>Al</th><th>Precio</th><th></th></tr>${j.ultimos.map((u) => `<tr><td>${esc(u.ticker)}</td><td>${car(u.decision)}</td><td>${dia(u.fecha)}</td><td>${dia(u.cierre)}</td><td>${pct(u.final_pct)}</td><td>${u.bien === null ? "" : u.bien ? '<span class="si">Acertó</span>' : '<span class="no">Erró</span>'}</td></tr>`).join("")}</table></div>` : "";
    const hoy = j.hoy.filas.length ? `<div class="card ancho"><h2>Lo que quedó anotado el ${dia(j.hoy.fecha)}, a ${esc(j.nombre)}</h2><table><tr><th>Activo</th><th>Cartel</th><th>Puntaje</th></tr>${j.hoy.filas.map((f) => `<tr><td>${esc(f.nombre)} <span style="color:var(--mut)">${esc(f.ticker)}</span></td><td>${car(f.decision)}</td><td>${f.puntaje}</td></tr>`).join("")}</table><p class="nota">Lo dejamos a la vista para que lo puedas controlar después.</p></div>` : "";
    $("#ra").innerHTML = nums + (j.registros_previos_excluidos ? '<p class="nota">' + j.registros_previos_excluidos + ' registros anteriores excluidos de la muestra prospectiva (se conservan en la base).</p>' : "") + tabla + ult + hoy;
  };
  ver("1s");
}
