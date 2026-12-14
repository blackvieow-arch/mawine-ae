package app.aemu.core

import android.content.Context
import android.os.Build
import java.io.File
import java.io.RandomAccessFile
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * One archive with everything needed to debug a failed boot: device/app info, the settings of
 * every imported image, the engine log and the latest guest logs. Shared from the main screen.
 */
object Diagnostics {
    private const val MAX_TAIL = 2 * 1024 * 1024

    fun export(ctx: Context): File {
        val dir = File(ctx.cacheDir, "diagnostics").apply { mkdirs() }
        dir.listFiles()?.forEach { it.delete() }
        val out = File(dir, "mawine-ae-${SimpleDateFormat("yyyyMMdd-HHmmss", Locale.US).format(Date())}.zip")
        ZipOutputStream(out.outputStream().buffered()).use { zip ->
            put(zip, "device.txt", deviceInfo(ctx).toByteArray())
            put(zip, "images.txt", imagesInfo(ctx).toByteArray())
            val images = File(ctx.filesDir, "images")
            images.listFiles()?.forEach { img ->
                if (!img.isDirectory) return@forEach
                val id = img.name
                tails(zip, "images/$id/run/aemu.log", File(img, "run/aemu.log"))
                tails(zip, "images/$id/run/mediaserver.log", File(img, "run/mediaserver.log"), 256 * 1024)
                tails(zip, "images/$id/run/binderd.log", File(img, "run/binderd.log"), 256 * 1024)
                tails(zip, "images/$id/guest-main.log", File(img, "root/dev/log/main"))
                tails(zip, "images/$id/guest-system.log", File(img, "root/dev/log/system"))
            }
        }
        return out
    }

    private fun put(zip: ZipOutputStream, name: String, data: ByteArray) {
        zip.putNextEntry(ZipEntry(name))
        zip.write(data)
        zip.closeEntry()
    }

    private fun tails(zip: ZipOutputStream, name: String, file: File, max: Int = MAX_TAIL) {
        if (!file.isFile) return
        runCatching {
            RandomAccessFile(file, "r").use { raf ->
                val len = minOf(raf.length(), max.toLong()).toInt()
                val buf = ByteArray(len)
                raf.seek(raf.length() - len)
                raf.readFully(buf)
                put(zip, name, buf)
            }
        }
    }

    private fun deviceInfo(ctx: Context): String {
        val ver = runCatching {
            val p = ctx.packageManager.getPackageInfo(ctx.packageName, 0)
            "${p.versionName} (${p.longVersionCode})"
        }.getOrDefault("?")
        val mem = runCatching {
            val mi = android.app.ActivityManager.MemoryInfo()
            (ctx.getSystemService(Context.ACTIVITY_SERVICE) as android.app.ActivityManager).getMemoryInfo(mi)
            "total ${mi.totalMem / 1048576} MB, available ${mi.availMem / 1048576} MB, lowMemory=${mi.lowMemory}"
        }.getOrDefault("?")
        return buildString {
            appendLine("app: mawine-ae $ver")
            appendLine("device: ${Build.MANUFACTURER} ${Build.MODEL}")
            appendLine("android: ${Build.VERSION.RELEASE} (API ${Build.VERSION.SDK_INT})")
            appendLine("abis: ${Build.SUPPORTED_ABIS.joinToString()}")
            appendLine("hardware: ${Build.HARDWARE} / ${Build.BOARD}")
            appendLine("memory: $mem")
            appendLine("locale: ${Locale.getDefault()}")
            appendLine("time: ${Date()}")
        }
    }

    private fun imagesInfo(ctx: Context): String = buildString {
        runCatching {
            ImageStore.list(ctx).forEach { img ->
                appendLine("== ${img.id}: ${img.name} (${img.release}, API ${img.api}, ${img.skin}, ${img.engine})")
                appendLine(File(ctx.filesDir, "images/${img.id}/image.json").readText())
                appendLine()
            }
        }
    }
}
