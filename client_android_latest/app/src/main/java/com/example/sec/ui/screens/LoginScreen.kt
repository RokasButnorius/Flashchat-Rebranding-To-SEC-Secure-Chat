package com.example.sec.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import android.app.Activity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import com.example.sec.data.Engine
import androidx.compose.ui.platform.LocalContext
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import androidx.compose.ui.window.Dialog
import com.example.sec.data.AppState
import com.example.sec.ui.components.AppBackground
import com.example.sec.ui.components.Glyph
import com.example.sec.ui.components.GradientButton
import com.example.sec.ui.components.NeoCard
import com.example.sec.ui.components.SecChip
import com.example.sec.ui.components.SecIcon
import com.example.sec.ui.components.SecTextField
import com.example.sec.ui.components.StatusLine
import com.example.sec.ui.components.sideCutoutPadding
import com.example.sec.ui.theme.AlternateGradient
import com.example.sec.ui.theme.AppFont
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.LineSoft

@Composable
fun LoginScreen(state: AppState) {
    var user by remember { mutableStateOf(state.prefillUser) }
    var passphrase by remember { mutableStateOf("") }
    var anonymous by remember { mutableStateOf(false) }
    var remember by remember { mutableStateOf(true) }
    var showPassphrase by remember { mutableStateOf(false) }
    var showRecovery by remember { mutableStateOf(false) }
    var showDropboxRestore by remember { mutableStateOf(false) }
    var pendingImport by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(state.prefillUser) {
        if (state.prefillUser.isNotBlank()) user = state.prefillUser
    }
    val backupContext = LocalContext.current
    val backupScope = rememberCoroutineScope()

    val importLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            backupScope.launch {
                val text = withContext(Dispatchers.IO) {
                    runCatching {
                        backupContext.contentResolver.openInputStream(uri)
                            ?.bufferedReader()?.use { it.readText() }
                    }.getOrNull()
                }
                if (text.isNullOrBlank()) {
                    state.notify("Could not read that file")
                } else {
                    pendingImport = text
                }
            }
        }
    }
    val context = LocalContext.current
    val scope = rememberCoroutineScope()

    // Which button started the request, so only that one shows a spinner.
    var pending by remember { mutableStateOf<Boolean?>(null) }

    val submit: (Boolean) -> Unit = { create ->
        pending = create
        state.login(user, passphrase, anonymous, remember, create)
    }

    LaunchedEffect(state.busy) {
        if (!state.busy) pending = null
    }

    AppBackground {
        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .statusBarsPadding()
                .navigationBarsPadding()
                .sideCutoutPadding()
                .imePadding()
                .padding(horizontal = 20.dp)
        ) {
            Spacer(Modifier.height(40.dp))

            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier
                        .size(62.dp)
                        .clip(RoundedCornerShape(18.dp))
                        .background(BlueSoft)
                        .border(2.dp, Blue, RoundedCornerShape(18.dp)),
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        "SEC",
                        color = Blue,
                        fontFamily = AppFont,
                        fontWeight = FontWeight.Bold,
                        fontSize = 17.sp,
                        letterSpacing = (-0.4).sp,
                    )
                }
                Spacer(Modifier.width(14.dp))
                Text(
                    "SEC Secure Chat",
                    style = MaterialTheme.typography.headlineSmall,
                    color = Ink,
                )
            }

            Spacer(Modifier.height(26.dp))

            NeoCard {
                Text("Sign in or sign up", style = MaterialTheme.typography.headlineSmall, color = Ink)
                Spacer(Modifier.height(6.dp))
                Text(
                    "Your keys are created and unlocked on this phone. The relay only ever sees encrypted envelopes.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = InkSoft,
                )
                Spacer(Modifier.height(18.dp))

                SecTextField(
                    value = user,
                    onValueChange = { user = it },
                    placeholder = "Username",
                    enabled = !state.busy,
                    imeAction = ImeAction.Next,
                )

                if (state.prefillUser.isNotBlank() && user == state.prefillUser) {
                    Spacer(Modifier.height(6.dp))
                    Text(
                        "Saved account on this phone — enter your password to unlock.",
                        style = MaterialTheme.typography.bodySmall,
                        color = InkDim,
                    )
                }

                Spacer(Modifier.height(12.dp))

                if (!anonymous) {
                    SecTextField(
                        value = passphrase,
                        onValueChange = { passphrase = it },
                        placeholder = "Password",
                        password = true,
                        visible = showPassphrase,
                        keyboardType = KeyboardType.Password,
                        imeAction = ImeAction.Done,
                        enabled = !state.busy,
                        onImeAction = { submit(false) },
                        leading = {
                            SecIcon(Glyph.Lock, InkDim, 18.dp)
                        },
                        trailing = {
                            Text(
                                if (showPassphrase) "Hide" else "Show",
                                style = MaterialTheme.typography.labelMedium,
                                color = Blue,
                                modifier = Modifier
                                    .padding(end = 10.dp)
                                    .clip(RoundedCornerShape(8.dp))
                                    .border(1.dp, LineSoft, RoundedCornerShape(8.dp))
                                    .clickable { showPassphrase = !showPassphrase }
                                    .padding(horizontal = 8.dp, vertical = 5.dp),
                            )
                        },
                    )
                    Spacer(Modifier.height(12.dp))
                }

                Row(
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    SecChip(
                        text = "Anonymous",
                        selected = anonymous,
                        onClick = {
                            anonymous = !anonymous
                            if (anonymous) remember = false
                        },
                    )
                    SecChip(
                        text = "Stay signed in",
                        selected = remember && !anonymous,
                        onClick = { if (!anonymous) remember = !remember },
                    )
                }

                if (anonymous) {
                    Spacer(Modifier.height(10.dp))
                    Text(
                        "Anonymous mode makes a temporary identity — nothing is kept once you sign out.",
                        style = MaterialTheme.typography.bodySmall,
                        color = InkDim,
                    )
                }

                if (state.status.isNotBlank()) {
                    Spacer(Modifier.height(12.dp))
                    StatusLine(state.status, state.statusIsError)
                }

                Spacer(Modifier.height(14.dp))

                if (!anonymous) {
                    Text(
                        "New device? Import a backup file",
                        style = MaterialTheme.typography.labelMedium,
                        color = Blue,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable { importLauncher.launch(arrayOf("application/json")) }
                            .padding(vertical = 4.dp),
                    )
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "New device? Restore from Dropbox",
                        style = MaterialTheme.typography.labelMedium,
                        color = Blue,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable {
                                state.clearLoginRestoreStatus()
                                showDropboxRestore = true
                            }
                            .padding(vertical = 4.dp),
                    )
                    Spacer(Modifier.height(6.dp))
                    Text(
                        "Forgot your password? Use a recovery key",
                        style = MaterialTheme.typography.labelMedium,
                        color = Blue,
                        modifier = Modifier
                            .clip(RoundedCornerShape(8.dp))
                            .clickable { showRecovery = true }
                            .padding(vertical = 4.dp),
                    )
                    Spacer(Modifier.height(14.dp))
                }

                if (anonymous) {
                    GradientButton(
                        text = "Continue anonymously",
                        onClick = { submit(true) },
                        enabled = !state.busy,
                        loading = state.busy && pending == true,
                    )
                } else {
                    Row(
                        horizontalArrangement = Arrangement.spacedBy(12.dp),
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        GradientButton(
                            text = "Sign In",
                            onClick = { submit(false) },
                            modifier = Modifier.weight(1f),
                            enabled = !state.busy,
                            loading = state.busy && pending == false,
                        )
                        GradientButton(
                            text = "Sign Up",
                            onClick = { submit(true) },
                            modifier = Modifier.weight(1f),
                            enabled = !state.busy,
                            loading = state.busy && pending == true,
                            colors = AlternateGradient,
                        )
                    }
                }
            }

            Spacer(Modifier.height(16.dp))

            NeoCard(
                color = Card,
                shadow = 3.dp,
                contentPadding = androidx.compose.foundation.layout.PaddingValues(16.dp),
            ) {
                Row(verticalAlignment = Alignment.Top) {
                    Spacer(
                        Modifier
                            .padding(top = 4.dp)
                            .size(width = 5.dp, height = 40.dp)
                            .clip(RoundedCornerShape(3.dp))
                            .background(Blue)
                    )
                    Spacer(Modifier.width(12.dp))
                    Column {
                        Text(
                            "First time here?",
                            style = MaterialTheme.typography.titleSmall,
                            color = Ink,
                        )
                        Spacer(Modifier.height(3.dp))
                        Text(
                            "Pick any username and a strong password. Your identity is created on this device the first time you sign up. Nobody can reset the password for you — that is what keeps the account yours.",
                            style = MaterialTheme.typography.bodySmall,
                            color = InkSoft,
                        )
                    }
                }
            }

            Spacer(Modifier.height(20.dp))

            Row(
                Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.Center,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SecIcon(Glyph.Lock, InkSoft, 14.dp, 1.6.dp)
                Spacer(Modifier.width(6.dp))
                Text(
                    "X3DH + Double Ratchet · end-to-end",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
            }

            Spacer(Modifier.height(24.dp))
        }
    }

    if (showRecovery) {
        RecoveryDialog(state) { showRecovery = false }
    }
    pendingImport?.let { text ->
        ImportBackupDialog(
            onDismiss = { pendingImport = null },
            onImport = { password ->
                state.importBackup(text, password)
                pendingImport = null
            },
        )
    }
    if (showDropboxRestore) {
        DropboxRestoreDialog(
            state = state,
            initialUser = user,
            onDismiss = { showDropboxRestore = false },
            onRestored = { name, pass ->
                user = name
                passphrase = pass
                showDropboxRestore = false
            },
        )
    }
}


