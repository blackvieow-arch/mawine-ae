package android.net

import java.io.File

class Uri(val path: String) {
    override fun toString(): String = "file://$path"
    companion object {
        @JvmStatic fun fromFile(f: File): Uri = Uri(f.absolutePath)
        @JvmStatic fun parse(s: String): Uri = Uri(s.removePrefix("file://"))
    }
}
