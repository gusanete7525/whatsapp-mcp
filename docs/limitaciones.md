# Limitaciones

Cada punto indica su estado: **Verificado** (probado de verdad), **Por diseño** (se deriva de cómo funciona Android/WhatsApp y del código; aún no probado en un móvil real) o **Pendiente** (hay que probarlo en el Android 16 de Fernando). No se afirma ninguna capacidad que no esté en una de las dos primeras categorías.

## Lo que el sistema NO puede hacer

| Limitación | Estado | Motivo |
|---|---|---|
| Leer el historial completo de chats | Por diseño | Solo se ve lo que llega como notificación mientras el puente está activo. `whatsapp_get_status` lo indica con `full_history: false`. |
| Iniciar conversaciones nuevas | Por diseño | Solo se puede responder usando la acción *Responder* de una notificación existente. |
| Responder tras descartar la notificación | Por diseño | Al descartarla (o abrir el chat en WhatsApp), Android retira la acción *Responder*. El servidor lo detecta (`reply_available: false`) y no lo intenta. |
| Confirmar la entrega o la lectura | Por diseño | WhatsApp no expone recibos a otras apps. El estado máximo es `reply_action_executed`; si WhatsApp actualiza la notificación con tu mensaje, se añade como evidencia, pero `delivery_confirmed` nunca se marca sin prueba. |
| Leer fotos, audios, documentos | Por diseño | Solo llega el texto de la notificación (p. ej. "📷 Foto"). |
| Chats silenciados | Por diseño | Si silencias un chat, WhatsApp no publica notificación y el puente no ve esos mensajes. |
| Notificaciones con contenido oculto | Por diseño | Si en WhatsApp desactivas la vista previa, o Android oculta contenido sensible (p. ej. códigos de un solo uso, Android 15+), no llega el texto. |
| Abrir WhatsApp automáticamente | Por diseño | Android no deja que una app en segundo plano abra otra; `whatsapp_open_chat` muestra un aviso que hay que tocar. |
| Mensajes de varias notificaciones agrupadas | Pendiente | Se descartan los resúmenes de grupo y se leen las notificaciones por conversación; hay que verificarlo con WhatsApp actual. |
| Distinguir siempre tus mensajes de los ajenos | Pendiente | Se asume que un mensaje sin remitente en `MessagingStyle` es tuyo (es lo que hace Android); hay que verificarlo con WhatsApp. |

## Comportamientos que hay que probar en el móvil real (Android 16)

| Caso | Estado |
|---|---|
| Notificación activa → leer y responder | Pendiente |
| Respuesta después de descartar la notificación | Pendiente (se espera: no disponible) |
| Grupos | Pendiente |
| Chats silenciados | Pendiente (se espera: no visibles) |
| Pantalla apagada / Doze | Pendiente |
| Reinicio del móvil (arranque automático del puente) | Pendiente |
| Instalación fuera de Play y "ajustes restringidos" de Android 16 | Pendiente |
| WhatsApp Business | Pendiente |

## Clientes de IA

| Caso | Estado |
|---|---|
| Cliente MCP oficial contra la URL pública (OAuth + herramientas) | **Verificado** (3/12/2026) |
| Claude (web / app) con conector personalizado | Pendiente de prueba con la cuenta de Fernando |
| ChatGPT | Pendiente; el envío requiere plan Business/Enterprise/Edu (Pro: solo lectura) |
| Modo voz (Claude o ChatGPT) | **No verificado.** Hay incidencias abiertas que indican que no funciona con conectores personalizados. No se afirma que funcione. |

## Infraestructura

- **GitHub Actions** no puede ejecutar la compilación mientras la cuenta de GitHub tenga el bloqueo por facturación. La APK se compila en el VPS con `android/build-in-docker.sh`.
