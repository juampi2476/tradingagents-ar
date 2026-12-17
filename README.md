# TradingAgents-AR · página web

Página donde ponés un ticker (CEDEAR, acción de BYMA o futuro de MATba-Rofex) y tu mail.
Un equipo de agentes de IA lo analiza (adaptación del paper TradingAgents, arXiv:2412.20138)
y te muestra todo en la página: decisión, gráficos interactivos, informes de los analistas,
debate, macro argentina, noticias y fundamentos. Además te manda el informe completo por mail.

## Cómo publicarla gratis en internet (GitHub + Render)

Hugging Face ahora cobra los servidores de Python, así que usamos **Render** (render.com),
que tiene plan gratis sin tarjeta. Render toma el código de **GitHub**.

1. **Cuentas** (gratis): github.com/signup y render.com (entrá con "GitHub").
2. **Token de GitHub**: github.com/settings/tokens → *Generate new token (classic)* → marcá **repo** → copialo.
3. **Corré `publicar.py`** en Spyder (F5). Te va a:
   - pedir el token de GitHub (ventanita, oculto) y subir el proyecto a `github.com/<vos>/tradingagents-ar`;
   - abrir Render: tocá **Deploy Blueprint**;
   - pedir tu **clave de API de Render** (dashboard.render.com → Account Settings → API Keys → Create);
   - pedir el **código de acceso** de la página;
   - cargar tus claves de IA (las de ⚙️ IA) como variables seguras y arrancar el servidor.
4. La dirección queda en `MI_PAGINA.txt`. Para **actualizar** la página, volvé a correr `publicar.py`.

| IA | Variable | ¿Gratis? | Dónde sacar la clave |
|---|---|---|---|
| Gemini (Google) | `GEMINI_API_KEY` | Sí, con límites | https://aistudio.google.com/apikey |
| Groq | `GROQ_API_KEY` | Sí, con límites | https://console.groq.com/keys |
| OpenRouter | `OPENROUTER_API_KEY` | Sí (solo modelos `:free`) | https://openrouter.ai/keys |
| Mistral | `MISTRAL_API_KEY` | Plan gratis con límites | https://console.mistral.ai |
| Claude (Anthropic) | `ANTHROPIC_API_KEY` | Pago | https://console.anthropic.com |
| ChatGPT (OpenAI) | `OPENAI_API_KEY` | Pago | https://platform.openai.com/api-keys |
| Grok (xAI) | `XAI_API_KEY` | Pago | https://console.x.ai |
| DeepSeek | `DEEPSEEK_API_KEY` | Pago (barato) | https://platform.deepseek.com |

Mails (opcional): `BREVO_API_KEY` y `MAIL_REMITENTE` (brevo.com).

## Cosas a saber
- **Para probar sin gastar**, poné `TA_PROVEEDOR=mock`: usa datos reales y recorre todo, pero sin gastar en IA.
- **Mails**: Brevo no deja mandar "desde" una dirección @gmail.com, así que la reemplaza por una
  @brevosend.com. Llega igual, pero la primera vez revisá *Spam* y marcalo como "No es spam".
- **Render la duerme** después de 15 minutos sin uso; al entrar se despierta sola (tarda ~1 minuto).
- **Los informes guardados se borran** cuando el servidor se duerme o se reinicia. Siempre te quedan en el mail.
- **Yahoo Finance** a veces limita los pedidos desde servidores. Si un ticker da "No encontré precios",
  probá de nuevo en unos minutos.
- Cada análisis hace ~14 llamadas a la IA. El código de acceso y el límite diario protegen tus créditos.

## Correrla en tu Mac
Abrí `iniciar_local.py` en Spyder y apretá F5: levanta el servidor y abre http://localhost:7860
(código de acceso: 1234). Las claves de las IA se cargan desde la página con **⚙️ IA**
y quedan guardadas en `~/.tradingagents_ar.env`.

No es asesoramiento financiero. Sistema experimental.
