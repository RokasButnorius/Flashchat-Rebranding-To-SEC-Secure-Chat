package com.example.sec.calls

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.media.projection.MediaProjectionManager
import android.media.Ringtone
import android.media.RingtoneManager
import android.os.Build
import android.os.Bundle
import android.view.View
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import com.example.sec.bg.AppVisibility
import com.example.sec.bg.EventBus
import com.example.sec.bg.Notifier
import com.example.sec.data.Engine
import com.example.sec.ui.components.Avatar
import com.example.sec.ui.components.Glyph
import com.example.sec.ui.components.SecIcon
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Danger
import com.example.sec.ui.theme.Green
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import com.example.sec.ui.theme.Paper
import com.example.sec.ui.theme.SECTheme
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONObject
import org.webrtc.RendererCommon
import org.webrtc.SurfaceViewRenderer
import org.webrtc.VideoTrack

class CallActivity : ComponentActivity() {

    private var session: CallSession? = null
    private var ringtone: Ringtone? = null
    private var ticker: Job? = null
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)
    private var pendingAction: String? = null
    private var remoteRenderer: SurfaceViewRenderer? = null
    private var localRenderer: SurfaceViewRenderer? = null
    private var remoteVideoTrack: VideoTrack? = null
    private var localVideoTrack: VideoTrack? = null

    private val peer: String
        get() = intent.getStringExtra(EXTRA_PEER).orEmpty()

    private val wantsAnswer: Boolean
        get() = intent.getStringExtra(EXTRA_DIRECTION) == DIRECTION_INCOMING

    private val withVideo: Boolean
        get() = intent.getBooleanExtra(EXTRA_VIDEO, false) ||
            intent.getStringExtra(EXTRA_OFFER).orEmpty().contains("m=video ")

    private var status by mutableStateOf("")
    private var connected by mutableStateOf(false)
    private var needsAnswer by mutableStateOf(false)
    private var muted by mutableStateOf(false)
    private var deafened by mutableStateOf(false)
    private var cameraOn by mutableStateOf(false)
    private var hasRemoteVideo by mutableStateOf(false)
    private var outputLabel by mutableStateOf("Speaker")
    private var seconds by mutableStateOf(0)
    private var avatarPath by mutableStateOf<String?>(null)
    private var closing = false
    private var sharing by mutableStateOf(false)
    private var hasLocalVideo by mutableStateOf(false)
    private var linkTier by mutableStateOf(0)
    private var linkWifi by mutableStateOf(true)

    private val micPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { granted ->
        if (granted) {
            pendingAction?.let { begin(it) }
        } else {
            status = "Microphone permission is required for calls"
            finishSoon()
            pendingAction = null
        }
    }

    private val cameraPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { executePending() }

    private val bluetoothPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { }

    private val projectionPermission = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult()
    ) { result ->
        val data = result.data
        if (result.resultCode == RESULT_OK && data != null) {
            session?.startScreenShare(result.resultCode, data)
        } else {
            sharing = false
            status = "Screen sharing was cancelled"
        }
    }

    private val listener: (JSONObject) -> Unit = { event ->
        if (event.optString("kind") == "rtc" &&
            event.optString("peer") == peer
        ) {
            when (event.optString("rtc_kind")) {
                "answer" -> session?.handleAnswer(event.optString("payload"))
                "ice" -> session?.handleIce(event.optString("payload"))
                "end" -> session?.remoteEnded()
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true)
            setTurnScreenOn(true)
        }
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        AppVisibility.callActive = true
        Notifier.cancelCall(this)
        EventBus.ensureStarted()
        EventBus.add(listener)

        if (Build.VERSION.SDK_INT >= 31 &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.BLUETOOTH_CONNECT) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            bluetoothPermission.launch(Manifest.permission.BLUETOOTH_CONNECT)
        }

        needsAnswer = wantsAnswer && !intent.getBooleanExtra(EXTRA_AUTO_ACCEPT, false)
        status = when {
            needsAnswer -> "Incoming call"
            wantsAnswer -> "Connecting…"
            else -> "Calling…"
        }

        scope.launch {
            val cache = kotlinx.coroutines.withContext(Dispatchers.IO) { Engine.cachedAvatars() }
            avatarPath = cache[peer]
        }

        if (needsAnswer) startRinging()

        cameraOn = withVideo
        if (withVideo) {
            val egl = WebRtcCore.eglBase(this).eglBaseContext
            remoteRenderer = SurfaceViewRenderer(this).apply {
                init(egl, null)
                setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FILL)
                setEnableHardwareScaler(true)
            }
            localRenderer = SurfaceViewRenderer(this).apply {
                init(egl, null)
                setScalingType(RendererCommon.ScalingType.SCALE_ASPECT_FILL)
                setEnableHardwareScaler(true)
                setMirror(true)
            }
        }

        setContent {
            SECTheme {
                Surface(Modifier.fillMaxSize(), color = Paper) {
                    Box(Modifier.fillMaxSize()) {
                        val remote = remoteRenderer
                        if (hasRemoteVideo && remote != null) {
                            AndroidView(
                                factory = { remote },
                                modifier = Modifier.fillMaxSize(),
                            )
                            Box(
                                Modifier
                                    .fillMaxSize()
                                    .background(Color.Black.copy(alpha = 0.32f))
                            )
                        }
                        CallScreen(
                            peer = peer,
                            status = status,
                            needsAnswer = needsAnswer,
                            connected = connected,
                            seconds = seconds,
                            muted = muted,
                            deafened = deafened,
                            withVideo = withVideo,
                            cameraOn = cameraOn,
                            outputLabel = outputLabel,
                            avatarPath = avatarPath,
                            onAccept = { accept() },
                            onDecline = { decline() },
                            onMute = {
                                muted = !muted
                                session?.setMuted(muted)
                            },
                            onCamera = {
                                cameraOn = !cameraOn
                                session?.setCameraOn(cameraOn)
                            },
                            sharing = sharing,
                            onShare = {
                                if (sharing) {
                                    session?.stopScreenShare()
                                } else {
                                    CallService.startProjection(this@CallActivity, peer)
                                    val manager = getSystemService(MediaProjectionManager::class.java)
                                    projectionPermission.launch(manager.createScreenCaptureIntent())
                                }
                            },
                            onDeafen = {
                                deafened = !deafened
                                session?.setDeafened(deafened)
                            },
                            onOutput = {
                                val value = session?.cycleOutput()
                                outputLabel = when (value) {
                                    CallSession.Output.SPEAKER -> "Speaker"
                                    CallSession.Output.EARPIECE -> "Earpiece"
                                    CallSession.Output.BLUETOOTH -> "Bluetooth"
                                    null -> "Speaker"
                                }
                            },
                            onEnd = { endCall("Call ended") },
                            linkTier = linkTier,
                            linkWifi = linkWifi,
                        )
                        val local = localRenderer
                        if (withVideo && local != null && hasLocalVideo) {
                            AndroidView(
                                factory = { local },
                                modifier = Modifier
                                    .align(Alignment.TopEnd)
                                    .padding(top = 64.dp, end = 14.dp)
                                    .size(width = 104.dp, height = 140.dp)
                                    .clip(RoundedCornerShape(14.dp))
                                    .border(1.5.dp, Line, RoundedCornerShape(14.dp)),
                            )
                        }
                    }
                }
            }
        }

        if (wantsAnswer) {
            if (intent.getBooleanExtra(EXTRA_AUTO_ACCEPT, false)) {
                accept()
            }
        } else {
            begin(ACTION_OUTGOING)
        }
    }

    private fun begin(action: String) {
        pendingAction = action
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
            != PackageManager.PERMISSION_GRANTED
        ) {
            micPermission.launch(Manifest.permission.RECORD_AUDIO)
            return
        }
        if (withVideo &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA)
            != PackageManager.PERMISSION_GRANTED
        ) {
            cameraPermission.launch(Manifest.permission.CAMERA)
            return
        }
        executePending()
    }

    private fun executePending() {
        val action = pendingAction ?: return
        pendingAction = null
        when (action) {
            ACTION_OUTGOING -> startOutgoingNow()
            ACTION_ACCEPT -> acceptNow()
        }
    }

    private fun accept() {
        stopRinging()
        begin(ACTION_ACCEPT)
    }

    private fun startOutgoingNow() {
        CallService.start(this, peer)
        session = buildSession()
        session?.startOutgoing()
    }

    private fun acceptNow() {
        needsAnswer = false
        stopRinging()
        CallService.start(this, peer)
        session = buildSession()
        session?.accept(intent.getStringExtra(EXTRA_OFFER).orEmpty())
    }

    private fun buildSession(): CallSession = CallSession(
        context = this,
        peer = peer,
        withVideo = withVideo,
        onRemoteVideo = { track ->
            runOnUiThread {
                remoteVideoTrack?.let { old -> remoteRenderer?.let { old.removeSink(it) } }
                remoteVideoTrack = track
                hasRemoteVideo = track != null
                if (track != null) remoteRenderer?.let { track.addSink(it) }
            }
        },
        onLocalVideo = { track ->
            runOnUiThread {
                localVideoTrack = track
                hasLocalVideo = track != null
                if (track != null) localRenderer?.let { track.addSink(it) }
            }
        },
        onScreenShare = { active -> runOnUiThread { sharing = active } },
        onState = { value -> runOnUiThread { status = value } },
        onConnected = {
            runOnUiThread {
                connected = true
                status = "Connected"
                startTicker()
            }
        },
        onEnded = { message -> runOnUiThread { endCall(message) } },
        onLinkQuality = { tier, wifi ->
            runOnUiThread {
                linkTier = tier
                linkWifi = wifi
            }
        },
    )

    private fun startTicker() {
        ticker?.cancel()
        ticker = scope.launch {
            var total = 0
            while (true) {
                delay(1000)
                total += 1
                seconds = total
            }
        }
    }

    private fun decline() {
        scope.launch(Dispatchers.IO) { Engine.callSend("end", peer, "{}") }
        endCall("Declined", notifyPeer = false)
    }

    private fun endCall(message: String, notifyPeer: Boolean = true) {
        if (closing) return
        closing = true
        if (notifyPeer) session?.end() else session?.end(sendSignal = false)
        session = null
        status = message
        stopRinging()
        ticker?.cancel()
        Notifier.cancelCall(this)
        CallService.stop(this)
        AppVisibility.callActive = false
        finishSoon()
    }

    private fun finishSoon() {
        scope.launch {
            delay(500)
            finish()
        }
    }

    private fun startRinging() {
        try {
            val uri = RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE)
            ringtone = RingtoneManager.getRingtone(this, uri)?.apply {
                if (Build.VERSION.SDK_INT >= 28) {
                    isLooping = true
                    audioAttributes = android.media.AudioAttributes.Builder()
                        .setUsage(android.media.AudioAttributes.USAGE_NOTIFICATION_RINGTONE)
                        .setContentType(android.media.AudioAttributes.CONTENT_TYPE_SONIFICATION)
                        .build()
                }
                play()
            }
        } catch (_: Throwable) {
        }
    }

    private fun stopRinging() {
        try {
            ringtone?.stop()
        } catch (_: Throwable) {
        }
        ringtone = null
    }

    override fun onDestroy() {
        EventBus.remove(listener)
        ticker?.cancel()
        stopRinging()
        if (connected) session?.end() else session?.end(sendSignal = false)
        session = null
        try {
            remoteVideoTrack?.let { t -> remoteRenderer?.let { t.removeSink(it) } }
            localVideoTrack?.let { t -> localRenderer?.let { t.removeSink(it) } }
            remoteRenderer?.release()
            localRenderer?.release()
        } catch (_: Throwable) {
        }
        remoteRenderer = null
        localRenderer = null
        Notifier.cancelCall(this)
        CallService.stop(this)
        AppVisibility.callActive = false
        super.onDestroy()
    }

    companion object {
        const val EXTRA_PEER = "peer"
        const val EXTRA_DIRECTION = "direction"
        const val EXTRA_OFFER = "offer"
        const val EXTRA_AUTO_ACCEPT = "auto_accept"
        const val EXTRA_VIDEO = "video"
        const val DIRECTION_INCOMING = "incoming"
        const val DIRECTION_OUTGOING = "outgoing"
        private const val ACTION_OUTGOING = "outgoing"
        private const val ACTION_ACCEPT = "accept"
    }
}

