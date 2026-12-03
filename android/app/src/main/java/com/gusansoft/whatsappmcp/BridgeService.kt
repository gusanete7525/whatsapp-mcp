package com.gusansoft.whatsappmcp

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/** Servicio en primer plano que mantiene viva la conexión con el servidor. */
class BridgeService : Service() {
    companion object {
        @Volatile private var running = false

        fun start(ctx: Context) {
            ctx.startForegroundService(Intent(ctx, BridgeService::class.java))
        }

        fun stop(ctx: Context) {
            ctx.stopService(Intent(ctx, BridgeService::class.java))
        }

        fun refresh(ctx: Context) {
            if (!running) return
            ctx.getSystemService(NotificationManager::class.java).notify(Notifs.ID_BRIDGE, build(ctx))
        }

        private fun build(ctx: Context): Notification {
            val text = when (Bridge.state) {
                Bridge.State.CONNECTED -> "Conectado al servidor"
                Bridge.State.CONNECTING -> "Conectando…"
                Bridge.State.DISCONNECTED -> "Sin conexión; reintentando"
                Bridge.State.AUTH_FAILED -> "El servidor rechazó el dispositivo; vuelve a vincularlo"
                Bridge.State.REVOKED -> "Dispositivo revocado en el servidor"
                Bridge.State.UNPAIRED -> "Sin vincular"
            }
            val open = PendingIntent.getActivity(
                ctx, 0, Intent(ctx, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
            )
            return Notification.Builder(ctx, Notifs.CH_BRIDGE)
                .setSmallIcon(R.drawable.ic_notify)
                .setContentTitle("WhatsApp MCP")
                .setContentText(text)
                .setContentIntent(open)
                .setOngoing(true)
                .build()
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        running = true
        val n = build(this)
        if (Build.VERSION.SDK_INT >= 34) {
            startForeground(Notifs.ID_BRIDGE, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(Notifs.ID_BRIDGE, n)
        }
        Bridge.start()
        return START_STICKY
    }

    override fun onDestroy() {
        running = false
        Bridge.stop()
        super.onDestroy()
    }
}
