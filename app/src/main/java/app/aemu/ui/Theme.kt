package app.aemu.ui

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialExpressiveTheme
import androidx.compose.material3.MotionScheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

// фирменный синий значка (#3D5AFE) и производные тона Material 3
private val Light = lightColorScheme(
    primary = Color(0xFF1B7F4B), onPrimary = Color.White,
    primaryContainer = Color(0xFFBFF5D2), onPrimaryContainer = Color(0xFF00210F),
    secondary = Color(0xFF4F6354), onSecondary = Color.White,
    secondaryContainer = Color(0xFFD1E8D9), onSecondaryContainer = Color(0xFF0C1F13),
    tertiary = Color(0xFF3D6470), onTertiary = Color.White,
    tertiaryContainer = Color(0xFFC1E9F7), onTertiaryContainer = Color(0xFF001F27),
    background = Color(0xFFF7FBF7), surface = Color(0xFFF7FBF7),
    surfaceContainer = Color(0xFFEBF2EC), surfaceContainerHigh = Color(0xFFE4ECE6),
    surfaceContainerHighest = Color(0xFFDEE7E0), surfaceContainerLow = Color(0xFFF1F7F2),
    error = Color(0xFFBA1A1A),
)

private val Dark = darkColorScheme(
    primary = Color(0xFF39FF88), onPrimary = Color(0xFF00391A),
    primaryContainer = Color(0xFF1F6B45), onPrimaryContainer = Color(0xFFC8FFDA),
    secondary = Color(0xFFB7CCBC), onSecondary = Color(0xFF223528),
    secondaryContainer = Color(0xFF384B3E), onSecondaryContainer = Color(0xFFD3E8D8),
    tertiary = Color(0xFFA5CDD9), onTertiary = Color(0xFF073540),
    tertiaryContainer = Color(0xFF244C58), onTertiaryContainer = Color(0xFFC1E9F7),
    background = Color(0xFF0B0F14), surface = Color(0xFF0B0F14),
    surfaceContainer = Color(0xFF141B23), surfaceContainerHigh = Color(0xFF1B2530),
    surfaceContainerHighest = Color(0xFF24313D), surfaceContainerLow = Color(0xFF10161C),
    error = Color(0xFFFF5C5C),
)

private val AppShapes = Shapes(
    extraSmall = RoundedCornerShape(8.dp),
    small = RoundedCornerShape(12.dp),
    medium = RoundedCornerShape(20.dp),
    large = RoundedCornerShape(28.dp),
    extraLarge = RoundedCornerShape(36.dp),
)

private val base = Typography()
private val AppType = base.copy(
    displaySmall = base.displaySmall.copy(fontWeight = FontWeight.SemiBold),
    headlineLarge = base.headlineLarge.copy(fontWeight = FontWeight.SemiBold, letterSpacing = (-0.5).sp),
    headlineMedium = base.headlineMedium.copy(fontWeight = FontWeight.SemiBold),
    titleLarge = base.titleLarge.copy(fontWeight = FontWeight.SemiBold),
    labelLarge = base.labelLarge.copy(fontWeight = FontWeight.SemiBold),
)

@Composable
fun AemuTheme(forceDark: Boolean? = null, content: @Composable () -> Unit) {
    val ctx = LocalContext.current
    // the main screen stays alive while the settings screen changes the theme: follow the stored value
    val rev = androidx.compose.runtime.remember { androidx.compose.runtime.mutableIntStateOf(0) }
    androidx.compose.runtime.DisposableEffect(ctx) {
        val sp = app.aemu.AppPrefs.prefs(ctx)
        val l = android.content.SharedPreferences.OnSharedPreferenceChangeListener { _, _ -> rev.intValue++ }
        sp.registerOnSharedPreferenceChangeListener(l)
        onDispose { sp.unregisterOnSharedPreferenceChangeListener(l) }
    }
    rev.intValue
    val dark = forceDark ?: when (app.aemu.AppPrefs.theme(ctx)) {
        app.aemu.AppPrefs.THEME_LIGHT -> false
        app.aemu.AppPrefs.THEME_DARK -> true
        else -> isSystemInDarkTheme()
    }
    val scheme = when {
        Build.VERSION.SDK_INT >= 31 && app.aemu.AppPrefs.dynamicColor(ctx) -> if (dark) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
        dark -> Dark
        else -> Light
    }
    MaterialExpressiveTheme(
        colorScheme = scheme,
        motionScheme = MotionScheme.expressive(),
        shapes = AppShapes,
        typography = AppType,
        content = content,
    )
}

val Mono = TextStyle(fontFamily = androidx.compose.ui.text.font.FontFamily.Monospace, fontSize = 11.sp, lineHeight = 14.sp)
