package com.example.sec.ui.components

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import java.io.File
import java.io.FileOutputStream
import kotlin.math.max

/**
 * Reads a picked picture, scales it down and writes a small JPEG to the
 * cache directory. Keeps uploads well under the relay's 1 MB limit and
 * avoids shipping a full camera photo over the socket.
 */
fun savePickedPicture(context: Context, uri: Uri): String? {
    val bitmap = try {
        context.contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it) }
    } catch (t: Throwable) {
        null
    } ?: return null

    val largest = max(bitmap.width, bitmap.height)
    val scale = if (largest > 512) 512f / largest else 1f
    val scaled = if (scale < 1f) {
        Bitmap.createScaledBitmap(
            bitmap,
            (bitmap.width * scale).toInt().coerceAtLeast(1),
            (bitmap.height * scale).toInt().coerceAtLeast(1),
            true,
        )
    } else {
        bitmap
    }

    val file = File(context.cacheDir, "picture_${System.currentTimeMillis()}.jpg")
    try {
        FileOutputStream(file).use { out ->
            scaled.compress(Bitmap.CompressFormat.JPEG, 82, out)
        }
    } catch (t: Throwable) {
        return null
    } finally {
        if (scaled !== bitmap) scaled.recycle()
        bitmap.recycle()
    }
    return file.absolutePath
}
