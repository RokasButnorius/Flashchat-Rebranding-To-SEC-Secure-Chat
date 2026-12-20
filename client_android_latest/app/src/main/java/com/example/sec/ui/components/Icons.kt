package com.example.sec.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Bluetooth
import androidx.compose.material.icons.filled.Call
import androidx.compose.material.icons.filled.CallEnd
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ContentCopy
import androidx.compose.material.icons.filled.Headphones
import androidx.compose.material.icons.filled.KeyboardArrowRight
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.MicOff
import androidx.compose.material.icons.filled.ScreenShare
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.SignalCellularAlt
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material.icons.filled.VolumeUp
import androidx.compose.material.icons.filled.Wifi
import androidx.compose.material.icons.filled.WifiOff
import androidx.compose.material3.Icon
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp

/** Standard Material symbols, so the app's controls look like every other
 *  Android app instead of carrying a hand-drawn set. */
enum class Glyph {
    Back, Send, Search, Sliders, Plus, Close, Copy, Check, Lock, Chevron,
    Mic, MicOff, Speaker, Headphones, Hangup, Phone, Bluetooth, Camera, Screen,
    Wifi, WifiOff, SignalBad,
}

private fun vectorFor(glyph: Glyph): ImageVector? = when (glyph) {
    Glyph.Back -> Icons.AutoMirrored.Filled.ArrowBack
    Glyph.Send -> Icons.AutoMirrored.Filled.Send
    Glyph.Search -> Icons.Filled.Search
    Glyph.Sliders -> Icons.Filled.Tune
    Glyph.Plus -> Icons.Filled.Add
    Glyph.Close -> Icons.Filled.Close
    Glyph.Copy -> Icons.Filled.ContentCopy
    Glyph.Check -> Icons.Filled.Check
    Glyph.Lock -> Icons.Filled.Lock
    Glyph.Chevron -> Icons.Filled.KeyboardArrowRight
    Glyph.Mic -> Icons.Filled.Mic
    Glyph.MicOff -> Icons.Filled.MicOff
    Glyph.Speaker -> Icons.Filled.VolumeUp
    Glyph.Headphones -> Icons.Filled.Headphones
    Glyph.Hangup -> Icons.Filled.CallEnd
    Glyph.Phone -> Icons.Filled.Call
    Glyph.Bluetooth -> Icons.Filled.Bluetooth
    Glyph.Camera -> Icons.Filled.Videocam
    Glyph.Screen -> Icons.Filled.ScreenShare
    Glyph.Wifi -> Icons.Filled.Wifi
    Glyph.WifiOff -> Icons.Filled.WifiOff
    Glyph.SignalBad -> Icons.Filled.SignalCellularAlt
}

@Composable
fun SecIcon(
    glyph: Glyph,
    tint: Color,
    size: Dp = 22.dp,
    stroke: Dp = 2.dp,
    modifier: Modifier = Modifier,
) {
    val vector = vectorFor(glyph)
    if (vector != null) {
        Icon(
            imageVector = vector,
            contentDescription = null,
            tint = tint,
            modifier = modifier.size(size),
        )
        return
    }
    Canvas(modifier.size(size)) {
        drawCircle(tint, radius = this.size.minDimension * 0.04f)
    }
}
