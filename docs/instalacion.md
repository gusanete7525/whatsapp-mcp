# Instalación y operación

## 1. Servidor (VPS)

Desplegado en `vps-git` en `/opt/whatsapp-mcp`. El contenedor escucha solo en `127.0.0.1:8787` y Caddy lo publica en `https://whatsapp-mcp.gusansoft.com`.

Instalar o actualizar (idempotente):

```bash
# copiar el código a /opt/whatsapp-mcp (git archive, scp, etc.) y luego:
sudo bash /opt/whatsapp-mcp/deploy/install.sh
```

La primera vez crea `deploy/.env` con una clave de cifrado aleatoria (`WMCP_DATA_KEY`). **Guárdala aparte**: sin ella la base de datos no se puede leer.

Caddy: añadir `deploy/Caddyfile.snippet` al final de `/etc/caddy/Caddyfile`, validar y recargar:

```bash
caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && systemctl reload caddy
```

### Contraseña del propietario

Es la que se pide en la pantalla de autorización cuando conectas un cliente (Claude, ChatGPT…). Mínimo 12 caracteres.

```bash
cd /opt/whatsapp-mcp/deploy
docker compose exec -it whatsapp-mcp whatsapp-mcp-admin set-password
```

### Administración

Todos los comandos: `docker compose exec whatsapp-mcp whatsapp-mcp-admin <comando>`

| Comando | Para qué |
|---|---|
| `pair --name "Mi móvil"` | Código de vinculación del móvil (un solo uso, 10 min) |
| `devices` / `revoke-device ID` | Ver y revocar móviles (la conexión se corta en ≤3 s) |
| `clients` / `revoke-client ID` | Ver y revocar clientes OAuth y todos sus tokens |
| `contacts` | Conversaciones conocidas y sus permisos |
| `allow-send ID` / `deny-send ID` / `allow-read ID` / `deny-read ID` | Permisos por conversación |
| `purge` | Aplica ya la política de conservación |

Ajustes en `deploy/.env` (ver `.env.example`): modo de confirmación, días de conservación, límite de envíos por hora, etc. Tras cambiarlos: `docker compose up -d`.

## 2. Móvil Android

1. Instala la APK (Ajustes → permitir instalar desde esta fuente).
2. Abre **WhatsApp MCP**. En el VPS ejecuta `whatsapp-mcp-admin pair --name "Mi móvil"` y escribe el código en la app → **Vincular**.
3. Concede los permisos que marca la app:
   - **Acceso a notificaciones.** En Android 13+ las apps instaladas fuera de Play muestran el interruptor bloqueado ("ajuste restringido"): Ajustes → Aplicaciones → WhatsApp MCP → ⋮ → *Permitir ajustes restringidos*, y vuelve a activarlo.
   - **Notificaciones** de la app (para pedirte confirmación de los envíos).
   - **Sin restricción de batería** (para no perder la conexión con la pantalla apagada).
4. Cuando lleguen mensajes, la app lista las conversaciones. Por defecto se pueden **leer** pero no **responder**: activa *Responder* solo en los contactos que quieras.

Para desvincular: botón *Desvincular este móvil* y, en el servidor, `revoke-device`.
