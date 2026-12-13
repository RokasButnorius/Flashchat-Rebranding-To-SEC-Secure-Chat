package com.example.sec.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable

// One deliberate look, everywhere: black pages, deep blue panels, ink-on-dark
// text, light blue accents. (No dynamic colour -- Material You would repaint
// the brand with the user's wallpaper.)
private val SecColors = darkColorScheme(
    primary = Blue,
    onPrimary = Paper,
    primaryContainer = BlueSoft,
    onPrimaryContainer = Blue,
    secondary = Green,
    onSecondary = Paper,
    secondaryContainer = GreenSoft,
    onSecondaryContainer = Green,
    background = Paper,
    onBackground = Ink,
    surface = Card,
    onSurface = Ink,
    surfaceVariant = BlueSoft,
    onSurfaceVariant = InkSoft,
    outline = Line,
    error = Danger,
    onError = Paper,
)

@Composable
fun SECTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = SecColors,
        typography = Typography,
        content = content,
    )
}