@Composable
private fun DropboxRestoreDialog(
    state: AppState,
    initialUser: String,
    onDismiss: () -> Unit,
    onRestored: (String, String) -> Unit,
) {
    var user by remember { mutableStateOf(initialUser) }
    var password by remember { mutableStateOf("") }
    Dialog(onDismissRequest = { if (!state.dropboxLoginBusy) onDismiss() }) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text("Restore from Dropbox", style = MaterialTheme.typography.titleLarge, color = Ink)
            Spacer(Modifier.height(8.dp))
            Text(
                "On a new device? Sign in to the Dropbox account that holds your backup. " +
                    "SEC downloads the encrypted backup, unlocks it with the password this " +
                    "account had, and puts your keys and messages on this device.",
                style = MaterialTheme.typography.bodySmall,
                color = InkSoft,
            )
            Spacer(Modifier.height(14.dp))
            SecTextField(
                value = user,
                onValueChange = { user = it },
                placeholder = "Username",
            )
            Spacer(Modifier.height(10.dp))
            SecTextField(
                value = password,
                onValueChange = { password = it },
                placeholder = "Password the account had",
                password = true,
            )
            if (state.dropboxLoginStatus.isNotBlank()) {
                Spacer(Modifier.height(10.dp))
                Text(
                    state.dropboxLoginStatus,
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
            }
            Spacer(Modifier.height(14.dp))
            GradientButton(
                text = if (state.dropboxLoginBusy) "Restoring..." else "Restore from Dropbox",
                onClick = {
                    state.restoreFromDropboxAtLogin(user, password) { restored ->
                        onRestored(restored, password)
                    }
                },
                enabled = !state.dropboxLoginBusy,
                loading = state.dropboxLoginBusy,
                height = 48.dp,
            )
            Spacer(Modifier.height(10.dp))
            Text(
                "Cancel",
                style = MaterialTheme.typography.labelMedium,
                color = InkDim,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { if (!state.dropboxLoginBusy) onDismiss() }
                    .padding(vertical = 6.dp),
            )
        }
    }
}


