package app.aemu.desktop

import android.content.Context
import android.content.AssetManager
import android.net.Uri
import app.aemu.core.Engine
import app.aemu.core.ImageStore
import app.aemu.core.TreeFixer
import app.aemu.core.VmPaths
import app.aemu.importer.Importer
import java.io.File
import java.nio.file.Files

/**
 * Desktop command-line front end for the Android importer (same Importer/Analyzer/TreeFixer code).
 * Usage: mawine-import --images-dir DIR --assets DIR [--no-fixup] firmware.(zip|tar|md5|img|...)
 * Prints progress lines and finally: IMAGE_ID=<id> IMAGE_DIR=<dir>
 */
fun main(args: Array<String>) {
    var imagesDir: File? = null
    var assetsDir: File? = null
    var doFixup = true
    var file: File? = null
    var fixupOnlyDir: File? = null
    var i = 0
    while (i < args.size) {
        when (args[i]) {
            "--images-dir" -> { imagesDir = File(args[++i]); }
            "--assets" -> { assetsDir = File(args[++i]); }
            "--no-fixup" -> { doFixup = false }
            "--fixup-image" -> { fixupOnlyDir = File(args[++i]).absoluteFile; imagesDir = fixupOnlyDir.parentFile; file = fixupOnlyDir }
            "-h", "--help" -> {
                println("Usage: mawine-import --images-dir DIR --assets DIR [--no-fixup] <firmware-file>")
                return
            }
            else -> file = File(args[i])
        }
        i++
    }
    val target = imagesDir?.absoluteFile ?: run { System.err.println("error: --images-dir is required"); kotlin.system.exitProcess(2) }
    val assets = assetsDir?.absoluteFile ?: File(System.getenv("MAWINE_HOME") ?: ".", "assets").absoluteFile
    val fw = file?.absoluteFile ?: run { System.err.println("error: firmware file is required"); kotlin.system.exitProcess(2) }
    if (fixupOnlyDir == null && !fw.isFile) { System.err.println("error: file not found: $fw"); kotlin.system.exitProcess(2) }
    if (!target.isDirectory) target.mkdirs()
    if (!assets.isDirectory) { System.err.println("error: assets dir not found: $assets"); kotlin.system.exitProcess(2) }

    // The Android code stores images under ctx.filesDir/images; make a tiny context root so any target path works.
    val parent = target.parentFile ?: File("/")
    val direct = target.name == "images"
    val ctxRoot: File
    val cleanupRoot: Boolean
    if (direct) {
        ctxRoot = parent; cleanupRoot = false
    } else {
        ctxRoot = Files.createTempDirectory(parent.toPath(), ".mawine-import-ctx-").toFile()
        Files.createSymbolicLink(File(ctxRoot, "images").toPath(), target.toPath())
        cleanupRoot = true
    }
    val cache = File(ctxRoot, ".import-cache-${ProcessHandle.current().pid()}").apply { mkdirs() }
    val ctx = Context(filesDir = ctxRoot, cacheDir = cache, assets = AssetManager(assets))

    try {
        if (fixupOnlyDir != null) {
            val id = fixupOnlyDir.name
            val cur = ImageStore.get(ctx, id) ?: run { System.err.println("error: no image.json in $fixupOnlyDir"); kotlin.system.exitProcess(2) }
            val eff = cur.effective()
            ImageStore.save(ctx, eff)
            TreeFixer(ctx, VmPaths(ctx, eff.id), eff) { msg -> println("LOG $msg"); System.out.flush() }.fixup()
            println("IMAGE_ID=${eff.id}")
            println("IMAGE_DIR=${target.absolutePath}/${eff.id}")
            return
        }
        val imp = Importer(
            ctx = ctx,
            expectedBytes = fw.length(),
            onProgress = { msg, frac -> println("PROGRESS ${(frac * 100).toInt()}\t$msg"); System.out.flush() },
            log = { msg -> println("LOG $msg"); System.out.flush() },
        )
        var img = imp.import(Uri.fromFile(fw), fw.name)
        // arm64 images use the native arm64 engine (N64); desktop runs it under qemu-aarch64.
        // Software framebuffer and audio stub on the desktop.
        if (img.abi == "arm64-v8a") img = img.copy(engine = Engine.N64)
        img = img.copy(settings = img.settings.copy(gpu = false, hwui = false, audio = false))
        ImageStore.save(ctx, img)
        if (doFixup) {
            try {
                println("PROGRESS 98\tPreparing image for first boot")
                TreeFixer(ctx, VmPaths(ctx, img.id), img) { msg -> println("LOG $msg"); System.out.flush() }.fixup()
            } catch (t: Throwable) {
                println("LOG fixup warning: ${t.message}")
            }
        }
        println("IMAGE_ID=${img.id}")
        println("IMAGE_DIR=${target.absolutePath}/${img.id}")
        println("PROGRESS 100\tDone")
        System.out.flush()
    } catch (t: Throwable) {
        System.err.println("IMPORT_ERROR ${t.javaClass.simpleName}: ${t.message}")
        t.printStackTrace()
        kotlin.system.exitProcess(1)
    } finally {
        runCatching { cache.deleteRecursively() }
        if (cleanupRoot) {
            // ctxRoot/images is a symlink to the user's target: unlink it, never recurse into it!
            runCatching { Files.deleteIfExists(File(ctxRoot, "images").toPath()) }
            runCatching { ctxRoot.delete() }
        }
    }
}
