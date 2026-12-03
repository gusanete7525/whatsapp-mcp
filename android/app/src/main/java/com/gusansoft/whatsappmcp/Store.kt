package com.gusansoft.whatsappmcp

import android.content.Context
import android.content.SharedPreferences
import org.json.JSONArray
import org.json.JSONObject

/**
 * Estado local mínimo. No guarda credenciales de WhatsApp ni el contenido de los mensajes:
 * solo la configuración, la política por conversación, los resultados de respuestas ya
 * ejecutadas (para no repetirlas) y la cola de eventos pendientes de confirmar por el servidor.
 * La clave privada del dispositivo vive en el Android Keystore (ver DeviceKey).
 */
object Store {
    const val DEFAULT_SERVER = "https://whatsapp-mcp.gusansoft.com"
    private const val MAX_QUEUE = 500
    private const val MAX_HANDLED = 500

    private lateinit var p: SharedPreferences
    private val lock = Any()

    fun init(ctx: Context) {
        p = ctx.getSharedPreferences("wmcp", Context.MODE_PRIVATE)
    }

    var serverUrl: String
        get() = p.getString("server", DEFAULT_SERVER) ?: DEFAULT_SERVER
        set(v) = p.edit().putString("server", v.trimEnd('/')).apply()

    var deviceId: String?
        get() = p.getString("device_id", null)
        set(v) = p.edit().putString("device_id", v).apply()

    var revoked: Boolean
        get() = p.getBoolean("revoked", false)
        set(v) = p.edit().putBoolean("revoked", v).apply()

    /** Si es false, las conversaciones nuevas no se envían al servidor hasta que el usuario las autorice. */
    var shareNewConversations: Boolean
        get() = p.getBoolean("share_new", true)
        set(v) = p.edit().putBoolean("share_new", v).apply()

    // ---- conversaciones conocidas y política local --------------------------------------
    data class Conv(val key: String, val title: String, val read: Boolean, val send: Boolean, val lastSeen: Long)

    private fun convs(): JSONObject = JSONObject(p.getString("convs", "{}") ?: "{}")

    fun conversations(): List<Conv> = synchronized(lock) {
        val o = convs()
        o.keys().asSequence().map { k ->
            val c = o.getJSONObject(k)
            Conv(k, c.optString("title"), c.optBoolean("read", true), c.optBoolean("send", false), c.optLong("seen"))
        }.sortedByDescending { it.lastSeen }.toList()
    }

    /** Registra la conversación y devuelve si está permitido compartirla. */
    fun touchConversation(key: String, title: String): Conv = synchronized(lock) {
        val o = convs()
        val c = o.optJSONObject(key) ?: JSONObject().put("read", shareNewConversations).put("send", false)
        c.put("title", title).put("seen", System.currentTimeMillis())
        o.put(key, c)
        // Límite para no crecer sin fin.
        if (o.length() > 400) {
            val oldest = o.keys().asSequence().minByOrNull { o.getJSONObject(it).optLong("seen") }
            if (oldest != null && oldest != key) o.remove(oldest)
        }
        p.edit().putString("convs", o.toString()).apply()
        Conv(key, title, c.optBoolean("read", true), c.optBoolean("send", false), c.optLong("seen"))
    }

    fun conversation(key: String): Conv? = synchronized(lock) {
        val c = convs().optJSONObject(key) ?: return null
        Conv(key, c.optString("title"), c.optBoolean("read", true), c.optBoolean("send", false), c.optLong("seen"))
    }

    fun setPolicy(key: String, read: Boolean, send: Boolean) = synchronized(lock) {
        val o = convs()
        val c = o.optJSONObject(key) ?: JSONObject().put("title", key)
        c.put("read", read).put("send", send && read)
        o.put(key, c)
        p.edit().putString("convs", o.toString()).apply()
    }

    fun forgetConversations() = synchronized(lock) { p.edit().remove("convs").apply() }

    // ---- respuestas ya gestionadas (idempotencia) ---------------------------------------
    fun handledOutcome(replyId: String): String? = synchronized(lock) {
        JSONObject(p.getString("handled", "{}") ?: "{}").optJSONObject(replyId)?.optString("outcome")
    }

    fun markHandled(replyId: String, outcome: String) = synchronized(lock) {
        val o = JSONObject(p.getString("handled", "{}") ?: "{}")
        o.put(replyId, JSONObject().put("outcome", outcome).put("t", System.currentTimeMillis()))
        while (o.length() > MAX_HANDLED) {
            val oldest = o.keys().asSequence().minByOrNull { o.getJSONObject(it).optLong("t") } ?: break
            o.remove(oldest)
        }
        p.edit().putString("handled", o.toString()).apply()
    }

    // ---- cola de eventos ------------------------------------------------------------------
    fun enqueue(event: JSONObject) = synchronized(lock) {
        val q = JSONArray(p.getString("queue", "[]") ?: "[]")
        q.put(event)
        val trimmed = if (q.length() > MAX_QUEUE) {
            val n = JSONArray()
            for (i in q.length() - MAX_QUEUE until q.length()) n.put(q.get(i))
            n
        } else q
        p.edit().putString("queue", trimmed.toString()).apply()
    }

    fun ack(eventId: String) = synchronized(lock) {
        val q = JSONArray(p.getString("queue", "[]") ?: "[]")
        val n = JSONArray()
        for (i in 0 until q.length()) {
            val e = q.getJSONObject(i)
            if (e.optString("event_id") != eventId) n.put(e)
        }
        p.edit().putString("queue", n.toString()).apply()
    }

    fun pending(): List<JSONObject> = synchronized(lock) {
        val q = JSONArray(p.getString("queue", "[]") ?: "[]")
        (0 until q.length()).map { q.getJSONObject(it) }
    }

    fun queueSize(): Int = synchronized(lock) { JSONArray(p.getString("queue", "[]") ?: "[]").length() }

    fun resetPairing() = synchronized(lock) {
        p.edit().remove("device_id").remove("queue").remove("handled").putBoolean("revoked", false).apply()
    }
}
