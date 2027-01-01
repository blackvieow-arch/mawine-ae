package app.aemu.core

import android.content.Context
import app.aemu.AppPrefs
import org.json.JSONObject
import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.FileOutputStream
import java.io.InputStream
import java.net.InetSocketAddress
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.Locale
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicLong
import java.util.concurrent.atomic.AtomicReference
import javax.net.ssl.SSLSocketFactory

/** Одна прошивка в каталоге (ответ GET /api/roms). */
data class CatalogRom(
    val id: String,
    val name: String,
    val device: String,
    val androidVersion: String,
    val romVersion: String,
    val submittedBy: String,
    val notes: String,
    val filename: String,
    val sizeBytes: Long,
    val sha256: String,
    val downloadUrl: String,
    val createdAt: Long,
    val downloads: Int,
)

/**
 * Клиент каталога прошивок mawine-ae: список с /api/roms и скачивание файла с проверкой sha256.
 *
 * Сначала всегда пробуем напрямую (быстро и без лишних трат). Если прямой адрес недоступен
 * (например, IP сервера не открывается с российских провайдеров), запрос повторяется через
 * прокси из настроек: `socks5://user:pass@host:port` или `http://user:pass@host:port`
 * (логин/пароль необязательны).
 */
object Catalog {
    const val DEFAULT_URL = "https://mawine-ae.duckdns.org"
    private const val UA = "mawine-ae-catalog"

    fun baseUrl(ctx: Context): String =
        AppPrefs.catalogUrl(ctx).trim().trimEnd('/').ifEmpty { DEFAULT_URL }

    fun webUrl(ctx: Context): String = baseUrl(ctx) + "/"

    // ---------- настройки прокси ----------

    private data class ProxyCfg(val kind: String, val host: String, val port: Int, val user: String, val pass: String)

    /** Разбор строки прокси; null — строка пустая или неверная. */
    private fun parseProxy(s: String): ProxyCfg? {
        val t = s.trim()
        if (t.isEmpty()) return null
        val scheme = t.substringBefore("://", "").lowercase(Locale.ROOT)
        val kind = when (scheme) {
            "socks5", "socks5h", "socks" -> "socks5"
            "http", "https" -> "http"
            else -> return null
        }
        val rest = t.substringAfter("://")
        val hostPort: String
        var user = ""
        var pass = ""
        val at = rest.lastIndexOf('@')
        if (at >= 0) {
            val auth = rest.substring(0, at)
            user = auth.substringBefore(':')
            pass = auth.substringAfter(':', "")
            hostPort = rest.substring(at + 1)
        } else hostPort = rest
        val host = hostPort.substringBeforeLast(':', "")
        val port = hostPort.substringAfterLast(':', "").toIntOrNull() ?: return null
        if (host.isEmpty() || port !in 1..65535) return null
        return ProxyCfg(kind, host, port, user, pass)
    }

    /** Список прокси из настроек: несколько адресов через запятую/точку с запятой/перенос строки. */
    private fun parseProxies(s: String): List<ProxyCfg> =
        s.split(',', ';', '\n').mapNotNull { parseProxy(it) }

    /** Прокси из настроек приложения (или null, если не задан/неверен). */
    fun proxyConfigured(ctx: Context): Boolean = parseProxies(AppPrefs.catalogProxy(ctx)).isNotEmpty()

    // ---------- низкоуровневый HTTP (напрямую или через прокси) ----------

    private class Response(val status: Int, val headers: Map<String, String>, val body: InputStream)

