package app.aemu.core

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.system.Os
import android.system.OsConstants
import java.io.File
import java.io.FileDescriptor
import java.io.FileInputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.ConcurrentHashMap

/**
 * The phone's sensors and vibration motor for the guest.
 *  - sensors: 16-byte little-endian records (int32 Android sensor type, float x, y, z) into the FIFO
 *    /dev/aemu_sensors, read by the emulator's sensors HAL (native/sensorshal); only while the VM screen is shown.
 *  - manual overrides: values set by the user are sent to the same FIFO about 20 times a second, even when the
 *    screen is off, so a running guest sees them immediately instead of the host sensors.
 *  - vibration: /sys/class/timed_output/vibrator/enable is a FIFO; libhardware_legacy / the vibrator HAL of 2.3–7.x
 *    write the duration in ms there, and the phone vibrates for that long.
 */
class Sensors(private val ctx: Context, private val root: File, private val log: (String) -> Unit) : SensorEventListener {
    /** One emulated sensor: Android type id, number of meaningful floats (1 or 3) and default value. */
    data class Desc(val type: Int, val axes: Int, val fallback: FloatArray)

    private val fifo = File(root, "dev/aemu_sensors")
    private val vibFifo = File(root, "sys/class/timed_output/vibrator/enable")
    @Volatile private var out: FileDescriptor? = null
    @Volatile private var running = false
    @Volatile private var visible = false
    private val rec = ByteBuffer.allocate(16).order(ByteOrder.LITTLE_ENDIAN)
    /** last values reported by the phone (for the dialog) */
    private val values = ConcurrentHashMap<Int, FloatArray>()
    /** manual overrides: sensor type -> x, y, z */
    private val overrides = ConcurrentHashMap<Int, FloatArray>()

    private val worker by lazy {
        Thread({
            while (true) {
                if (running) {
                    // never write the FIFO from the UI thread: SensorManager delivers on the main looper and a full
                    // pipe/guest delay used to block the VM window (ANR). Emit the latest host values and overrides here.
                    for ((type, v) in overrides) writeRecord(type, v)
                    for ((type, v) in values) if (!overrides.containsKey(type)) writeRecord(type, v)
                    runCatching { Thread.sleep(50) }
                } else {
                    runCatching { Thread.sleep(500) }
                }
            }
        }, "sensors-override").apply { isDaemon = true }
    }

    fun start() {
        running = true
        runCatching {
            mkfifo(fifo)
            // O_RDWR | O_NONBLOCK: opening needs no reader, and a full pipe (guest not polling) drops samples
            out = Os.open(fifo.absolutePath, OsConstants.O_RDWR or OsConstants.O_NONBLOCK or OsConstants.O_CLOEXEC, 0)
            apply()
        }.onFailure { log("sensors: sensor channel failed: ${it.message}") }
        runCatching {
            vibFifo.parentFile?.mkdirs()
            mkfifo(vibFifo)
            Thread({ vibrations() }, "vibrator").apply { isDaemon = true; start() }
        }.onFailure { log("sensors: vibrator channel failed: ${it.message}") }
        runCatching { if (!worker.isAlive) worker.start() }
    }

    fun stop() {
        running = false
        apply()
        overrides.clear()
        runCatching { out?.let { Os.close(it) } }; out = null
        runCatching { File(vibFifo.absolutePath).appendText("0\n") }
    }

    /** The VM screen is visible: feed the host sensors (about 50 Hz). Remembered until the channel is up. */
    fun resume(on: Boolean) {
        visible = on
        apply()
    }

    private fun apply() {
        val sm = ctx.getSystemService(SensorManager::class.java) ?: return
        sm.unregisterListener(this)
        if (!(visible && running && out != null)) return
        for (d in ALL) {
            val s = sm.getDefaultSensor(d.type) ?: continue
            sm.registerListener(this, s, SensorManager.SENSOR_DELAY_GAME)
        }
    }

    override fun onSensorChanged(e: SensorEvent) {
        val type = e.sensor.type
        if (ALL.none { it.type == type }) return
        val v = FloatArray(3)
        for (i in 0 until minOf(3, e.values.size)) v[i] = e.values[i]
        values[type] = v
    }

