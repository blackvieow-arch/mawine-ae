package app.aemu.core

import java.io.File

/** Desktop-only stubs for classes referenced by TreeFixer that the importer never instantiates. */

class PropService(private val paths: VmPaths, private val log: (String) -> Unit) {
    fun get(name: String): String? = null
}

object InputService {
    const val KEY_HOME = 102
    const val KEY_BACK = 158
    const val KEY_MENU = 139
    const val KEY_SEARCH = 217
    const val KEY_POWER = 116
    const val KEY_VOLUMEDOWN = 114
    const val KEY_VOLUMEUP = 115
    const val KEY_APPSELECT = 580
}

object WebView64 {
    fun prefer64(apk: File, log: (String) -> Unit) {}
}

class AudioOut(private val paths: VmPaths, private val log: (String) -> Unit) {
    fun makeFifo() {}
}
