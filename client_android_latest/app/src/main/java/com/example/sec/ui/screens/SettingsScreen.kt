package com.example.sec.ui.screens

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.ContentValues
import android.os.Build
import android.os.Environment
import android.provider.MediaStore
import android.util.Log
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.displayCutoutPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.example.sec.data.AppState
import com.example.sec.data.BackupProfile
import com.example.sec.data.Contact
import com.example.sec.data.Engine
import com.example.sec.ui.components.Avatar
import com.example.sec.ui.components.Glyph
import com.example.sec.ui.components.GradientButton
import com.example.sec.ui.components.NeoCard
import com.example.sec.ui.components.SecIcon
import com.example.sec.ui.components.SecTextField
import com.example.sec.ui.components.SectionLabel
import com.example.sec.ui.components.savePickedPicture
import com.example.sec.ui.components.sideCutoutPadding
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueDeep
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Danger
import com.example.sec.ui.theme.DangerSoft
import com.example.sec.ui.theme.Green
import com.example.sec.ui.theme.GreenDeep
import com.example.sec.ui.theme.GreenSoft
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import com.example.sec.ui.theme.LineSoft
import com.example.sec.ui.theme.Paper
import com.example.sec.ui.theme.AppFont
import com.example.sec.ui.theme.Palette
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
fun SettingsScreen(state: AppState) {
    val context = LocalContext.current
    var joinToken by remember { mutableStateOf("") }
    var photoTarget by remember { mutableStateOf<String?>(null) }

    val pickPicture = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        if (uri != null) {
            val path = savePickedPicture(context, uri)
            when {
                path == null -> state.notify("Could not read that picture")
                photoTarget == "profile" -> state.setAvatarImage(path)
            }
        }
        photoTarget = null
    }

    val scope = rememberCoroutineScope()
    val uriHandler = LocalUriHandler.current
    val prefs = context.getSharedPreferences("sec", Context.MODE_PRIVATE)
    var confirmImport by remember { mutableStateOf<String?>(null) }
    var showPassword by remember { mutableStateOf(false) }
    fun exportToDownloads() {
        scope.launch {
            val json = withContext(Dispatchers.IO) { Engine.exportData() }
            if (json.isNullOrBlank()) {
                Log.e("sec-export", "exportData returned nothing")
                state.notify("Could not build the backup")
                return@launch
            }
            val bytes = json.toByteArray()
            val name = "sec-backup-${state.userId}-${System.currentTimeMillis()}.json"
            val written = withContext(Dispatchers.IO) {
                runCatching {
                    if (Build.VERSION.SDK_INT >= 29) {
                        val values = ContentValues().apply {
                            put(MediaStore.MediaColumns.DISPLAY_NAME, name)
                            put(MediaStore.MediaColumns.MIME_TYPE, "application/json")
                            put(MediaStore.MediaColumns.RELATIVE_PATH,
                                Environment.DIRECTORY_DOWNLOADS + "/SEC")
                        }
                        val uri = context.contentResolver.insert(
                            MediaStore.Downloads.EXTERNAL_CONTENT_URI, values
                        ) ?: error("no uri")
                        context.contentResolver.openOutputStream(uri, "wt")?.use {
                            it.write(bytes)
                            it.flush()
                        } ?: error("no stream")
                    } else {
                        val dir = java.io.File(
                            context.getExternalFilesDir(null), "exports"
                        ).apply { mkdirs() }
                        java.io.File(dir, name).writeBytes(bytes)
                    }
                    bytes.size
                }.onFailure { Log.e("sec-export", "write failed: ${it.message}", it) }
                    .getOrDefault(0)
            }
            Log.i("sec-export", "wrote $written of ${bytes.size} bytes")
            state.notify(
                if (written > 0)
                    "Backup saved to Downloads/SEC ($written bytes)"
                else "Backup failed - see logcat (sec-export)"
            )
        }
    }

    val exportLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.CreateDocument("application/json")
    ) { uri ->
        if (uri != null) {
            scope.launch {
                val json = withContext(Dispatchers.IO) { Engine.exportData() }
                if (json.isNullOrBlank()) {
                    state.notify("Could not export data")
                    return@launch
                }
                val bytes = json.toByteArray()
                val written = withContext(Dispatchers.IO) {
                    runCatching {
                        context.contentResolver.openOutputStream(uri, "wt")?.use {
                            it.write(bytes)
                            it.flush()
                        } ?: error("no stream")
                        // Verify: read back the size so a silently empty file
                        // can never be reported as a success.
                        context.contentResolver.openInputStream(uri)?.use { input ->
                            input.readBytes().size
                        } ?: 0
                    }.getOrDefault(0)
                }
                state.notify(
                    if (written == bytes.size && written > 0)
                        "Backup exported (${written / 1024} KB)"
                    else "Backup failed: wrote $written of ${bytes.size} bytes"
                )
            }
        }
    }

    val importLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.OpenDocument()
    ) { uri ->
        if (uri != null) {
            scope.launch {
                val text = withContext(Dispatchers.IO) {
                    runCatching {
                        context.contentResolver.openInputStream(uri)
                            ?.bufferedReader()?.use { it.readText() }
                    }.getOrNull()
                }
                if (text.isNullOrBlank()) {
                    state.notify("Could not read that file")
                } else {
                    confirmImport = text
                }
            }
        }
    }

    Column(Modifier.fillMaxSize().background(Paper)) {

        Column(Modifier.fillMaxWidth().background(Card)) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .statusBarsPadding()
                    .displayCutoutPadding()
                    .padding(horizontal = 8.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .clickable { state.openChats() },
                    contentAlignment = Alignment.Center,
                ) { SecIcon(Glyph.Back, Ink, 20.dp, 2.dp) }

                Spacer(Modifier.width(4.dp))

                Column(Modifier.weight(1f)) {
                    Text("Settings", style = MaterialTheme.typography.titleLarge, color = Ink)
                    Text(
                        "Signed in as ${state.userId}",
                        style = MaterialTheme.typography.bodySmall,
                        color = InkSoft,
                    )
                }

                Box(
                    Modifier
                        .clip(RoundedCornerShape(50))
                        .background(if (state.anonymous) GreenSoft else BlueSoft)
                        .border(
                            1.5.dp,
                            if (state.anonymous) GreenDeep else BlueDeep,
                            RoundedCornerShape(50),
                        )
                        .padding(horizontal = 10.dp, vertical = 5.dp),
                ) {
                    Text(
                        if (state.anonymous) "anonymous" else "secured",
                        style = MaterialTheme.typography.labelSmall,
                        color = if (state.anonymous) GreenDeep else BlueDeep,
                    )
                }
            }
            Box(Modifier.fillMaxWidth().height(2.dp).background(Line))
        }

        Column(
            Modifier
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .navigationBarsPadding()
                .sideCutoutPadding()
                .padding(horizontal = 18.dp, vertical = 14.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {

            state.notice?.let { message ->
                NeoCard(
                    color = BlueSoft,
                    shadow = 2.dp,
                    border = 1.5.dp,
                    contentPadding = PaddingValues(12.dp),
                ) {
                    Text(
                        message,
                        style = MaterialTheme.typography.bodySmall,
                        color = Ink,
                    )
                }
            }

            // ---- profile -------------------------------------------
            SectionLabel("Your profile")
            NeoCard(shadow = 3.dp) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Avatar(
                        name = state.userId,
                        avatarId = state.avatarId,
                        size = 60.dp,
                        imagePath = state.avatarPaths[state.userId],
                    )
                    Spacer(Modifier.width(14.dp))
                    Column(Modifier.weight(1f)) {
                        Text(
                            state.userId,
                            style = MaterialTheme.typography.titleLarge,
                            color = Ink,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                        Spacer(Modifier.height(2.dp))
                        Text(
                            if (state.anonymous) {
                                "Temporary identity — nothing is saved"
                            } else {
                                "Keys live on this device only"
                            },
                            style = MaterialTheme.typography.bodySmall,
                            color = InkSoft,
                        )
                    }
                }

                Spacer(Modifier.height(16.dp))
                Text("Photo", style = MaterialTheme.typography.labelMedium, color = InkSoft)
                Spacer(Modifier.height(6.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    ActionChip(
                        text = if (state.avatarPaths[state.userId] != null) "Change photo" else "Upload photo",
                        onClick = {
                            photoTarget = "profile"
                            pickPicture.launch("image/*")
                        },
                    )
                    if (state.avatarPaths[state.userId] != null) {
                        ActionChip("Remove photo") { state.removeAvatarImage() }
                    }
                }

                Spacer(Modifier.height(16.dp))
                Text("Bio", style = MaterialTheme.typography.labelMedium, color = InkSoft)
                Spacer(Modifier.height(6.dp))
                SecTextField(
                    value = state.bio,
                    onValueChange = { state.updateBio(it) },
                    placeholder = "Say something about you",
                    enabled = !state.anonymous,
                )

                Spacer(Modifier.height(14.dp))
                if (!state.anonymous) {
                    Spacer(Modifier.height(16.dp))
                    GradientButton(
                        text = if (state.myBioSaved) "Saved" else "Save profile",
                        onClick = { state.saveProfile() },
                        height = 48.dp,
                    )
                }
            }

            // ---- backup -------------------------------------------
            SectionLabel("Message and account backup")
            NeoCard(shadow = 2.dp, contentPadding = PaddingValues(16.dp)) {
                Text(
                    "Back up your encrypted account and message history to your own " +
                        "Dropbox, or save it to a file you control. Dropbox only ever " +
                        "sees ciphertext inside the app's own folder.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                Spacer(Modifier.height(12.dp))
                if (!state.dropboxConnected) {
                    Row(
                        Modifier.horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        ActionChip(if (state.dropboxBusy) "Connecting..." else "Connect Dropbox") {
                            if (!state.dropboxBusy) state.dropboxConnect()
                        }
                    }
                } else {
                    Text(
                        "Dropbox: " + state.dropboxEmail.ifBlank { "connected" },
                        style = MaterialTheme.typography.labelMedium,
                        color = GreenDeep,
                    )
                    Spacer(Modifier.height(8.dp))
                    Row(
                        Modifier.horizontalScroll(rememberScrollState()),
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        ActionChip(if (state.dropboxBusy) "Working..." else "Sync & back up now") {
                            if (!state.dropboxBusy) state.backupNow()
                        }
                        ActionChip("Disconnect") { state.dropboxDisconnect() }
                    }
                    Spacer(Modifier.height(10.dp))
                    Row(
                        Modifier.fillMaxWidth(),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(
                            "Automatic backup",
                            style = MaterialTheme.typography.bodySmall,
                            color = InkSoft,
                        )
                        Switch(
                            checked = state.backupProfile?.enabled == true,
                            onCheckedChange = { state.setBackupEnabled(it) },
                        )
                    }
                    if (state.backupProfile?.enabled == true) {
                        Row(
                            Modifier.horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            BackupProfile.intervals.forEach { minutes ->
                                SelectChip(
                                    text = BackupProfile.label(minutes),
                                    selected = state.backupProfile?.intervalMinutes == minutes,
                                    onClick = { state.setBackupInterval(minutes) },
                                )
                            }
                        }
                    }
                }
                if (state.dropboxStatus.isNotBlank()) {
                    Spacer(Modifier.height(8.dp))
                    Text(
                        state.dropboxStatus,
                        style = MaterialTheme.typography.labelSmall,
                        color = InkDim,
                    )
                }
                state.backupProfile?.lastBackup?.takeIf { it > 0L }?.let { ts ->
                    Spacer(Modifier.height(4.dp))
                    Text(
                        "Last backup: " + android.text.format.DateFormat.format("d MMM, HH:mm", ts),
                        style = MaterialTheme.typography.labelSmall,
                        color = InkDim,
                    )
                }
                Spacer(Modifier.height(14.dp))
                Text(
                    "Or export / import a file manually:",
                    style = MaterialTheme.typography.labelSmall,
                    color = InkDim,
                )
                Spacer(Modifier.height(8.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    ActionChip("Export to file") { exportToDownloads() }
                    ActionChip("Import from file") {
                        importLauncher.launch(arrayOf("application/json"))
                    }
                }
            }

            // ---- password ------------------------------------------
            SectionLabel("Password")
            NeoCard(shadow = 2.dp, contentPadding = PaddingValues(16.dp)) {
                Text(
                    "Changing your password re-locks this account's keys on this " +
                        "phone. Your contacts and messages stay the same.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                Spacer(Modifier.height(12.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    ActionChip("Change password") { showPassword = true }
                }
            }

            // ---- recovery ------------------------------------------
            SectionLabel("Account recovery")
            NeoCard(shadow = 2.dp, contentPadding = PaddingValues(16.dp)) {
                Text(
                    "A twelve-word recovery key lets you reset your password if you " +
                        "forget it. It is shown once; keep it somewhere safe.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                Spacer(Modifier.height(12.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    ActionChip("Show recovery key") { state.generateRecoveryKey() }
                }
            }

            // ---- themes -------------------------------------------
            SectionLabel("Themes")
            NeoCard(shadow = 2.dp, contentPadding = PaddingValues(16.dp)) {
                Text(
                    "Pick a look. It changes straight away and is remembered.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
                Spacer(Modifier.height(12.dp))
                Row(
                    Modifier.horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    Palette.names.forEach { name ->
                        ThemeChip(
                            name = name,
                            selected = Palette.mode == name,
                            onClick = {
                                Palette.mode = name
                                prefs.edit().putString("ui_palette", name).apply()
                            },
                        )
                    }
                }
            }

            if (state.deviceRooted) {
                SectionLabel("Device warning")
                NeoCard(shadow = 2.dp, contentPadding = PaddingValues(16.dp)) {
                    Text(
                        state.deviceWarning.ifBlank {
                            "This phone appears to be rooted, so other apps may be able to read SEC's keys."
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = Danger,
                    )
                }
            }

            SectionLabel("Account")
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(52.dp)
                    .clip(RoundedCornerShape(16.dp))
                    .background(DangerSoft)
                    .border(2.dp, Danger, RoundedCornerShape(16.dp))
                    .clickable { state.signOut() },
                contentAlignment = Alignment.Center,
            ) {
                Text(
                    "Sign out",
                    style = MaterialTheme.typography.labelLarge,
                    color = Danger,
                )
            }

            Spacer(Modifier.height(18.dp))
            Text(
                state.version,
                modifier = Modifier.fillMaxWidth(),
                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                style = MaterialTheme.typography.labelSmall,
                color = InkDim,
            )

            Spacer(Modifier.height(10.dp))
        }
    }




    if (showPassword) {
        PasswordDialog(
            state = state,
            onDismiss = { showPassword = false },
        )
    }


    confirmImport?.let { text ->
        ConfirmDialog(
            title = "Import backup?",
            message = "This writes the backup's local files and signs you out. Sign in with that account afterwards.",
            confirm = "Import",
            onDismiss = { confirmImport = null },
            onConfirm = {
                confirmImport = null
                scope.launch {
                    val error = withContext(Dispatchers.IO) { Engine.importData(text) }
                    if (error == null) state.afterImport() else state.notify(error)
                }
            },
        )
    }

}


@Composable
private fun SelectChip(text: String, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(if (selected) BlueSoft else Card)
            .border(
                if (selected) 2.dp else 1.5.dp,
                if (selected) Blue else LineSoft,
                RoundedCornerShape(50),
            )
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text,
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) Blue else InkSoft,
        )
    }
}

