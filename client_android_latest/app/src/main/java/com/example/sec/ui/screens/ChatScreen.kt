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
import androidx.compose.foundation.layout.displayCutoutPadding
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import com.example.sec.data.AppState
import com.example.sec.data.Message
import com.example.sec.data.NOT_FRIEND_MSG
import com.example.sec.ui.components.Avatar
import com.example.sec.ui.components.Glyph
import com.example.sec.ui.components.GradientButton
import com.example.sec.ui.components.NeoCard
import com.example.sec.ui.components.SecIcon
import com.example.sec.ui.components.SecTextField
import com.example.sec.ui.components.neoShadow
import com.example.sec.ui.components.sideCutoutPadding
import com.example.sec.ui.formatClock
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueDeep
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Danger
import com.example.sec.ui.theme.DangerSoft
import com.example.sec.ui.theme.PrimaryGradient
import com.example.sec.ui.theme.GreenDeep
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import com.example.sec.ui.theme.LineSoft
import com.example.sec.ui.theme.Paper

@Composable
fun ChatScreen(state: AppState) {
    val peer = state.peerId ?: return
    val contact = state.contacts[peer]
    val messages = state.conversation(peer)
    val listState = rememberLazyListState()
    val context = androidx.compose.ui.platform.LocalContext.current
    var input by remember(peer) { mutableStateOf("") }
    var showProfile by remember(peer) { mutableStateOf(false) }

    LaunchedEffect(peer, messages.size) {
        if (messages.isNotEmpty()) listState.scrollToItem(0)
    }

    val send = {
        val body = input.trim()
        if (body.isNotEmpty()) {
            state.send(body)
            input = ""
        }
    }

    Column(
        Modifier
            .fillMaxSize()
            .background(Paper)
            .imePadding()
    ) {
        // ---- header -------------------------------------------------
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
            ) {
                SecIcon(Glyph.Back, Ink, 20.dp, 2.dp)
            }

            Avatar(
                name = peer,
                avatarId = if (state.isFriend(peer)) (contact?.avatarId ?: "default") else "default",
                online = contact?.online == true,
                size = 40.dp,
                modifier = Modifier
                    .alpha(if (state.isFriend(peer)) 1f else 0.35f)
                    .clickable { showProfile = true },
                imagePath = if (state.isFriend(peer)) state.avatarPaths[peer] else null,
            )

            Spacer(Modifier.width(10.dp))

            Column(Modifier.weight(1f).clickable { showProfile = true }) {
                Text(
                    peer,
                    style = MaterialTheme.typography.titleMedium,
                    color = Ink,
                    maxLines = 1,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                )
                Text(
                    if (contact?.online == true) "online" else "offline",
                    style = MaterialTheme.typography.bodySmall,
                    color = if (contact?.online == true) GreenDeep else InkDim,
                )
            }

            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                CallChip("Call") {
                    if (!state.isFriend(peer)) {
                        state.notify(NOT_FRIEND_MSG)
                    } else {
                        val intent = android.content.Intent(context, com.example.sec.calls.CallActivity::class.java)
                            .putExtra(com.example.sec.calls.CallActivity.EXTRA_PEER, peer)
                            .putExtra(
                                com.example.sec.calls.CallActivity.EXTRA_DIRECTION,
                                com.example.sec.calls.CallActivity.DIRECTION_OUTGOING,
                            )
                        context.startActivity(intent)
                    }
                }
                CallChip("Video") {
                    if (!state.isFriend(peer)) {
                        state.notify(NOT_FRIEND_MSG)
                    } else {
                        val intent = android.content.Intent(context, com.example.sec.calls.CallActivity::class.java)
                            .putExtra(com.example.sec.calls.CallActivity.EXTRA_PEER, peer)
                            .putExtra(
                                com.example.sec.calls.CallActivity.EXTRA_DIRECTION,
                                com.example.sec.calls.CallActivity.DIRECTION_OUTGOING,
                            )
                            .putExtra(com.example.sec.calls.CallActivity.EXTRA_VIDEO, true)
                        context.startActivity(intent)
                    }
                }
            }
            }

            Box(Modifier.fillMaxWidth().height(2.dp).background(Line))
        }

        // ---- messages -----------------------------------------------
        LazyColumn(
            state = listState,
            reverseLayout = true,
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(messages.reversed(), key = { it.id }) { message ->
                MessageBubble(message)
            }

            item {
                Text(
                    "Messages in this chat are end-to-end encrypted. Only you and $peer hold the keys.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkDim,
                    textAlign = TextAlign.Center,
                    modifier = Modifier
                        .fillMaxWidth()
                        .padding(horizontal = 24.dp, vertical = 8.dp),
                )
            }
        }

        // ---- composer -----------------------------------------------
        Column(Modifier.fillMaxWidth().background(Card)) {
            Box(Modifier.fillMaxWidth().height(2.dp).background(Line))
            Row(
                Modifier
                    .fillMaxWidth()
                    .navigationBarsPadding()
                    .sideCutoutPadding()
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                SecTextField(
                    value = input,
                    onValueChange = { input = it },
                    placeholder = "Message…",
                    modifier = Modifier.weight(1f),
                    imeAction = androidx.compose.ui.text.input.ImeAction.Send,
                    onImeAction = { send() },
                )

                Spacer(Modifier.width(10.dp))

                Box(
                    Modifier
                        .size(50.dp)
                        .neoShadow(CircleShape, 3.dp)
                        .padding(3.dp)
                ) {
                    Box(
                        Modifier
                            .fillMaxSize()
                            .clip(CircleShape)
                            .background(Brush.horizontalGradient(PrimaryGradient))
                            .border(2.dp, Line, CircleShape)
                            .clickable(enabled = input.isNotBlank()) { send() },
                        contentAlignment = Alignment.Center,
                    ) {
                        SecIcon(Glyph.Send, Color.White, 20.dp, 2.2.dp)
                    }
                }
            }
        }
    }

    if (showProfile) {
        PeerProfileDialog(state, peer) { showProfile = false }
    }
}

