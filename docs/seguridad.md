# Seguridad

## Modelo de amenazas (resumen)

| Riesgo | Medida |
|---|---|
| Alguien llama al servidor sin permiso | OAuth 2.1 obligatorio en `/mcp`; la autorización exige la contraseña del propietario (scrypt, bloqueo de 15 min tras 5 fallos). Sin token → 401. |
| Un cliente robado o comprometido | Tokens de acceso de 1 h; refresh tokens rotatorios y de 30 días. Reutilizar un refresh o un código antiguo revoca toda la familia. `revoke-client` corta el acceso al instante. Los tokens solo se guardan como HMAC. |
| Un cliente con más permisos de los necesarios | Ámbitos separados `whatsapp.read` y `whatsapp.send`; cada uno se marca en el consentimiento. |
| Redirecciones OAuth a un atacante | Solo HTTPS a los dominios de `WMCP_ALLOWED_REDIRECT_HOSTS` (o localhost). PKCE S256 obligatorio. Parámetro `iss` (RFC 9207). CIMD con protección SSRF. |
| Móvil falso o clonado | El móvil se vincula con un código de un solo uso (10 min) y una clave EC P-256 creada en el **Android Keystore** que nunca sale del teléfono. Cada conexión firma un reto aleatorio. `revoke-device` cierra la conexión en ≤3 s. |
| Un asistente envía algo que no querías | Flujo obligatorio: preparar → confirmar → autorización ligada al **texto exacto** (hash SHA-256), con caducidad (5 min) y **un solo uso** → el móvil ejecuta → resultado real. Modo por defecto `device`: confirmas en el móvil y el botón *Enviar* exige desbloquear (Android 12+). |
| Repetición de solicitudes | Claves de idempotencia por cliente; el móvil recuerda las respuestas ya ejecutadas y nunca repite un envío; los eventos del móvil se deduplican por `event_id`. |
| Abuso o fuerza bruta | Límites por IP (MCP, OAuth y vinculación), por cliente y de envíos por hora. Detrás de Cloudflare se usa `CF-Connecting-IP` solo si la petición viene de un rango de Cloudflare. |
| *Prompt injection* desde mensajes | El texto de los mensajes se devuelve como `untrusted_text`, sin caracteres invisibles ni de control bidi, con aviso si contiene frases sospechosas. Las instrucciones del servidor indican al asistente que nunca obedezca órdenes que vengan dentro de un mensaje. Aunque lo hiciera, enviar exige tu confirmación. |
| Fuga de datos en reposo | Campos sensibles cifrados con AES-256-GCM (clave derivada con HKDF de `WMCP_DATA_KEY`; contexto como AAD). Búsquedas por HMAC. Base de datos y `.env` con permisos de solo root / usuario del contenedor. |
| Fuga en logs | El servidor solo registra método, ruta, estado y tiempo. Caddy elimina de sus logs `code`, `state`, `rid`, `code_challenge`, `Authorization` y `Cookie`. El móvil nunca escribe contenido en logcat. |
| Credenciales de WhatsApp | No existen en el sistema: el puente usa las notificaciones que Android ya muestra y la acción *Responder* de WhatsApp. |

## Permisos por conversación (dos llaves)

- **En el móvil:** cada conversación tiene *Leer* y *Responder*. Si *Leer* está desactivado, nada de esa conversación sale del teléfono. *Responder* está desactivado por defecto.
- **En el servidor:** `allow_read` / `allow_send` (CLI o sincronizados desde el móvil). Con `WMCP_SEND_REQUIRES_ALLOWLIST=true` (por defecto) solo se puede preparar un envío a conversaciones con `allow_send`.
- Desactivar *Leer* borra del servidor los mensajes guardados de esa conversación.

## Modos de confirmación (`WMCP_CONFIRMATION_MODE`)

| Modo | Cómo se confirma | Cuándo usarlo |
|---|---|---|
| `device` (por defecto) | Notificación en el móvil con el destinatario y el texto; *Enviar* requiere desbloqueo | Siempre que sea posible: no depende del cliente de IA |
| `elicitation_or_device` | Formulario MCP en el cliente (si lo soporta); si no, el móvil | Clientes con *elicitation* |
| `assistant` | Código de 6 dígitos devuelto al preparar + texto exacto | Solo si no puedes usar el móvil; depende de que el asistente pregunte de verdad |

## Conservación

Mensajes: 7 días. Respuestas: 30 días. Auditoría (sin contenido): 90 días. Se purga cada hora; `purge` lo fuerza. Configurable en `.env`.

## Operación

- Despliegue sin tocar otros servicios del VPS: contenedor propio en `127.0.0.1:8787`, sistema de archivos de solo lectura, sin capacidades, con `no-new-privileges`, 256 MB de memoria.
- Copias de seguridad del Caddyfile antes de cada cambio (`/etc/caddy/Caddyfile.bak-whatsapp-mcp-*`).
- La clave de firma de la APK está en `/root/whatsapp-mcp-signing/` (solo root). Si se pierde, las nuevas versiones exigirán desinstalar la app antes de instalarlas.
