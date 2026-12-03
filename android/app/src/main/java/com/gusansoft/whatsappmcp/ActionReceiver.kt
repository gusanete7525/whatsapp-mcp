package com.gusansoft.whatsappmcp

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Recibe "Enviar"/"Cancelar" de la notificación de confirmación (receptor no exportado). */
class ActionReceiver : BroadcastReceiver() {
    companion object {
        const val ACTION_APPROVE = "com.gusansoft.whatsappmcp.APPROVE"
        const val ACTION_DECLINE = "com.gusansoft.whatsappmcp.DECLINE"
    }

    override fun onReceive(ctx: Context, intent: Intent) {
        val replyId = intent.getStringExtra("reply_id") ?: return
        val hash = intent.getStringExtra("text_sha256") ?: return
        when (intent.action) {
            ACTION_APPROVE -> Replies.confirm(replyId, true, hash)
            ACTION_DECLINE -> Replies.confirm(replyId, false, hash)
            else -> return
        }
        Notifs.dismissConfirm(ctx, replyId)
    }
}
