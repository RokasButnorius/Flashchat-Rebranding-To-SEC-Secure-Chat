package com.example.sec.ui.components

import androidx.compose.foundation.background
import androidx.compose.foundation.Image
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.OutlinedTextFieldDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Outline
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.Shape
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.graphics.drawscope.translate
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.example.sec.ui.theme.Blue
import com.example.sec.ui.theme.BlueSoft
import com.example.sec.ui.theme.Card
import com.example.sec.ui.theme.Green
import com.example.sec.ui.theme.PrimaryGradient
import com.example.sec.ui.theme.Header
import com.example.sec.ui.theme.Ink
import com.example.sec.ui.theme.InkDim
import com.example.sec.ui.theme.InkSoft
import com.example.sec.ui.theme.Line
import com.example.sec.ui.theme.LineSoft
import com.example.sec.ui.theme.Paper
import com.example.sec.ui.theme.AppFont

/** Cutout insets on the sides only. The top inset belongs to whichever
 *  header already applies the status bar padding. */
@Composable
fun Modifier.sideCutoutPadding(): Modifier =
    windowInsetsPadding(WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal))

/** Black page with a flat deep-blue band across the top. */
@Composable
fun AppBackground(
    modifier: Modifier = Modifier,
    content: @Composable BoxScope.() -> Unit,
) {
    Box(
        modifier
            .fillMaxSize()
            .background(Paper)
    ) {
        Box(
            Modifier
                .fillMaxWidth()
                .fillMaxHeight(0.34f)
                .background(Header)
        )
        content()
    }
}

/** Hard offset shadow, like the website's cards. */
fun Modifier.neoShadow(
    shape: Shape = RoundedCornerShape(18.dp),
    offset: Dp = 4.dp,
    color: Color = Line,
): Modifier = drawBehind {
    val o = offset.toPx()
    if (o <= 0f) return@drawBehind
    val outline = shape.createOutline(
        Size(size.width - o, size.height - o),
        layoutDirection,
        this,
    )
    translate(left = o, top = o) {
        when (outline) {
            is Outline.Rounded -> drawPath(
                Path().apply { addRoundRect(outline.roundRect) },
                color = color,
            )

            is Outline.Generic -> drawPath(outline.path, color = color)

            is Outline.Rectangle -> drawRect(
                color = color,
                topLeft = outline.rect.topLeft,
                size = outline.rect.size,
            )
        }
    }
}

@Composable
fun NeoCard(
    modifier: Modifier = Modifier,
    color: Color = Card,
    shape: Shape = RoundedCornerShape(20.dp),
    border: Dp = 2.dp,
    shadow: Dp = 4.dp,
    contentPadding: PaddingValues = PaddingValues(18.dp),
    onClick: (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    Box(modifier.neoShadow(shape, shadow).padding(end = shadow, bottom = shadow)) {
        Column(
            Modifier
                .fillMaxWidth()
                .clip(shape)
                .background(color)
                .border(border, Line, shape)
                .then(if (onClick != null) Modifier.clickable { onClick() } else Modifier)
                .padding(contentPadding),
            content = content,
        )
    }
}

@Composable
fun GradientButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    loading: Boolean = false,
    colors: List<Color> = PrimaryGradient,
    height: Dp = 54.dp,
) {
    val shape = RoundedCornerShape(16.dp)
    Box(
        modifier
            .height(height)
            .alpha(if (enabled) 1f else 0.5f)
            .neoShadow(shape, 3.dp)
            .padding(end = 3.dp, bottom = 3.dp)
    ) {
        Row(
            Modifier
                .fillMaxSize()
                .clip(shape)
                .background(Brush.horizontalGradient(colors))
                .border(2.dp, Line, shape)
                .clickable(enabled = enabled && !loading) { onClick() },
            horizontalArrangement = Arrangement.Center,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            if (loading) {
                CircularProgressIndicator(
                    modifier = Modifier.size(20.dp),
                    color = Color.White,
                    strokeWidth = 2.dp,
                )
            } else {
                Text(
                    text = text,
                    color = Color.White,
                    fontFamily = AppFont,
                    fontWeight = FontWeight.Bold,
                    fontSize = 16.sp,
                    letterSpacing = 0.2.sp,
                )
            }
        }
    }
}