@Composable
private fun ThemeChip(name: String, selected: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(if (selected) BlueSoft else Card)
            .border(
                if (selected) 2.dp else 1.5.dp,
                if (selected) Blue else LineSoft,
                RoundedCornerShape(50),
            )
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Box(
            Modifier
                .size(12.dp)
                .clip(RoundedCornerShape(50))
                .background(Palette.swatch(name)),
        )
        Text(
            Palette.label(name),
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) Blue else InkSoft,
        )
    }
}



@Composable
fun ActionChip(text: String, onClick: () -> Unit) {
    Box(
        Modifier
            .clip(RoundedCornerShape(50))
            .background(Card)
            .border(1.5.dp, LineSoft, RoundedCornerShape(50))
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 7.dp),
    ) {
        Text(
            text,
            style = MaterialTheme.typography.labelMedium,
            color = InkSoft,
        )
    }
}


@Composable
fun ConfirmDialog(
    title: String,
    message: String,
    confirm: String,
    onDismiss: () -> Unit,
    onConfirm: () -> Unit,
) {
    Dialog(onDismissRequest = onDismiss) {
        NeoCard(shadow = 4.dp, contentPadding = PaddingValues(18.dp)) {
            Text(title, style = MaterialTheme.typography.titleMedium, color = Ink)
            Spacer(Modifier.height(8.dp))
            Text(message, style = MaterialTheme.typography.bodySmall, color = InkSoft)
            Spacer(Modifier.height(16.dp))
            Box(
                Modifier
                    .fillMaxWidth()
                    .height(46.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(DangerSoft)
                    .border(1.5.dp, Danger, RoundedCornerShape(14.dp))
                    .clickable { onConfirm() },
                contentAlignment = Alignment.Center,
            ) {
                Text(confirm, style = MaterialTheme.typography.labelLarge, color = Danger)
            }
            Spacer(Modifier.height(8.dp))
            Text(
                "Cancel",
                style = MaterialTheme.typography.labelMedium,
                color = InkSoft,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .clickable { onDismiss() }
                    .padding(vertical = 8.dp),
            )
        }
    }
}

@Composable
private fun InfoRow(label: String, value: String) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.Top) {
        Text(
            label,
            style = MaterialTheme.typography.bodySmall,
            color = InkDim,
            modifier = Modifier.width(74.dp),
        )
        Text(
            value,
            style = MaterialTheme.typography.bodySmall,
            color = InkSoft,
            modifier = Modifier.weight(1f),
        )
    }
}

fun copyToClipboard(context: Context, text: String) {
    val manager = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    manager.setPrimaryClip(ClipData.newPlainText("SEC invite", text))
}


@Composable
private fun PasswordDialog(state: AppState, onDismiss: () -> Unit) {
    var current by remember { mutableStateOf("") }
    var replacement by remember { mutableStateOf("") }

    Dialog(onDismissRequest = onDismiss) {
        NeoCard(shadow = 3.dp, contentPadding = PaddingValues(20.dp)) {
            Text("Change password", style = MaterialTheme.typography.titleLarge, color = Ink)
            Spacer(Modifier.height(14.dp))
            SecTextField(
                value = current,
                onValueChange = { current = it },
                placeholder = "Current password",
                password = true,
            )
            Spacer(Modifier.height(10.dp))
            SecTextField(
                value = replacement,
                onValueChange = { replacement = it },
                placeholder = "New password",
                password = true,
            )
            Spacer(Modifier.height(14.dp))
            GradientButton(
                text = "Change password",
                onClick = {
                    state.changePassword(current, replacement)
                    onDismiss()
                },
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
