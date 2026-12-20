package com.example.sec.calls

import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjection
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.DisplayMetrics
import android.util.Log
import android.view.WindowManager
import com.example.sec.data.Engine
import kotlin.math.max
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import org.json.JSONObject
import org.webrtc.AudioSource
import org.webrtc.AudioTrack
import org.webrtc.Camera1Enumerator
import org.webrtc.Camera2Enumerator
import org.webrtc.CameraVideoCapturer
import org.webrtc.DataChannel
import org.webrtc.DefaultVideoDecoderFactory
import org.webrtc.DefaultVideoEncoderFactory
import org.webrtc.EglBase
import org.webrtc.IceCandidate
import org.webrtc.MediaConstraints
import org.webrtc.MediaStream
import org.webrtc.PeerConnection
import org.webrtc.PeerConnectionFactory
import org.webrtc.RTCStatsCollectorCallback
import org.webrtc.RTCStatsReport
import org.webrtc.RtpParameters
import org.webrtc.RtpReceiver
import org.webrtc.RtpSender
import org.webrtc.ScreenCapturerAndroid
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.SurfaceTextureHelper
import org.webrtc.VideoCodecInfo
import org.webrtc.VideoEncoder
import org.webrtc.VideoEncoderFactory
import org.webrtc.VideoSource
import org.webrtc.VideoTrack

/**
 * WebRTC call. Media stays on Android's own WebRTC stack; the Python core
 * only signs / verifies the DTLS fingerprint and carries the SDP + ICE
 * through the relay, exactly like the desktop client does.
 */
