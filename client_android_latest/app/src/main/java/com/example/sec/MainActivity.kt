package com.example.sec

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Color as AndroidColor
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.animateColor
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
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
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.sec.data.AppState
import com.example.sec.data.Engine
import com.example.sec.data.Route
import com.example.sec.bg.AppVisibility
import com.example.sec.bg.EventBus
import com.example.sec.bg.MessagingService
import com.example.sec.ui.components.AppBackground
import com.example.sec.ui.screens.ChatScreen
import com.example.sec.ui.screens.ConversationsScreen
import com.example.sec.ui.screens.LoginScreen
import com.example.sec.ui.screens.SettingsScreen
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Danger
import com.example.sec.ui.theme.DangerSoft
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import androidx.compose.foundation.layout.PaddingValues
import com.example.sec.ui.components.NeoCard
import com.example.sec.ui.components.GradientButton
import com.example.sec.ui.theme.Paper
import com.example.sec.ui.theme.SECTheme
import com.example.sec.ui.theme.AppFont
import com.example.sec.ui.theme.Palette
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject

class MainActivity : ComponentActivity() {

    private val pendingPeer = mutableStateOf<String?>(null)

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission()
    ) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        pendingPeer.value = intent?.getStringExtra("peer")
        val prefs = getSharedPreferences("sec", MODE_PRIVATE)
        Palette.mode = prefs.getString("ui_palette", Palette.DEFAULT) ?: Palette.DEFAULT
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        enableEdgeToEdge(
            statusBarStyle = SystemBarStyle.dark(AndroidColor.TRANSPARENT),
            navigationBarStyle = SystemBarStyle.dark(AndroidColor.TRANSPARENT),
        )

        setContent {
            SECTheme {
                val scope = rememberCoroutineScope()
                val filesDir = remember { filesDir.absolutePath }
                val state = remember { AppState(scope, prefs, filesDir, applicationContext) }
                var privacyAccepted by remember {
                    mutableStateOf(prefs.getBoolean("privacy_accepted", false))
                }

                LaunchedEffect(privacyAccepted) {
                    if (privacyAccepted) state.bootstrap()
                }

                // Python pushes each event the moment it happens; no polling.
                DisposableEffect(Unit) {
                    EventBus.ensureStarted()
                    val listener: (JSONObject) -> Unit = { event ->
                        if (!isFinishing) {
                            scope.launch(Dispatchers.Main) {
                                state.handleEvents(listOf(event))
                            }
                        }
                    }
                    EventBus.add(listener)
                    scope.launch(Dispatchers.IO) {
                        val queued = Engine.pollEvents()
                        if (queued.isNotEmpty()) {
                            withContext(Dispatchers.Main) { state.handleEvents(queued) }
                        }
                    }
                    onDispose { EventBus.remove(listener) }
                }

                LaunchedEffect(state.connected) {
                    if (privacyAccepted && state.connected) MessagingService.start(applicationContext)
                    state.onConnectionChanged(state.connected)
                }

                LaunchedEffect(state.route, state.peerId) {
                    AppVisibility.openPeer = if (state.route == Route.Chat) state.peerId else null
                }

                LaunchedEffect(state.connected, pendingPeer.value) {
                    val target = pendingPeer.value
                    if (state.connected && !target.isNullOrBlank()) {
                        state.openChat(target)
                        pendingPeer.value = null
                    }
                }

                BackHandler(
                    enabled = state.route == Route.Chat || state.route == Route.Settings
                ) {
                    state.back()
                }

                Box(Modifier.fillMaxSize()) {
                    Surface(Modifier.fillMaxSize(), color = Paper) {
                        when (state.route) {
                            Route.Splash -> SplashScreen()
                            Route.Login -> LoginScreen(state)
                            Route.Chats -> ConversationsScreen(state)
                            Route.Chat -> ChatScreen(state)
                            Route.Settings -> SettingsScreen(state)
                        }
                    }

                    AnnouncementBanner(state)

                    if (state.pendingRecovery != null || state.pendingTwoStep != null) {
                        RecoveryKeyDialog(
                            phrase = state.pendingRecovery.orEmpty(),
                            twoStep = state.pendingTwoStep.orEmpty(),
                            onDone = { state.clearPendingRecovery() },
                        )
                    }

                    state.resetPrompt?.let { message ->
                        ResetPromptDialog(
                            message = message,
                            onYes = { state.finishReset() },
                            onNo = { state.dismissResetPrompt() },
                        )
                    }

                    if (!privacyAccepted) {
                        PrivacyGate(
                            onAccept = {
                                prefs.edit().putBoolean("privacy_accepted", true).apply()
                                privacyAccepted = true
                            },
                            onDecline = {
                                MessagingService.stop(applicationContext)
                                finishAffinity()
                            },
                        )
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        AppVisibility.resumed = true
    }

    override fun onPause() {
        AppVisibility.resumed = false
        super.onPause()
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        pendingPeer.value = intent.getStringExtra("peer")
    }
}

@Composable
private fun PrivacyGate(onAccept: () -> Unit, onDecline: () -> Unit) {
    val uri = LocalUriHandler.current
    Box(
        Modifier
            .fillMaxSize()
            .background(Paper),
        contentAlignment = Alignment.Center,
    ) {
        Column(Modifier.fillMaxWidth().padding(horizontal = 24.dp)) {
            Text("SEC Secure Chat", style = MaterialTheme.typography.headlineSmall, color = Ink)
            Spacer(Modifier.height(18.dp))
            Text(
                "Before you start",
                style = MaterialTheme.typography.titleMedium,
                color = Ink,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                "SEC keeps your keys only on this device and encrypts every message end to end. " +
                    "The relay stores encrypted envelopes, never plain text. " +
                    "Read the full policy before continuing.",
                style = MaterialTheme.typography.bodyMedium,
                color = InkSoft,
            )
            Spacer(Modifier.height(10.dp))
            Text(
                "flashchat.store/privacy",
                style = MaterialTheme.typography.bodyMedium,
                color = Blue,
                modifier = Modifier.clickable {
                    uri.openUri("https://flashchat.store/privacy")
                },
            )
            Spacer(Modifier.height(22.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(52.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(BlueSoft)
                    .border(1.5.dp, Blue, RoundedCornerShape(14.dp))
                    .clickable { onAccept() },
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "Yes, I accept",
                    style = MaterialTheme.typography.labelLarge,
                    color = Ink,
                )
            }
            Spacer(Modifier.height(10.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(50.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .border(1.5.dp, Danger, RoundedCornerShape(14.dp))
                    .clickable { onDecline() },
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "No, exit",
                    style = MaterialTheme.typography.labelLarge,
                    color = Danger,
                )
            }
            Spacer(Modifier.height(12.dp))
            Text(
                "Declining closes SEC without connecting or creating any data.",
                style = MaterialTheme.typography.bodySmall,
                color = InkDim,
                textAlign = TextAlign.Center,
                modifier = Modifier.fillMaxWidth(),
            )
        }
    }
}

@Composable
private fun SplashScreen() {
    AppBackground {
        Column(
            Modifier.fillMaxSize(),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.Center,
        ) {
            Box(
                Modifier
                    .size(92.dp)
                    .clip(RoundedCornerShape(26.dp))
                    .background(BlueSoft)
                    .border(2.dp, Blue, RoundedCornerShape(26.dp)),
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "SEC",
                    fontFamily = AppFont,
                    fontWeight = FontWeight.Bold,
                    fontSize = 25.sp,
                    letterSpacing = (-0.6).sp,
                    color = Blue,
                )
            }
            Spacer(Modifier.height(18.dp))
            Text(
                "SEC Secure Chat",
                style = MaterialTheme.typography.titleMedium,
                color = Ink,
            )
            Spacer(Modifier.height(6.dp))
            Text(
                "Unlocking your vaultâ€¦",
                style = MaterialTheme.typography.bodySmall,
                color = InkSoft,
            )
            Spacer(Modifier.height(26.dp))
            CircularProgressIndicator(
                modifier = Modifier.size(26.dp),
                color = Ink,
                strokeWidth = 2.dp,
            )
        }
    }
}

// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// live announcements from the relay
// ---------------------------------------------------------------------------

private fun noticeColors(kind: String): Pair<Color, Color> = when (kind) {
    "success" -> Color(0xFF0C2A20) to Color(0xFF6FE3B4)
    "warning" -> Color(0xFF33260A) to Color(0xFFFFC24B)
    "critical" -> Color(0xFF2A1418) to Color(0xFFFF8A8A)
    else -> Color(0xFF10243C) to Color(0xFF8FC8FF)
}

@Composable
private fun AnnouncementBanner(state: AppState) {
    val banner = state.banner ?: return
    val colors = noticeColors(banner.kind)
    Row(
        Modifier
            .fillMaxWidth()
            .statusBarsPadding()
            .background(colors.first)
            .clickable { state.dismissBanner() }
            .padding(horizontal = 16.dp, vertical = 11.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            banner.text,
            Modifier.weight(1f),
            style = MaterialTheme.typography.bodySmall,
            color = colors.second,
        )
        Spacer(Modifier.size(10.dp))
        Text("x", style = MaterialTheme.typography.titleMedium, color = colors.second)
    }
}


@Composable
private fun RecoveryKeyDialog(phrase: String, twoStep: String, onDone: () -> Unit) {
    androidx.compose.ui.window.Dialog(
        onDismissRequest = { },
        properties = androidx.compose.ui.window.DialogProperties(
            dismissOnBackPress = false,
            dismissOnClickOutside = false,
        ),
    ) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text(
                "Your recovery key",
                style = MaterialTheme.typography.titleLarge,
                color = Ink,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                "Write these twelve words down and keep them somewhere safe. If you " +
                    "forget your password, they are the only way back into this account.",
                style = MaterialTheme.typography.bodySmall,
                color = InkSoft,
            )
            Spacer(Modifier.height(16.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(14.dp))
                    .background(BlueSoft)
                    .border(1.5.dp, Line, RoundedCornerShape(14.dp))
                    .padding(16.dp),
            ) {
                Text(
                    phrase,
                    style = MaterialTheme.typography.titleMedium,
                    color = Ink,
                )
            }
            if (twoStep.isNotBlank()) {
                Spacer(Modifier.height(16.dp))
                Text(
                    "Permanent 14-word key",
                    style = MaterialTheme.typography.titleSmall,
                    color = Ink,
                )
                Spacer(Modifier.height(4.dp))
                Text(
                    "Fourteen words that can always reset your password. This one is " +
                        "permanent - anyone who has it can take over and delete the " +
                        "account. Keep it offline, with the twelve words above.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                Spacer(Modifier.height(8.dp))
                Box(
                    Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(14.dp))
                        .background(BlueSoft)
                        .border(1.5.dp, Line, RoundedCornerShape(14.dp))
                        .padding(16.dp),
                ) {
                    Text(
                        twoStep,
                        style = MaterialTheme.typography.titleLarge,
                        color = Ink,
                    )
                }
            }
            Spacer(Modifier.height(16.dp))
            GradientButton(
                text = "I have saved it",
                onClick = onDone,
                height = 48.dp,
            )
        }
    }
}


@Composable
private fun ResetPromptDialog(message: String, onYes: () -> Unit, onNo: () -> Unit) {
    androidx.compose.ui.window.Dialog(onDismissRequest = { }) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text("Start fresh", style = MaterialTheme.typography.titleLarge, color = Ink)
            Spacer(Modifier.height(10.dp))
            Text(message, style = MaterialTheme.typography.bodyMedium, color = InkSoft)
            Spacer(Modifier.height(8.dp))
            Text(
                "Yes deletes this device's SEC data. Any Dropbox backup you made " +
                    "is not touched. You will sign up again with a new account.",
                style = MaterialTheme.typography.bodySmall,
                color = InkDim,
            )
            Spacer(Modifier.height(16.dp))
            GradientButton(text = "Yes, delete and start fresh", onClick = onYes, height = 48.dp)
            Spacer(Modifier.height(10.dp))
            Text(
                "Not now",
                style = MaterialTheme.typography.labelMedium,
                color = InkDim,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onNo() }
                    .padding(vertical = 6.dp),
            )
        }
    }
}
