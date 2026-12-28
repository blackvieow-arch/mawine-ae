package android.system

import java.io.File
import java.nio.file.Files
import java.nio.file.LinkOption
import java.nio.file.Path
import java.nio.file.attribute.BasicFileAttributes
import java.nio.file.attribute.PosixFileAttributes
import java.nio.file.attribute.PosixFilePermission

class StructStat(
    val st_mode: Int,
    val st_dev: Long,
    val st_ino: Long,
    val st_size: Long = 0,
    val st_uid: Int = 0,
    val st_gid: Int = 0,
)

object OsConstants {
    const val S_IFMT = 0xF000
    const val S_IFSOCK = 0xC000
    const val S_IFLNK = 0xA000
    const val S_IFREG = 0x8000
    const val S_IFBLK = 0x6000
    const val S_IFDIR = 0x4000
    const val S_IFCHR = 0x2000
    const val S_IFIFO = 0x1000
    const val S_ISUID = 0x800
    const val S_ISGID = 0x400
    const val S_ISVTX = 0x200
    const val S_IRWXU = 0x1C0
    const val S_IRUSR = 0x100
    const val S_IWUSR = 0x80
    const val S_IXUSR = 0x40
    const val S_IRWXG = 0x38
    const val S_IRWXO = 0x7

    @JvmStatic fun S_ISLNK(m: Int): Boolean = (m and S_IFMT) == S_IFLNK
    @JvmStatic fun S_ISREG(m: Int): Boolean = (m and S_IFMT) == S_IFREG
    @JvmStatic fun S_ISDIR(m: Int): Boolean = (m and S_IFMT) == S_IFDIR
    @JvmStatic fun S_ISCHR(m: Int): Boolean = (m and S_IFMT) == S_IFCHR
    @JvmStatic fun S_ISBLK(m: Int): Boolean = (m and S_IFMT) == S_IFBLK
    @JvmStatic fun S_ISFIFO(m: Int): Boolean = (m and S_IFMT) == S_IFIFO
    @JvmStatic fun S_ISSOCK(m: Int): Boolean = (m and S_IFMT) == S_IFSOCK
}

object Os {
    private fun modeOf(p: Path): Int {
        val attrs = try {
            Files.readAttributes(p, PosixFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
        } catch (e: Throwable) {
            val b = Files.readAttributes(p, BasicFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
            var m = 0
            if (b.isDirectory) m = m or OsConstants.S_IFDIR
            else if (b.isRegularFile) m = m or OsConstants.S_IFREG
            else if (b.isSymbolicLink) m = m or OsConstants.S_IFLNK
            return m
        }
        var m = when {
            attrs.isSymbolicLink -> OsConstants.S_IFLNK
            attrs.isDirectory -> OsConstants.S_IFDIR
            attrs.isRegularFile -> OsConstants.S_IFREG
            attrs.isOther -> if (attrs.isSymbolicLink) OsConstants.S_IFLNK else OsConstants.S_IFREG
            else -> OsConstants.S_IFREG
        }
        for (perm in attrs.permissions()) {
            m = m or when (perm) {
                PosixFilePermission.OWNER_READ -> 0x100
                PosixFilePermission.OWNER_WRITE -> 0x80
                PosixFilePermission.OWNER_EXECUTE -> 0x40
                PosixFilePermission.GROUP_READ -> 0x20
                PosixFilePermission.GROUP_WRITE -> 0x10
                PosixFilePermission.GROUP_EXECUTE -> 0x8
                PosixFilePermission.OTHERS_READ -> 0x4
                PosixFilePermission.OTHERS_WRITE -> 0x2
                PosixFilePermission.OTHERS_EXECUTE -> 0x1
            }
        }
        return m
    }

    @JvmStatic fun lstat(path: String): StructStat {
        val p = File(path).toPath()
        val mode = modeOf(p)
        var dev = 0L
        var ino = 0L
        var size = 0L
        try {
            val b = Files.readAttributes(p, BasicFileAttributes::class.java, LinkOption.NOFOLLOW_LINKS)
            size = b.size()
            val key = b.fileKey()?.toString()
            if (key != null) {
                val md = Regex("dev=(\\d+)").find(key)
                val mi = Regex("ino=(\\d+)").find(key)
                if (md != null) dev = md.groupValues[1].toLongOrNull() ?: 0
                if (mi != null) ino = mi.groupValues[1].toLongOrNull() ?: 0
            }
        } catch (_: Throwable) {}
        return StructStat(mode, dev, ino, size)
    }

    @JvmStatic fun symlink(oldpath: String, newpath: String) {
        Files.createSymbolicLink(File(newpath).toPath(), File(oldpath).toPath())
    }

    @JvmStatic fun remove(path: String) {
        Files.deleteIfExists(File(path).toPath())
    }

    @JvmStatic fun readlink(path: String): String = Files.readSymbolicLink(File(path).toPath()).toString()

    @JvmStatic fun chmod(path: String, mode: Int) {
        val f = File(path)
        val p = f.toPath()
        if (Files.isSymbolicLink(p)) return
        val perms = HashSet<PosixFilePermission>()
        if ((mode and 0x100) != 0) perms.add(PosixFilePermission.OWNER_READ)
        if ((mode and 0x80) != 0) perms.add(PosixFilePermission.OWNER_WRITE)
        if ((mode and 0x40) != 0) perms.add(PosixFilePermission.OWNER_EXECUTE)
        if ((mode and 0x20) != 0) perms.add(PosixFilePermission.GROUP_READ)
        if ((mode and 0x10) != 0) perms.add(PosixFilePermission.GROUP_WRITE)
        if ((mode and 0x8) != 0) perms.add(PosixFilePermission.GROUP_EXECUTE)
        if ((mode and 0x4) != 0) perms.add(PosixFilePermission.OTHERS_READ)
        if ((mode and 0x2) != 0) perms.add(PosixFilePermission.OTHERS_WRITE)
        if ((mode and 0x1) != 0) perms.add(PosixFilePermission.OTHERS_EXECUTE)
        Files.setPosixFilePermissions(p, perms)
    }

    @JvmStatic fun link(oldpath: String, newpath: String) {
        Files.createLink(File(newpath).toPath(), File(oldpath).toPath())
    }

    @JvmStatic fun mkfifo(path: String, mode: Int) {
        val p = File(path).toPath()
        runCatching { Files.deleteIfExists(p) }
        val rc = ProcessBuilder("mkfifo", "-m", Integer.toOctalString(mode), path).inheritIO().start().waitFor()
        if (rc != 0) throw java.io.IOException("mkfifo failed: $rc")
    }
}
