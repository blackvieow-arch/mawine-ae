package app.aemu.ui

import app.aemu.R
import androidx.compose.ui.res.stringResource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.horizontalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonGroupDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.ListItem
import androidx.compose.material3.ListItemDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Slider
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.material3.Text
import androidx.compose.material3.ToggleButton
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.unit.dp
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import app.aemu.core.CpuInfo
import app.aemu.core.Engine
import app.aemu.core.GuestImage
import app.aemu.core.VmSettings

private data class Res(val label: String, val w: Int, val h: Int, val dpi: Int)

private val RESOLUTIONS = listOf(
    Res("480×800", 480, 800, 240),
    Res("540×960", 540, 960, 240),
    Res("720×1280", 720, 1280, 320),
)

private val RAM_STEPS = listOf(0, 256, 512, 768, 1024, 1536, 2048, 3072, 4096, 6144, 8192)
private const val RAM_CUSTOM_MIN = 128
private const val RAM_CUSTOM_MAX = 16384

@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
fun SettingsSheet(img: GuestImage, onDismiss: () -> Unit, onSave: (VmSettings) -> Unit) {
    var s by remember { mutableStateOf(img.settings) }
    val skinCtx = androidx.compose.ui.platform.LocalContext.current
    var themes by remember { mutableStateOf(app.aemu.core.SkinTheme.list(skinCtx)) }
    var musicName by remember { mutableStateOf(uriDisplayName(skinCtx, s.bootMusic)) }
    val pickMusic = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            runCatching { skinCtx.contentResolver.takePersistableUriPermission(uri, android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION) }
            s = s.copy(bootMusic = uri.toString())
            musicName = uriDisplayName(skinCtx, uri.toString())
        }
    }
    val pickSkin = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            val id = runCatching { app.aemu.core.SkinTheme.import(skinCtx, uri) }.getOrNull()
            if (id != null) { themes = app.aemu.core.SkinTheme.list(skinCtx); s = s.copy(theme = id) }
        }
    }
    val state = rememberModalBottomSheetState(skipPartiallyExpanded = true)
    ModalBottomSheet(onDismissRequest = onDismiss, sheetState = state) {
        Column(Modifier.verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).navigationBarsPadding()) {
            Text(stringResource(R.string.settings), style = MaterialTheme.typography.headlineSmall)
            Text(img.name, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(16.dp))

            Text(stringResource(R.string.vs_screen), style = MaterialTheme.typography.titleMedium)
            Spacer(Modifier.height(8.dp))
            if (s.legacyEngine && img.api < 14) {
                Text(stringResource(R.string.vs_fixed_2x), style = MaterialTheme.typography.bodyMedium)
            } else {
                Row(horizontalArrangement = Arrangement.spacedBy(ButtonGroupDefaults.ConnectedSpaceBetween), modifier = Modifier.fillMaxWidth()) {
                    RESOLUTIONS.forEachIndexed { i, r ->
                        ToggleButton(
                            checked = s.width == r.w && s.height == r.h,
                            onCheckedChange = { s = s.copy(width = r.w, height = r.h, density = r.dpi) },
                            shapes = when (i) {
                                0 -> ButtonGroupDefaults.connectedLeadingButtonShapes()
                                RESOLUTIONS.lastIndex -> ButtonGroupDefaults.connectedTrailingButtonShapes()
                                else -> ButtonGroupDefaults.connectedMiddleButtonShapes()
                            },
                            modifier = Modifier.weight(1f).semantics { role = Role.RadioButton },
                        ) { Text(r.label) }
                    }
                }
                Spacer(Modifier.height(8.dp))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                    NumField(stringResource(R.string.vs_width), s.width, Modifier.weight(1f)) { s = s.copy(width = it.coerceIn(240, 2160) and 0x7ffffffe) }
                    NumField(stringResource(R.string.vs_height), s.height, Modifier.weight(1f)) { s = s.copy(height = it.coerceIn(320, 3840) and 0x7ffffffe) }
                    NumField(stringResource(R.string.vs_dpi), s.density, Modifier.weight(1f)) { s = s.copy(density = it.coerceIn(96, 640)) }
                }
                Text(stringResource(R.string.vs_screen_hint), style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.padding(top = 6.dp))
            }
            Spacer(Modifier.height(16.dp))

            Text(stringResource(R.string.vs_skin), style = MaterialTheme.typography.titleMedium)
            Text(stringResource(R.string.vs_skin_sub), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.height(8.dp))
            Row(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
            ) {
                androidx.compose.material3.FilterChip(selected = s.theme.isEmpty(), onClick = { s = s.copy(theme = "") },
                    label = { Text(stringResource(R.string.vs_skin_none)) })
                themes.forEach { id ->
                    androidx.compose.material3.FilterChip(selected = s.theme == id, onClick = { s = s.copy(theme = id) },
                        label = { Text(id.removeSuffix(".aetheme")) })
                }
                androidx.compose.material3.FilterChip(selected = false, onClick = { pickSkin.launch(arrayOf("*/*")) },
                    label = { Text(stringResource(R.string.vs_skin_pick)) })
            }
            Spacer(Modifier.height(16.dp))

            Text(stringResource(R.string.vs_perf), style = MaterialTheme.typography.titleMedium)
            Toggle(stringResource(R.string.vs_gpu), stringResource(R.string.vs_gpu_sub), s.gpu) { s = s.copy(gpu = it) }
            Toggle(stringResource(R.string.vs_audio), stringResource(R.string.vs_audio_sub), s.audio) { s = s.copy(audio = it) }
            if (img.api >= 14) Toggle(stringResource(R.string.vs_hwui), stringResource(R.string.vs_hwui_sub), s.hwui) { s = s.copy(hwui = it) }
            Toggle(stringResource(R.string.vs_jit), stringResource(R.string.vs_jit_sub), s.jit) { s = s.copy(jit = it) }
            if (img.api >= 21) Toggle(stringResource(R.string.vs_fulldex), stringResource(R.string.vs_fulldex_sub), s.fullDexopt) { s = s.copy(fullDexopt = it) }
            if (img.api < 14) Toggle(stringResource(R.string.vs_legacy), stringResource(R.string.vs_legacy_sub), s.legacyEngine) { s = s.copy(legacyEngine = it) }
            val has32 = CpuInfo.hasAArch32
            Toggle(
                stringResource(R.string.vs_native32),
                if (has32) stringResource(R.string.vs_native32_sub) else stringResource(R.string.vs_native32_unsupported),
                s.native32 && has32
            ) { if (has32) s = s.copy(native32 = it) }
            val ramCustom = s.ramMb !in RAM_STEPS
            var ramText by remember { mutableStateOf(if (ramCustom) s.ramMb.toString() else "") }
            var ramPrev by remember { mutableStateOf(0) }
            val ramIdx = RAM_STEPS.indexOf(s.ramMb).coerceAtLeast(0)
            ListItem(
                headlineContent = { Text(stringResource(R.string.vs_ram)) },
                supportingContent = {
                    Column {
                        if (ramCustom) {
                            OutlinedTextField(
                                value = ramText,
                                onValueChange = { v ->
                                    val t = v.filter(Char::isDigit).take(5)
                                    ramText = t
                                    t.toIntOrNull()?.coerceIn(RAM_CUSTOM_MIN, RAM_CUSTOM_MAX)?.let { s = s.copy(ramMb = it) }
                                },
                                label = { Text(stringResource(R.string.vs_ram_custom_mb)) },
                                placeholder = { Text("$RAM_CUSTOM_MIN–$RAM_CUSTOM_MAX") },
                                singleLine = true,
                                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                                modifier = Modifier.fillMaxWidth(),
                            )
                        } else {
                            Text(if (s.ramMb == 0) stringResource(R.string.vs_ram_auto) else "${s.ramMb} MB")
                            Slider(value = ramIdx.toFloat(), onValueChange = { s = s.copy(ramMb = RAM_STEPS[it.toInt()]) },
                                valueRange = 0f..RAM_STEPS.lastIndex.toFloat(), steps = RAM_STEPS.size - 2)
                        }
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            Checkbox(checked = ramCustom, onCheckedChange = { on ->
                                if (on) {
                                    ramPrev = s.ramMb
                                    val v = ramText.toIntOrNull()?.takeIf { it in RAM_CUSTOM_MIN..RAM_CUSTOM_MAX } ?: 5120
                                    ramText = v.toString()
                                    s = s.copy(ramMb = v)
                                } else {
                                    ramText = ""
                                    s = s.copy(ramMb = if (ramPrev in RAM_STEPS) ramPrev else 4096)
                                }
                            })
                            Text(stringResource(R.string.vs_ram_custom))
                        }
                    }
                },
                colors = ListItemDefaults.colors(containerColor = Color.Transparent),
            )
            Toggle(stringResource(R.string.vs_lowram), stringResource(R.string.vs_lowram_sub), s.lowRam) { s = s.copy(lowRam = it) }
            Toggle(stringResource(R.string.vs_proxy), stringResource(R.string.vs_proxy_sub), s.netProxy) { s = s.copy(netProxy = it) }
            ListItem(
                headlineContent = { Text(stringResource(R.string.vs_bat_status)) },
                supportingContent = {
                    Column {
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            androidx.compose.material3.FilterChip(selected = s.batteryStatus == 0, onClick = { s = s.copy(batteryStatus = 0) }, label = { Text(stringResource(R.string.vs_bat_auto)) })
                            androidx.compose.material3.FilterChip(selected = s.batteryStatus == 2, onClick = { s = s.copy(batteryStatus = 2) }, label = { Text(stringResource(R.string.vs_bat_charging)) })
                            androidx.compose.material3.FilterChip(selected = s.batteryStatus == 3, onClick = { s = s.copy(batteryStatus = 3) }, label = { Text(stringResource(R.string.vs_bat_discharging)) })
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            androidx.compose.material3.FilterChip(selected = s.batteryStatus == 4, onClick = { s = s.copy(batteryStatus = 4) }, label = { Text(stringResource(R.string.vs_bat_not)) })
                            androidx.compose.material3.FilterChip(selected = s.batteryStatus == 5, onClick = { s = s.copy(batteryStatus = 5) }, label = { Text(stringResource(R.string.vs_bat_full)) })
                        }
                    }
                },
                colors = ListItemDefaults.colors(containerColor = Color.Transparent),
            )

            Text(stringResource(R.string.vs_cpu), style = MaterialTheme.typography.titleMedium)
            Text(stringResource(R.string.vs_cpu_sub), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Text(app.aemu.core.CpuInfo.topologySummary(), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.primary, modifier = Modifier.padding(top = 2.dp))
            val allCpu = app.aemu.core.CpuInfo.allMask
            val selCpu = if (s.cpuMask == 0L) allCpu else (s.cpuMask and allCpu)
            androidx.compose.foundation.layout.FlowRow(
                horizontalArrangement = Arrangement.spacedBy(8.dp),
                modifier = Modifier.fillMaxWidth().padding(top = 4.dp),
            ) {
                app.aemu.core.CpuInfo.cores.forEach { c ->
                    val bit = 1L shl c.id
                    androidx.compose.material3.FilterChip(
                        selected = (selCpu and bit) != 0L,
                        onClick = {
                            val next = selCpu xor bit
                            if (next != 0L) s = s.copy(cpuMask = if (next == allCpu) 0L else next)
                        },
                        label = { Text("CPU${c.id} " + app.aemu.core.CpuInfo.freqLabel(c.maxKhz)) },
                    )
                }
            }
            Spacer(Modifier.height(16.dp))

            Text(stringResource(R.string.vs_boot_music), style = MaterialTheme.typography.titleMedium)
            Text(stringResource(R.string.vs_boot_music_sub), style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth().padding(top = 4.dp)) {
                androidx.compose.material3.FilterChip(
                    selected = s.bootMusic.isNotBlank(),
                    onClick = { pickMusic.launch(arrayOf("audio/*")) },
                    label = { Text(if (musicName.isNotBlank()) "🎵 " + musicName.take(32) else stringResource(R.string.vs_boot_music_pick)) },
                )
                if (s.bootMusic.isNotBlank()) {
                    androidx.compose.material3.FilterChip(selected = false, onClick = { s = s.copy(bootMusic = ""); musicName = "" },
                        label = { Text(stringResource(R.string.vs_boot_music_clear)) })
                }
            }
            Spacer(Modifier.height(8.dp))

            Text(stringResource(R.string.vs_radio_title), style = MaterialTheme.typography.titleMedium)
            Toggle(stringResource(R.string.vs_radio), stringResource(R.string.vs_radio_sub), s.radio) { s = s.copy(radio = it) }
            if (s.radio) Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.fillMaxWidth()) {
                OutlinedTextField(value = s.imei, onValueChange = { v -> s = s.copy(imei = v.filter(Char::isDigit).take(15)) },
                    label = { Text("IMEI") }, placeholder = { Text(VmSettings.DEFAULT_IMEI) }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number), modifier = Modifier.weight(1f))
                TextButton(onClick = { s = s.copy(imei = VmSettings.randomImei()) }) { Text(stringResource(R.string.vs_random)) }
            }
            if (s.radio) {
                Toggle(stringResource(R.string.vs_sim), stringResource(R.string.vs_sim_sub), s.simPresent) { s = s.copy(simPresent = it) }
                if (s.simPresent) {
                    OutlinedTextField(value = s.carrierCode, onValueChange = { v -> s = s.copy(carrierCode = v.filter(Char::isDigit).take(6)) },
                        label = { Text(stringResource(R.string.vs_carrier_code)) }, placeholder = { Text("25001") }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))
                    OutlinedTextField(value = s.carrierName, onValueChange = { v -> s = s.copy(carrierName = v.take(32)) },
                        label = { Text(stringResource(R.string.vs_carrier_name)) }, placeholder = { Text("mawine-ae") }, singleLine = true,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))
                }
            }

            Spacer(Modifier.height(8.dp))
            Text(stringResource(R.string.vs_advanced), style = MaterialTheme.typography.titleMedium)
            OutlinedTextField(value = s.qemuArgs, onValueChange = { s = s.copy(qemuArgs = it) },
                label = { Text(stringResource(R.string.vs_qemu_args)) }, supportingText = { Text(stringResource(R.string.vs_qemu_args_sub)) },
                modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp))

            Spacer(Modifier.height(8.dp))
            RecoverySection(img)

            Spacer(Modifier.height(8.dp))
            Text(stringResource(R.string.vs_controls), style = MaterialTheme.typography.titleMedium)
            Toggle(stringResource(R.string.vs_nav), stringResource(R.string.vs_nav_sub), s.showNavBar) { s = s.copy(showNavBar = it) }
            if (s.showNavBar) NavBarSetup(s) { s = it }
            Toggle(stringResource(R.string.vs_awake), stringResource(R.string.vs_awake_sub), s.keepScreenOn) { s = s.copy(keepScreenOn = it) }
            Toggle(stringResource(R.string.as_led), stringResource(R.string.as_led_sub), s.showLed) { s = s.copy(showLed = it) }
            Toggle(stringResource(R.string.vs_single), stringResource(R.string.vs_single_sub), s.mtMode == 4) { s = s.copy(mtMode = if (it) 4 else 0) }

            Spacer(Modifier.height(16.dp))
            Button(onClick = { onSave(s) }, modifier = Modifier.fillMaxWidth().height(52.dp)) { Text(stringResource(R.string.save)) }
            Spacer(Modifier.height(16.dp))
        }
    }
}

