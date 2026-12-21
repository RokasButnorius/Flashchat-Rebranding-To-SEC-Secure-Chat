package com.example.sec.ui.screens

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
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.displayCutoutPadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.ui.draw.alpha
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
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import com.example.sec.data.AppState
import com.example.sec.data.Contact
import com.example.sec.ui.components.Avatar
import com.example.sec.ui.components.Glyph
import com.example.sec.ui.components.NeoCard
import com.example.sec.ui.components.SecIcon
import com.example.sec.ui.components.SecTextField
import com.example.sec.ui.components.SectionLabel
import com.example.sec.ui.components.sideCutoutPadding
import com.example.sec.ui.formatListTime
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueDeep
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Danger
import com.example.sec.ui.theme.DangerSoft
import com.example.sec.ui.theme.PrimaryGradient
import com.example.sec.ui.theme.GreenDeep
import com.example.sec.ui.theme.Header
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import com.example.sec.ui.theme.LineSoft
import com.example.sec.ui.theme.Paper
import com.example.sec.ui.theme.AppFont
import kotlinx.coroutines.delay

@Composable
fun ConversationsScreen(state: AppState) {

    LaunchedEffect(state.searchQuery) {
        val query = state.searchQuery.trim()
        if (query.length >= 2) {
            delay(400)
            state.runSearch(query)
        }
    }

    Column(Modifier.fillMaxSize().background(Paper)) {

        // ---- header -------------------------------------------------
        Column(
            Modifier
                .fillMaxWidth()
                .clip(RoundedCornerShape(bottomStart = 26.dp, bottomEnd = 26.dp))
                .background(Header)
                .border(
                    2.dp,
                    Line,
                    RoundedCornerShape(bottomStart = 26.dp, bottomEnd = 26.dp),
                )
                .statusBarsPadding()
                .displayCutoutPadding()
                .padding(horizontal = 18.dp, vertical = 14.dp)
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        "SEC",
                        style = MaterialTheme.typography.labelSmall,
                        color = Ink.copy(alpha = 0.75f),
                    )
                    Text(
                        "Messages",
                        style = MaterialTheme.typography.headlineSmall,
                        color = Ink,
                    )
                }

                Avatar(
                    name = state.userId,
                    avatarId = state.avatarId,
                    size = 40.dp,
                    modifier = Modifier
                        .clip(CircleShape)
                        .clickable { state.openSettings() },
                    imagePath = state.avatarPaths[state.userId],
                )

                Spacer(Modifier.width(10.dp))

                Box(
                    Modifier
                        .size(40.dp)
                        .clip(CircleShape)
                        .background(Card)
                        .border(2.dp, Line, CircleShape)
                        .clickable { state.openSettings() },
                    contentAlignment = Alignment.Center,
                ) {
                    SecIcon(Glyph.Sliders, Ink, 18.dp, 2.dp)
                }
            }

            Spacer(Modifier.height(12.dp))

            Text(
                if (state.connected) {
                    "End-to-end encrypted · ${state.contacts.size} chats"
                } else {
                    "Reconnecting…"
                },
                style = MaterialTheme.typography.bodySmall,
                color = Ink.copy(alpha = 0.8f),
            )
        }

        // ---- search -------------------------------------------------
        val clearButton: (@Composable () -> Unit)? = if (state.searchQuery.isNotBlank()) {
            {
                Box(
                    Modifier
                        .padding(end = 12.dp)
                        .size(22.dp)
                        .clip(CircleShape)
                        .clickable { state.dismissSearch() },
                    contentAlignment = Alignment.Center,
                ) { SecIcon(Glyph.Close, InkSoft, 14.dp, 1.8.dp) }
            }
        } else {
            null
        }

        SecTextField(
            value = state.searchQuery,
            onValueChange = { state.updateSearch(it) },
            placeholder = "Search a username",
            modifier = Modifier.padding(horizontal = 18.dp, vertical = 12.dp),
            leading = { SecIcon(Glyph.Search, InkDim, 18.dp) },
            trailing = clearButton,
        )

        state.notice?.let { message ->
            NeoCard(
                modifier = Modifier.padding(horizontal = 18.dp),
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
            Spacer(Modifier.height(10.dp))
        }

        // ---- list ---------------------------------------------------
        val results = state.searchResults
        val searching = state.searching

        LazyColumn(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth()
                .navigationBarsPadding()
                .sideCutoutPadding(),
            contentPadding = PaddingValues(start = 18.dp, end = 18.dp, top = 4.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            if (state.searchQuery.trim().length >= 2) {
                item { SectionLabel("Search results") }
                if (results.isEmpty() && !searching) {
                    item {
                        Text(
                            "No user found with that ID.",
                            style = MaterialTheme.typography.bodySmall,
                            color = InkSoft,
                            modifier = Modifier.padding(horizontal = 4.dp, vertical = 8.dp),
                        )
                    }
                }
                items(results, key = { "search-${it.userId}" }) { contact ->
                    SearchResultRow(
                        contact = contact,
                        imagePath = state.avatarPaths[contact.userId],
                        onOpen = { state.openChat(contact.userId) },
                        onAdd = { state.addContact(contact.userId) },
                        onAccept = { state.acceptFriendRequest(contact.userId) },
                    )
                }
                item { Spacer(Modifier.height(4.dp)) }
            }

            if (state.incomingRequests.isNotEmpty()) {
                item { SectionLabel("Friend requests") }
                items(state.incomingRequests, key = { "req-$it" }) { user ->
                    FriendRequestRow(
                        user = user,
                        onAccept = { state.acceptFriendRequest(user) },
                        onDecline = { state.declineFriendRequest(user) },
                    )
                }
                item { Spacer(Modifier.height(4.dp)) }
            }

            if (state.outgoingRequests.isNotEmpty()) {
                item {
                    Text(
                        "Waiting for: " + state.outgoingRequests.joinToString(", "),
                        style = MaterialTheme.typography.bodySmall,
                        color = InkDim,
                        modifier = Modifier.padding(horizontal = 4.dp, vertical = 2.dp),
                    )
                }
            }

            item { SectionLabel("Chats") }

            if (state.sortedContacts.isEmpty()) {
                item { EmptyChatsCard() }
            } else {
                items(state.sortedContacts, key = { it.userId }) { contact ->
                    ContactRow(
                        contact = contact,
                        friend = state.isFriend(contact.userId),
                        imagePath = state.avatarPaths[contact.userId],
                        onClick = { state.openChat(contact.userId) },
                    )
                }
            }
        }
    }
}

