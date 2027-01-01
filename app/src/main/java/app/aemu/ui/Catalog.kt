package app.aemu.ui

import android.content.Intent
import android.net.Uri
import android.os.Handler
import android.os.Looper
import android.text.format.Formatter
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Close
import androidx.compose.material.icons.rounded.Download
import androidx.compose.material.icons.rounded.Public
import androidx.compose.material.icons.rounded.Refresh
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ElevatedCard
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.IconButtonDefaults
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import app.aemu.R
import app.aemu.core.Catalog
import app.aemu.core.CatalogRom
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Каталог прошивок: список с нашего сервера (GET /api/roms), поиск, скачивание и импорт в один тап.
 * Заливка прошивки — через веб-форму каталога (кнопка «Залить прошивку»).
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CatalogSheet(model: LibraryModel, onDismiss: () -> Unit) {
    val ctx = LocalContext.current
    val scope = rememberCoroutineScope()
    var roms by remember { mutableStateOf<List<CatalogRom>?>(null) }
    var loading by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf<String?>(null) }
    var query by remember { mutableStateOf("") }
    var reload by remember { mutableStateOf(0) }
    var dlRom by remember { mutableStateOf<CatalogRom?>(null) }
    var dlDone by remember { mutableStateOf(0L) }
    var dlTotal by remember { mutableStateOf(-1L) }
    var dlError by remember { mutableStateOf<String?>(null) }
    var job by remember { mutableStateOf<Job?>(null) }
    val main = remember { Handler(Looper.getMainLooper()) }

    LaunchedEffect(reload) {
        loading = true
        error = null
        try {
            roms = withContext(Dispatchers.IO) { Catalog.fetch(ctx) }
        } catch (e: kotlinx.coroutines.CancellationException) {
            throw e
        } catch (t: Throwable) {
            error = t.message ?: t.toString()
        } finally {
            loading = false
        }
    }

    fun openUrl(url: String) {
        runCatching { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url))) }
    }

    fun startDownload(rom: CatalogRom) {
        if (job?.isActive == true) return
        dlRom = rom
        dlDone = 0L
        dlTotal = rom.sizeBytes
        dlError = null
        job = scope.launch {
            try {
                val file = withContext(Dispatchers.IO) {
                    val ctxJob = coroutineContext[Job]
                    Catalog.download(ctx, rom,
                        onProgress = { d, t -> main.post { if (dlRom?.id == rom.id) { dlDone = d; dlTotal = t } } },
                        isCancelled = { ctxJob?.isActive == false })
                }
                onDismiss()
                model.import(Uri.fromFile(file))
            } catch (e: kotlinx.coroutines.CancellationException) {
                // отменено пользователем
            } catch (t: Throwable) {
                dlError = t.message ?: t.toString()
            } finally {
                if (dlRom?.id == rom.id) dlRom = null
            }
        }
    }

    ModalBottomSheet(
        onDismissRequest = {
            job?.cancel()
            onDismiss()
        },
        shape = RoundedCornerShape(topStart = 28.dp, topEnd = 28.dp),
        containerColor = MaterialTheme.colorScheme.surfaceContainerLow,
    ) {
        Column(
            Modifier
                .padding(horizontal = 20.dp)
                .padding(bottom = 32.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    Text(
                        stringResource(R.string.m_catalog),
                        style = MaterialTheme.typography.headlineSmall,
                        fontWeight = FontWeight.Bold
                    )
                    Text(
                        stringResource(R.string.m_catalog_sub),
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant
                    )
                }
                IconButton(onClick = { reload++ }, enabled = !loading) {
                    Icon(Icons.Rounded.Refresh, stringResource(R.string.m_catalog_refresh))
                }
                FilledIconButton(
                    onClick = { job?.cancel(); onDismiss() },
                    colors = IconButtonDefaults.filledIconButtonColors(containerColor = MaterialTheme.colorScheme.surfaceContainerHighest)
                ) {
                    Icon(Icons.Rounded.Close, stringResource(R.string.close))
                }
            }

            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    placeholder = { Text(stringResource(R.string.m_catalog_search)) },
                    singleLine = true,
                    modifier = Modifier.weight(1f)
                )
                TextButton(onClick = { openUrl(Catalog.webUrl(ctx)) }) {
                    Icon(Icons.Rounded.Public, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Text(stringResource(R.string.m_catalog_upload))
                }
            }

            error?.let {
                Text(stringResource(R.string.m_catalog_error, it), color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium)
            }
            if (loading && roms == null) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 3.dp)
                    Text(stringResource(R.string.m_catalog_loading), style = MaterialTheme.typography.bodyMedium)
                }
            }
            val list = roms
            if (list != null) {
                val q = query.trim().lowercase()
                val shown = if (q.isEmpty()) list else list.filter {
                    listOf(it.name, it.device, it.androidVersion, it.romVersion, it.notes, it.submittedBy)
                        .joinToString(" ").lowercase().contains(q)
                }
                if (shown.isEmpty()) {
                    Text(stringResource(R.string.m_catalog_empty), style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                for (rom in shown) {
                    val active = dlRom?.id == rom.id
                    ElevatedCard(
                        shape = MaterialTheme.shapes.large,
                        modifier = Modifier.fillMaxWidth()
                    ) {
                        Column(Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(rom.name.ifEmpty { rom.filename }, style = MaterialTheme.typography.titleMedium,
                                fontWeight = FontWeight.SemiBold, maxLines = 2, overflow = TextOverflow.Ellipsis)
                            val meta = buildList {
                                if (rom.device.isNotBlank()) add(rom.device)
                                if (rom.androidVersion.isNotBlank()) add("Android ${rom.androidVersion}")
                                if (rom.romVersion.isNotBlank()) add(rom.romVersion)
                                if (rom.sizeBytes > 0) add(Formatter.formatShortFileSize(ctx, rom.sizeBytes))
                                if (rom.downloads > 0) add("↓ ${rom.downloads}")
                            }.joinToString(" · ")
                            if (meta.isNotBlank()) {
                                Text(meta, style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            if (rom.submittedBy.isNotBlank()) {
                                Text(stringResource(R.string.m_catalog_by, rom.submittedBy),
                                    style = MaterialTheme.typography.labelSmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                            if (rom.notes.isNotBlank()) {
                                Text(rom.notes, style = MaterialTheme.typography.bodySmall, maxLines = 4,
                                    overflow = TextOverflow.Ellipsis)
                            }
                            if (active) {
                                val frac = if (dlTotal > 0) (dlDone.toFloat() / dlTotal).coerceIn(0f, 1f) else 0f
                                if (dlTotal > 0) LinearProgressIndicator(progress = { frac }, modifier = Modifier.fillMaxWidth())
                                else LinearProgressIndicator(Modifier.fillMaxWidth())
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    val txt = if (dlTotal > 0)
                                        stringResource(R.string.m_catalog_downloading,
                                            "${Formatter.formatShortFileSize(ctx, dlDone)} / ${Formatter.formatShortFileSize(ctx, dlTotal)}")
                                    else stringResource(R.string.m_catalog_downloading, Formatter.formatShortFileSize(ctx, dlDone))
                                    Text(txt, style = MaterialTheme.typography.bodySmall, modifier = Modifier.weight(1f))
                                    TextButton(onClick = { job?.cancel() }) { Text(stringResource(R.string.m_catalog_cancel)) }
                                }
                            } else {
                                Button(onClick = { startDownload(rom) }, enabled = job?.isActive != true) {
                                    Icon(Icons.Rounded.Download, null, Modifier.size(18.dp))
                                    Spacer(Modifier.width(6.dp))
                                    Text(stringResource(R.string.m_catalog_download))
                                }
                            }
                        }
                    }
                }
            }
            dlError?.let {
                Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall)
            }
            Text(Catalog.baseUrl(ctx), style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}