@Composable
private fun CallChip(text: String, onClick: () -> Unit) {
    Box(
        Modifier
            .clip(RoundedCornerShape(50))
            .border(1.5.dp, Blue, RoundedCornerShape(50))
            .clickable { onClick() }
            .padding(horizontal = 12.dp, vertical = 6.dp),
    ) {
        Text(
            text,
            style = MaterialTheme.typography.labelSmall,
            color = Blue,
        )
    }
}

@Composable
private fun PeerProfileDialog(state: AppState, peer: String, onClose: () -> Unit) {
    val contact = state.contacts[peer]
    val friend = state.isFriend(peer)
    val incoming = state.incomingRequests.contains(peer)
    val outgoing = state.outgoingRequests.contains(peer)
    Dialog(onDismissRequest = onClose) {
        NeoCard(shadow = 4.dp, contentPadding = PaddingValues(20.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Avatar(
                    name = peer,
                    avatarId = if (friend) (contact?.avatarId ?: "default") else "default",
                    size = 64.dp,
                    modifier = Modifier.alpha(if (friend) 1f else 0.35f),
                    imagePath = if (friend) state.avatarPaths[peer] else null,
                )
                Spacer(Modifier.width(14.dp))
                Column(Modifier.weight(1f)) {
                    Text(
                        peer,
                        style = MaterialTheme.typography.titleLarge,
                        color = if (friend) Ink else InkDim,
                        maxLines = 1,
                    )
                    Text(
                        when {
                            !friend && outgoing -> "Friend request sent"
                            !friend && incoming -> "Wants to be friends"
                            !friend -> "Not friends yet"
                            contact?.online == true -> "online"
                            else -> "offline"
                        },
                        style = MaterialTheme.typography.bodySmall,
                        color = if (friend && contact?.online == true) GreenDeep else InkDim,
                    )
                }
            }

            Spacer(Modifier.height(18.dp))

            if (friend) {
                Box(
                    Modifier
                        .fillMaxWidth()
                        .height(48.dp)
                        .clip(RoundedCornerShape(14.dp))
                        .background(DangerSoft)
                        .border(1.5.dp, Danger, RoundedCornerShape(14.dp))
                        .clickable {
                            state.removeContact(peer)
                            onClose()
                        },
                    contentAlignment = Alignment.Center,
                ) {
                    Text(
                        "Remove friend",
                        style = MaterialTheme.typography.labelLarge,
                        color = Danger,
                    )
                }
            } else if (incoming) {
                GradientButton(
                    text = "Accept friend request",
                    onClick = {
                        state.acceptFriendRequest(peer)
                        onClose()
                    },
                    height = 48.dp,
                )
                Spacer(Modifier.height(8.dp))
                Text(
                    "Decline request",
                    style = MaterialTheme.typography.labelMedium,
                    color = Danger,
                    textAlign = TextAlign.Center,
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(10.dp))
                        .clickable {
                            state.declineFriendRequest(peer)
                            onClose()
                        }
                        .padding(vertical = 8.dp),
                )
            } else if (outgoing) {
                Text(
                    "Oh! Looks Like This User Hasnt Accepted Your Friend Request! Wait Until The Persons Profile Isnt Grayed Out",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
                )
            } else {
                GradientButton(
                    text = "Add friend",
                    onClick = {
                        state.addContact(peer)
                        onClose()
                    },
                    height = 48.dp,
                )
            }

            Spacer(Modifier.height(10.dp))
            Text(
                "Close",
                style = MaterialTheme.typography.labelMedium,
                color = InkSoft,
                textAlign = TextAlign.Center,
                modifier = Modifier
                    .fillMaxWidth()
                    .clip(RoundedCornerShape(10.dp))
                    .clickable { onClose() }
                    .padding(vertical = 8.dp),
            )
        }
    }
}

