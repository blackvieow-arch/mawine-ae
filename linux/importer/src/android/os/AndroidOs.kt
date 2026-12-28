package android.os

import java.io.Closeable
import java.io.File
import java.io.FileDescriptor
import java.io.FileInputStream
import java.io.RandomAccessFile

class ParcelFileDescriptor private constructor(
    val fileDescriptor: FileDescriptor,
    private val raf: RandomAccessFile?,
    private val fis: FileInputStream?,
) : Closeable {
    override fun close() {
        try { raf?.close() } catch (_: Throwable) {}
        try { fis?.close() } catch (_: Throwable) {}
    }
    companion object {
        fun open(f: File, mode: String): ParcelFileDescriptor {
            val raf = RandomAccessFile(f, "r")
            return ParcelFileDescriptor(raf.fd, raf, null)
        }
    }
}

class StatFs(path: String) {
    private val f = File(path)
    val availableBytes: Long get() = f.usableSpace
    val totalBytes: Long get() = f.totalSpace
    val freeBytes: Long get() = f.freeSpace
}