@Composable
private fun ContactRow(contact: Contact, friend: Boolean, imagePath: String?, onClick: () -> Unit) {
    NeoCard(
        shape = RoundedCornerShape(16.dp),
        shadow = 2.dp,
        contentPadding = PaddingValues(12.dp),
        onClick = onClick,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Avatar(
                name = contact.userId,
                avatarId = if (friend) contact.avatarId else "default",
                online = contact.online,
                size = 46.dp,
                modifier = Modifier.alpha(if (friend) 1f else 0.35f),
                imagePath = if (friend) imagePath else null,
            )
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    contact.userId,
                    style = MaterialTheme.typography.titleMedium,
                    color = Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(2.dp))
                Text(
                    text = "DM · " + contact.lastText.ifBlank {
                        contact.bio.ifBlank {
                            if (contact.online) "Online — say hello" else "No messages yet"
                        }
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = if (contact.lastTs > 0) InkSoft else InkDim,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            if (contact.lastTs > 0) {
                Spacer(Modifier.width(8.dp))
                Text(
                    formatListTime(contact.lastTs),
                    style = MaterialTheme.typography.labelSmall,
                    color = InkDim,
                    fontSize = 9.sp,
                )
            }
            Spacer(Modifier.width(6.dp))
            SecIcon(Glyph.Chevron, InkDim, 16.dp, 1.8.dp)
        }
    }
}

