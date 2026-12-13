package com.example.sec.calls

import android.content.Context
import android.content.Intent
import android.media.projection.MediaProjection
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import com.example.sec.data.Engine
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
import org.webrtc.RtpReceiver
import org.webrtc.RtpSender
import org.webrtc.ScreenCapturerAndroid
import org.webrtc.SdpObserver
import org.webrtc.SessionDescription
import org.webrtc.SurfaceTextureHelper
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
) {
    enum class Output { EARPIECE, SPEAKER, BLUETOOTH }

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
    var isScreenSharing = false
        private set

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
                pc?.setRemoteDescription(noopObserver, SessionDescription(SessionDescription.Type.ANSWER, sdp))
                onState("Connecting…")
            }
        }
    }

    fun handleIce(payload: String) {
        val data = runCatching { JSONObject(payload) }.getOrNull() ?: return
        val candidate = data.optString("candidate")
        if (candidate.isBlank()) return
        mainHandler.post {
            pc?.addIceCandidate(
                IceCandidate(data.optString("sdpMid"), data.optInt("sdpMLineIndex"), candidate)
            )
        }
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
        cam.startCapture(640, 480, 24)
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
                val source = f.createVideoSource(false)
                val capturer = ScreenCapturerAndroid(data, object : MediaProjection.Callback() {
                    override fun onStop() {
                        mainHandler.post { stopScreenShare() }
                    }
                })
                capturer.initialize(helper, context, source.capturerObserver)
                capturer.startCapture(1280, 720, 24)
                val track = f.createVideoTrack("screen0", source)
                sender.setTrack(track, true)
                screenCapturer = capturer
                screenSource = source
                screenTrack = track
                screenHelper = helper
                isScreenSharing = true
                onScreenShare(true)
                onState("Sharing your screen")
                Log.d(TAG, "screen share started")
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
            if (connected) onState("Connected")
            onScreenShare(false)
        }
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
            Engine.callSend("ice", peer, payload)
        }

        override fun onIceConnectionChange(state: PeerConnection.IceConnectionState?) {
            when (state) {
                PeerConnection.IceConnectionState.CONNECTED,
                PeerConnection.IceConnectionState.COMPLETED -> {
                    connected = true
                    onState("Connected")
                    onConnected()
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
        return PeerConnectionFactory.builder()
            .setVideoEncoderFactory(
                DefaultVideoEncoderFactory(egl.eglBaseContext, true, true)
            )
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
