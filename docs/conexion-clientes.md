# Conectar Claude, ChatGPT y otros clientes

URL del servidor MCP: **`https://whatsapp-mcp.gusansoft.com/mcp`**

El servidor es el mismo para todos los clientes: OAuth 2.1 estándar (PKCE S256, registro dinámico DCR, documentos de metadatos de cliente CIMD, refresh tokens con `offline_access`). Al conectar, el cliente abre una página de autorización del propio servidor donde:

1. Escribes la **contraseña de propietario** (ver `instalacion.md`).
2. Eliges los permisos: **Leer** (`whatsapp.read`), **Preparar y enviar** (`whatsapp.send`) y **Mantener la sesión** (`offline_access`).

Cada cliente queda registrado por separado y se puede revocar con `whatsapp-mcp-admin revoke-client`.

## Claude (web, escritorio y móvil)

Planes con conectores personalizados: Free (1), Pro, Max, Ultra, Team y Enterprise.

1. claude.ai → **Configuración → Conectores → Añadir conector personalizado**.
2. Nombre: `WhatsApp`. URL: `https://whatsapp-mcp.gusansoft.com/mcp`. Sin cliente OAuth propio (Claude usa su identidad publicada o el registro automático).
3. **Conectar** → se abre la página de autorización → contraseña → permisos → *Autorizar*.
4. En los permisos del conector, deja **`whatsapp_send_reply` en "Necesita aprobación"**.

El conector añadido en la cuenta también está disponible en la app Android de Claude.

## ChatGPT (solo web para conectarlo)

- **Business / Enterprise / Edu**: lectura y envío.
- **Pro**: solo herramientas de lectura (las de envío no estarán disponibles).
- Plus / Free: OpenAI no documenta MCP personalizado.

1. chatgpt.com (web) → **Plugins → + → Add custom MCP server**.
2. URL: `https://whatsapp-mcp.gusansoft.com/mcp`, autenticación **OAuth**.
3. Autoriza en la página del servidor como arriba. Con Pro, concede solo *Leer*.

## Otros clientes MCP

Cualquier cliente compatible con MCP Streamable HTTP y OAuth 2.1 (Claude Code, Cursor, VS Code, el SDK oficial…) funciona igual. Ejemplo con Claude Code:

```bash
claude mcp add --transport http whatsapp https://whatsapp-mcp.gusansoft.com/mcp
```

Las URL de redirección permitidas se configuran en `WMCP_ALLOWED_REDIRECT_HOSTS` (por defecto: chatgpt.com, chat.openai.com, claude.ai, claude.com, localhost, 127.0.0.1). Si un cliente usa otro dominio de retorno, añádelo ahí.

## Frases de uso

- «Léeme los WhatsApp nuevos» → `whatsapp_get_unread_messages`
- «¿Qué me ha escrito mi padrino?» → `whatsapp_search_contacts` + `whatsapp_get_messages`
- «Prepara una respuesta para María» → `whatsapp_prepare_reply` (si hay varias María, el asistente te pregunta cuál)
- «Envíale este mensaje» → `whatsapp_send_reply` → confirmas en el móvil → resultado real
- «Cancela el envío» → `whatsapp_cancel_reply`

**Modo voz:** no verificado en ningún cliente. Ver `compatibilidad-clientes.md`.
