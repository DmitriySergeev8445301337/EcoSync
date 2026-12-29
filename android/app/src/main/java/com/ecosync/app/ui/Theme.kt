package com.ecosync.app.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color

val EcoBlack = Color(0xFF07080B)
val EcoSurface = Color(0xFF13141A)
val EcoSurface2 = Color(0xFF1A1C24)
val EcoSurface3 = Color(0xFF222530)
val EcoBorder = Color(0x14FFFFFF)
val EcoWhite = Color(0xFFF8FAFC)
val EcoDarkInk = Color(0xFF070A10)
val EcoMuted = Color(0xFF8B90A3)

// Aurora warm palette (Yellow -> Orange -> Pink)
val EcoYellow = Color(0xFFFACC15)
val EcoOrange = Color(0xFFFB923C)
val EcoPink = Color(0xFFF472B6)

// Mint-Cyan-Blue palette (Mint -> Cyan -> Blue)
val EcoMint = Color(0xFF6EE7B7)
val EcoCyan = Color(0xFF38BDF8)
val EcoBlue = Color(0xFF3B82F6)
val EcoDanger = Color(0xFFFB7185)

val AuroraBrush = Brush.horizontalGradient(listOf(EcoYellow, EcoOrange, EcoPink))
val MintBrush = Brush.horizontalGradient(listOf(EcoMint, EcoCyan, EcoBlue))

private val EcoDarkColorScheme = darkColorScheme(
    primary = EcoCyan,
    onPrimary = EcoDarkInk,
    secondary = EcoOrange,
    onSecondary = EcoDarkInk,
    background = EcoBlack,
    onBackground = EcoWhite,
    surface = EcoSurface,
    onSurface = EcoWhite,
    surfaceVariant = EcoSurface2,
    onSurfaceVariant = EcoMuted,
    outline = EcoBorder,
    error = EcoDanger,
)

@Composable
fun EcoSyncTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = EcoDarkColorScheme,
        content = content,
    )
}
