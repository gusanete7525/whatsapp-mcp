package com.gusansoft.whatsappmcp

import android.app.PendingIntent
import android.app.RemoteInput
import android.content.Context
import android.content.Intent
import android.os.Bundle
import org.json.JSONObject
import java.security.MessageDigest

/**
 * Ejecuta una respuesta ya autorizada usando la acción "Responder" de la notificación de WhatsApp
 * (la misma que se usa desde la persiana o un reloj). Idempotente por reply_id.
 */
object Replies {
    fun sha256(text: String): String =
        MessageDigest.getInstance("SHA-256").digest(text.toByteArray(Charsets.UTF_8)).joinToString("") { "%02x".format(it) }

    private fun result(replyId: String, outcome: String, detail: String? = null) {
        val o = JSONObject().put("reply_id", replyId).put("outcome", outcome)
        if (detail != null) o.put("detail", detail)
        Bridge.emit("reply_result", o)
    }

    fun execute(ctx: Context, m: JSONObject) {
        val replyId = m.optString("reply_id")
        val key = m.optString("conversation_key")
        val text = m.optString("text")
        if (replyId.isEmpty()) return

        // Ya se gestionó (p. ej. reenvío tras reconexión): se repite el resultado, nunca el envío.
        Store.handledOutcome(replyId)?.let { result(replyId, it, "already_handled"); return }

        if (sha256(text) != m.optString("text_sha256")) {
            Store.markHandled(replyId, "error"); result(replyId, "error", "text_hash_mismatch"); return
        }
        val conv = Store.conversation(key)
        if (conv == null || !conv.send) {
            Store.markHandled(replyId, "error"); result(replyId, "error", "send_not_allowed_on_device"); return
        }
        val action = WaListener.replyActions[key]
        val inputs = action?.remoteInputs?.filter { it.allowFreeFormInput }
        if (action == null || inputs.isNullOrEmpty()) {
            Store.markHandled(replyId, "no_reply_action"); result(replyId, "no_reply_action"); return
        }
        try {
            val intent = Intent()
            val results = Bundle()
            for (ri in inputs) results.putCharSequence(ri.resultKey, text)
            RemoteInput.addResultsToIntent(inputs.toTypedArray(), intent, results)
            RemoteInput.setResultsSource(intent, RemoteInput.SOURCE_FREE_FORM_INPUT)
            // Se marca antes de enviar: si el proceso muere a mitad, nunca se reenvía dos veces.
            Store.markHandled(replyId, "executed")
            action.actionIntent.send(ctx, 0, intent)
            Notifs.dismissConfirm(ctx, replyId)
            result(replyId, "executed", "remote_input_sent")
        } catch (e: PendingIntent.CanceledException) {
            WaListener.replyActions.remove(key)
            Store.markHandled(replyId, "no_reply_action")
            result(replyId, "no_reply_action", "pending_intent_cancelled")
        } catch (e: Exception) {
            Store.markHandled(replyId, "error")
            result(replyId, "error", "send_failed_" + e.javaClass.simpleName)
        }
    }

    fun cancel(ctx: Context, replyId: String) {
        if (replyId.isEmpty()) return
        Notifs.dismissConfirm(ctx, replyId)
        val prev = Store.handledOutcome(replyId)
        if (prev != null) { result(replyId, prev, "already_handled"); return }
        Store.markHandled(replyId, "cancelled")
        result(replyId, "cancelled")
    }

    /** Respuesta del usuario a la petición de confirmación mostrada en el móvil. */
    fun confirm(replyId: String, approved: Boolean, textSha256: String) {
        Bridge.emit(
            "confirmation",
            JSONObject().put("reply_id", replyId).put("approved", approved).put("text_sha256", textSha256)
        )
    }
}
