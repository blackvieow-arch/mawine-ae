package app.aemu.core

import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Точечные правки 32-битных ARM-библиотек гостя по именам экспортируемых функций.
 *
 * Нужны для проверок «настоящего железа», которые на эмуляторе проваливаются заведомо и
 * при провале роняют процесс (MediaTek DRVB) — их обходим так же, как обошёл бы их любой
 * эмулятор: функция проверки сразу возвращает «успех».
 */
object ElfPatch {
    private const val ARM_RET0 = 0xE3A00000.toInt()   // mov r0, #0
    private const val ARM_BX_LR = 0xE12FFF1E.toInt()  // bx lr
    private const val THUMB_RET0 = 0x47702000         // movs r0, #0 ; bx lr

    /** Адрес → смещение в файле, для каждой функции из списка. null — не ELF32 ARM или символа нет. */
    fun symbols(f: File, names: Set<String>): Map<String, Long>? {
        val d = runCatching { f.readBytes() }.getOrNull() ?: return null
        if (d.size < 52 || d[0] != 0x7f.toByte() || d[1] != 'E'.code.toByte() || d[4] != 1.toByte()) return null
        val b = ByteBuffer.wrap(d).order(ByteOrder.LITTLE_ENDIAN)
        if (b.getShort(18).toInt() != 40) return null // EM_ARM
        val shoff = b.getInt(32); val shentsize = b.getShort(46).toInt() and 0xffff; val shnum = b.getShort(48).toInt() and 0xffff
        val phoff = b.getInt(28); val phentsize = b.getShort(42).toInt() and 0xffff; val phnum = b.getShort(44).toInt() and 0xffff
        if (shoff <= 0 || shoff + shnum * shentsize > d.size) return null
        val out = HashMap<String, Long>()
        for (i in 0 until shnum) {
            val sh = shoff + i * shentsize
            if (b.getInt(sh + 4) != 11) continue // SHT_DYNSYM
            val symOff = b.getInt(sh + 16); val symSize = b.getInt(sh + 20); val link = b.getInt(sh + 24)
            val strOff = b.getInt(shoff + link * shentsize + 16)
            var s = symOff
            while (s + 16 <= symOff + symSize && s + 16 <= d.size) {
                val nameOff = b.getInt(s); val value = b.getInt(s + 4).toLong() and 0xffffffffL
                val info = d[s + 12].toInt()
                if ((info and 0xf) == 2 && value != 0L) { // STT_FUNC
                    var e = strOff + nameOff
                    while (e < d.size && d[e] != 0.toByte()) e++
                    val name = String(d, strOff + nameOff, e - strOff - nameOff, Charsets.US_ASCII)
                    if (name in names) {
                        // виртуальный адрес → смещение в файле по заголовкам программы
                        val va = value and 0xfffffffeL
                        for (p in 0 until phnum) {
                            val ph = phoff + p * phentsize
                            if (b.getInt(ph) != 1) continue
                            val off = b.getInt(ph + 4).toLong() and 0xffffffffL
                            val vaddr = b.getInt(ph + 8).toLong() and 0xffffffffL
                            val filesz = b.getInt(ph + 16).toLong() and 0xffffffffL
                            if (va >= vaddr && va + 8 <= vaddr + filesz) {
                                out[name] = (off + va - vaddr) or ((value and 1L) shl 40) // бит 40 — Thumb
                            }
                        }
                    }
                }
                s += 16
            }
        }
        return out
    }

    /** Сделать функции «return 0». Возвращает число изменённых (уже исправленные не считаются). */
    fun returnZero(f: File, names: Set<String>): Int {
        val syms = symbols(f, names) ?: return 0
        var n = 0
        RandomAccessFile(f, "rw").use { raf ->
            for ((_, v) in syms) {
                val thumb = (v shr 40) and 1L == 1L
                val off = v and 0xffffffffffL
                val want = ByteBuffer.allocate(8).order(ByteOrder.LITTLE_ENDIAN).apply {
                    if (thumb) putInt(THUMB_RET0).putInt(THUMB_RET0) else putInt(ARM_RET0).putInt(ARM_BX_LR)
                }.array()
                val have = ByteArray(if (thumb) 4 else 8)
                raf.seek(off); raf.readFully(have)
                if (have.contentEquals(want.copyOf(have.size))) continue
                raf.seek(off); raf.write(want, 0, have.size)
                n++
            }
        }
        return n
    }