@Composable
private fun SearchResultRow(
    contact: Contact,
    imagePath: String?,
    onOpen: () -> Unit,
    onAdd: () -> Unit,
    onAccept: () -> Unit,
) {
    val relation = contact.relation.ifBlank { "none" }
    val friend = relation == "friends"
    NeoCard(
        shape = RoundedCornerShape(16.dp),
        shadow = 2.dp,
        contentPadding = PaddingValues(12.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Avatar(
                contact.userId,
                if (friend) contact.avatarId else "default",
                contact.online,
                44.dp,
                modifier = Modifier.alpha(if (friend) 1f else 0.35f),
                imagePath = if (friend) imagePath else null,
            )
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    contact.userId,
                    style = MaterialTheme.typography.titleMedium,
                    color = if (friend) Ink else InkDim,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    when (relation) {
                        "friends" -> if (contact.online) "online" else "offline"
                        "outgoing" -> "Friend request sent"
                        "incoming" -> "Wants to be friends"
                        else -> "Not friends yet"
                    },
                    style = MaterialTheme.typography.bodySmall,
                    color = InkDim,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
            Spacer(Modifier.width(8.dp))
            val label = when (relation) {
                "friends" -> "Open"
                "outgoing" -> "Sent"
                "incoming" -> "Accept"
                else -> "Add"
            }
            val filled = relation == "friends" || relation == "incoming"
            val fill = if (filled) {
                Modifier.background(BlueSoft)
            } else {
                Modifier.background(Brush.horizontalGradient(PrimaryGradient))
            }
            Box(
                Modifier
                    .clip(RoundedCornerShape(50))
                    .then(fill)
                    .border(
                        1.5.dp,
                        if (filled) BlueDeep else Line,
                        RoundedCornerShape(50),
                    )
                    .clickable(enabled = relation != "outgoing") {
                        when (relation) {
                            "friends" -> onOpen()
                            "incoming" -> onAccept()
                            "outgoing" -> Unit
                            else -> onAdd()
                        }
                    }
                    .padding(horizontal = 14.dp, vertical = 7.dp),
            ) {
                Text(
                    label,
                    style = MaterialTheme.typography.labelMedium,
                    color = if (filled) BlueDeep else Color.White,
                    fontFamily = AppFont,
                    fontWeight = FontWeight.SemiBold,
                )
            }
        }
    }
}

@Composable
private fun FriendRequestRow(
    user: String,
    onAccept: () -> Unit,
    onDecline: () -> Unit,
) {
    NeoCard(
        shape = RoundedCornerShape(16.dp),
        shadow = 2.dp,
        contentPadding = PaddingValues(12.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Avatar(user, "default", size = 44.dp, modifier = Modifier.alpha(0.35f))
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(
                    user,
                    style = MaterialTheme.typography.titleMedium,
                    color = Ink,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    "wants to be friends",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkDim,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                Box(
                    Modifier
                        .clip(RoundedCornerShape(50))
                        .background(DangerSoft)
                        .border(1.5.dp, Danger, RoundedCornerShape(50))
                        .clickable { onDecline() }
                        .padding(horizontal = 10.dp, vertical = 7.dp),
                ) {
                    Text(
                        "Decline",
                        style = MaterialTheme.typography.labelMedium,
                        color = Danger,
                        fontFamily = AppFont,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
                Box(
                    Modifier
                        .clip(RoundedCornerShape(50))
                        .background(BlueSoft)
                        .border(1.5.dp, BlueDeep, RoundedCornerShape(50))
                        .clickable { onAccept() }
                        .padding(horizontal = 12.dp, vertical = 7.dp),
                ) {
                    Text(
                        "Accept",
                        style = MaterialTheme.typography.labelMedium,
                        color = BlueDeep,
                        fontFamily = AppFont,
                        fontWeight = FontWeight.SemiBold,
                    )
                }
            }
        }
    }
}

@Composable
private fun EmptyChatsCard() {
    NeoCard(shadow = 3.dp, contentPadding = PaddingValues(22.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Box(
                Modifier
                    .size(52.dp)
                    .clip(CircleShape)
                    .background(BlueSoft)
                    .border(2.dp, LineSoft, CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                SecIcon(Glyph.Lock, GreenDeep, 22.dp)
            }
            Spacer(Modifier.width(14.dp))
            Column {
                Text(
                    "No conversations yet",
                    style = MaterialTheme.typography.titleMedium,
                    color = Ink,
                )
                Spacer(Modifier.height(3.dp))
                Text(
                    "Search a username above, add them, and the first message will set up an encrypted session automatically.",
                    style = MaterialTheme.typography.bodySmall,
                    color = InkSoft,
                )
            }
        }
    }
}