@Composable
fun SecTextField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    modifier: Modifier = Modifier,
    leading: (@Composable () -> Unit)? = null,
    trailing: (@Composable () -> Unit)? = null,
    password: Boolean = false,
    visible: Boolean = true,
    keyboardType: KeyboardType = KeyboardType.Text,
    imeAction: ImeAction = ImeAction.Next,
    enabled: Boolean = true,
    singleLine: Boolean = true,
    onImeAction: (() -> Unit)? = null,
) {
    OutlinedTextField(
        value = value,
        onValueChange = onValueChange,
        modifier = modifier.fillMaxWidth(),
        placeholder = {
            Text(placeholder, style = MaterialTheme.typography.bodyLarge, color = InkDim)
        },
        leadingIcon = leading,
        trailingIcon = trailing,
        singleLine = singleLine,
        enabled = enabled,
        shape = RoundedCornerShape(14.dp),
        textStyle = MaterialTheme.typography.bodyLarge.copy(color = Ink),
        visualTransformation = if (password && !visible) {
            PasswordVisualTransformation()
        } else {
            VisualTransformation.None
        },
        keyboardOptions = KeyboardOptions(keyboardType = keyboardType, imeAction = imeAction),
        keyboardActions = KeyboardActions(
            onDone = { onImeAction?.invoke() },
            onSend = { onImeAction?.invoke() },
        ),
        colors = OutlinedTextFieldDefaults.colors(
            focusedTextColor = Ink,
            unfocusedTextColor = Ink,
            disabledTextColor = InkDim,
            focusedContainerColor = Card,
            unfocusedContainerColor = Card,
            disabledContainerColor = Card,
            focusedBorderColor = Blue,
            unfocusedBorderColor = LineSoft,
            disabledBorderColor = LineSoft,
            cursorColor = Blue,
            focusedPlaceholderColor = InkDim,
            unfocusedPlaceholderColor = InkDim,
        ),
    )
}

@Composable
fun Avatar(
    name: String,
    avatarId: String = "default",
    online: Boolean = false,
    size: Dp = 46.dp,
    modifier: Modifier = Modifier,
    imagePath: String? = null,
) {
    val picture = remember(imagePath) {
        imagePath
            ?.takeIf { it.isNotBlank() }
            ?.let { path ->
                runCatching {
                    android.graphics.BitmapFactory.decodeFile(path)?.asImageBitmap()
                }.getOrNull()
            }
    }
    Box(modifier.size(size)) {
        Box(
            Modifier
                .fillMaxSize()
                .clip(CircleShape)
                .background(BlueSoft)
                .border(2.dp, Line, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            if (picture != null) {
                Image(
                    bitmap = picture,
                    contentDescription = null,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize(),
                )
            } else {
                Text(
                    text = name.take(1).uppercase().ifBlank { "?" },
                    color = Ink,
                    fontFamily = AppFont,
                    fontWeight = FontWeight.Bold,
                    fontSize = (size.value * 0.38f).sp,
                )
            }
        }
        if (online) {
            Box(
                Modifier
                    .align(Alignment.BottomEnd)
                    .size(size * 0.30f)
                    .clip(CircleShape)
                    .background(Green)
                    .border(2.dp, Card, CircleShape)
            )
        }
    }
}

@Composable
fun SectionLabel(text: String, modifier: Modifier = Modifier) {
    Row(
        modifier.padding(horizontal = 4.dp, vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            Modifier
                .size(width = 16.dp, height = 4.dp)
                .clip(RoundedCornerShape(2.dp))
                .background(Blue)
        )
        Spacer(Modifier.width(8.dp))
        Text(
            text = text.uppercase(),
            style = MaterialTheme.typography.labelSmall,
            color = InkSoft,
        )
    }
}

@Composable
fun SecChip(
    text: String,
    selected: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val shape = RoundedCornerShape(50)
    Row(
        modifier
            .clip(shape)
            .background(if (selected) BlueSoft else Card)
            .border(if (selected) 2.dp else 1.dp, if (selected) Blue else LineSoft, shape)
            .clickable { onClick() }
            .padding(horizontal = 13.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(
            text = text,
            style = MaterialTheme.typography.labelMedium,
            color = if (selected) Blue else InkSoft,
        )
    }
}

@Composable
fun StatusLine(text: String, isError: Boolean, modifier: Modifier = Modifier) {
    if (text.isBlank()) return
    Text(
        text = text,
        style = MaterialTheme.typography.bodyMedium,
        color = if (isError) com.example.sec.ui.theme.Danger else InkSoft,
        modifier = modifier,
    )
}