    /**
     * Android 1.5–2.2 (API ≤ 8): libpixelflinger собирает код сканирования в кучу из malloc() и вызывает
     * cacheflush(начало, конец, 0). Настоящее ядро (ARMv5/6 без NX) запускает такой код прямо из кучи, а
     * qemu-usr исполнять страницу без PROT_EXEC отказывается: SurfaceFlinger (поток внутри system_server)
     * падает с SIGSEGV на первой же сгенерированной строке, PC в самом начале rw-области.
     * Подменяем стандартную заглушку bionic cacheflush восемью ARM-инструкциями: выровнять начало по
     * странице, посчитать длину, вызвать mprotect(start, len, RWX) и вернуться. Возвращает 1, если
     * пропатчили, 0 — если не подходит или уже пропатчено.
     */
    fun execCacheflush(f: File): Int {
        val syms = symbols(f, setOf("cacheflush")) ?: return 0
        val v = syms["cacheflush"] ?: return 0
        if ((v shr 40) and 1L == 1L) return 0 // Thumb-вариант не трогаем
        val off = (v and 0xffffffffffL).toInt()
        val d = runCatching { f.readBytes() }.getOrNull() ?: return 0
        if (off < 0 || off % 4 != 0 || off + 4 * 12 > d.size) return 0
        val b = ByteBuffer.wrap(d).order(ByteOrder.LITTLE_ENDIAN)
        // новые слова: r7/lr сохранить, r0 = start & ~0xFFF, r1 = end-start, r2 = RWX(7), r7 = 125(mprotect), svc, вернуться
        val code = intArrayOf(
            0xE92D4080.toInt(), // stmfd sp!, {r7, lr}
            0xE3C000FF.toInt(), // bic r0, r0, #0xff
            0xE3C00C0F.toInt(), // bic r0, r0, #0xf00
            0xE0411000.toInt(), // sub r1, r1, r0
            0xE3A02007.toInt(), // mov r2, #7
            0xE3A0707D.toInt(), // mov r7, #125
            0xEF000000.toInt(), // svc #0
            0xE8BD8080.toInt(), // ldmfd sp!, {r7, pc}
        )
        if (b.getInt(off) == code[0] && b.getInt(off + 4) == code[1]) return 0 // уже пропатчено
        // ищем литерал номера ARM cacheflush (0xF0002) в пределах 12 слов и проверяем, что перед ним
        // действительно загрузка r7 из этого литерала и svc
        var lit = -1
        for (i in 0 until 12) if (b.getInt(off + 4 * i) == 0x000F0002) { lit = i; break }
        if (lit < code.size - 1) return 0
        var ldr = -1
        var swi = -1
        for (i in 0 until lit) {
            val w = b.getInt(off + 4 * i)
            if ((w and 0xFFFFF000.toInt()) == 0xE59F7000.toInt() && 4 * i + 8 + (w and 0xFFF) == 4 * lit) ldr = i
            if (w == 0xEF000000.toInt()) swi = i
        }
        if (ldr < 0 || swi < ldr) return 0
        val out = ByteBuffer.allocate(4 * (lit + 1)).order(ByteOrder.LITTLE_ENDIAN)
        for (w in code) out.putInt(w)
        while (out.hasRemaining()) out.putInt(0xE1A00000.toInt()) // nop
        RandomAccessFile(f, "rw").use { raf -> raf.seek(off.toLong()); raf.write(out.array()) }
        return 1
    }

