package app.aemu.core

import android.os.Build
import java.io.File

object CpuInfo {
    /**
     * Checks if the host device CPU and kernel support 32-bit ARM (AArch32 EL0) execution.
     * On 64-bit-only devices (e.g., Snapdragon 8 Gen 3/4, 8 Elite, Dimensity 9300),
     * this will return false. On devices with AArch32 support, it returns true.
     */
    val hasAArch32: Boolean by lazy {
        Build.SUPPORTED_32_BIT_ABIS.isNotEmpty() || runCatching {
            val f = File("/proc/cpuinfo")
            if (f.canRead()) {
                val t = f.readText()
                t.contains("Features") && (t.contains("swp") || t.contains("half") || t.contains("thumb"))
            } else false
        }.getOrDefault(false)
    }

    /**
     * True if host is running on a 64-bit CPU.
     */
    val is64Bit: Boolean by lazy {
        Build.SUPPORTED_64_BIT_ABIS.isNotEmpty()
    }

    /** One host CPU core: id (for sched_setaffinity/taskset bit), max frequency in kHz (0 if unknown), cluster label. */
    data class Core(val id: Int, val maxKhz: Long, val label: String)

    /** CPU topology read once from sysfs: little/mid/big clusters and max frequencies. */
    val cores: List<Core> by lazy {
        val ids = runCatching {
            File("/sys/devices/system/cpu").listFiles()
                ?.mapNotNull { Regex("cpu(\\d+)").matchEntire(it.name)?.groupValues?.get(1)?.toIntOrNull() }
                ?.filter { id ->
                    val online = File("/sys/devices/system/cpu/cpu$id/online")
                    !online.exists() || runCatching { online.readText().trim() } .getOrDefault("1") != "0"
                }
                ?.sorted()
                ?.take(64)
        }.getOrNull().orEmpty().ifEmpty {
            (0 until Runtime.getRuntime().availableProcessors().coerceIn(1, 64)).toList()
        }
        fun freq(id: Int): Long = runCatching {
            listOf("cpufreq/cpuinfo_max_freq", "cpufreq/scaling_max_freq").firstNotNullOfOrNull { rel ->
                File("/sys/devices/system/cpu/cpu$id/$rel").takeIf { it.canRead() }?.readText()?.trim()?.toLongOrNull()
            } ?: 0L
        }.getOrDefault(0L)
        val raw = ids.map { it to freq(it) }
        val known = raw.map { it.second }.filter { it > 0 }.distinct().sorted()
        fun label(f: Long): String = when {
            f <= 0 -> "CPU"
            known.size == 1 -> "CPU"
            known.size == 2 -> if (f <= known[0]) "little" else "big"
            known.size >= 3 -> when (f) {
                known[0] -> "little"
                known.last() -> "big"
                else -> "mid"
            }
            else -> "CPU"
        }
        raw.map { (id, f) -> Core(id, f, label(f)) }
    }

    val allMask: Long get() = cores.fold(0L) { acc, c -> acc or (1L shl c.id) }

    fun freqLabel(khz: Long): String = when {
        khz <= 0 -> ""
        khz >= 1_000_000 -> "%.2f ГГц".format(khz / 1_000_000.0).replace(".00", "")
        else -> "${khz / 1000} МГц"
    }

    /** Short line like "8 ядер: 4×little 2.0 ГГц, 4×big 2.4 ГГц". */
    fun topologySummary(): String {
        val cs = cores
        if (cs.isEmpty()) return "CPU"
        val groups = cs.groupBy { it.label to it.maxKhz }.entries.sortedBy { it.key.second }
        if (groups.size == 1 && groups[0].key.second <= 0) return "${cs.size} ядер"
        return "${cs.size} ядер: " + groups.joinToString(", ") { (k, list) ->
            "${list.size}×${k.first}" + (if (k.second > 0) " ${freqLabel(k.second)}" else "")
        }
    }
}