class CallSession(
    private val context: Context,
    val peer: String,
    private val withVideo: Boolean = false,
    private val onRemoteVideo: (VideoTrack?) -> Unit = {},
    private val onLocalVideo: (VideoTrack?) -> Unit = {},
    private val onScreenShare: (Boolean) -> Unit = {},
    private val onState: (String) -> Unit,
    private val onConnected: () -> Unit,
    private val onEnded: (String) -> Unit,
    private val onLinkQuality: (tier: Int, wifi: Boolean) -> Unit = { _, _ -> },
) {
    enum class Output { EARPIECE, SPEAKER, BLUETOOTH }

    private data class VideoProfile(
        val maxBitrate: Int,
        val minBitrate: Int,
        val maxFps: Int,
        val scale: Double,
    )

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val audio = context.getSystemService(AudioManager::class.java)
    private val audioAttributes = AudioAttributes.Builder()
        .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
        .build()
    private var focusRequest: AudioFocusRequest? = null

    private var factory: PeerConnectionFactory? = null
    private var pc: PeerConnection? = null
    private var audioSource: AudioSource? = null
    private var audioTrack: AudioTrack? = null
    private var videoSource: VideoSource? = null
    private var videoTrack: VideoTrack? = null
    private var capturer: CameraVideoCapturer? = null
    private var surfaceHelper: SurfaceTextureHelper? = null
    private var videoSender: RtpSender? = null
    private var screenCapturer: ScreenCapturerAndroid? = null
    private var screenSource: VideoSource? = null
    private var screenTrack: VideoTrack? = null
    private var screenHelper: SurfaceTextureHelper? = null
    private var screenProjection: MediaProjection? = null
    private var cameraOn = withVideo
    private var ended = false
    private var connected = false
    private var muted = false
    private var deafened = false
    private var output = Output.EARPIECE
    private var remoteDescriptionSet = false
    private val pendingIce = mutableListOf<IceCandidate>()
    var isScreenSharing = false
        private set

    private var screenMode = false
    private var linkTier = 0
    private var pendingTier = 0
    private var pendingTierCount = 0
    private var cpuStrikes = 0
    private var cpuNarrow = false
    private var activeProfile: VideoProfile? = null
    private var statsRunning = false
    private var lastStatsUs = 0.0
    private var lastFramesSent = -1.0
    private var lastLinkTier = 0
    private var lastLinkWifi = true

    private val statsRunnable = object : Runnable {
        override fun run() {
            if (ended || pc == null) {
                statsRunning = false
                return
            }
            mainHandler.postDelayed(this, STATS_INTERVAL_MS)
            requestStats()
        }
    }

    fun startOutgoing() {
        prepareAudio()
        onState("Calling…")
        if (!buildPeer(addAudio = true, addVideo = withVideo)) return
        val constraints = MediaConstraints()
        pc?.createOffer(object : SdpObserver {
            override fun onCreateSuccess(description: SessionDescription?) {
                if (description == null) {
                    fail("Could not start the call")
                    return
                }
                pc?.setLocalDescription(object : SdpObserver {
                    override fun onSetSuccess() {
                        sendSigned("offer", description.description)
                    }

                    override fun onSetFailure(error: String?) = fail(error ?: "SDP error")
                    override fun onCreateSuccess(p0: SessionDescription?) = Unit
                    override fun onCreateFailure(p0: String?) = Unit
                }, description)
            }

            override fun onSetSuccess() = Unit
            override fun onCreateFailure(error: String?) = fail(error ?: "Could not start the call")
            override fun onSetFailure(p0: String?) = Unit
        }, constraints)
    }

    fun accept(offerJson: String) {
        prepareAudio()
        val data = runCatching { JSONObject(offerJson) }.getOrNull()
        val sdp = data?.optString("sdp").orEmpty()
        val signature = data?.optString("fingerprint_sig").orEmpty()
        if (sdp.isBlank() || signature.isBlank()) {
            fail("That call carried no signed fingerprint")
            return
        }
        // The phone can do audio or audio+video now. A second audio m-line
        // (desktop screen-share sound) still makes libwebrtc abort while it
        // builds the answer, so only refuse that shape.
        val audioLines = Regex("(?m)^m=audio ").findAll(sdp).count()
        val offerHasVideo = sdp.contains("m=video ")
        if (audioLines > 1) {
            fail("The other side sent extra audio — the phone handles voice or video calls only")
            return
        }
        onState("Connecting…")
        scope.launch {
            val error = Engine.verifySdp(peer, sdp, signature)
            if (error != null) {
                mainHandler.post { fail(error) }
                return@launch
            }
            // WebRTC objects must be created and driven from a thread with a
            // Looper. Creating the factory on an IO worker makes the video
            // codec setup abort natively as soon as an offer is created.
            mainHandler.post {
                if (!buildPeer(addAudio = false, addVideo = false)) return@post
                pc?.setRemoteDescription(object : SdpObserver {
                    override fun onSetSuccess() {
                        remoteDescriptionSet = true
                        flushPendingIce()
                        // The offer's m-lines must exist before our tracks are attached;
                        // adding before setRemote mis-maps mids on multi-line offers.
                        val connection = pc ?: return
                        addLocalAudio(connection)
                        if (offerHasVideo && withVideo) addLocalVideo(connection)
                        pc?.createAnswer(object : SdpObserver {
                            override fun onCreateSuccess(description: SessionDescription?) {
                                if (description == null) {
                                    fail("Could not answer the call")
                                    return
                                }
                                pc?.setLocalDescription(object : SdpObserver {
                                    override fun onSetSuccess() = sendSigned("answer", description.description)
                                    override fun onSetFailure(error: String?) =
                                        fail(error ?: "SDP error")

                                    override fun onCreateSuccess(p0: SessionDescription?) = Unit
                                    override fun onCreateFailure(p0: String?) = Unit
                                }, description)
                            }

                            override fun onSetSuccess() = Unit
                            override fun onCreateFailure(error: String?) =
                                fail(error ?: "Could not answer the call")

                            override fun onSetFailure(p0: String?) = Unit
                        }, MediaConstraints())
                    }

                    override fun onSetFailure(error: String?) = fail(error ?: "SDP error")
                    override fun onCreateSuccess(p0: SessionDescription?) = Unit
                    override fun onCreateFailure(p0: String?) = Unit
                }, SessionDescription(SessionDescription.Type.OFFER, sdp))
            }
        }
    }

    fun handleAnswer(payload: String) {
        val data = runCatching { JSONObject(payload) }.getOrNull() ?: return
        val sdp = data.optString("sdp")
        val signature = data.optString("fingerprint_sig")
        if (sdp.isBlank() || signature.isBlank()) {
            fail("The answer carried no signed fingerprint")
            return
        }
        scope.launch {
            val error = Engine.verifySdp(peer, sdp, signature)
            if (error != null) {
                mainHandler.post { fail(error) }
                return@launch
            }
            mainHandler.post {
                pc?.setRemoteDescription(object : SdpObserver {
                    override fun onSetSuccess() {
                        remoteDescriptionSet = true
                        flushPendingIce()
                        onState("Connecting…")
                    }

                    override fun onSetFailure(error: String?) = fail(error ?: "SDP error")
                    override fun onCreateSuccess(p0: SessionDescription?) = Unit
                    override fun onCreateFailure(p0: String?) = Unit
                }, SessionDescription(SessionDescription.Type.ANSWER, sdp))
            }
        }
    }

    fun handleIce(payload: String) {
        val data = runCatching { JSONObject(payload) }.getOrNull() ?: return
        val candidate = data.optString("candidate")
        if (candidate.isBlank()) return
        val ice = IceCandidate(data.optString("sdpMid"), data.optInt("sdpMLineIndex"), candidate)
        mainHandler.post {
            val connection = pc
            if (connection == null || !remoteDescriptionSet) {
                pendingIce.add(ice)
            } else {
                connection.addIceCandidate(ice)
            }
        }
    }

    private fun flushPendingIce() {
        val connection = pc ?: return
        if (pendingIce.isEmpty()) return
        val queued = pendingIce.toList()
        pendingIce.clear()
        for (item in queued) connection.addIceCandidate(item)
    }

    fun setMuted(value: Boolean) {
        muted = value
        audioTrack?.setEnabled(!value && !deafened)
    }

    fun setDeafened(value: Boolean) {
        deafened = value
        audioTrack?.setEnabled(!value && !muted)
        try {
            audio?.adjustStreamVolume(
                AudioManager.STREAM_VOICE_CALL,
                if (value) AudioManager.ADJUST_MUTE else AudioManager.ADJUST_UNMUTE,
                0,
            )
        } catch (_: Throwable) {
        }
    }

    fun cycleOutput(): Output {
        output = when (output) {
            Output.EARPIECE -> Output.SPEAKER
            Output.SPEAKER -> Output.BLUETOOTH
            Output.BLUETOOTH -> Output.EARPIECE
        }
        applyOutput()
        return output
    }

    private fun applyOutput() {
        try {
            when (output) {
                Output.SPEAKER -> {
                    stopBluetooth()
                    audio?.isSpeakerphoneOn = true
                }

                Output.EARPIECE -> {
                    stopBluetooth()
                    audio?.isSpeakerphoneOn = false
                }

                Output.BLUETOOTH -> {
                    audio?.isSpeakerphoneOn = false
                    if (Build.VERSION.SDK_INT >= 31) {
                        audio?.isBluetoothScoOn = true
                    } else {
                        @Suppress("DEPRECATION")
                        audio?.startBluetoothSco()
                    }
                }
            }
        } catch (_: Throwable) {
        }
    }

    private fun stopBluetooth() {
        try {
            if (Build.VERSION.SDK_INT >= 31) {
                audio?.isBluetoothScoOn = false
            } else {
                @Suppress("DEPRECATION")
                audio?.stopBluetoothSco()
            }
        } catch (_: Throwable) {
        }
    }

    fun end(sendSignal: Boolean = true) {
        if (ended) return
        ended = true
        if (sendSignal) {
            scope.launch { runCatching { Engine.callSend("end", peer, "{}") } }
        }
        cleanup()
        onEnded("Call ended")
    }

    fun remoteEnded() {
        if (ended) return
        ended = true
        mainHandler.post {
            cleanup()
            onEnded("Call ended")
        }
    }

    private fun fail(message: String) {
        if (ended) return
        ended = true
        Log.e(TAG, "call with $peer failed: $message")
        scope.launch { runCatching { Engine.callSend("end", peer, "{}") } }
        mainHandler.post {
            cleanup()
            onEnded(message)
        }
    }

    private fun buildPeer(addAudio: Boolean = true, addVideo: Boolean = false): Boolean {
        if (pc != null) return true
        return try {
            ensureFactory()
            val iceServers = listOf(
                PeerConnection.IceServer.builder("stun:stun.l.google.com:19302").createIceServer()
            )
            val config = PeerConnection.RTCConfiguration(iceServers).apply {
                sdpSemantics = PeerConnection.SdpSemantics.UNIFIED_PLAN
                bundlePolicy = PeerConnection.BundlePolicy.MAXBUNDLE
                continualGatheringPolicy =
                    PeerConnection.ContinualGatheringPolicy.GATHER_CONTINUALLY
            }
            val connection = factory?.createPeerConnection(config, observer)
            if (connection == null) {
                fail("WebRTC is unavailable on this device")
                return false
            }
            pc = connection
            if (addAudio) addLocalAudio(connection)
            if (addVideo) addLocalVideo(connection)
            Log.d(TAG, "peer connection ready")
            true
        } catch (t: Throwable) {
            fail(t.message ?: "Could not open the audio device")
            false
        }
    }

    private fun addLocalAudio(connection: PeerConnection) {
        if (audioTrack != null) return
        try {
            audioSource = factory?.createAudioSource(MediaConstraints())
            audioTrack = factory?.createAudioTrack("audio0", audioSource)
            audioTrack?.let { connection.addTrack(it, listOf("sec-audio")) }
            audioTrack?.setEnabled(!muted && !deafened)
        } catch (t: Throwable) {
            fail(t.message ?: "Could not open the audio device")
        }
    }

    fun setCameraOn(on: Boolean) {
        cameraOn = on
        if (!isScreenSharing) videoTrack?.setEnabled(on)
    }

    fun localVideoTrack(): VideoTrack? = videoTrack

    private fun addLocalVideo(connection: PeerConnection) {
        try {
            if (videoTrack == null) openCamera()
            val track = videoTrack ?: return
            track.setEnabled(cameraOn)
            videoSender = connection.addTrack(track, listOf("sec-video"))
            screenMode = false
            activeProfile = null
            applyProfile()
            onLocalVideo(track)
        } catch (t: Throwable) {
            Log.e(TAG, "camera unavailable: ${t.message}")
            onState("Camera unavailable — audio only")
        }
    }

    private fun openCamera() {
        val f = factory ?: return
        if (capturer != null) return
        val helper = SurfaceTextureHelper.create(
            "sec-camera", WebRtcCore.eglBase(context).eglBaseContext
        )

        // Camera2 is the default; some OEM builds expose nothing through it
        // while the legacy API still works, so fall back before giving up.
        val candidates = mutableListOf<CameraVideoCapturer>()
        val c2 = Camera2Enumerator(context)
        Log.d(TAG, "camera2 devices: ${c2.deviceNames}")
        val front2 = c2.deviceNames.firstOrNull { c2.isFrontFacing(it) }
            ?: c2.deviceNames.firstOrNull()
        if (front2 != null) c2.createCapturer(front2, null)?.let { candidates.add(it) }

        if (candidates.isEmpty()) {
            val c1 = Camera1Enumerator(true)
            Log.d(TAG, "camera1 devices: ${c1.deviceNames}")
            val front1 = c1.deviceNames.firstOrNull { c1.isFrontFacing(it) }
                ?: c1.deviceNames.firstOrNull()
            if (front1 != null) c1.createCapturer(front1, null)?.let { candidates.add(it) }
        }

        val cam = candidates.firstOrNull() ?: run {
            helper.dispose()
            Log.e(TAG, "camera unavailable: no capturing device")
            return
        }

        val source = f.createVideoSource(false)
        cam.initialize(helper, context, source.capturerObserver)
        try {
            cam.startCapture(1280, 720, 30)
        } catch (t: Throwable) {
            cam.startCapture(640, 480, 24)
        }
        Log.d(TAG, "camera started: ${cam.javaClass.simpleName}")
        surfaceHelper = helper
        videoSource = source
        capturer = cam
        videoTrack = f.createVideoTrack("video0", source)
    }

    /** Swap the outgoing video for the screen without renegotiating: the same
     *  sender keeps the negotiated m-line, so the other side simply starts
     *  receiving a different picture. */
    fun startScreenShare(resultCode: Int, data: Intent?) {
        if (data == null) {
            onState("Screen sharing was cancelled")
            return
        }
        if (isScreenSharing) return
        mainHandler.post {
            val sender = videoSender ?: run {
                onState("Screen sharing needs a video call")
                return@post
            }
            try {
                val f = factory ?: WebRtcCore.factory(context).also { factory = it }
                val helper = SurfaceTextureHelper.create(
                    "sec-screen", WebRtcCore.eglBase(context).eglBaseContext
                )
                val source = f.createVideoSource(true)
                val capturer = ScreenCapturerAndroid(data, object : MediaProjection.Callback() {
                    override fun onStop() {
                        mainHandler.post { stopScreenShare() }
                    }
                })
                capturer.initialize(helper, context, source.capturerObserver)
                val (capWidth, capHeight) = screenCaptureSize()
                capturer.startCapture(capWidth, capHeight, 30)
                val track = f.createVideoTrack("screen0", source)
                sender.setTrack(track, true)
                screenMode = true
                activeProfile = null
                applyProfile()
                screenCapturer = capturer
                screenSource = source
                screenTrack = track
                screenHelper = helper
                isScreenSharing = true
                onScreenShare(true)
                onState("Sharing your screen")
                Log.d(TAG, "screen share started at ${capWidth}x${capHeight}")
            } catch (t: Throwable) {
                Log.e(TAG, "screen share failed: ${t.message}")
                onState("Could not start screen sharing")
            }
        }
    }

    fun stopScreenShare() {
        if (!isScreenSharing) return
        isScreenSharing = false
        mainHandler.post {
            try {
                screenCapturer?.stopCapture()
                screenCapturer?.dispose()
                screenHelper?.dispose()
                screenSource?.dispose()
            } catch (_: Throwable) {
            }
            screenCapturer = null
            screenHelper = null
            screenSource = null
            screenTrack = null
            val camera = videoTrack
            if (camera != null) {
                try {
                    videoSender?.setTrack(camera, false)
                } catch (_: Throwable) {
                }
            }
            screenMode = false
            activeProfile = null
            applyProfile()
            if (connected) onState("Connected")
            onScreenShare(false)
        }
    }

    /** Capture at the phone's own aspect ratio and a resolution the encoder
     *  can afford to keep sharp, instead of squashing a portrait screen into
     *  a landscape 720p frame. */
    private fun screenCaptureSize(): Pair<Int, Int> {
        val wm = context.getSystemService(WindowManager::class.java)
        var width = 0
        var height = 0
        try {
            if (wm != null) {
                if (Build.VERSION.SDK_INT >= 30) {
                    val bounds = wm.currentWindowMetrics.bounds
                    width = bounds.width()
                    height = bounds.height()
                } else {
                    val metrics = DisplayMetrics()
                    @Suppress("DEPRECATION")
                    wm.defaultDisplay.getRealMetrics(metrics)
                    width = metrics.widthPixels
                    height = metrics.heightPixels
                }
            }
        } catch (_: Throwable) {
        }
        if (width <= 0 || height <= 0) {
            val metrics = context.resources.displayMetrics
            width = metrics.widthPixels
            height = metrics.heightPixels
        }
        val longest = max(width, height)
        val scale = if (longest > 1920) 1920f / longest else 1f
        val outWidth = ((width * scale).toInt() / 2 * 2).coerceAtLeast(2)
        val outHeight = ((height * scale).toInt() / 2 * 2).coerceAtLeast(2)
        return outWidth to outHeight
    }

    private fun profileFor(): VideoProfile {
        val base = if (screenMode) {
            when (linkTier) {
                2 -> VideoProfile(900_000, 300_000, 20, 1.5)
                1 -> VideoProfile(2_200_000, 450_000, 24, 1.0)
                else -> VideoProfile(4_500_000, 600_000, 30, 1.0)
            }
        } else {
            when (linkTier) {
                2 -> VideoProfile(550_000, 150_000, 20, 1.5)
                1 -> VideoProfile(1_000_000, 200_000, 24, 1.0)
                else -> VideoProfile(2_000_000, 250_000, 30, 1.0)
            }
        }
        return if (cpuNarrow) {
            base.copy(scale = minOf(2.0, base.scale * 1.25), maxFps = minOf(base.maxFps, 24))
        } else {
            base
        }
    }

    private fun applyProfile() {
        val sender = videoSender ?: return
        val profile = profileFor()
        if (profile == activeProfile) return
        if (applyVideoParams(sender, profile.maxBitrate, profile.minBitrate,
                profile.maxFps, profile.scale)) {
            activeProfile = profile
            Log.d(TAG, "video profile tier=$linkTier cpu=$cpuNarrow -> $profile")
        }
    }

    private fun applyVideoParams(
        sender: RtpSender?,
        maxBitrate: Int,
        minBitrate: Int,
        maxFps: Int,
        scale: Double,
    ): Boolean {
        val target = sender ?: return false
        return try {
            val params: RtpParameters = target.parameters ?: return false
            if (params.encodings.isNullOrEmpty()) return false
            for (encoding in params.encodings) {
                encoding.maxBitrateBps = maxBitrate
                encoding.minBitrateBps = minBitrate
                encoding.maxFramerate = maxFps
                encoding.scaleResolutionDownBy = scale
            }
            val ok = target.setParameters(params)
            Log.d(TAG, "video params $maxBitrate/$minBitrate bps, ${maxFps} fps, scale $scale -> $ok")
            ok
        } catch (t: Throwable) {
            Log.e(TAG, "could not set video params: ${t.message}")
            false
        }
    }

    private fun startStats() {
        if (statsRunning) return
        statsRunning = true
        mainHandler.postDelayed(statsRunnable, 1500)
    }

    private fun requestStats() {
        val connection = pc ?: return
        try {
            connection.getStats(object : RTCStatsCollectorCallback {
                override fun onStatsDelivered(report: RTCStatsReport?) {
                    if (report == null || ended) return
                    try {
                        val sample = readStats(report)
                        mainHandler.post { processStats(sample) }
                    } catch (t: Throwable) {
                        Log.e(TAG, "stats parse failed: ${t.message}")
                    }
                }
            })
        } catch (t: Throwable) {
            Log.e(TAG, "getStats failed: ${t.message}")
        }
    }

    private data class StatsSample(
        val timeUs: Double,
        val rtt: Double,
        val availOut: Double,
        val loss: Double,
        val framesSent: Double,
        val fpsReported: Double,
        val width: Int,
        val height: Int,
        val limit: String,
        val codec: String,
    )

    private fun readStats(report: RTCStatsReport): StatsSample {
        val stats = report.statsMap
        var rtt = -1.0
        var availOut = -1.0
        var pairDone = false
        var loss = -1.0
        var framesSent = -1.0
        var fpsReported = -1.0
        var width = 0
        var height = 0
        var limit = ""
        var codec = ""
        for (stat in stats.values) {
            val m = stat.members
            val kind = (m["kind"] ?: m["mediaType"]) as? String
            when (stat.type) {
                "candidate-pair" -> {
                    if ((m["state"] as? String) == "succeeded") {
                        val nominated = m["nominated"] as? Boolean ?: false
                        if (!pairDone || nominated) {
                            (m["currentRoundTripTime"] as? Number)?.let { rtt = it.toDouble() }
                            (m["availableOutgoingBitrate"] as? Number)?.let {
                                availOut = it.toDouble()
                            }
                            if (nominated) pairDone = true
                        }
                    }
                }
                "remote-inbound-rtp" -> {
                    if (kind == "video") {
                        (m["fractionLost"] as? Number)?.let { v ->
                            if (v.toDouble() > loss) loss = v.toDouble()
                        }
                        (m["roundTripTime"] as? Number)?.let { v ->
                            if (rtt < 0) rtt = v.toDouble()
                        }
                    }
                }
                "outbound-rtp" -> {
                    if (kind == "video") {
                        limit = (m["qualityLimitationReason"] as? String) ?: ""
                        (m["framesSent"] as? Number)?.let { framesSent = it.toDouble() }
                        (m["framesPerSecond"] as? Number)?.let { fpsReported = it.toDouble() }
                        (m["frameWidth"] as? Number)?.let { width = it.toInt() }
                        (m["frameHeight"] as? Number)?.let { height = it.toInt() }
                        val codecId = m["codecId"] as? String
                        if (codecId != null) {
                            val mime = stats[codecId]?.members?.get("mimeType") as? String
                            if (!mime.isNullOrBlank()) codec = mime.substringAfter("/")
                        }
                    }
                }
            }
        }
        return StatsSample(report.timestampUs, rtt, availOut, loss, framesSent,
            fpsReported, width, height, limit, codec)
    }

    private fun connectionIsWifi(): Boolean {
        return try {
            val cm = context.getSystemService(ConnectivityManager::class.java)
            val caps = cm?.getNetworkCapabilities(cm.activeNetwork)
            caps?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true
        } catch (_: Throwable) {
            lastLinkWifi
        }
    }

    private fun processStats(sample: StatsSample) {
        if (ended || pc == null) return
        var outFps = sample.fpsReported
        val dt = if (lastStatsUs > 0) (sample.timeUs - lastStatsUs) / 1_000_000.0 else 0.0
        if (dt > 0.4 && sample.framesSent >= 0 && lastFramesSent >= 0) {
            outFps = (sample.framesSent - lastFramesSent) / dt
        }
        if (sample.timeUs > 0) lastStatsUs = sample.timeUs
        if (sample.framesSent >= 0) lastFramesSent = sample.framesSent

        val bw = sample.availOut
        val rawTier = when {
            (sample.rtt >= 0 && sample.rtt > 0.45) ||
                (sample.loss >= 0 && sample.loss > 0.10) ||
                (bw > 0 && bw < 300_000) -> 2
            (sample.rtt >= 0 && sample.rtt > 0.22) ||
                (sample.loss >= 0 && sample.loss > 0.04) ||
                sample.limit == "bandwidth" ||
                (bw > 0 && bw < 900_000) -> 1
            else -> 0
        }

        var profileDirty = false
        if (rawTier == linkTier) {
            pendingTier = rawTier
            pendingTierCount = 0
        } else {
            if (rawTier == pendingTier) {
                pendingTierCount++
            } else {
                pendingTier = rawTier
                pendingTierCount = 1
            }
            val needed = if (rawTier > linkTier) 2 else 3
            if (pendingTierCount >= needed) {
                linkTier = rawTier
                pendingTierCount = 0
                profileDirty = true
            }
        }

        val cpuLimited = sample.limit == "cpu" && videoSender != null &&
            (outFps < 0 || outFps < 22)
        cpuStrikes = if (cpuLimited) cpuStrikes + 1 else max(0, cpuStrikes - 1)
        if (!cpuNarrow && cpuStrikes >= 4) {
            cpuNarrow = true
            profileDirty = true
        } else if (cpuNarrow && cpuStrikes <= 0) {
            cpuNarrow = false
            profileDirty = true
        }
        if (profileDirty) applyProfile()

        val wifi = connectionIsWifi()
        if (linkTier != lastLinkTier || (linkTier > 0 && wifi != lastLinkWifi)) {
            lastLinkTier = linkTier
            lastLinkWifi = wifi
            onLinkQuality(linkTier, wifi)
            Log.d(TAG, "link quality -> tier=$linkTier wifi=$wifi")
        }
        val fpsText = if (outFps >= 0) "%.1f".format(outFps) else "n/a"
        Log.d(TAG, "stats codec=${sample.codec} out=$fpsText fps " +
            "${sample.width}x${sample.height} rtt=${(sample.rtt * 1000).toInt()}ms " +
            "loss=${(sample.loss * 100).toInt()}% bw=${(sample.availOut / 1000).toInt()}kbps " +
            "limit=${sample.limit} tier=$linkTier wifi=$wifi")
    }

    @Synchronized
    private fun ensureFactory() {
        if (factory != null) return
        factory = WebRtcCore.factory(context)
    }

    private fun prepareAudio() {
        try {
            audio?.mode = AudioManager.MODE_IN_COMMUNICATION
            if (Build.VERSION.SDK_INT >= 26) {
                focusRequest = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT)
                    .setAudioAttributes(audioAttributes)
                    .build()
                    .also { audio?.requestAudioFocus(it) }
            }
        } catch (_: Throwable) {
        }
    }

    private fun cleanup() {
        mainHandler.removeCallbacks(statsRunnable)
        statsRunning = false
        lastStatsUs = 0.0
        lastFramesSent = -1.0
        linkTier = 0
        pendingTier = 0
        pendingTierCount = 0
        cpuStrikes = 0
        cpuNarrow = false
        screenMode = false
        activeProfile = null
        try {
            pc?.close()
            pc?.dispose()
        } catch (_: Throwable) {
        }
        try {
            audioTrack?.dispose()
            audioSource?.dispose()
        } catch (_: Throwable) {
        }
        try {
            capturer?.stopCapture()
            capturer?.dispose()
            surfaceHelper?.dispose()
            videoTrack?.dispose()
            videoSource?.dispose()
        } catch (_: Throwable) {
        }
        try {
            screenCapturer?.stopCapture()
            screenCapturer?.dispose()
            screenHelper?.dispose()
            screenSource?.dispose()
            screenProjection?.stop()
        } catch (_: Throwable) {
        }
        isScreenSharing = false
        screenCapturer = null
        screenHelper = null
        screenSource = null
        screenTrack = null
        screenProjection = null
        videoSender = null
        pc = null
        remoteDescriptionSet = false
        pendingIce.clear()
        audioTrack = null
        audioSource = null
        capturer = null
        surfaceHelper = null
        videoTrack = null
        videoSource = null
        factory = null
        try {
            stopBluetooth()
            audio?.isSpeakerphoneOn = false
            audio?.mode = AudioManager.MODE_NORMAL
            if (Build.VERSION.SDK_INT >= 26) {
                focusRequest?.let { audio?.abandonAudioFocusRequest(it) }
            }
        } catch (_: Throwable) {
        }
    }

    private fun sendSigned(kind: String, sdp: String) {
        Log.d(TAG, "sending $kind, sdp=${sdp.length} chars")
        scope.launch {
            val signature = Engine.signSdp(sdp)
            if (signature == null) {
                fail("Could not sign this call")
                return@launch
            }
            val payload = JSONObject()
                .put("sdp", sdp)
                .put("type", if (kind == "offer") "offer" else "answer")
                .put("fingerprint_sig", signature)
                .toString()
            val sent = Engine.callSend(kind, peer, payload)
            Log.d(TAG, "$kind send -> $sent")
            if (!sent) {
                fail("Could not reach the relay")
            }
        }
    }

    private val observer = object : PeerConnection.Observer {
        override fun onIceCandidate(candidate: IceCandidate?) {
            candidate ?: return
            val payload = JSONObject()
                .put("candidate", candidate.sdp)
                .put("sdpMid", candidate.sdpMid)
                .put("sdpMLineIndex", candidate.sdpMLineIndex)
                .toString()
            scope.launch {
                val sent = Engine.callSend("ice", peer, payload)
                Log.d(TAG, "ice candidate send -> $sent")
            }
        }

        override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) {
            Log.d(TAG, "ice connection -> $state")
            when (state) {
                PeerConnection.IceConnectionState.CONNECTED,
                PeerConnection.IceConnectionState.COMPLETED -> {
                    if (!connected) {
                        connected = true
                        onState("Connected")
                        onConnected()
                        startStats()
                    }
                }

                PeerConnection.IceConnectionState.FAILED ->
                    fail("Could not connect the call")

                PeerConnection.IceConnectionState.DISCONNECTED ->
                    if (connected) fail("Connection lost")

                else -> Unit
            }
        }

        override fun onSignalingChange(p0: PeerConnection.SignalingState?) = Unit
        override fun onIceConnectionReceivingChange(p0: Boolean) = Unit
        override fun onIceGatheringChange(p0: PeerConnection.IceGatheringState?) = Unit
        override fun onIceCandidatesRemoved(p0: Array<out IceCandidate>?) = Unit
        override fun onAddStream(p0: MediaStream?) = Unit
        override fun onRemoveStream(p0: MediaStream?) = Unit
        override fun onDataChannel(p0: DataChannel?) = Unit
        override fun onRenegotiationNeeded() = Unit
        override fun onAddTrack(p0: RtpReceiver?, p1: Array<out MediaStream>?) {
            val track = p0?.track()
            if (track is VideoTrack) {
                mainHandler.post { onRemoteVideo(track) }
            }
        }

        override fun onTrack(p0: org.webrtc.RtpTransceiver?) {
            val track = p0?.receiver?.track()
            if (track is VideoTrack) {
                Log.d(TAG, "remote video track arrived")
                mainHandler.post { onRemoteVideo(track) }
            }
        }
    }

    private val noopObserver = object : SdpObserver {
        override fun onCreateSuccess(p0: SessionDescription?) = Unit
        override fun onSetSuccess() = Unit
        override fun onCreateFailure(p0: String?) = Unit
        override fun onSetFailure(p0: String?) = Unit
    }

    companion object {
        private const val TAG = "sec-call"
        private const val STATS_INTERVAL_MS = 2000L
    }
}