/** Which buttons the bar has (tap to add or remove; added ones go to the end) and how big it is. */
@OptIn(androidx.compose.foundation.layout.ExperimentalLayoutApi::class)
@Composable
internal fun NavBarSetup(s: VmSettings, set: (VmSettings) -> Unit) {
    val keys = s.navKeys.split(',').filter { it in VmSettings.NAV_ALL }
    androidx.compose.foundation.layout.FlowRow(Modifier.fillMaxWidth().padding(horizontal = 16.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for (k in keys + VmSettings.NAV_ALL.filter { it !in keys }) {
            val on = k in keys
            androidx.compose.material3.FilterChip(selected = on, label = { Text(navKeyLabel(k)) },
                onClick = { set(s.copy(navKeys = (if (on) keys - k else keys + k).joinToString(","))) })
        }
    }
    Toggle(stringResource(R.string.vs_nav_compact), stringResource(R.string.vs_nav_compact_sub), s.navSize == 0) { set(s.copy(navSize = if (it) 0 else 1)) }
}

@Composable
internal fun navKeyLabel(k: String) = stringResource(when (k) {
    "back" -> R.string.back; "home" -> R.string.home; "recents" -> R.string.recents; "menu" -> R.string.menu
    "search" -> R.string.nav_search; "volup" -> R.string.vol_up; "voldown" -> R.string.vol_down
    "power" -> R.string.power; else -> R.string.nav_dpad
})

@Composable
internal fun Toggle(title: String, sub: String, on: Boolean, set: (Boolean) -> Unit) {
    ListItem(
        headlineContent = { Text(title) },
        supportingContent = { Text(sub) },
        trailingContent = { Switch(checked = on, onCheckedChange = set) },
        colors = ListItemDefaults.colors(containerColor = Color.Transparent),
        modifier = Modifier.fillMaxWidth(),
    )
}

private fun uriDisplayName(ctx: android.content.Context, uri: String): String {
    if (uri.isBlank()) return ""
    return runCatching {
        val u = android.net.Uri.parse(uri)
        var name: String? = null
        ctx.contentResolver.query(u, arrayOf(android.provider.OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) name = c.getString(0)
        }
        name ?: u.lastPathSegment ?: "audio"
    }.getOrDefault("audio")
}

@Composable
private fun NumField(label: String, value: Int, modifier: Modifier, set: (Int) -> Unit) {
    var text by remember(value) { mutableStateOf(value.toString()) }
    OutlinedTextField(value = text, onValueChange = { v -> text = v.filter(Char::isDigit).take(4); text.toIntOrNull()?.let(set) },
        label = { Text(label) }, singleLine = true, modifier = modifier,
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number))
}

