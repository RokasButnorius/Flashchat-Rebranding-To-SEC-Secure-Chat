package com.example.sec.data

import org.json.JSONObject

const val NOT_FRIEND_MSG =
    "Oh! Looks Like This User Hasnt Accepted Your Friend Request! Wait Until The Persons Profile Isnt Grayed Out"

data class Contact(
    val userId: String,
    val bio: String = "",
    val avatarId: String = "default",
    val online: Boolean = false,
    val lastText: String = "",
    val lastTs: Long = 0L,
    val avatarVersion: Int = 0,
    val relation: String = "",
)

data class Message(
    val id: String,
    val peer: String,
    val text: String,
    val mine: Boolean,
    val ts: Long,
    val system: Boolean = false,
)

data class LoginResult(
    val ok: Boolean,
    val userId: String = "",
    val error: String? = null,
)

fun JSONObject.toContact(): Contact = Contact(
    userId = optString("user_id"),
    bio = "",
    avatarId = optString("avatar_id", "default").ifBlank { "default" },
    online = optBoolean("online", false),
    avatarVersion = optInt("avatar_version", 0),
    relation = optString("relation", ""),
)

