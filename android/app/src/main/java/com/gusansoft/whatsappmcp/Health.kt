package com.gusansoft.whatsappmcp

import android.Manifest
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.PowerManager
import org.json.JSONObject

/** Estado de permisos y del sistema, para la pantalla principal y para whatsapp_get_status. */
object Health {
    fun listenerEnabled(ctx: Context): Boolean {
        val cn = ComponentName(ctx, WaListener::class.java)
        if (Build.VERSION.SDK_INT >= 27) {
            return ctx.getSystemService(NotificationManager::class.java).isNotificationListenerAccessGranted(cn)
        }
        val flat = android.provider.Settings.Secure.getString(ctx.contentResolver, "enabled_notification_listeners") ?: return false
        return flat.split(':').any { ComponentName.unflattenFromString(it) == cn }
    }

    fun notificationsAllowed(ctx: Context): Boolean =
        if (Build.VERSION.SDK_INT >= 33)
            ctx.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED
        else ctx.getSystemService(NotificationManager::class.java).areNotificationsEnabled()

    fun batteryUnrestricted(ctx: Context): Boolean =
        ctx.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(ctx.packageName)

    fun installed(ctx: Context, pkg: String): Boolean = try {
        ctx.packageManager.getPackageInfo(pkg, 0); true
    } catch (e: PackageManager.NameNotFoundException) { false }

    fun snapshot(ctx: Context): JSONObject = JSONObject()
        .put("app_version", BuildConfig.VERSION_NAME)
        .put("android_sdk", Build.VERSION.SDK_INT)
        .put("listener_enabled", listenerEnabled(ctx))
        .put("listener_connected", WaListener.instance != null)
        .put("notifications_permission", notificationsAllowed(ctx))
        .put("battery_optimization_ignored", batteryUnrestricted(ctx))
        .put("whatsapp_installed", installed(ctx, "com.whatsapp"))
        .put("whatsapp_business_installed", installed(ctx, "com.whatsapp.w4b"))
        .put("screen_on", ctx.getSystemService(PowerManager::class.java).isInteractive)
}
