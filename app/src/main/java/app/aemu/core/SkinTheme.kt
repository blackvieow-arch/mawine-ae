package app.aemu.core

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.RectF
import android.net.Uri
import android.util.Base64
import org.json.JSONObject
import java.io.File

/**
 * A skin/theme in the `.aetheme` format: a JSON file with an embedded frame PNG and the normalized geometry of the
 * phone body. The frame is drawn around (and partly over) the guest screen; the screen rectangle says where the
 * guest framebuffer goes, and the keys are the touch zones of the body's buttons (back/home/menu/...).
 */
class SkinTheme(
    val id: String,
    val name: String,
    val bitmap: Bitmap,
    /** screen area in normalized frame coordinates: [0..1] */
    val screen: RectF,
    val keys: List<Key>,
    val width: Int,
    val height: Int,
    val density: Int,
    val corner: Float,
) {
    data class Key(val key: String, val area: RectF)

    companion object {
        private const val DIR = "themes"

        /** Available themes: application assets first, then themes imported by the user. */
        fun list(ctx: Context): List<String> {
            val names = LinkedHashSet<String>()
            runCatching { ctx.assets.list(DIR)?.forEach { if (it.endsWith(".aetheme")) names.add(it) } }
            val dir = File(ctx.filesDir, DIR)
            dir.listFiles()?.forEach { if (it.isFile && it.name.endsWith(".aetheme")) names.add(it.name) }
            return names.toList().sortedWith(String.CASE_INSENSITIVE_ORDER)
        }

        fun load(ctx: Context, id: String): SkinTheme? {
            if (id.isBlank()) return null
            val clean = File(id).name
            val bytes = runCatching {
                File(ctx.filesDir, "$DIR/$clean").takeIf { it.isFile }?.readBytes()
            }.getOrNull() ?: runCatching { ctx.assets.open("$DIR/$clean").use { it.readBytes() } }.getOrNull()
            return bytes?.let { parse(clean, it) }
        }

        /** Copy a user-picked `.aetheme` into the app's files and return its id. */
        fun import(ctx: Context, uri: Uri): String? {
            val bytes = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return null
            val parsed = parse("import.aetheme", bytes) ?: return null
            val base = parsed.name.trim().ifEmpty { "theme" }.replace(Regex("[\\\\/:*?\"<>|\\x00-\\x1f]"), "_").take(60)
            val id = "$base.aetheme"
            val dir = File(ctx.filesDir, DIR).apply { mkdirs() }
            val dst = File(dir, id)
            dst.writeBytes(bytes)
            parsed.bitmap.recycle()
            return id
        }

        fun parse(id: String, bytes: ByteArray): SkinTheme? = runCatching {
            val root = JSONObject(String(bytes, Charsets.UTF_8))
            if (root.optString("format") != "aemu-theme") return null
            val t = root.getJSONObject("theme")
            val b64 = root.getString("image")
            val png = Base64.decode(b64, Base64.DEFAULT)
            val bmp = BitmapFactory.decodeByteArray(png, 0, png.size) ?: return null
            val sc = t.optJSONArray("skinScreen")
            val screen = if (sc != null && sc.length() >= 4) RectF(
                sc.optDouble(0).toFloat(), sc.optDouble(1).toFloat(),
                sc.optDouble(2).toFloat(), sc.optDouble(3).toFloat()
            ) else RectF(0f, 0f, 1f, 1f)
            val keys = ArrayList<Key>()
            t.optJSONArray("skinKeys")?.let { arr ->
                for (i in 0 until arr.length()) {
                    val k = arr.optJSONObject(i) ?: continue
                    val name = k.optString("key")
                    val a = k.optJSONArray("area") ?: continue
                    if (name.isNotEmpty() && a.length() >= 4) keys.add(Key(name, RectF(
                        a.optDouble(0).toFloat(), a.optDouble(1).toFloat(),
                        a.optDouble(2).toFloat(), a.optDouble(3).toFloat()
                    )))
                }
            }
            SkinTheme(
                id = id, name = t.optString("name", id.removeSuffix(".aetheme")), bitmap = bmp,
                screen = screen, keys = keys,
                width = t.optInt("skinWidth", bmp.width), height = t.optInt("skinHeight", bmp.height),
                density = t.optInt("skinDensity", 160),
                corner = t.optDouble("screenCorner", 0.0).toFloat(),
            )
        }.getOrNull()
    }
}
