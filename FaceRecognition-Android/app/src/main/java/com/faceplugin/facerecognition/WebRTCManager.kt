package com.faceplugin.facerecognition

import android.content.Context
import android.content.Intent
import android.graphics.Bitmap
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import io.socket.client.Socket
import io.socket.emitter.Emitter
import org.json.JSONArray
import org.json.JSONObject
import org.webrtc.*
import java.nio.ByteBuffer
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

/** Publishes the attendance camera to one server-authorised browser session. */
class WebRTCManager(
    private val context: Context,
    private val socket: Socket,
    private val vendorId: Int,
    private val deviceId: String
) {
    private val tag = "WebRTCManager"
    private var peerConnectionFactory: PeerConnectionFactory? = null
    private var peerConnection: PeerConnection? = null
    private var videoSource: VideoSource? = null
    private var videoTrack: VideoTrack? = null
    private val eglBase: EglBase = EglBase.create()
    private var activeSessionId: String? = null
    private var iceServers: List<PeerConnection.IceServer> = defaultIceServers()
    private val pendingCandidates = CopyOnWriteArrayList<IceCandidate>()
    @Volatile private var remoteDescriptionReady = false
    private val expiryHandler = Handler(Looper.getMainLooper())
    private val expiryRunnable = Runnable { closeSession(true, "session_expired") }

    private val connectListener = Emitter.Listener { registerDevice() }
    private val requestListener = Emitter.Listener { args ->
        val data = args.firstOrNull() as? JSONObject ?: return@Listener
        if (data.optInt("vendor_id", -1) != vendorId || data.optString("device_id") != deviceId) return@Listener
        val sessionId = data.optString("session_id").trim()
        if (sessionId.isEmpty()) return@Listener
        synchronized(this) {
            if (activeSessionId != null && activeSessionId != sessionId) {
                respond(sessionId, false, "device_busy")
                return@Listener
            }
            activeSessionId = sessionId
            iceServers = parseIceServers(data.optJSONArray("ice_servers"))
            expiryHandler.removeCallbacks(expiryRunnable)
            val duration = data.optLong("max_duration_seconds", 120L).coerceIn(30L, 600L)
            expiryHandler.postDelayed(expiryRunnable, duration * 1000L + 5000L)
            if (!startLiveIndicator()) {
                respond(sessionId, false, "privacy_indicator_unavailable")
                closeSession(false, "privacy_indicator_unavailable")
                return@Listener
            }
            respond(sessionId, true, null)
        }
    }
    private val signalListener = Emitter.Listener { args ->
        val data = args.firstOrNull() as? JSONObject ?: return@Listener
        val sessionId = data.optString("session_id")
        if (sessionId.isEmpty() || sessionId != activeSessionId) return@Listener
        val signal = data.optJSONObject("signal") ?: return@Listener
        when (data.optString("type")) {
            "offer" -> handleOffer(sessionId, signal)
            "candidate" -> handleCandidate(signal)
        }
    }
    private val statusListener = Emitter.Listener { args ->
        val data = args.firstOrNull() as? JSONObject ?: return@Listener
        if (data.optString("session_id") != activeSessionId) return@Listener
        when (data.optString("status")) {
            "ended", "rejected", "failed" -> closeSession(false, data.optString("reason", "ended"))
        }
    }

    private var yBuffer: ByteBuffer? = null
    private var uBuffer: ByteBuffer? = null
    private var vBuffer: ByteBuffer? = null
    private var argbBuffer: IntArray? = null
    private var lastWidth = 0
    private var lastHeight = 0
    private val frameExecutor = Executors.newSingleThreadExecutor()
    private val frameBusy = AtomicBoolean(false)
    @Volatile private var lastFrameQueuedAt = 0L

    init { initWebRTC() }

    private fun initWebRTC() {
        PeerConnectionFactory.initialize(
            PeerConnectionFactory.InitializationOptions.builder(context)
                .setEnableInternalTracer(false)
                .createInitializationOptions()
        )
        peerConnectionFactory = PeerConnectionFactory.builder()
            .setVideoEncoderFactory(DefaultVideoEncoderFactory(eglBase.eglBaseContext, true, true))
            .setVideoDecoderFactory(DefaultVideoDecoderFactory(eglBase.eglBaseContext))
            .createPeerConnectionFactory()
        videoSource = peerConnectionFactory?.createVideoSource(false)
        videoTrack = peerConnectionFactory?.createVideoTrack("tapinx-camera", videoSource)
        videoTrack?.setEnabled(true)

        socket.on(Socket.EVENT_CONNECT, connectListener)
        socket.on("live_feed_requested", requestListener)
        socket.on("live_feed_signal", signalListener)
        socket.on("live_feed_status", statusListener)
        if (socket.connected()) registerDevice()
    }

    private fun registerDevice() {
        socket.emit("register_live_device", JSONObject().put("device_id", deviceId))
    }

    private fun respond(sessionId: String, accepted: Boolean, reason: String?) {
        socket.emit("live_feed_response", JSONObject().apply {
            put("session_id", sessionId)
            put("accepted", accepted)
            if (reason != null) put("reason", reason)
        })
    }

    private fun createPeerConnection(sessionId: String) {
        closePeerConnection()
        remoteDescriptionReady = false
        pendingCandidates.clear()
        val config = PeerConnection.RTCConfiguration(iceServers).apply {
            sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
            continualGatheringPolicy = PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY
        }
        peerConnection = peerConnectionFactory?.createPeerConnection(config, object : PeerConnection.Observer {
            override fun onIceCandidate(candidate: IceCandidate) {
                sendSignal(sessionId, "candidate", JSONObject().apply {
                    put("sdpMid", candidate.sdpMid)
                    put("sdpMLineIndex", candidate.sdpMLineIndex)
                    put("candidate", candidate.sdp)
                })
            }
            override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) {
                when (state) {
                    PeerConnection.IceConnectionState.CONNECTED,
                    PeerConnection.IceConnectionState.COMPLETED -> emitState(sessionId, "live")
                    PeerConnection.IceConnectionState.FAILED -> closeSession(true, "connection_failed")
                    else -> Log.d(tag, "ICE state: $state")
                }
            }
            override fun onConnectionChange(state: PeerConnection.PeerConnectionState?) {
                if (state == PeerConnection.PeerConnectionState.CONNECTED) emitState(sessionId, "live")
                if (state == PeerConnection.PeerConnectionState.FAILED) closeSession(true, "connection_failed")
            }
            override fun onIceCandidatesRemoved(candidates: Array<out IceCandidate>?) {}
            override fun onSignalingChange(state: PeerConnection.SignalingState?) {}
            override fun onIceConnectionReceivingChange(receiving: Boolean) {}
            override fun onIceGatheringChange(state: PeerConnection.IceGatheringState?) {}
            override fun onAddStream(stream: MediaStream?) {}
            override fun onRemoveStream(stream: MediaStream?) {}
            override fun onDataChannel(channel: DataChannel?) {}
            override fun onRenegotiationNeeded() {}
            override fun onAddTrack(receiver: RtpReceiver?, streams: Array<out MediaStream>?) {}
        })
        videoTrack?.let { peerConnection?.addTrack(it, listOf("tapinx-live")) }
        emitState(sessionId, "connecting")
    }

    private fun handleOffer(sessionId: String, json: JSONObject) {
        val sdpText = json.optString("sdp")
        if (sdpText.isEmpty() || sdpText.length > 131072) return
        createPeerConnection(sessionId)
        peerConnection?.setRemoteDescription(object : SimpleSdpObserver() {
            override fun onSetSuccess() {
                remoteDescriptionReady = true
                pendingCandidates.forEach { peerConnection?.addIceCandidate(it) }
                pendingCandidates.clear()
                peerConnection?.createAnswer(object : SimpleSdpObserver() {
                    override fun onCreateSuccess(description: SessionDescription) {
                        peerConnection?.setLocalDescription(object : SimpleSdpObserver() {
                            override fun onSetSuccess() {
                                sendSignal(sessionId, "answer", JSONObject().apply {
                                    put("type", "answer")
                                    put("sdp", description.description)
                                })
                            }
                        }, description)
                    }
                }, MediaConstraints())
            }
        }, SessionDescription(SessionDescription.Type.OFFER, sdpText))
    }

    private fun handleCandidate(json: JSONObject) {
        val candidateText = json.optString("candidate")
        if (candidateText.isEmpty() || candidateText.length > 8192) return
        val candidate = IceCandidate(json.optString("sdpMid"), json.optInt("sdpMLineIndex", 0), candidateText)
        if (remoteDescriptionReady) peerConnection?.addIceCandidate(candidate) else pendingCandidates.add(candidate)
    }

    private fun sendSignal(sessionId: String, type: String, signal: JSONObject) {
        if (sessionId != activeSessionId) return
        socket.emit("live_feed_signal", JSONObject().apply {
            put("session_id", sessionId)
            put("type", type)
            put("signal", signal)
        })
    }

    private fun emitState(sessionId: String, state: String) {
        if (sessionId != activeSessionId) return
        socket.emit("live_feed_state", JSONObject().apply {
            put("session_id", sessionId)
            put("status", state)
            put("connection_type", "unknown")
        })
    }

    /**
     * Copy and queue at most 10 FPS. Pixel conversion never blocks face
     * recognition, and a slow phone drops frames instead of building a queue.
     */
    fun onNewFrame(bitmap: Bitmap) {
        if (activeSessionId == null) return
        val now = System.currentTimeMillis()
        if (now - lastFrameQueuedAt < 100 || !frameBusy.compareAndSet(false, true)) return
        lastFrameQueuedAt = now
        val targetWidth = minOf(bitmap.width, 640).coerceAtLeast(2).let { it - it % 2 }
        val targetHeight = ((bitmap.height.toDouble() * targetWidth / bitmap.width).toInt())
            .coerceAtLeast(2).let { it - it % 2 }
        val scaled = Bitmap.createScaledBitmap(bitmap, targetWidth, targetHeight, false)
        val owned = if (scaled === bitmap) bitmap.copy(Bitmap.Config.ARGB_8888, false) else scaled
        if (owned == null) {
            frameBusy.set(false)
            return
        }
        frameExecutor.execute {
            try {
                pushBitmapFrame(owned)
            } finally {
                if (!owned.isRecycled) owned.recycle()
                frameBusy.set(false)
            }
        }
    }

    private fun pushBitmapFrame(bitmap: Bitmap) {
        if (activeSessionId == null) return
        val capturer = videoSource?.capturerObserver ?: return
        val width = bitmap.width
        val height = bitmap.height
        if (width <= 0 || height <= 0 || width % 2 != 0 || height % 2 != 0) return
        if (width != lastWidth || height != lastHeight || yBuffer == null) {
            lastWidth = width
            lastHeight = height
            yBuffer = ByteBuffer.allocateDirect(width * height)
            uBuffer = ByteBuffer.allocateDirect(width * height / 4)
            vBuffer = ByteBuffer.allocateDirect(width * height / 4)
            argbBuffer = IntArray(width * height)
        }
        val y = yBuffer ?: return
        val u = uBuffer ?: return
        val v = vBuffer ?: return
        val argb = argbBuffer ?: return
        y.clear(); u.clear(); v.clear()
        bitmap.getPixels(argb, 0, width, 0, 0, width, height)
        for (row in 0 until height) {
            for (column in 0 until width) {
                val pixel = argb[row * width + column]
                val red = (pixel shr 16) and 0xff
                val green = (pixel shr 8) and 0xff
                val blue = pixel and 0xff
                y.put(row * width + column, (((66 * red + 129 * green + 25 * blue + 128) shr 8) + 16).coerceIn(0, 255).toByte())
                if (row % 2 == 0 && column % 2 == 0) {
                    val index = (row / 2) * (width / 2) + column / 2
                    u.put(index, (((-38 * red - 74 * green + 112 * blue + 128) shr 8) + 128).coerceIn(0, 255).toByte())
                    v.put(index, (((112 * red - 94 * green - 18 * blue + 128) shr 8) + 128).coerceIn(0, 255).toByte())
                }
            }
        }
        val buffer = JavaI420Buffer.wrap(width, height, y, width, u, width / 2, v, width / 2, null)
        val frame = VideoFrame(buffer, 0, System.nanoTime())
        capturer.onFrameCaptured(frame)
        frame.release()
    }

    @Synchronized
    private fun closeSession(notifyServer: Boolean, reason: String) {
        val sessionId = activeSessionId ?: return
        if (notifyServer) socket.emit("live_feed_stop", JSONObject().apply {
            put("session_id", sessionId)
            put("reason", reason)
        })
        activeSessionId = null
        expiryHandler.removeCallbacks(expiryRunnable)
        closePeerConnection()
        stopLiveIndicator()
    }

    private fun closePeerConnection() {
        remoteDescriptionReady = false
        pendingCandidates.clear()
        peerConnection?.close()
        peerConnection?.dispose()
        peerConnection = null
    }

    private fun startLiveIndicator(): Boolean {
        return try {
            val intent = Intent(context, LiveFeedIndicatorService::class.java)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) context.startForegroundService(intent) else context.startService(intent)
            true
        } catch (error: Exception) {
            Log.e(tag, "Unable to show live camera privacy indicator", error)
            false
        }
    }

    private fun stopLiveIndicator() {
        context.stopService(Intent(context, LiveFeedIndicatorService::class.java))
    }

    private fun parseIceServers(array: JSONArray?): List<PeerConnection.IceServer> {
        if (array == null) return defaultIceServers()
        val result = mutableListOf<PeerConnection.IceServer>()
        for (index in 0 until minOf(array.length(), 5)) {
            val item = array.optJSONObject(index) ?: continue
            val value = item.opt("urls")
            val urls = when (value) {
                is String -> listOf(value)
                is JSONArray -> (0 until value.length()).mapNotNull { value.optString(it).takeIf(String::isNotBlank) }
                else -> emptyList()
            }.filter { it.startsWith("stun:") || it.startsWith("turn:") || it.startsWith("turns:") }
            if (urls.isEmpty()) continue
            val builder = PeerConnection.IceServer.builder(urls)
            item.optString("username").takeIf(String::isNotEmpty)?.let(builder::setUsername)
            item.optString("credential").takeIf(String::isNotEmpty)?.let(builder::setPassword)
            result.add(builder.createIceServer())
        }
        return result.ifEmpty { defaultIceServers() }
    }

    private fun defaultIceServers() = listOf(
        PeerConnection.IceServer.builder("stun:stun.l.google.com:19302").createIceServer()
    )

    open class SimpleSdpObserver : SdpObserver {
        override fun onCreateSuccess(description: SessionDescription) {}
        override fun onSetSuccess() {}
        override fun onCreateFailure(error: String?) { Log.e("WebRTC", "SDP create failed: $error") }
        override fun onSetFailure(error: String?) { Log.e("WebRTC", "SDP set failed: $error") }
    }

    fun dispose() {
        expiryHandler.removeCallbacks(expiryRunnable)
        closeSession(true, "camera_closed")
        socket.off(Socket.EVENT_CONNECT, connectListener)
        socket.off("live_feed_requested", requestListener)
        socket.off("live_feed_signal", signalListener)
        socket.off("live_feed_status", statusListener)
        videoTrack?.dispose()
        videoSource?.dispose()
        peerConnectionFactory?.dispose()
        eglBase.release()
        videoTrack = null
        videoSource = null
        peerConnectionFactory = null
        frameExecutor.shutdownNow()
        yBuffer = null; uBuffer = null; vBuffer = null; argbBuffer = null
    }
}