/** One PeerConnectionFactory for the whole process. Building and disposing it
 *  around every call leaves WebRTC's audio module half-shut-down and aborts
 *  the next call on a native worker thread. */
object WebRtcCore {
    private var factory: PeerConnectionFactory? = null
    private var egl: EglBase? = null

    @Synchronized
    fun factory(context: Context): PeerConnectionFactory {
        factory?.let { return it }
        val egl = eglBase(context)
        PeerConnectionFactory.initialize(
            PeerConnectionFactory.InitializationOptions.builder(context.applicationContext)
                .setEnableInternalTracer(false)
                .createInitializationOptions()
        )
        val encoders = PreferredVideoEncoderFactory(
            DefaultVideoEncoderFactory(egl.eglBaseContext, true, true)
        )
        return PeerConnectionFactory.builder()
            .setVideoEncoderFactory(encoders)
            .setVideoDecoderFactory(
                DefaultVideoDecoderFactory(egl.eglBaseContext)
            )
            .createPeerConnectionFactory()
            .also { factory = it }
    }

    @Synchronized
    fun eglBase(context: Context): EglBase {
        egl?.let { return it }
        return EglBase.create().also { egl = it }
    }
}

/** Hardware H.264 (baseline) first: software VP8 cannot encode a full-height
 *  portrait screen share at 30 fps, while the phone's video encoder can. */
private class PreferredVideoEncoderFactory(
    private val base: VideoEncoderFactory,
) : VideoEncoderFactory {
    private val codecs: Array<VideoCodecInfo> = run {
        val all = base.supportedCodecs.toList()
        val h264 = all.filter { isBaselineH264(it) }
        val rest = all.filter { it !in h264 }
        Log.d("sec-call", "encoder codecs: " + all.joinToString { info ->
            val profile = info.params["profile-level-id"]
            if (profile == null) info.name else info.name + ":" + profile
        })
        (h264 + rest).toTypedArray()
    }

    override fun createEncoder(info: VideoCodecInfo): VideoEncoder? = base.createEncoder(info)

    override fun getSupportedCodecs(): Array<VideoCodecInfo> = codecs

    private fun isBaselineH264(info: VideoCodecInfo): Boolean {
        if (!info.name.equals("H264", ignoreCase = true)) return false
        val profile = info.params["profile-level-id"]?.lowercase() ?: return true
        return profile == "42001f" || profile == "42e01f"
    }
}
