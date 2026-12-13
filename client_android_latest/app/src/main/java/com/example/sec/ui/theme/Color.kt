package com.example.sec.ui.theme

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.graphics.Color

// Four palettes shared with the desktop client. The selected one is a Compose
// state, so changing it repaints the whole UI without restarting the app.
object Palette {
    const val DEFAULT = "default"
    const val PURPLE = "purple"
    const val ORANGE = "orange"
    const val TEAL = "teal"

    val names = listOf(DEFAULT, PURPLE, ORANGE, TEAL)

    private val selected = mutableStateOf(DEFAULT)

    var mode: String
        get() = selected.value
        set(value) {
            selected.value = if (value in names) value else DEFAULT
        }

    fun swatch(name: String): Color = when (name) {
        PURPLE -> Color(0xFFC08BFF)
        ORANGE -> Color(0xFFFFB067)
        TEAL -> Color(0xFF5FE0C8)
        else -> Color(0xFF62B6FF)
    }

    fun label(name: String): String = when (name) {
        PURPLE -> "Royal Purple"
        ORANGE -> "Ember"
        TEAL -> "Teal"
        else -> "Midnight Blue"
    }
}

private fun pick(default: Long, purple: Long, orange: Long, teal: Long): Color =
    Color(
        when (Palette.mode) {
            Palette.PURPLE -> purple
            Palette.ORANGE -> orange
            Palette.TEAL -> teal
            else -> default
        }
    )

// Dark palette. Black pages, deep panels, one accent colour for anything that
// has to read as interactive, green kept for the action gradient.
val Paper = Color(0xFF05070A)
val Header: Color get() = pick(0xFF0A1626, 0xFF140D24, 0xFF1F1207, 0xFF06201E)
val Card: Color get() = pick(0xFF0E1A2B, 0xFF1A1230, 0xFF22160C, 0xFF0B2320)
val CardRaised: Color get() = pick(0xFF122338, 0xFF231840, 0xFF2E1D0F, 0xFF10302C)

val Ink = Color(0xFFEAF2FF)
val InkSoft = Color(0xFF9DB3D2)
val InkDim = Color(0xFF6C819F)

val Green = Color(0xFF19B57A)
val GreenDeep = Color(0xFF0F7F55)
val GreenSoft = Color(0xFF0C2A20)

val Blue: Color get() = pick(0xFF62B6FF, 0xFFC08BFF, 0xFFFFB067, 0xFF5FE0C8)
val BlueDeep: Color get() = pick(0xFF123C6B, 0xFF3B2260, 0xFF5A2E12, 0xFF0F4A46)
val BlueSoft: Color get() = pick(0xFF10243C, 0xFF241738, 0xFF311D0E, 0xFF0D2E2A)

val Line: Color get() = pick(0xFF24415F, 0xFF4A3168, 0xFF5C3A20, 0xFF1F4A45)
val LineSoft: Color get() = pick(0x332A4A6E, 0x334A3168, 0x335C3A20, 0x331F4A45)

val Danger = Color(0xFFFF6B6B)
val DangerSoft = Color(0xFF2A1418)

// Action gradients: primary runs blue to green, the alternate the other way,
// so paired buttons stay in the same family without looking identical.
val PrimaryGradient: List<Color> get() = listOf(BlueDeep, Green)
val AlternateGradient: List<Color> get() = listOf(Green, BlueDeep)
