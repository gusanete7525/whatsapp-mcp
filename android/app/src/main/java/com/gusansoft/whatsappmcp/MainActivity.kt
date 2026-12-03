package com.gusansoft.whatsappmcp

import android.Manifest
import android.app.Activity
import android.content.ComponentName
import android.content.Intent
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.view.View
import android.view.WindowInsets
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

/** Pantalla única: vinculación, permisos, estado y permisos por conversación. Sin dependencias de UI. */
class MainActivity : Activity() {

    private lateinit var root: LinearLayout
    private val onBridge: () -> Unit = { runOnUiThread { render() } }

    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(20), dp(20), dp(20))
        }
        val scroll = ScrollView(this).apply { addView(root) }
        scroll.setOnApplyWindowInsetsListener { v, insets ->
            val (top, bottom) = if (Build.VERSION.SDK_INT >= 30) {
                val b = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.ime())
                b.top to b.bottom
            } else {
                @Suppress("DEPRECATION")
                insets.systemWindowInsetTop to insets.systemWindowInsetBottom
            }
            v.setPadding(0, top, 0, bottom)
            insets
        }
        setContentView(scroll)
    }

    override fun onResume() {
        super.onResume()
        Bridge.addListener(onBridge)
        if (Store.deviceId != null && !Store.revoked) {
            BridgeService.start(this)
            Bridge.sendStatus()
        }
        render()
    }

    override fun onPause() {
        Bridge.removeListener(onBridge)
        super.onPause()
    }

    // ---- helpers de UI ------------------------------------------------------------------
    private fun title(t: String) = TextView(this).apply {
        text = t; textSize = 22f; setTypeface(typeface, Typeface.BOLD); setPadding(0, 0, 0, dp(8))
    }

    private fun section(t: String) = TextView(this).apply {
        text = t; textSize = 17f; setTypeface(typeface, Typeface.BOLD); setPadding(0, dp(20), 0, dp(6))
    }

    private fun body(t: String) = TextView(this).apply { text = t; textSize = 14f; setPadding(0, dp(2), 0, dp(2)) }

    private fun button(t: String, onClick: () -> Unit) = Button(this).apply { text = t; setOnClickListener { onClick() } }

    private fun check(ok: Boolean, label: String, fixLabel: String?, fix: (() -> Unit)?) {
        root.addView(body((if (ok) "✅ " else "⚠️ ") + label))
        if (!ok && fix != null && fixLabel != null) root.addView(button(fixLabel, fix))
    }

    // ---- pantalla -----------------------------------------------------------------------
    private fun render() {
        root.removeAllViews()
        root.addView(title("WhatsApp MCP – Gusansoft"))
        root.addView(body("Servidor: ${Store.serverUrl}"))

        val st = Bridge.state
        val stateText = when (st) {
            Bridge.State.UNPAIRED -> "Sin vincular"
            Bridge.State.CONNECTING -> "Conectando…"
            Bridge.State.CONNECTED -> "Conectado"
            Bridge.State.DISCONNECTED -> "Desconectado (reintentando)" + (Bridge.lastError?.let { " · $it" } ?: "")
            Bridge.State.AUTH_FAILED -> "El servidor no reconoce este móvil. Vuelve a vincularlo."
            Bridge.State.REVOKED -> "Este móvil fue revocado en el servidor. Vuelve a vincularlo si quieres usarlo."
        }
        root.addView(body("Estado: $stateText"))
        if (Store.queueSize() > 0) root.addView(body("Eventos pendientes de entregar: ${Store.queueSize()}"))

        if (Store.deviceId == null || st == Bridge.State.AUTH_FAILED || st == Bridge.State.REVOKED) renderPairing()

        root.addView(section("Permisos"))
        check(Health.listenerEnabled(this), "Acceso a notificaciones (para leer WhatsApp)", "Conceder acceso") {
            val i = if (Build.VERSION.SDK_INT >= 30)
                Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS)
                    .putExtra(Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, ComponentName(this, WaListener::class.java).flattenToString())
            else Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS")
            runCatching { startActivity(i) }.onFailure { startActivity(Intent("android.settings.ACTION_NOTIFICATION_LISTENER_SETTINGS")) }
        }
        if (!Health.listenerEnabled(this)) {
            root.addView(body(
                "Si el interruptor aparece bloqueado (\"ajuste restringido\"): Ajustes → Aplicaciones → WhatsApp MCP → menú ⋮ → " +
                    "\"Permitir ajustes restringidos\", y vuelve a intentarlo."
            ))
        }
        check(Health.notificationsAllowed(this), "Notificaciones de esta app (para pedirte confirmación)", "Permitir") {
            if (Build.VERSION.SDK_INT >= 33) requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 1)
            else startActivity(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, packageName))
        }
        check(Health.batteryUnrestricted(this), "Sin restricción de batería (para no perder la conexión)", "Quitar restricción") {
            @Suppress("BatteryLife")
            val i = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName"))
            runCatching { startActivity(i) }
        }
        val wa = Health.installed(this, "com.whatsapp") || Health.installed(this, "com.whatsapp.w4b")
        check(wa, "WhatsApp instalado", null, null)

        root.addView(section("Privacidad"))
        root.addView(Switch(this).apply {
            text = "Compartir automáticamente las conversaciones nuevas (lectura)"
            isChecked = Store.shareNewConversations
            setOnCheckedChangeListener { _, c -> Store.shareNewConversations = c }
        })
        root.addView(body(
            "Responder siempre está desactivado por defecto: actívalo solo en los contactos a los que quieras que el asistente pueda escribir. " +
                "Cada envío necesita además tu confirmación."
        ))

        val convs = Store.conversations()
        root.addView(section("Conversaciones vistas (${convs.size})"))
        if (convs.isEmpty()) root.addView(body("Aparecerán aquí cuando llegue una notificación de WhatsApp."))
        for (c in convs) {
            root.addView(TextView(this).apply { text = c.title; textSize = 15f; setTypeface(typeface, Typeface.BOLD); setPadding(0, dp(10), 0, 0) })
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            val read = Switch(this).apply { text = "Leer  "; isChecked = c.read }
            val send = Switch(this).apply { text = "Responder"; isChecked = c.send; isEnabled = c.read }
            read.setOnCheckedChangeListener { _, v ->
                Store.setPolicy(c.key, v, send.isChecked && v)
                send.isEnabled = v; if (!v) send.isChecked = false
                Bridge.pushPolicy(c.key)
            }
            send.setOnCheckedChangeListener { _, v ->
                Store.setPolicy(c.key, read.isChecked, v)
                Bridge.pushPolicy(c.key)
            }
            row.addView(read); row.addView(send)
            root.addView(row)
        }

        if (Store.deviceId != null) {
            root.addView(section("Dispositivo"))
            root.addView(body("ID: ${Store.deviceId}"))
            root.addView(button("Desvincular este móvil") {
                Bridge.unpair()
                BridgeService.stop(this)
                Store.forgetConversations()
                Toast.makeText(this, "Desvinculado. Revoca también el dispositivo en el servidor.", Toast.LENGTH_LONG).show()
                root.postDelayed({ render() }, 300)
            })
        }
        root.addView(body("\nVersión ${BuildConfig.VERSION_NAME}"))
    }

    private fun renderPairing() {
        root.addView(section("Vincular con el servidor"))
        root.addView(body("En el servidor ejecuta: whatsapp-mcp-admin pair --name \"Mi móvil\" y escribe aquí el código (caduca en 10 minutos)."))
        val server = EditText(this).apply {
            setText(Store.serverUrl); inputType = InputType.TYPE_TEXT_VARIATION_URI; hint = "https://…"
        }
        val code = EditText(this).apply {
            hint = "Código de vinculación"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS
        }
        root.addView(server); root.addView(code)
        val btn = button("Vincular") {}
        btn.setOnClickListener {
            btn.isEnabled = false
            val name = (Build.MANUFACTURER + " " + Build.MODEL).trim().take(80)
            val s = server.text.toString(); val c = code.text.toString()
            Thread {
                val err = Bridge.pair(s, c, name)
                runOnUiThread {
                    btn.isEnabled = true
                    if (err != null) Toast.makeText(this, err, Toast.LENGTH_LONG).show()
                    else {
                        Toast.makeText(this, "Vinculado", Toast.LENGTH_SHORT).show()
                        BridgeService.start(this)
                        render()
                    }
                }
            }.start()
        }
        root.addView(btn)
        root.addView(View(this).apply { minimumHeight = dp(8) })
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        render()
    }
}
