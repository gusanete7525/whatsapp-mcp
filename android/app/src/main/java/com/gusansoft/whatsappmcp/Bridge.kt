package com.gusansoft.whatsappmcp

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.os.Handler
import android.os.HandlerThread
import android.util.Log
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.UUID
import java.util.concurrent.TimeUnit
import kotlin.math.min
import kotlin.random.Random

/**
 * Canal saliente con el servidor (wss://…/device/ws). Autenticación por reto firmado con la
 * clave del Keystore; reconexión automática con espera exponencial; cola persistente de
 * eventos que se reenvía hasta que el servidor confirma su recepción (ack).
 */
object Bridge {
    private const val TAG = "WmcpBridge"
    const val PROTOCOL = 1

    enum class State { UNPAIRED, DISCONNECTED, CONNECTING, CONNECTED, AUTH_FAILED, REVOKED }

    private lateinit var app: Context
    private val thread = HandlerThread("wmcp-bridge").apply { start() }
    val handler = Handler(thread.looper)

    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(0, TimeUnit.SECONDS)
        .pingInterval(30, TimeUnit.SECONDS)
        .build()

    @Volatile var state: State = State.DISCONNECTED
        private set
    @Volatile var lastError: String? = null
        private set
    @Volatile private var ws: WebSocket? = null
    @Volatile private var running = false
    private var attempt = 0
    private val listeners = mutableSetOf<() -> Unit>()