    /**
     * Android 1.5–2.1 (API ≤ 7): EventHub (system/lib/libui.so) считает устройство сенсорным только если в
     * EVIOCGBIT(EV_KEY) есть BTN_TOUCH и в EVIOCGBIT(EV_ABS) — ABS_X и ABS_Y. Эмуляторный «dhd-touch»/«guest-touch»
     * сообщает только мультитач-оси (ABS_MT_*), поэтому 1.6 видит его как клавиатуру (classes=0x1) и тапы
     * игнорирует. Патчим EventHub::open_device: ветки проверки BTN_TOUCH и ABS_X/ABS_Y превращаем в NOP —
     * касание считается сенсорным, а при отсутствии ABS-диапазонов InputDevice берёт координаты как есть
     * (0..ширина-1), что совпадает с тем, что шлёт InputService в режиме одиночного касания.
     * Возвращает число пропатченных веток (3) или 0, если сигнатура не найдена / уже пропатчено.
     */
    fun legacyTouchClass(f: File): Int {
        val syms = symbols(f, setOf("_ZN7android8EventHub11open_deviceEPKc", "_ZN7android8EventHub17openPlatformInputEv")) ?: return 0
        val v = syms["_ZN7android8EventHub11open_deviceEPKc"] ?: syms["_ZN7android8EventHub17openPlatformInputEv"] ?: return 0
        if ((v shr 40) and 1L != 1L) return 0 // ожидаем Thumb-код
        val off = (v and 0xffffffffffL).toInt()
        val d = runCatching { f.readBytes() }.getOrNull() ?: return 0
        if (off <= 0 || off + 200 > d.size) return 0
        // ищем в пределах функции последовательность ldrb r1,[r5]; movs r5,#4; tst r1,r5; beq ...
        val pat = byteArrayOf(0x29, 0x78, 0x04, 0x25, 0x29, 0x42)
        var pos = -1
        var i = off
        val end = minOf(d.size - 8, off + 1400)
        while (i <= end) {
            var ok = true
            for (k in pat.indices) if (d[i + k] != pat[k]) { ok = false; break }
            if (ok) { pos = i; break }
            i += 2
        }
        if (pos < 0) return 0
        // уже пропатчено? (beq заменён на nop 0xBF00)
        if (d[pos + 6] == 0x00.toByte() && d[pos + 7] == 0xBF.toByte()) return 0
        if ((d[pos + 7].toInt() and 0xF0) != 0xD0) return 0 // это должна быть условная ветка (beq)
        // две проверки bpl после ioctl EVIOCGBIT(EV_ABS): lsls r1,r2,#0x1f; bpl ... ; lsls r3,r2,#0x1e; bpl ...
        val p1 = indexOfBytes(d, byteArrayOf(0xD1.toByte(), 0x07), pos + 8, minOf(d.size - 4, pos + 80))
        if (p1 < 0 || (d[p1 + 3].toInt() and 0xFF) != 0xD5) return 0 // bpl (cond 5)
        val p2 = indexOfBytes(d, byteArrayOf(0x93.toByte(), 0x07), p1 + 4, minOf(d.size - 4, p1 + 24))
        if (p2 < 0 || (d[p2 + 3].toInt() and 0xFF) != 0xD5) return 0
        RandomAccessFile(f, "rw").use { raf ->
            raf.seek((pos + 6).toLong()); raf.write(byteArrayOf(0x00, 0xBF.toByte())) // beq -> nop
            raf.seek((p1 + 2).toLong()); raf.write(byteArrayOf(0x00, 0xBF.toByte())) // bpl -> nop
            raf.seek((p2 + 2).toLong()); raf.write(byteArrayOf(0x00, 0xBF.toByte())) // bpl -> nop
        }
        return 3
    }

    private fun indexOfBytes(d: ByteArray, pat: ByteArray, from: Int, to: Int): Int {
        var i = from
        while (i <= to - pat.size) {
            var ok = true
            for (k in pat.indices) if (d[i + k] != pat[k]) { ok = false; break }
            if (ok) return i
            i += 2
        }
        return -1
    }
}