@Composable
private fun CallScreen(
    peer: String,
    status: String,
    needsAnswer: Boolean,
    connected: Boolean,
    seconds: Int,
    muted: Boolean,
    deafened: Boolean,
    withVideo: Boolean,
    cameraOn: Boolean,
    sharing: Boolean,
    outputLabel: String,
    avatarPath: String?,
    onAccept: () -> Unit,
    onDecline: () -> Unit,
    onMute: () -> Unit,
    onCamera: () -> Unit,
    onShare: () -> Unit,
    onDeafen: () -> Unit,
    onOutput: () -> Unit,
    onEnd: () -> Unit,
    linkTier: Int,
    linkWifi: Boolean,
) {
    val controls: @Composable () -> Unit = {
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            if (needsAnswer) {
                Row(horizontalArrangement = Arrangement.spacedBy(30.dp)) {
                    RoundButton("Decline", Danger, 74, filled = true, glyph = Glyph.Hangup, onClick = onDecline)
                    RoundButton("Accept", Green, 74, filled = true, glyph = Glyph.Phone, onClick = onAccept)
                }
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    RoundButton(
                        if (muted) "Muted" else "Mute",
                        Blue, 58,
                        active = muted,
                        glyph = if (muted) Glyph.MicOff else Glyph.Mic,
                        onClick = onMute,
                    )
                    if (withVideo) {
                        RoundButton(
                            if (cameraOn) "Camera" else "Cam off",
                            Blue, 58,
                            active = cameraOn,
                            glyph = Glyph.Camera,
                            onClick = onCamera,
                        )
                    }
                    if (withVideo) {
                        RoundButton(
                            if (sharing) "Sharing" else "Share",
                            Blue, 58,
                            active = sharing,
                            glyph = Glyph.Screen,
                            onClick = onShare,
                        )
                    }
                    RoundButton(
                        outputLabel,
                        Blue, 58,
                        glyph = when (outputLabel) {
                            "Bluetooth" -> Glyph.Bluetooth
                            "Earpiece" -> Glyph.Phone
                            else -> Glyph.Speaker
                        },
                        onClick = onOutput,
                    )
                    RoundButton(
                        if (deafened) "Deaf" else "Deafen",
                        Blue, 58,
                        active = deafened,
                        glyph = Glyph.Headphones,
                        onClick = onDeafen,
                    )
                }
                Spacer(Modifier.height(20.dp))
                RoundButton("End", Danger, 72, filled = true, glyph = Glyph.Hangup, onClick = onEnd)
            }
        }
    }

    if (withVideo) {
        Column(Modifier.fillMaxSize()) {
            Column(
                Modifier
                    .fillMaxWidth()
                    .padding(top = 52.dp, start = 24.dp, end = 130.dp),
            ) {
                Text(peer, style = MaterialTheme.typography.titleLarge, color = Ink, maxLines = 1)
                Text(
                    if (connected) "${status} · ${formatDuration(seconds)}" else status,
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                if (linkTier > 0) {
                    Spacer(Modifier.height(8.dp))
                    LinkBadge(tier = linkTier, wifi = linkWifi)
                }
            }
            Spacer(Modifier.weight(1f))
            controls()
            Spacer(Modifier.height(22.dp))
        }
    } else {
        Column(
            Modifier
                .fillMaxSize()
                .padding(horizontal = 24.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Avatar(name = peer, size = 120.dp, imagePath = avatarPath)
            Spacer(Modifier.height(18.dp))
            Text(peer, style = MaterialTheme.typography.headlineSmall, color = Ink)
            Spacer(Modifier.height(6.dp))
            Text(
                if (connected) "${status} · ${formatDuration(seconds)}" else status,
                style = MaterialTheme.typography.bodyMedium,
                color = InkSoft,
                textAlign = TextAlign.Center,
            )
            if (linkTier > 0) {
                Spacer(Modifier.height(12.dp))
                LinkBadge(tier = linkTier, wifi = linkWifi)
            }
            Spacer(Modifier.height(44.dp))
            controls()
        }
    }
}

@Composable
private fun LinkBadge(tier: Int, wifi: Boolean) {
    val color = if (tier >= 2) Danger else Color(0xFFE0A100)
    val label = when {
        wifi && tier >= 2 -> "Bad Wi-Fi"
        wifi -> "Weak Wi-Fi"
        tier >= 2 -> "Poor connection"
        else -> "Weak connection"
    }
    val glyph = when {
        wifi && tier >= 2 -> Glyph.WifiOff
        wifi -> Glyph.Wifi
        else -> Glyph.SignalBad
    }
    Row(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(color.copy(alpha = 0.18f))
            .border(1.dp, color.copy(alpha = 0.55f), RoundedCornerShape(50))
            .padding(horizontal = 10.dp, vertical = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(5.dp),
    ) {
        SecIcon(glyph = glyph, tint = color, size = 14.dp, stroke = 2.dp)
        Text(label, style = MaterialTheme.typography.labelSmall, color = color)
    }
}

@Composable
private fun RoundButton(
    label: String,
    accent: Color,
    size: Int,
    filled: Boolean = false,
    active: Boolean = false,
    glyph: Glyph,
    onClick: () -> Unit,
) {
    Column(horizontalAlignment = Alignment.CenterHorizontally) {
        Box(
            Modifier
                .size(size.dp)
                .clip(CircleShape)
                .background(
                    when {
                        filled -> accent
                        active -> accent.copy(alpha = 0.28f)
                        else -> Card
                    }
                )
                .border(2.dp, if (filled || active) accent else Line, CircleShape)
                .clickable { onClick() },
            contentAlignment = Alignment.Center,
        ) {
            SecIcon(
                glyph = glyph,
                tint = if (filled) Color.White else Ink,
                size = (size * 0.40f).dp,
                stroke = 2.dp,
            )
        }
        Spacer(Modifier.height(6.dp))
        Text(label, style = MaterialTheme.typography.labelSmall, color = InkSoft)
    }
}

private fun formatDuration(seconds: Int): String {
    val minutes = seconds / 60
    val rest = seconds % 60
    return "%d:%02d".format(minutes, rest)
}
