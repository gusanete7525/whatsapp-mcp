package com.gusansoft.whatsappmcp

import android.app.Notification
import android.app.PendingIntent
import android.app.Person
import android.content.ComponentName
import android.os.Build
import android.os.Bundle
import android.os.Parcelable
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONArray
import org.json.JSONObject
import java.util.concurrent.ConcurrentHashMap

/**
 * Lee las notificaciones de WhatsApp y WhatsApp Business que Android ya muestra al usuario.
 * No abre WhatsApp, no lee su base de datos y no automatiza su interfaz: solo usa la API
 * pública de notificaciones y la acción "Responder" (RemoteInput) que la propia WhatsApp ofrece.
 */
class WaListener : NotificationListenerService() {

    companion object {
        val PACKAGES = setOf("com.whatsapp", "com.whatsapp.w4b")

        @Volatile var instance: WaListener? = null
            private set

        /** Acción "Responder" vigente por conversación (solo en memoria; caduca con la notificación). */
        val replyActions = ConcurrentHashMap<String, Notification.Action>()
        /** Intent que abre la conversación (el que usa la propia notificación). */
        val contentIntents = ConcurrentHashMap<String, PendingIntent>()

        fun conversationKey(sbn: StatusBarNotification): String? {
            val n = sbn.notification
            val ex = n.extras
            val shortcut = if (Build.VERSION.SDK_INT >= 26) n.shortcutId else null
            return shortcut?.takeIf { it.isNotBlank() }
                ?: sbn.tag?.takeIf { it.isNotBlank() }
                ?: ex.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)?.toString()
                ?: ex.getCharSequence(Notification.EXTRA_TITLE)?.toString()
        }

        fun findReplyAction(n: Notification): Notification.Action? {
            val direct = n.actions?.firstOrNull { a -> a.remoteInputs?.any { it.allowFreeFormInput } == true }
            if (direct != null) return direct
            return Notification.WearableExtender(n).actions.firstOrNull { a ->
                a.remoteInputs?.any { it.allowFreeFormInput } == true
            }
        }

        fun isSummary(sbn: StatusBarNotification) =
            (sbn.notification.flags and Notification.FLAG_GROUP_SUMMARY) != 0
    }

    override fun onListenerConnected() {
        instance = this
        Bridge.sendStatus()
        sendSnapshot()
    }

    override fun onListenerDisconnected() {
        instance = null
        Bridge.sendStatus()
        requestRebind(ComponentName(this, WaListener::class.java))
    }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        if (sbn.packageName !in PACKAGES || isSummary(sbn)) return
        try {
            handlePosted(sbn)
        } catch (e: Exception) {
            // Nunca registrar el contenido; solo el tipo de error.
            android.util.Log.w("WmcpListener", "Notificación no procesada: ${e.javaClass.simpleName}")
        }
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification) {
        if (sbn.packageName !in PACKAGES || isSummary(sbn)) return
        val key = conversationKey(sbn) ?: return
        replyActions.remove(key)
        val c = Store.conversation(key)
        if (c != null && c.read) {
            Bridge.emit("notification_removed", JSONObject().put("conversation_key", key))
        }
    }

    private fun handlePosted(sbn: StatusBarNotification) {
        val n = sbn.notification
        val ex = n.extras
        val key = conversationKey(sbn) ?: return
        val isGroup = if (Build.VERSION.SDK_INT >= 28) ex.getBoolean(Notification.EXTRA_IS_GROUP_CONVERSATION) else false
        val title = (ex.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)
            ?: ex.getCharSequence(Notification.EXTRA_TITLE))?.toString() ?: key

        val action = findReplyAction(n)
        if (action != null) replyActions[key] = action else replyActions.remove(key)
        n.contentIntent?.let { contentIntents[key] = it }

        val conv = Store.touchConversation(key, title)
        if (!conv.read) return // Excluida en el móvil: no sale nada del teléfono.

        val messages = JSONArray()
        @Suppress("DEPRECATION")
        val arr: Array<Parcelable>? = ex.getParcelableArray(Notification.EXTRA_MESSAGES)
        if (arr != null && arr.isNotEmpty()) {
            for (p in arr.takeLast(50)) {
                val b = p as? Bundle ?: continue
                messages.put(messageJson(b))
            }
        } else {
            val text = ex.getCharSequence(Notification.EXTRA_TEXT)?.toString()
            if (text != null) {
                messages.put(
                    JSONObject().put("text", text).put("timestamp_ms", sbn.postTime)
                        .put("sender", if (isGroup) JSONObject.NULL else title).put("is_self", false).put("kind", "text")
                )
            }
        }

        Bridge.emit(
            "notification",
            JSONObject()
                .put("package", sbn.packageName)
                .put("conversation_key", key)
                .put("title", title)
                .put("is_group", isGroup)
                .put("has_reply_action", action != null)
                .put("posted_at_ms", sbn.postTime)
                .put("messages", messages)
        )
    }

    private fun messageJson(b: Bundle): JSONObject {
        val text = b.getCharSequence("text")?.toString()
        val time = b.getLong("time")
        var sender: String? = null
        if (Build.VERSION.SDK_INT >= 28) {
            @Suppress("DEPRECATION")
            val person = b.getParcelable<Person>("sender_person")
            sender = person?.name?.toString()
        }
        if (sender == null) sender = b.getCharSequence("sender")?.toString()
        val hasMedia = b.getString("type") != null
        return JSONObject()
            .put("text", text ?: JSONObject.NULL)
            .put("timestamp_ms", time)
            .put("sender", sender ?: JSONObject.NULL)
            // En MessagingStyle, un mensaje sin remitente es del propio usuario.
            .put("is_self", sender == null)
            .put("kind", if (hasMedia) "media" else "text")
    }

    /** Envía qué conversaciones tienen ahora una notificación activa (y con acción de respuesta). */
    fun sendSnapshot() {
        val items = JSONArray()
        val sbns = try { activeNotifications } catch (e: Exception) { null } ?: return
        val seen = HashSet<String>()
        for (sbn in sbns) {
            if (sbn.packageName !in PACKAGES || isSummary(sbn)) continue
            val key = conversationKey(sbn) ?: continue
            val action = findReplyAction(sbn.notification)
            if (action != null) replyActions[key] = action
            sbn.notification.contentIntent?.let { contentIntents[key] = it }
            seen.add(key)
            val c = Store.conversation(key)
            if (c != null && c.read) items.put(JSONObject().put("conversation_key", key).put("has_reply_action", action != null))
        }
        replyActions.keys.retainAll(seen)
        Bridge.emit("active_notifications", JSONObject().put("items", items))
    }
}