    /** Открыть TCP-туннель к host:port через SOCKS5 (RFC 1928/1929) с опциональной авторизацией. */
    private fun socksConnect(cfg: ProxyCfg, host: String, port: Int, timeoutMs: Int): Socket {
        val sock = Socket()
        sock.connect(InetSocketAddress(cfg.host, cfg.port), timeoutMs)
        sock.soTimeout = timeoutMs
        val inp = BufferedInputStream(sock.getInputStream())
        val out = sock.getOutputStream()
        val hasAuth = cfg.user.isNotEmpty() || cfg.pass.isNotEmpty()
        if (hasAuth) out.write(byteArrayOf(5, 2, 0, 2)) else out.write(byteArrayOf(5, 1, 0))
        out.flush()
        val ver = inp.read(); val method = inp.read()
        if (ver != 5) throw java.io.IOException("SOCKS5: bad greeting")
        if (method == 2) {
            val u = cfg.user.toByteArray(Charsets.UTF_8); val p = cfg.pass.toByteArray(Charsets.UTF_8)
            if (u.size > 255 || p.size > 255) throw java.io.IOException("SOCKS5: auth too long")
            val req = ByteArrayOutputStream()
            req.write(1); req.write(u.size); req.write(u); req.write(p.size); req.write(p)
            out.write(req.toByteArray()); out.flush()
            if (inp.read() != 1 || inp.read() != 0) throw java.io.IOException("SOCKS5: auth failed")
        } else if (method != 0) throw java.io.IOException("SOCKS5: no acceptable auth method")
        val hb = host.toByteArray(Charsets.UTF_8)
        val req = ByteArrayOutputStream()
        req.write(5); req.write(1); req.write(0); req.write(3); req.write(hb.size); req.write(hb)
        req.write((port shr 8) and 0xff); req.write(port and 0xff)
        out.write(req.toByteArray()); out.flush()
        if (inp.read() != 5) throw java.io.IOException("SOCKS5: bad reply")
        val rep = inp.read(); if (rep != 0) throw java.io.IOException("SOCKS5: connect error $rep")
        inp.read() // reserved
        when (inp.read()) {
            1 -> { val b = ByteArray(6); var n = 0; while (n < 6) { val r = inp.read(b, n, 6 - n); if (r < 0) throw java.io.IOException("SOCKS5: eof"); n += r } }
            3 -> { val l = inp.read(); val b = ByteArray(l + 2); var n = 0; while (n < b.size) { val r = inp.read(b, n, b.size - n); if (r < 0) throw java.io.IOException("SOCKS5: eof"); n += r } }
            4 -> { val b = ByteArray(18); var n = 0; while (n < 18) { val r = inp.read(b, n, 18 - n); if (r < 0) throw java.io.IOException("SOCKS5: eof"); n += r } }
            else -> throw java.io.IOException("SOCKS5: bad address type")
        }
        return sock
    }

    /** Прочитать HTTP-ответ (заголовки + поток тела) из уже установленного соединения. */
    private fun readHttpResponse(inp0: InputStream, sock: Socket, method: String, url: String, headers: Map<String, String>, timeoutMs: Int): Response {
        val inp = BufferedInputStream(inp0)
        fun line(): String {
            val sb = StringBuilder()
            while (true) {
                val c = inp.read()
                if (c < 0) break
                if (c == '\n'.code) break
                if (c != '\r'.code) sb.append(c.toChar())
            }
            return sb.toString()
        }
        val statusLine = line()
        val parts = statusLine.split(' ', limit = 3)
        if (parts.size < 2 || !parts[0].startsWith("HTTP/")) throw java.io.IOException("HTTP: bad response")
        val status = parts[1].toIntOrNull() ?: throw java.io.IOException("HTTP: bad status")
        val hdrs = HashMap<String, String>()
        while (true) {
            val l = line()
            if (l.isEmpty()) break
            val i = l.indexOf(':')
            if (i > 0) hdrs[l.substring(0, i).trim().lowercase(Locale.ROOT)] = l.substring(i + 1).trim()
        }
        val te = hdrs["transfer-encoding"]?.lowercase(Locale.ROOT) ?: ""
        val cl = hdrs["content-length"]?.toLongOrNull()
        val body: InputStream = when {
            method == "HEAD" || status == 204 || status == 304 -> (ByteArray(0).inputStream())
            te.contains("chunked") -> ChunkedInputStream(inp)
            cl != null -> LimitedInputStream(inp, cl)
            else -> inp // читаем до закрытия соединения
        }
        return Response(status, hdrs, body)
    }

