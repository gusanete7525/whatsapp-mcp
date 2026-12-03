# Compatibilidad real con ChatGPT y Claude

Verificación hecha el **3 de diciembre de 2026** contra la documentación oficial vigente.
Cada afirmación lleva su fuente. Lo que no se ha probado en real se marca como **NO PROBADO**.

## Resumen

| Requisito | ChatGPT | Claude |
|---|---|---|
| Servidor MCP remoto personalizado | Sí, desde *Plugins → Add custom MCP server* | Sí, *Customize → Connectors → Add custom connector* |
| Herramientas de escritura (enviar) | Solo **Business y Enterprise/Edu** ("full MCP"). **Pro: solo lectura/fetch**. Plus/Free: no aparecen como planes con MCP personalizado | Sí, en Free (1 conector), Pro, Max, Ultra, Team y Enterprise |
| Autenticación | OAuth (con DCR o CIMD) o sin autenticación | OAuth (identidad publicada de Claude = CIMD, registro automático = DCR, o cliente propio), o cabeceras fijas (API key) |
| Transporte | Streamable HTTP y SSE | Streamable HTTP, HTTPS **puerto 443** obligatorio |
| Alta del conector desde el móvil | **No: solo web** | En beta en móvil; web/escritorio es la vía principal |
| Uso desde la app Android | La ayuda solo dice que la *conexión* es solo web; no documenta el uso en móvil. **NO PROBADO** | El conector configurado en la cuenta se usa también en las apps móviles (la conexión sale de la nube de Anthropic) |
| Modo voz | Sin soporte oficial documentado. Usuarios informan de que los conectores MCP **fallan en voz** (foro, mayo 2026). **NO PROBADO** | La ayuda dice que las herramientas funcionan igual en voz, pero hay un **bug abierto** (nov. 2026): los conectores *personalizados* no se cargan en modo voz en iOS; otro informa de que solo se exponen parte de las herramientas. **NO PROBADO** |
| Confirmación de escrituras | Pide confirmación para herramientas sin `readOnlyHint` | Permisos por herramienta: *Always allow / Needs approval / Blocked* |

## ChatGPT

Fuente principal: [Connecting custom MCP servers in ChatGPT](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt) (actualizada el 3/12/2026) y la guía de desarrolladores [Add custom MCP server](https://developers.openai.com/api/docs/guides/custom-mcp-server).

- **Planes**: "Custom MCP server connections and full MCP support are available for ChatGPT Business and Enterprise/Edu customers on ChatGPT web." En Business solo admins/owners pueden crear y publicar. En la FAQ: "Full MCP is only available to Business and Enterprise/Edu users, currently. Pro users can connect custom MCP servers with read/fetch permissions."
  - Consecuencia para este proyecto: con **ChatGPT Pro** se podrían leer mensajes pero **no enviar**. Con Plus o Free no hay MCP personalizado documentado. Para enviar desde ChatGPT hace falta **Business** (o Enterprise/Edu).
- **Alta**: Plugins → `+` → *Add custom MCP server* → URL HTTPS pública (o Secure MCP Tunnel) → autenticación → aceptar aviso de riesgo → *Create as a plugin*. Ya no hace falta activar Developer Mode.
- **Escritura**: la guía de desarrolladores indica que se respetan `readOnlyHint`; las herramientas sin esa anotación se tratan como escritura y piden confirmación (recordable por conversación).
- **OAuth**: la ayuda recomienda que el servidor emita *refresh tokens* y anuncie `offline_access` en `scopes_supported`; si no, ChatGPT puede perder el acceso al caducar el token. La guía de desarrolladores indica soporte de CIMD (cliente público `none` o `private_key_jwt`) y DCR.
- **Móvil**: "Can I connect custom MCP servers on mobile? No - web only."
- **Voz**: no hay documentación oficial. En el foro oficial ([hilo](https://community.openai.com/t/chatgpt-support-of-mcp-in-voice-mode-on-web-and-android/1382072), 30/05/2026) varios usuarios indican que los conectores funcionan en texto y fallan al pasar a voz. Sin respuesta de OpenAI.
- **Deep research**: solo lectura.

## Claude

Fuentes: [Get started with custom connectors using remote MCP](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp) y [Use connectors to extend Claude's capabilities](https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities).

- **Planes**: Free (máximo 1 conector personalizado), Pro, Max, Ultra, Team, Enterprise. En Team/Enterprise solo los Owners lo añaden a la organización.
- **Red**: Claude se conecta desde la infraestructura de Anthropic (también en móvil y escritorio). El servidor debe ser accesible desde Internet por **HTTPS en el puerto 443**; no admite otros puertos.
- **OAuth**: tres modos de cliente: identidad publicada de Claude (recomendado, CIMD), registro automático (DCR) o cliente propio con redirección `https://claude.ai/api/mcp/auth_callback`. También admite cabeceras fijas (`x-api-key`, etc.) sin OAuth.
- **Móvil**: instalar conectores en iOS/Android está en beta; un conector ya añadido en la cuenta está disponible en las apps.
- **Permisos**: por herramienta, *Always allow*, *Needs approval* o *Blocked*. Se recomienda dejar `whatsapp_send_reply` en *Needs approval*.
- **Voz**: incidencia abierta [anthropics/claude-ai-mcp#1368](https://github.com/anthropics/claude-ai-mcp/issues/1368) (26/11/2026): en voz (iOS) no se cargan los conectores personalizados aunque en texto funcionen; [#1370](https://github.com/anthropics/claude-ai-mcp/issues/1370) informa de que en voz solo se expone un subconjunto de herramientas. Por eso este servidor mantiene **pocas herramientas** y descripciones cortas.

## Decisiones de diseño derivadas

1. **OAuth 2.1 propio** con PKCE, DCR y CIMD, *refresh tokens* y `offline_access`, para que funcione con ChatGPT y con Claude sin cambiar nada.
2. **Ámbitos separados**: `whatsapp.read` y `whatsapp.send`. Con ChatGPT Pro se puede conceder solo lectura.
3. Anotaciones correctas: lecturas con `readOnlyHint: true`; `whatsapp_send_reply` con `destructiveHint: true` para que ambos clientes pidan confirmación.
4. La confirmación **no depende solo del cliente**: el servidor exige una autorización ligada al texto exacto, con caducidad y uso único, y por defecto pide confirmación en Android (ver `docs/seguridad.md`).
5. Puerto 443 detrás del proxy inverso del VPS.
6. El modo voz se documentará como **no verificado** hasta probarlo en real con el móvil.

## Prueba mínima autenticada

- **3/12/2026, URL pública (`https://whatsapp-mcp.gusansoft.com/mcp`) con el cliente oficial del SDK de MCP: superada.** Descubrimiento (RFC 9728/8414), registro dinámico, consentimiento con contraseña, token con `whatsapp.read whatsapp.send offline_access` y refresh token, `list_tools` (11 herramientas) y `call_tool whatsapp_get_status`. Sin token: 401 con `resource_metadata`. El cliente de prueba se revocó después.
- **Claude y ChatGPT con la cuenta de Fernando: pendiente** de que se defina la contraseña de propietario y se añada el conector. Ver `docs/resultados-pruebas.md`.