    fun init(ctx: Context) {
        app = ctx.applicationContext
        state = if (Store.deviceId == null) State.UNPAIRED else if (Store.revoked) State.REVOKED else State.DISCONNECTED
        val cm = app.getSystemService(ConnectivityManager::class.java)
        cm?.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
            override fun onAvailable(network: Network) {
                handler.post { if (running && state != State.CONNECTED && state != State.CONNECTING) reconnectNow() }
            }
        })
    }

    fun addListener(l: () -> Unit) = synchronized(listeners) { listeners.add(l) }
    fun removeListener(l: () -> Unit) = synchronized(listeners) { listeners.remove(l) }
    private fun changed() {
        val copy = synchronized(listeners) { listeners.toList() }
        copy.forEach { runCatching { it() } }
        BridgeService.refresh(app)
    }

    private fun setState(s: State, err: String? = null) {
        state = s
        lastError = err
        changed()
    }

    // ---- ciclo de vida ----------------------------------------------------------------------
    fun start() = handler.post {
        if (Store.deviceId == null) { setState(State.UNPAIRED); return@post }
        if (Store.revoked) { setState(State.REVOKED); return@post }
        running = true
        if (ws == null) connect()
    }

    fun stop() = handler.post {
        running = false
        handler.removeCallbacksAndMessages(RECONNECT)
        ws?.close(1000, "stop")
        ws = null
        setState(if (Store.deviceId == null) State.UNPAIRED else State.DISCONNECTED)
    }

    private val RECONNECT = Any()

    private fun reconnectNow() {
        handler.removeCallbacksAndMessages(RECONNECT)
        ws?.cancel()
        ws = null
        attempt = 0
        connect()
    }

    private fun scheduleReconnect() {
        if (!running) return
        attempt++
        val delay = min(60_000L, 1_000L shl min(attempt, 6)) + Random.nextLong(0, 1_000)
        handler.postAtTime({ if (running && ws == null) connect() }, RECONNECT, android.os.SystemClock.uptimeMillis() + delay)
    }

    private fun connect() {
        val deviceId = Store.deviceId ?: return
        val url = Store.serverUrl.replaceFirst("https://", "wss://") + "/device/ws"
        setState(State.CONNECTING)
        val req = Request.Builder().url(url).build()
        ws = http.newWebSocket(req, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                handler.post { if (webSocket === ws) onServerMessage(webSocket, deviceId, text) }
            }

            override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                webSocket.close(1000, null)
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) {
                handler.post { onDisconnected(webSocket, code, null) }
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                handler.post { onDisconnected(webSocket, response?.code ?: -1, t.javaClass.simpleName) }
            }
        })
    }

    private fun onDisconnected(socket: WebSocket, code: Int, err: String?) {
        if (socket !== ws) return
        ws = null
        when {
            state == State.REVOKED || state == State.AUTH_FAILED -> { running = false; changed() }
            code == 4003 -> { Store.revoked = true; running = false; setState(State.REVOKED) }
            else -> { setState(State.DISCONNECTED, err ?: "code $code"); scheduleReconnect() }
        }
    }

    private fun onServerMessage(socket: WebSocket, deviceId: String, text: String) {
        val m = try { JSONObject(text) } catch (e: Exception) { return }
        when (m.optString("type")) {
            "challenge" -> {
                val nonce = m.optString("nonce")
                val sig = try { DeviceKey.sign("whatsapp-mcp-ws|$nonce|$deviceId") } catch (e: Exception) {
                    Log.w(TAG, "No se pudo firmar: ${e.javaClass.simpleName}")
                    setState(State.AUTH_FAILED, "keystore"); socket.close(1000, null); return
                }
                socket.send(JSONObject().put("type", "auth").put("device_id", deviceId).put("signature", sig).put("protocol", PROTOCOL).toString())
            }
            "ready" -> {
                attempt = 0
                setState(State.CONNECTED)
                Store.pending().forEach { socket.send(it.toString()) }
                sendStatus()
                WaListener.instance?.sendSnapshot()
                pushAllPolicies()
            }
            "auth_failed" -> setState(State.AUTH_FAILED, "auth_failed")
            "revoked" -> { Store.revoked = true; setState(State.REVOKED) }
            "ack" -> Store.ack(m.optString("event_id"))
            "ping" -> socket.send(JSONObject().put("type", "pong").put("t", m.opt("t")).toString())
            "confirm_request" -> Notifs.showConfirm(app, m)
            "send_reply" -> Replies.execute(app, m)
            "cancel_reply" -> Replies.cancel(app, m.optString("reply_id"))
            "open_chat" -> Notifs.showOpenChat(app, m)
        }
    }

    // ---- eventos hacia el servidor ----------------------------------------------------------
    /** Encola un evento (persistente) y lo envía si hay conexión. El servidor responde con ack. */
    fun emit(type: String, fields: JSONObject = JSONObject()) {
        if (Store.deviceId == null || Store.revoked) return
        fields.put("type", type).put("event_id", UUID.randomUUID().toString())
        Store.enqueue(fields)
        handler.post { if (state == State.CONNECTED) ws?.send(fields.toString()) }
    }

    fun sendStatus() {
        emit("status", Health.snapshot(app).put("queued_events", Store.queueSize()))
    }

    fun pushPolicy(key: String) {
        val c = Store.conversation(key) ?: return
        emit("contact_policy", JSONObject().put("conversation_key", key).put("allow_read", c.read).put("allow_send", c.send))
    }

    private fun pushAllPolicies() {
        Store.conversations().forEach { pushPolicy(it.key) }
    }

    // ---- emparejamiento -----------------------------------------------------------------------
    /** Ejecutar fuera del hilo principal. Devuelve null si va bien o un mensaje de error. */
    fun pair(server: String, code: String, name: String): String? {
        val base = server.trim().trimEnd('/')
        if (!base.startsWith("https://")) return "La dirección del servidor debe empezar por https://"
        return try {
            val pub = DeviceKey.create()
            val body = JSONObject().put("code", code.trim()).put("name", name).put("public_key", pub).toString()
            val req = Request.Builder().url("$base/device/pair")
                .post(body.toRequestBody("application/json".toMediaType())).build()
            http.newCall(req).execute().use { r ->
                val txt = r.body?.string() ?: ""
                if (!r.isSuccessful) {
                    DeviceKey.delete()
                    return if (r.code == 403) "Código no válido o caducado" else "El servidor respondió ${r.code}"
                }
                val id = JSONObject(txt).getString("device_id")
                Store.serverUrl = base
                Store.resetPairing()
                Store.deviceId = id
                null
            }
        } catch (e: Exception) {
            "No se pudo contactar con el servidor (${e.javaClass.simpleName})"
        }
    }

    fun unpair() {
        stop()
        handler.post {
            DeviceKey.delete()
            Store.resetPairing()
            setState(State.UNPAIRED)
        }
    }
}