/** Recovery of this firmware: stock one from the import, or a custom recovery.img (TWRP, OrangeFox, CWM…). */
@Composable
private fun RecoverySection(img: GuestImage) {
    val ctx = androidx.compose.ui.platform.LocalContext.current
    val paths = remember(img.id) { app.aemu.core.VmPaths(ctx, img.id) }
    var status by remember { mutableStateOf(recoveryStatus(paths)) }
    var busy by remember { mutableStateOf(false) }
    val failed = stringResource(R.string.vs_recovery_failed)
    val pick = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.OpenDocument()) { uri ->
        if (uri == null) return@rememberLauncherForActivityResult
        busy = true
        Thread {
            val ok = runCatching {
                val data = ctx.contentResolver.openInputStream(uri)!!.use { it.readBytes() }
                app.aemu.core.RecoveryImage.install(paths, data) {}
            }.getOrDefault(false)
            android.os.Handler(android.os.Looper.getMainLooper()).post {
                busy = false
                status = recoveryStatus(paths)
                if (!ok) android.widget.Toast.makeText(ctx, failed, android.widget.Toast.LENGTH_LONG).show()
            }
        }.start()
    }
    Text(stringResource(R.string.vs_recovery), style = MaterialTheme.typography.titleMedium)
    ListItem(
        headlineContent = { Text(status ?: stringResource(R.string.vs_recovery_none)) },
        supportingContent = { Text(stringResource(R.string.vs_recovery_sub)) },
        trailingContent = {
            TextButton(enabled = !busy, onClick = { pick.launch(arrayOf("*/*")) }) { Text(stringResource(R.string.vs_recovery_install)) }
        },
        colors = ListItemDefaults.colors(containerColor = Color.Transparent),
    )
}

private fun recoveryStatus(paths: app.aemu.core.VmPaths): String? {
    if (!app.aemu.core.RecoveryImage.installed(paths)) return null
    val dir = app.aemu.core.RecoveryImage.dir(paths)
    val prop = runCatching { java.io.File(dir, "default.prop").readText() }.getOrDefault("")
    val twrp = Regex("""ro\.twrp\.version=(\S+)""").find(prop)?.groupValues?.get(1)
    return when {
        twrp != null -> "TWRP $twrp"
        java.io.File(dir, "twres").isDirectory -> "TWRP"
        java.io.File(dir, "sbin/orangefox.sh").exists() || prop.contains("orangefox", true) -> "OrangeFox"
        prop.contains("cwm", true) || java.io.File(dir, "res/images/icon_clockwork.png").exists() -> "ClockworkMod"
        else -> "Stock recovery"
    }
}
