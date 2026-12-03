# WhatsApp MCP – Gusansoft

Servidor MCP remoto que conecta tu WhatsApp personal con Claude, ChatGPT y cualquier cliente MCP, para leer los mensajes nuevos y responder con confirmación. El servidor no ejecuta ningún modelo de IA ni usa APIs de pago.

```
Claude / ChatGPT / cliente MCP ──HTTPS + OAuth 2.1──▶ whatsapp-mcp.gusansoft.com (VPS, Docker)
                                                              ▲
                                          WSS saliente, reto firmado con clave del Keystore
                                                              │
                                    Móvil Android: puente (lee notificaciones de WhatsApp
                                    y responde con la acción "Responder" de la notificación)
```

- No modifica WhatsApp, no usa protocolos privados, no guarda credenciales de WhatsApp y no automatiza su interfaz.
- Solo ve lo que llega como **notificación** mientras el puente está activo. No hay acceso al historial completo.
- Cada envío exige confirmación (por defecto, un toque en el móvil con el teléfono desbloqueado).

| Carpeta | Contenido |
|---|---|
| `server/` | Servidor MCP en Python (SDK oficial MCP 2.3), OAuth 2.1, SQLite cifrada |
| `android/` | Puente Android en Kotlin (sin dependencias de UI; solo OkHttp) |
| `deploy/` | Docker Compose, script de instalación y bloque de Caddy |
| `tests/` | Pruebas de extremo a extremo con el cliente MCP oficial y un Android simulado |
| `docs/` | Instalación, conexión de clientes, seguridad, limitaciones y resultados |

Documentación:
- [Instalación y operación](docs/instalacion.md)
- [Conectar Claude, ChatGPT y otros clientes](docs/conexion-clientes.md)
- [Compatibilidad real de ChatGPT y Claude (fuentes oficiales)](docs/compatibilidad-clientes.md)
- [Seguridad](docs/seguridad.md)
- [Limitaciones](docs/limitaciones.md)
- [Resultados de pruebas](docs/resultados-pruebas.md)