@Composable
private fun MessageBubble(message: Message) {
    if (message.system) {
        Row(
            Modifier.fillMaxWidth(),
            horizontalArrangement = Arrangement.Center,
        ) {
            Text(
                message.text,
                style = MaterialTheme.typography.bodySmall,
                color = if (message.text.startsWith("Not delivered")) Danger else InkDim,
                textAlign = TextAlign.Center,
                modifier = Modifier
                    .clip(RoundedCornerShape(12.dp))
                    .background(Card.copy(alpha = 0.7f))
                    .padding(horizontal = 12.dp, vertical = 6.dp),
            )
        }
        return
    }

    val shape = if (message.mine) {
        RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp, bottomEnd = 5.dp, bottomStart = 18.dp)
    } else {
        RoundedCornerShape(topStart = 18.dp, topEnd = 18.dp, bottomEnd = 18.dp, bottomStart = 5.dp)
    }

    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = if (message.mine) Arrangement.End else Arrangement.Start,
    ) {
        Column(
            Modifier
                .widthIn(max = 300.dp)
                .clip(shape)
                .then(
                    if (message.mine) {
                        Modifier.background(BlueDeep)
                    } else {
                        Modifier.background(Card)
                    }
                )
                .border(
                    if (message.mine) 2.dp else 1.5.dp,
                    if (message.mine) Blue else LineSoft,
                    shape,
                )
                .padding(horizontal = 14.dp, vertical = 9.dp),
        ) {
            Text(
                message.text,
                style = MaterialTheme.typography.bodyLarge,
                color = if (message.mine) Color.White else Ink,
            )
            Spacer(Modifier.height(3.dp))
            Text(
                formatClock(message.ts),
                style = MaterialTheme.typography.labelSmall,
                fontSize = 9.sp,
                color = if (message.mine) Color.White.copy(alpha = 0.72f) else InkDim,
                modifier = Modifier.align(Alignment.End),
            )
        }
    }
}
