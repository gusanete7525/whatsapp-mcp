package com.gusansoft.whatsappmcp

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.os.Build
import org.json.JSONObject

object Notifs {
    const val CH_BRIDGE = "bridge"
    const val CH_CONFIRM = "confirm"
    const val CH_OPEN = "open_chat"
    const val ID_BRIDGE = 1

    fun createChannels(ctx: Context) {
        val nm = ctx.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(
            NotificationChannel(CH_BRIDGE, "Estado del puente", NotificationManager.IMPORTANCE_MIN).apply {
                description = "Aviso permanente mientras el puente está activo"
                setShowBadge(false)
            }
        )
        nm.createNotificationChannel(
            NotificationChannel(CH_CONFIRM, "Confirmar envíos", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Te pide confirmación antes de enviar una respuesta preparada por el asistente"
                lockscreenVisibility = Notification.VISIBILITY_PRIVATE
            }
        )
        nm.createNotificationChannel(
            NotificationChannel(CH_OPEN, "Abrir conversación", NotificationManager.IMPORTANCE_HIGH).apply {
                description = "Avisos para abrir un chat de WhatsApp pedidos por el asistente"
            }
        )
    }

    private fun notifId(replyId: String) = 1000 + (replyId.hashCode() and 0x3fffffff) % 100000

    fun showConfirm(ctx: Context, m: JSONObject) {
        val replyId = m.optString("reply_id")
        val text = m.optString("text")
        val hash = m.optString("text_sha256")
        val recipient = m.optString("recipient").ifEmpty { "(desconocido)" }
        if (replyId.isEmpty() || Replies.sha256(text) != hash) return
        if (Store.handledOutcome(replyId) != null) return

        fun action(approve: Boolean, label: String, req: Int): Notification.Action {
            val i = Intent(ctx, ActionReceiver::class.java)
                .setAction(if (approve) ActionReceiver.ACTION_APPROVE else ActionReceiver.ACTION_DECLINE)
                .putExtra("reply_id", replyId).putExtra("text_sha256", hash)
            val pi = PendingIntent.getBroadcast(ctx, req, i, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
            val b = Notification.Action.Builder(null, label, pi)
            // Enviar exige desbloquear el móvil (Android 12+).
            if (approve && Build.VERSION.SDK_INT >= 31) b.setAuthenticationRequired(true)
            return b.build()
        }

        val id = notifId(replyId)
        val expiresMs = (m.optDouble("expires_at", 0.0) * 1000).toLong()
        val b = Notification.Builder(ctx, CH_CONFIRM)
            .setSmallIcon(R.drawable.ic_notify)
            .setContentTitle("¿Enviar a $recipient?")
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText("Para: $recipient\n\n$text"))
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setPublicVersion(
                Notification.Builder(ctx, CH_CONFIRM).setSmallIcon(R.drawable.ic_notify)
                    .setContentTitle("Confirmación de envío pendiente").build()
            )
            .setAutoCancel(false)
            .setOngoing(true)
            .addAction(action(true, "Enviar", id * 2))
            .addAction(action(false, "Cancelar", id * 2 + 1))
        if (expiresMs > System.currentTimeMillis()) b.setTimeoutAfter(expiresMs - System.currentTimeMillis())
        ctx.getSystemService(NotificationManager::class.java).notify(id, b.build())
    }

    fun dismissConfirm(ctx: Context, replyId: String) {
        ctx.getSystemService(NotificationManager::class.java).cancel(notifId(replyId))
    }

    fun showOpenChat(ctx: Context, m: JSONObject) {
        val key = m.optString("conversation_key")
        val title = m.optString("title").ifEmpty { key }
        val conv = Store.conversation(key)
        val target: PendingIntent? = WaListener.contentIntents[key] ?: run {
            val pkg = listOf("com.whatsapp", "com.whatsapp.w4b").firstOrNull { Health.installed(ctx, it) }
            pkg?.let { p ->
                ctx.packageManager.getLaunchIntentForPackage(p)?.let { li ->
                    PendingIntent.getActivity(ctx, 7, li, PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
                }
            }
        }
        val outcome = if (conv == null || !conv.read) {
            "not_allowed"
        } else if (target == null) {
            "whatsapp_not_found"
        } else {
            val exact = WaListener.contentIntents.containsKey(key)
            val n = Notification.Builder(ctx, CH_OPEN)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("Abrir chat: $title")
                .setContentText(if (exact) "Toca para abrir la conversación en WhatsApp" else "Toca para abrir WhatsApp")
                .setContentIntent(target)
                .setAutoCancel(true)
                .setTimeoutAfter(10 * 60 * 1000L)
                .build()
            ctx.getSystemService(NotificationManager::class.java).notify(900, n)
            if (exact) "notified_exact" else "notified_app_only"
        }
        Bridge.emit("open_chat_result", JSONObject().put("request_id", m.optString("request_id")).put("outcome", outcome))
    }
}