    override fun onAccuracyChanged(s: Sensor?, a: Int) {}

    private fun writeRecord(type: Int, v: FloatArray) {
        val fd = out ?: return
        synchronized(rec) {
            rec.clear()
            rec.putInt(type)
            rec.putFloat(v.getOrElse(0) { 0f })
            rec.putFloat(v.getOrElse(1) { 0f })
            rec.putFloat(v.getOrElse(2) { 0f })
            runCatching { Os.write(fd, rec.array(), 0, 16) }   // EAGAIN when the guest is not reading: dropped
        }
    }

    // ---- manual overrides (live, while the VM is running) ----

    fun setOverride(type: Int, v: FloatArray) {
        val a = FloatArray(3) { i -> v.getOrElse(i) { 0f } }
        overrides[type] = a
        writeRecord(type, a)
    }

    fun clearOverride(type: Int) { overrides.remove(type) }
    fun clearOverrides() { overrides.clear() }
    fun hasOverride(type: Int): Boolean = overrides.containsKey(type)

    /** Current value for the dialog: manual override, last host value, or the sensor's default. */
    fun current(type: Int): FloatArray {
        val v = overrides[type] ?: values[type] ?: ALL.firstOrNull { it.type == type }?.fallback
        return FloatArray(3) { i -> v?.getOrNull(i) ?: 0f }
    }

    private val hostTypes: Set<Int> by lazy {
        runCatching {
            val sm = ctx.getSystemService(SensorManager::class.java)
            ALL.mapNotNull { d -> if (sm?.getDefaultSensor(d.type) != null) d.type else null }.toSet()
        }.getOrDefault(emptySet())
    }

    /** True when the phone itself has this sensor; manual override works even when it returns false. */
    fun hasHostSensor(type: Int): Boolean = type in hostTypes

    private fun vibrations() {
        val fd = Os.open(vibFifo.absolutePath, OsConstants.O_RDWR or OsConstants.O_CLOEXEC, 0)
        val vib = ctx.getSystemService(Vibrator::class.java)
        val buf = ByteArray(64)
        FileInputStream(fd).use { s ->
            while (running) {
                val n = runCatching { s.read(buf) }.getOrDefault(-1)
                if (n <= 0) break
                val ms = String(buf, 0, n).trim().lines().lastOrNull()?.trim()?.toLongOrNull() ?: continue
                runCatching {
                    if (ms > 0) vib?.vibrate(VibrationEffect.createOneShot(ms.coerceAtMost(5_000), VibrationEffect.DEFAULT_AMPLITUDE)) else vib?.cancel()
                }
            }
        }
    }

    private fun mkfifo(f: File) {
        val isFifo = runCatching { OsConstants.S_ISFIFO(Os.lstat(f.absolutePath).st_mode) }.getOrDefault(false)
        if (isFifo) return
        f.delete(); f.parentFile?.mkdirs()
        Os.mkfifo(f.absolutePath, "666".toInt(8))
        Os.chmod(f.absolutePath, "666".toInt(8))
    }

    companion object {
        private const val FALLBACK_GRAVITY = 9.80665f
        val ALL: List<Desc> = listOf(
            Desc(Sensor.TYPE_ACCELEROMETER, 3, floatArrayOf(0f, 0f, FALLBACK_GRAVITY)),
            Desc(Sensor.TYPE_MAGNETIC_FIELD, 3, floatArrayOf(0f, 40f, 0f)),
            Desc(Sensor.TYPE_GYROSCOPE, 3, floatArrayOf(0f, 0f, 0f)),
            Desc(Sensor.TYPE_LIGHT, 1, floatArrayOf(100f)),
            Desc(Sensor.TYPE_PRESSURE, 1, floatArrayOf(1013.25f)),
            Desc(Sensor.TYPE_PROXIMITY, 1, floatArrayOf(5f)),
            Desc(Sensor.TYPE_RELATIVE_HUMIDITY, 1, floatArrayOf(50f)),
            Desc(Sensor.TYPE_AMBIENT_TEMPERATURE, 1, floatArrayOf(25f)),
        )
    }
}
