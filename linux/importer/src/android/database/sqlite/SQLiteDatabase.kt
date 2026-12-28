package android.database.sqlite

import android.content.ContentValues
import java.io.Closeable
import java.io.File

class SQLiteCursor(val count: Int) : Closeable {
    override fun close() {}
    fun moveToFirst(): Boolean = count > 0
    fun getString(column: Int): String? = null
    fun getInt(column: Int): Int = 0
}

/** Desktop stub: the import path never touches the settings DB (noScreenSleep does, at boot). */
class SQLiteDatabase : Closeable {
    private val path: String
    private constructor(path: String) { this.path = path }

    fun rawQuery(sql: String, selectionArgs: Array<String>? = null): SQLiteCursor {
        val file = File(path)
        if (!file.isFile) return SQLiteCursor(0)
        return try {
            val q = sql.trim().replace("'", "''")
            val out = ProcessBuilder("sqlite3", path, q).redirectErrorStream(true).start().inputStream.bufferedReader().readText().trim()
            SQLiteCursor(if (out.isEmpty()) 0 else out.lines().size)
        } catch (_: Throwable) { SQLiteCursor(0) }
    }

    fun update(table: String, values: ContentValues, whereClause: String?, whereArgs: Array<String>?): Int {
        if (!File(path).isFile) return 0
        val sets = values.values.entries.joinToString(",") { (k, v) ->
            "$k=" + when (v) { is Number -> v.toString(); null -> "NULL"; else -> "'" + v.toString().replace("'", "''") + "'" }
        }
        if (sets.isEmpty()) return 0
        var where = whereClause ?: ""
        if (!whereArgs.isNullOrEmpty()) {
            for (a in whereArgs) where = where.replaceFirst("?", "'" + a.replace("'", "''") + "'")
        }
        val sql = "UPDATE $table SET $sets" + (if (where.isNotBlank()) " WHERE $where" else "") + ";"
        return if (exec(sql)) 1 else 0
    }

    fun insert(table: String, nullColumnHack: String?, values: ContentValues): Long {
        if (!File(path).isFile) return -1
        val cols = values.values.keys.joinToString(",")
        val vals = values.values.values.joinToString(",") { v ->
            when (v) { is Number -> v.toString(); null -> "NULL"; else -> "'" + v.toString().replace("'", "''") + "'" }
        }
        val sql = "INSERT INTO $table ($cols) VALUES ($vals);"
        return if (exec(sql)) 1L else -1L
    }

    private fun exec(sql: String): Boolean = try {
        ProcessBuilder("sqlite3", path, sql).redirectErrorStream(true).start().waitFor() == 0
    } catch (_: Throwable) { false }

    override fun close() {}

    companion object {
        const val OPEN_READWRITE = 0
        const val OPEN_READONLY = 1
        @JvmStatic fun openDatabase(path: String, factory: Any?, flags: Int): SQLiteDatabase = SQLiteDatabase(path)
    }
}
