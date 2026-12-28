package android.content

import android.net.Uri
import android.os.ParcelFileDescriptor
import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.io.RandomAccessFile

/** Minimal desktop shims for the Android classes the importer uses. */

class ApplicationInfo(val nativeLibraryDir: String = "")

class AssetManager(private val root: File?) {
    fun list(path: String): Array<String> {
        val dir = File(root, path.trim('/'))
        if (!dir.isDirectory) return emptyArray()
        return dir.list()?.sorted()?.toTypedArray() ?: emptyArray()
    }

    fun open(path: String): InputStream {
        val f = File(root, path.trim('/'))
        if (!f.isFile) throw java.io.FileNotFoundException(path)
        return FileInputStream(f)
    }
}

class ContentResolver {
    fun openFileDescriptor(uri: Uri, mode: String): ParcelFileDescriptor? {
        val f = File(uri.path)
        if (!f.isFile) return null
        return ParcelFileDescriptor.open(f, mode)
    }
}

open class Context(
    val filesDir: File,
    val cacheDir: File,
    val assets: AssetManager,
    val applicationInfo: ApplicationInfo = ApplicationInfo(),
    val contentResolver: ContentResolver = ContentResolver(),
)

class ContentValues {
    val values = LinkedHashMap<String, Any?>()
    fun put(key: String, value: String): ContentValues { values[key] = value; return this }
    fun put(key: String, value: Int): ContentValues { values[key] = value; return this }
    fun put(key: String, value: Long): ContentValues { values[key] = value; return this }
    fun put(key: String, value: Boolean): ContentValues { values[key] = value; return this }
    fun put(key: String, value: ByteArray): ContentValues { values[key] = value; return this }
    fun putNull(key: String): ContentValues { values[key] = null; return this }
    fun keySet(): Set<String> = values.keys
    fun getAsString(key: String): String? = values[key]?.toString()
    fun getAsInteger(key: String): Int? = (values[key] as? Number)?.toInt()
    fun getAsLong(key: String): Long? = (values[key] as? Number)?.toLong()
    fun size(): Int = values.size
}