    private class LimitedInputStream(private val inp: InputStream, private var left: Long) : InputStream() {
        override fun read(): Int {
            if (left <= 0) return -1
            val b = inp.read(); if (b >= 0) left--; return b
        }
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (left <= 0) return -1
            val n = inp.read(b, off, minOf(len.toLong(), left).toInt())
            if (n > 0) left -= n
            return n
        }
    }

    private class ChunkedInputStream(private val inp: BufferedInputStream) : InputStream() {
        private var left = 0L
        private var done = false
        private fun nextChunk() {
            if (done) return
            var line = readLine()
            // пропускаем возможные пустые строки
            while (line.isEmpty()) line = readLine()
            val sz = line.substringBefore(';').trim().toLongOrNull(16) ?: throw java.io.IOException("HTTP: bad chunk")
            if (sz == 0L) {
                // читаем трейлеры до пустой строки
                while (true) { val l = readLine(); if (l.isEmpty()) break }
                done = true; left = 0
            } else left = sz
        }
        private fun readLine(): String {
            val sb = StringBuilder()
            while (true) {
                val c = inp.read()
                if (c < 0) break
                if (c == '\n'.code) break
                if (c != '\r'.code) sb.append(c.toChar())
            }
            return sb.toString()
        }
        override fun read(): Int {
            if (left == 0L) { if (done) return -1; nextChunk(); if (done) return -1 }
            val b = inp.read()
            if (b < 0) { done = true; return -1 }
            left--
            if (left == 0L) { readLine() /* CRLF после чанка */ }
            return b
        }
        override fun read(b: ByteArray, off: Int, len: Int): Int {
            if (len == 0) return 0
            if (left == 0L) { if (done) return -1; nextChunk(); if (done) return -1 }
            val n = inp.read(b, off, minOf(len.toLong(), left).toInt())
            if (n < 0) { done = true; return -1 }
            left -= n
            if (left == 0L) readLine()
            return n
        }
    }

    /**
     * GET с таймаутами; [proxy] == null — напрямую, иначе через прокси.
     * Возвращает открытый ответ (тело читает вызывающий и закрывает ответ через [Response.body]).
     * При ошибке бросает IOException.
     */
    private fun openGet(
        url: String, timeoutMs: Int, proxy: ProxyCfg?,
        rangeStart: Long = -1, rangeEnd: Long = -1,
    ): Pair<Response, Socket> {
        val u = java.net.URL(url)
        val scheme = u.protocol.lowercase(Locale.ROOT)
        val host = u.host
        val port = if (u.port > 0) u.port else if (scheme == "https") 443 else 80
        val path = (u.file ?: "/").ifEmpty { "/" }
        val range = if (rangeStart >= 0) "Range: bytes=$rangeStart-$rangeEnd\r\n" else ""
        var sock: Socket
        if (proxy == null) {
            sock = Socket()
            sock.connect(InetSocketAddress(host, port), timeoutMs)
            if (scheme == "https") sock = (SSLSocketFactory.getDefault() as SSLSocketFactory).createSocket(sock, host, port, true)
        } else if (proxy.kind == "socks5") {
            sock = socksConnect(proxy, host, port, timeoutMs)
            if (scheme == "https") sock = (SSLSocketFactory.getDefault() as SSLSocketFactory).createSocket(sock, host, port, true)
        } else {
            // HTTP-прокси
            sock = Socket()
            sock.connect(InetSocketAddress(proxy.host, proxy.port), timeoutMs)
            val auth = if (proxy.user.isNotEmpty() || proxy.pass.isNotEmpty())
                "Proxy-Authorization: Basic " + Base64.getEncoder().encodeToString("${proxy.user}:${proxy.pass}".toByteArray()) + "\r\n" else ""
            if (scheme == "http") {
                // обычный HTTP-запрос в absolute-form (прокси не обязан разрешать CONNECT на 8080)
                sock.soTimeout = timeoutMs
                val req = "GET $url HTTP/1.1\r\nHost: $host:$port\r\nUser-Agent: $UA\r\nAccept: */*\r\nConnection: close\r\n$range$auth\r\n"
                sock.getOutputStream().write(req.toByteArray(Charsets.UTF_8)); sock.getOutputStream().flush()
                val resp = readHttpResponse(sock.getInputStream(), sock, "GET", url, emptyMap(), timeoutMs)
                if (resp.status == 407) throw java.io.IOException("HTTP proxy: 407 proxy auth required")
                if (resp.status != 200 && resp.status != 206) throw java.io.IOException("HTTP ${resp.status}")
                return resp to sock
            }
            // HTTPS через CONNECT
            val req = "CONNECT $host:$port HTTP/1.1\r\nHost: $host:$port\r\n$auth\r\n"
            sock.getOutputStream().write(req.toByteArray(Charsets.UTF_8)); sock.getOutputStream().flush()
            val inp = BufferedInputStream(sock.getInputStream())
            fun rline(): String { val sb = StringBuilder(); while (true) { val c = inp.read(); if (c < 0 || c == '\n'.code) break; if (c != '\r'.code) sb.append(c.toChar()) }; return sb.toString() }
            val st = rline().split(' ', limit = 3)
            if (st.size < 2 || st[1] != "200") throw java.io.IOException("HTTP proxy CONNECT: ${st.getOrNull(1) ?: "?"}")
            while (true) { val l = rline(); if (l.isEmpty()) break }
            sock = (SSLSocketFactory.getDefault() as SSLSocketFactory).createSocket(sock, host, port, true)
        }
        sock.soTimeout = timeoutMs
        val req = "GET $path HTTP/1.1\r\nHost: $host:$port\r\nUser-Agent: $UA\r\nAccept: */*\r\nConnection: close\r\n$range\r\n"
        sock.getOutputStream().write(req.toByteArray(Charsets.UTF_8)); sock.getOutputStream().flush()
        val resp = readHttpResponse(sock.getInputStream(), sock, "GET", url, emptyMap(), timeoutMs)
        if (resp.status != 200 && resp.status != 206) throw java.io.IOException("HTTP ${resp.status}")
        return resp to sock
    }

    /** GET /api/roms. Блокирующий вызов — только из IO-потока. Сначала напрямую, потом прокси по очереди. */
    fun fetch(ctx: Context): List<CatalogRom> {
        val url = baseUrl(ctx) + "/api/roms"
        val proxies = parseProxies(AppPrefs.catalogProxy(ctx))
        var text: String? = null
        val errs = StringBuilder()
        var lastErr: Throwable? = null
        for (p in (listOf<ProxyCfg?>(null) + proxies)) {
            try {
                val (resp, sock) = openGet(url, if (p == null) 8000 else 15000, p)
                try {
                    text = resp.body.use { it.readBytes().toString(Charsets.UTF_8) }
                } finally { sock.close() }
                break
            } catch (t: Throwable) {
                lastErr = t
                errs.append(if (p == null) "напрямую" else "прокси ${p.host}:${p.port}")
                    .append(": ").append(t.message ?: t.javaClass.simpleName).append("; ")
            }
        }
        if (text == null) {
            val msg = if (proxies.isEmpty()) (lastErr?.message ?: "network error") + " (прокси не настроен)" else errs.toString().trimEnd(';', ' ')
            throw java.io.IOException(msg)
        }
        val arr = JSONObject(text).optJSONArray("roms") ?: return emptyList()
        val out = ArrayList<CatalogRom>(arr.length())
        for (i in 0 until arr.length()) {
            val o = arr.getJSONObject(i)
            out.add(
                CatalogRom(
                    id = o.optString("id"),
                    name = o.optString("name"),
                    device = o.optString("device"),
                    androidVersion = o.optString("android_version"),
                    romVersion = o.optString("rom_version"),
                    submittedBy = o.optString("submitted_by"),
                    notes = o.optString("notes"),
                    filename = o.optString("filename"),
                    sizeBytes = o.optLong("file_size_bytes"),
                    sha256 = o.optString("sha256"),
                    downloadUrl = o.optString("download_url"),
                    createdAt = o.optLong("created_at"),
                    downloads = o.optInt("downloads"),
                )
            )
        }
        return out
    }

    private fun safeName(name: String): String {
        val base = name.replace('\\', '/').substringAfterLast('/').trim()
        val cleaned = base.filter { it.code >= 32 && it != '/' && it != '\\' && it != ':' }
        return cleaned.take(180).ifEmpty { "firmware.zip" }
    }

    /** Одиночное скачивание (весь файл или диапазон) в part; onProgress — прирост байт. */
    private fun downloadVia(
        url: String, proxy: ProxyCfg?, part: File, rom: CatalogRom,
        onProgress: (Long, Long) -> Unit, isCancelled: () -> Boolean,
        rangeStart: Long = -1, rangeEnd: Long = -1,
    ): File {
        val (resp, sock) = openGet(url, if (proxy == null) 8000 else 20000, proxy, rangeStart, rangeEnd)
        try {
            val total = if (rangeStart >= 0) rangeEnd - rangeStart + 1
                else resp.headers["content-length"]?.toLongOrNull()?.takeIf { it > 0 } ?: rom.sizeBytes
            var done = 0L
            var lastReport = 0L
            resp.body.use { inp ->
                FileOutputStream(part).use { out ->
                    val buf = ByteArray(256 * 1024)
                    while (true) {
                        if (isCancelled()) throw java.util.concurrent.CancellationException("download cancelled")
                        val n = inp.read(buf)
                        if (n < 0) break
                        out.write(buf, 0, n)
                        done += n
                        val now = System.currentTimeMillis()
                        if (now - lastReport > 120 || (total > 0 && done >= total)) {
                            lastReport = now
                            onProgress(done, total)
                        }
                    }
                }
            }
            onProgress(done, total)
            return part
        } finally {
            runCatching { resp.body.close() }
            runCatching { sock.close() }
        }
    }

    /**
     * Параллельное скачивание большими кусками через все прокси (Range): каждый прокси тянет свою
     * часть файла, при сбое кусок перекидывается на следующий прокси. Возвращает склеенный файл part
     * с проверенным sha256 (если задан).
     */
    private fun downloadParallel(
        url: String, proxies: List<ProxyCfg>, part: File, rom: CatalogRom,
        onProgress: (Long, Long) -> Unit, isCancelled: () -> Boolean,
    ): File {
        val total = rom.sizeBytes
        val chunkCount = (proxies.size * 2).coerceIn(2, 8)
        val chunkSize = (total + chunkCount - 1) / chunkCount
        val chunks = ArrayList<Triple<Long, Long, File>>()
        var s = 0L
        var idx = 0
        while (s < total) {
            val e = minOf(total - 1, s + chunkSize - 1)
            chunks.add(Triple(s, e, File(part.parentFile, part.name + ".chunk$idx")))
            s = e + 1; idx++
        }
        val done = AtomicLong(0)
        val failed = AtomicReference<Throwable?>(null)
        val cancel = AtomicBoolean(false)
        val pool = Executors.newFixedThreadPool(chunks.size)
        try {
            for (ci in chunks.indices) {
                val (cs, ce, cf) = chunks[ci]
                pool.execute {
                    val order = (0 until proxies.size).map { proxies[(ci + it) % proxies.size] }
                    var last: Throwable? = null
                    for (p in order) {
                        if (cancel.get() || isCancelled()) return@execute
                        try {
                            cf.delete()
                            var reported = 0L
                            downloadVia(url, p, cf, rom, { chunkDone, _ ->
                                val delta = chunkDone - reported
                                reported = chunkDone
                                val d = done.addAndGet(delta)
                                onProgress(d, total)
                            }, { cancel.get() || isCancelled() }, cs, ce)
                            if (cf.length() == ce - cs + 1) return@execute
                            last = java.io.IOException("short chunk ${cf.length()} != ${ce - cs + 1}")
                        } catch (t: Throwable) {
                            cf.delete()
                            last = t
                            if (t is java.util.concurrent.CancellationException) { cancel.set(true); return@execute }
                        }
                    }
                    if (!cancel.get()) failed.compareAndSet(null, last ?: java.io.IOException("chunk failed"))
                    cancel.set(true)
                }
            }
            pool.shutdown()
            while (!pool.awaitTermination(1, TimeUnit.SECONDS)) {
                if (isCancelled()) { cancel.set(true); pool.shutdownNow() }
            }
            if (isCancelled()) throw java.util.concurrent.CancellationException("download cancelled")
            failed.get()?.let { throw it }
            // склейка + sha256
            val md = if (rom.sha256.isNotBlank()) MessageDigest.getInstance("SHA-256") else null
            FileOutputStream(part).use { out ->
                val buf = ByteArray(256 * 1024)
                for ((_, _, cf) in chunks) {
                    cf.inputStream().use { inp ->
                        while (true) {
                            val n = inp.read(buf); if (n < 0) break
                            out.write(buf, 0, n); md?.update(buf, 0, n)
                        }
                    }
                }
            }
            if (md != null) {
                val sha = md.digest().joinToString("") { "%02x".format(it) }
                if (!sha.equals(rom.sha256, ignoreCase = true)) {
                    part.delete(); throw IllegalStateException("sha256 mismatch")
                }
            }
            return part
        } finally {
            pool.shutdownNow()
            for ((_, _, cf) in chunks) cf.delete()
        }
    }

    private fun shaCheck(part: File, rom: CatalogRom) {
        if (rom.sha256.isBlank()) return
        val md = MessageDigest.getInstance("SHA-256")
        part.inputStream().use { inp ->
            val buf = ByteArray(256 * 1024)
            while (true) { val n = inp.read(buf); if (n < 0) break; md.update(buf, 0, n) }
        }
        val sha = md.digest().joinToString("") { "%02x".format(it) }
        if (!sha.equals(rom.sha256, ignoreCase = true)) { part.delete(); throw IllegalStateException("sha256 mismatch") }
    }

    /**
     * Скачивает прошивку в cacheDir/catalog/<filename>. Сначала напрямую; если не вышло — через прокси
     * (при нескольких прокси — параллельно кусками, до суммы их скоростей). В конце проверяется sha256.
     * @param onProgress (скачано байт, всего байт или -1)
     * @param isCancelled проверяется между кусками; при true бросает CancellationException
     */
    fun download(
        ctx: Context,
        rom: CatalogRom,
        onProgress: (done: Long, total: Long) -> Unit = { _, _ -> },
        isCancelled: () -> Boolean = { false },
    ): File {
        val dir = File(ctx.cacheDir, "catalog").apply { mkdirs() }
        val part = File(dir, safeName(rom.filename) + ".part")
        val dest = File(dir, safeName(rom.filename))
        val proxies = parseProxies(AppPrefs.catalogProxy(ctx))
        var directErr: Throwable? = null
        var used = false
        try {
            downloadVia(rom.downloadUrl, null, part, rom, onProgress, isCancelled)
            used = true
        } catch (e: java.util.concurrent.CancellationException) {
            part.delete(); throw e
        } catch (t: Throwable) {
            part.delete(); directErr = t
        }
        if (!used) {
            if (proxies.isEmpty()) throw directErr ?: java.io.IOException("network error")
            val errs = StringBuilder()
            // много прокси и крупный файл — качаем куски параллельно через все прокси
            if (proxies.size >= 2 && rom.sizeBytes >= 1_500_000L) {
                try {
                    downloadParallel(rom.downloadUrl, proxies, part, rom, onProgress, isCancelled)
                    used = true
                } catch (e: java.util.concurrent.CancellationException) {
                    part.delete(); throw e
                } catch (t: Throwable) {
                    part.delete(); errs.append("параллельно: ").append(t.message ?: t.javaClass.simpleName).append("; ")
                }
            }
            if (!used) {
                // одиночный поток: перебираем прокси по очереди
                for (p in proxies) {
                    try {
                        part.delete()
                        downloadVia(rom.downloadUrl, p, part, rom, onProgress, isCancelled)
                        shaCheck(part, rom)
                        used = true; break
                    } catch (e: java.util.concurrent.CancellationException) {
                        part.delete(); throw e
                    } catch (t: Throwable) {
                        part.delete()
                        errs.append("прокси ${p.host}:${p.port}: ").append(t.message ?: t.javaClass.simpleName).append("; ")
                    }
                }
            }
            if (!used) {
                part.delete()
                throw java.io.IOException((if (directErr != null) "напрямую: ${directErr.message}; " else "") + errs.toString().trimEnd(';', ' '))
            }
        } else if (proxies.isEmpty() || rom.sha256.isNotBlank()) {
            // при прямом скачивании sha256 проверяем здесь (downloadVia для диапазонов хеш не считает)
            if (rom.sha256.isNotBlank()) {
                try { shaCheck(part, rom) } catch (t: Throwable) { part.delete(); throw t }
            }
        }
        if (dest.exists()) dest.delete()
        if (!part.renameTo(dest)) {
            part.copyTo(dest, overwrite = true)
            part.delete()
        }
        return dest
    }
}