@Composable
private fun RecoveryDialog(state: AppState, onDismiss: () -> Unit) {
    var user by remember { mutableStateOf(state.prefillUser) }
    var phrase by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }

    Dialog(onDismissRequest = onDismiss) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text(
                "Use a recovery key",
                style = MaterialTheme.typography.titleLarge,
                color = Ink,
            )
            Spacer(Modifier.height(8.dp))
            Text(
                "Enter the twelve words you saved at sign-up, then choose a new " +
                    "password. Your messages and contacts stay exactly as they are.",
                style = MaterialTheme.typography.bodySmall,
                color = InkSoft,
            )
            Spacer(Modifier.height(14.dp))
            SecTextField(
                value = user,
                onValueChange = { user = it },
                placeholder = "Username",
            )
            Spacer(Modifier.height(10.dp))
            SecTextField(
                value = phrase,
                onValueChange = { phrase = it },
                placeholder = "Recovery key (12 words)",
            )
            Spacer(Modifier.height(10.dp))
            SecTextField(
                value = password,
                onValueChange = { password = it },
                placeholder = "New password",
                password = true,
            )
            Spacer(Modifier.height(14.dp))
            GradientButton(
                text = "Reset password",
                onClick = {
                    state.recoverAccount(user, phrase, password)
                    onDismiss()
                },
                height = 48.dp,
            )
            Spacer(Modifier.height(10.dp))
            Spacer(Modifier.height(6.dp))
            Text(
                "Use the permanent 14-word key instead",
                style = MaterialTheme.typography.labelMedium,
                color = Blue,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable {
                        if (user.isNotBlank() && phrase.isNotBlank() && password.isNotBlank()) {
                            state.recoverTwoStep(user, phrase, password)
                        } else {
                            state.notify("Fill in username, key and new password")
                        }
                    }
                    .padding(vertical = 6.dp),
            )
            Spacer(Modifier.height(4.dp))
            Text(
                "Cancel",
                style = MaterialTheme.typography.labelMedium,
                color = InkDim,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onDismiss() }
                    .padding(vertical = 6.dp),
            )
        }
    }
}




@Composable
private fun ImportBackupDialog(onDismiss: () -> Unit, onImport: (String) -> Unit) {
    var password by remember { mutableStateOf("") }
    Dialog(onDismissRequest = onDismiss) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text("Import a backup", style = MaterialTheme.typography.titleLarge, color = Ink)
            Spacer(Modifier.height(8.dp))
            Text(
                "Enter the password the account had when this backup was made. " +
                    "The keys and messages are written onto this phone.",
                style = MaterialTheme.typography.bodySmall,
                color = InkSoft,
            )
            Spacer(Modifier.height(14.dp))
            SecTextField(
                value = password,
                onValueChange = { password = it },
                placeholder = "Password",
                password = true,
            )
            Spacer(Modifier.height(14.dp))
            GradientButton(
                text = "Import",
                onClick = { onImport(password) },
                height = 48.dp,
            )
            Spacer(Modifier.height(10.dp))
            Text(
                "Cancel",
                style = MaterialTheme.typography.labelMedium,
                color = InkDim,
                modifier = Modifier
                    .fillMaxWidth()
                    .clickable { onDismiss() }
                    .padding(vertical = 6.dp),
            )
        }
    }
}
