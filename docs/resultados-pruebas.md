# Resultados de pruebas

## Pruebas automáticas del servidor (`pytest`)

**38 superadas, 0 fallidas** (3/12/2026). Servidor real (uvicorn) + cliente MCP oficial con OAuth completo + Android simulado que habla el mismo protocolo WebSocket y firma con EC P-256.

| Área | Qué se comprueba |
|---|---|
| OAuth | Descubrimiento, DCR, consentimiento, PKCE erróneo, redirección ajena, contraseña incorrecta y bloqueo, código de un solo uso, rotación de refresh y revocación de familia, cliente revocado, sin token → 401 |
| Permisos | Cliente solo lectura no puede preparar envíos; argumentos extra rechazados; aislamiento entre clientes |
| Aceptación | «Léeme los WhatsApp nuevos», «¿Qué me ha escrito mi padrino?», «Prepara una respuesta para María» (con destinatario ambiguo), «Envíale este mensaje», «Cancela el envío» |
| Robustez | Móvil desconectado, mensajes duplicados, autorización caducada, idempotencia, texto alterado, conversación sin acción de respuesta, revocación de dispositivo en caliente |
| Seguridad | Cifrado en reposo (el texto no aparece en el fichero SQLite), texto no fiable saneado, IP real tras Cloudflare/Caddy |
| Modos de confirmación | `device`, `elicitation_or_device` y `assistant` |

Ejecutar: `pip install -e 'server[test]' && pytest -q`

## Prueba contra el despliegue real

| Fecha | Prueba | Resultado |
|---|---|---|
| 3/12/2026 | `GET /healthz` vía Cloudflare | OK |
| 3/12/2026 | `POST /mcp` sin token | 401 con `WWW-Authenticate … resource_metadata=…` |
| 3/12/2026 | Metadatos OAuth y de recurso protegido | OK |
| 3/12/2026 | Cliente MCP oficial: DCR → consentimiento → token → `list_tools` (11) → `whatsapp_get_status` | OK; cliente de prueba revocado después |
| 3/12/2026 | Otros sitios de Caddy tras el cambio | Responden igual |

## Pendiente (requiere al usuario)

- Conectar Claude con la cuenta de Fernando y repetir las frases de aceptación con un móvil real.
- ChatGPT según plan.
- Casos de `limitaciones.md` en Android 16.
- Modo voz.
