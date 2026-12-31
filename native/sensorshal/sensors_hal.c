/*
 * sensors.default.so — sensors HAL of AEmulator for Android 2.3–7.x: accelerometer, magnetic field, gyroscope,
 * light, pressure, proximity, humidity and ambient temperature fed by the phone (or set manually in the app).
 *
 * The host writes fixed 16-byte records into the FIFO /dev/aemu_sensors: int32 type (Android sensor type id),
 * float x, y, z. For scalar sensors only x is used (y = z = 0). poll() turns records of active sensors into
 * sensors_event_t while the guest has them activated.
 *
 * On 32-bit ARM the layouts used here are identical from 2.3 to 7.1: sensor_t is 68 bytes and sensors_event_t is
 * 104 bytes. On LP64 sensor_t is 104 bytes (maxDelay and flags are 64-bit longs there), and the HIDL wrapper walks
 * the list with that stride; getting it wrong makes it read pointers from integer fields and crash. The device API version is
 * chosen from ro.build.version.sdk: 0.1 up to 4.3, 1.1 on 4.4, 1.3 from 5.0 (SensorService of 7.x refuses 1.0
 * devices).
 */
#include <stdint.h>

extern int open(const char *path, int flags, ...);
extern long read(int fd, void *buf, unsigned long n);
extern int close(int fd);
extern void *calloc(unsigned long n, unsigned long size);
extern void free(void *p);
extern int __system_property_get(const char *name, char *value);
struct timespec_ { long sec; long nsec; };
extern int clock_gettime(int clk, struct timespec_ *ts);
extern int nanosleep(const struct timespec_ *a, struct timespec_ *b);

#define O_RDWR 2
#define O_CLOEXEC 02000000
#define EXPORT __attribute__((visibility("default")))

/* ARM bionic exports no __aeabi_memclr8 on older releases; clang emits it for zeroing loops. */
#if defined(__arm__)
EXPORT void *__aeabi_memclr8(void *dst, unsigned long n) {
    volatile unsigned char *p = (volatile unsigned char *)dst;
    while (n--) *p++ = 0;
    return dst;
}
#endif

struct hw_module;
struct hw_device;
struct hw_module_methods { int (*open)(const struct hw_module *m, const char *id, struct hw_device **dev); };
struct hw_module {
    uint32_t tag;
    uint16_t module_api_version, hal_api_version;
    const char *id, *name, *author;
    struct hw_module_methods *methods;
    void *dso;
    unsigned long reserved[25]; /* uint32 on 32-bit, uint64 on 64-bit */
};
struct hw_device {
    uint32_t tag, version;
    struct hw_module *module;
    unsigned long reserved[12];
    int (*close)(struct hw_device *dev);
};

struct sensor_t {
    const char *name, *vendor;
    int version, handle, type;
    float maxRange, resolution, power;
    int32_t minDelay;
    uint32_t fifoReservedEventCount, fifoMaxEventCount;
    const char *stringType, *requiredPermission;
    long maxDelay;          /* 64-bit wide on LP64: sensor_t is 96 bytes on 32-bit and 104 on 64-bit */
    unsigned long flags;
    void *reserved[2];
};
struct sensors_event_t {
    int32_t version, sensor, type, reserved0;
    int64_t timestamp;
    float data[16];
    uint32_t flags, reserved1[3];
};
typedef char sensor_t_size_check[(sizeof(struct sensor_t) == (sizeof(void *) == 8 ? 104 : 68)) ? 1 : -1];
typedef char sensors_event_t_size_check[(sizeof(struct sensors_event_t) == 104) ? 1 : -1];
struct sensors_module {
    struct hw_module common;
    int (*get_sensors_list)(struct sensors_module *m, const struct sensor_t **list);
    void (*set_operation_mode)(unsigned mode);  /* 5.0+, unused here */
};
struct poll_device {
    struct hw_device common;
    int (*activate)(struct poll_device *d, int handle, int enabled);
    int (*setDelay)(struct poll_device *d, int handle, int64_t ns);
    int (*poll)(struct poll_device *d, struct sensors_event_t *data, int count);
    int (*batch)(struct poll_device *d, int handle, int flags, int64_t period_ns, int64_t timeout);
    int (*flush)(struct poll_device *d, int handle);
    int (*inject_sensor_data)(struct poll_device *d, const struct sensors_event_t *data);
    /* Xiaomi's 5.0 SensorService (MI 2, MIUI 7) has four vendor calls between poll and batch: there batch is
     * the slot at 0x5c and flush the one at 0x60, and 0x4c..0x58 take (dev, int[, int]). In AOSP these are the
     * first reserved slots, never called. */
    int (*vendor58)(struct poll_device *d, int a, int b);
    int (*batch_mi)(struct poll_device *d, int handle, int flags, int64_t period_ns, int64_t timeout);
    int (*flush_mi)(struct poll_device *d, int handle);
    void *reserved[5];
    /* ours */
    int fd;
    uint32_t active_mask;
    int flush_queue[8];
    int flush_count;
    int mi_layout;
};

#define HARDWARE_MODULE_TAG 0x484d4f44
#define HARDWARE_DEVICE_TAG 0x48574454
#define SENSOR_TYPE_META_DATA 0
#define SENSOR_TYPE_ACCELEROMETER 1
#define SENSOR_TYPE_MAGNETIC_FIELD 2
#define SENSOR_TYPE_GYROSCOPE 4
#define SENSOR_TYPE_LIGHT 5
#define SENSOR_TYPE_PRESSURE 6
#define SENSOR_TYPE_PROXIMITY 8
#define SENSOR_TYPE_RELATIVE_HUMIDITY 12
#define SENSOR_TYPE_AMBIENT_TEMPERATURE 13
#define META_DATA_FLUSH_COMPLETE 1
#define GRAVITY 9.80665f

static const struct sensor_t sensors[] = {
    {
        .name = "AEmulator 3-axis Accelerometer", .vendor = "AEmulator", .version = 1, .handle = 1,
        .type = SENSOR_TYPE_ACCELEROMETER, .maxRange = 4.0f * GRAVITY, .resolution = 1.0f / 4096.0f, .power = 0.2f,
        .minDelay = 10000, .stringType = "android.sensor.accelerometer", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator 3-axis Magnetic Field", .vendor = "AEmulator", .version = 1, .handle = 2,
        .type = SENSOR_TYPE_MAGNETIC_FIELD, .maxRange = 2000.0f, .resolution = 0.1f, .power = 0.2f,
        .minDelay = 10000, .stringType = "android.sensor.magnetic_field", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator 3-axis Gyroscope", .vendor = "AEmulator", .version = 1, .handle = 4,
        .type = SENSOR_TYPE_GYROSCOPE, .maxRange = 34.9f, .resolution = 0.001f, .power = 0.5f,
        .minDelay = 10000, .stringType = "android.sensor.gyroscope", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator Light", .vendor = "AEmulator", .version = 1, .handle = 5,
        .type = SENSOR_TYPE_LIGHT, .maxRange = 65535.0f, .resolution = 1.0f, .power = 0.1f,
        .minDelay = 10000, .stringType = "android.sensor.light", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator Pressure", .vendor = "AEmulator", .version = 1, .handle = 6,
        .type = SENSOR_TYPE_PRESSURE, .maxRange = 1100.0f, .resolution = 0.01f, .power = 0.1f,
        .minDelay = 10000, .stringType = "android.sensor.pressure", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator Proximity", .vendor = "AEmulator", .version = 1, .handle = 8,
        .type = SENSOR_TYPE_PROXIMITY, .maxRange = 5.0f, .resolution = 1.0f, .power = 0.1f,
        .minDelay = 10000, .stringType = "android.sensor.proximity", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator Humidity", .vendor = "AEmulator", .version = 1, .handle = 12,
        .type = SENSOR_TYPE_RELATIVE_HUMIDITY, .maxRange = 100.0f, .resolution = 0.1f, .power = 0.2f,
        .minDelay = 10000, .stringType = "android.sensor.relative_humidity", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
    {
        .name = "AEmulator Ambient Temperature", .vendor = "AEmulator", .version = 1, .handle = 13,
        .type = SENSOR_TYPE_AMBIENT_TEMPERATURE, .maxRange = 100.0f, .resolution = 0.1f, .power = 0.2f,
        .minDelay = 10000, .stringType = "android.sensor.ambient_temperature", .requiredPermission = "", .maxDelay = 1000000, .flags = 0,
    },
};

#define SENSOR_COUNT ((int)(sizeof(sensors) / sizeof(sensors[0])))

static int index_for_handle(int handle) {
    for (int i = 0; i < SENSOR_COUNT; i++) if (sensors[i].handle == handle) return i;
    return -1;
}
static int index_for_type(int type) {
    for (int i = 0; i < SENSOR_COUNT; i++) if (sensors[i].type == type) return i;
    return -1;
}

static int get_list(struct sensors_module *m, const struct sensor_t **list) { (void)m; *list = sensors; return SENSOR_COUNT; }

static int64_t now_ns(void) {
    struct timespec_ t;
    clock_gettime(1 /* CLOCK_MONOTONIC */, &t);
    return (int64_t)t.sec * 1000000000LL + t.nsec;
}

static int dev_activate(struct poll_device *d, int handle, int en) {
    int i = index_for_handle(handle);
    if (i < 0) return -22;
    if (en) d->active_mask |= (1u << i); else d->active_mask &= ~(1u << i);
    return 0;
}
static int dev_set_delay(struct poll_device *d, int handle, int64_t ns) { (void)d; (void)ns; return index_for_handle(handle) >= 0 ? 0 : -22; }
static int dev_batch(struct poll_device *d, int handle, int flags, int64_t p, int64_t t) { (void)d; (void)flags; (void)p; (void)t; return index_for_handle(handle) >= 0 ? 0 : -22; }
static int flush_enqueue(struct poll_device *d, int handle) {
    if (index_for_handle(handle) < 0) return -22;
    if (d->flush_count >= (int)(sizeof(d->flush_queue) / sizeof(d->flush_queue[0]))) return -12;
    d->flush_queue[d->flush_count++] = handle;
    return 0;
}
static int dev_flush(struct poll_device *d, int handle) {
    if (d->mi_layout) return 0;   /* a vendor call sits in this slot there */
    return flush_enqueue(d, handle);
}
static int dev_vendor(struct poll_device *d, int a, int b) { (void)d; (void)a; (void)b; return 0; }
static int dev_batch_mi(struct poll_device *d, int handle, int flags, int64_t p, int64_t t) { (void)handle; (void)flags; (void)p; (void)t; d->mi_layout = 1; return 0; }
static int dev_flush_mi(struct poll_device *d, int handle) { d->mi_layout = 1; return flush_enqueue(d, handle); }
static int dev_inject(struct poll_device *d, const struct sensors_event_t *e) { (void)d; (void)e; return -38; }

static int dev_poll(struct poll_device *d, struct sensors_event_t *out, int count) {
    if (count <= 0) return 0;
    for (;;) {
        if (d->flush_count > 0) {
            int handle = d->flush_queue[0];
            for (int i = 1; i < d->flush_count; i++) d->flush_queue[i - 1] = d->flush_queue[i];
            d->flush_count--;
            struct sensors_event_t *e = out;
            for (unsigned i = 0; i < sizeof(*e) / 4; i++) ((uint32_t *)e)[i] = 0;
            e->version = 3; /* META_DATA_VERSION */
            e->type = SENSOR_TYPE_META_DATA;
            ((int32_t *)e->data)[0] = META_DATA_FLUSH_COMPLETE; /* meta_data.what */
            ((int32_t *)e->data)[1] = handle;                   /* meta_data.sensor */
            return 1;
        }
        int32_t rec[4];
        long n = d->fd >= 0 ? read(d->fd, rec, sizeof(rec)) : -1;
        if (n != (long)sizeof(rec)) {
            /* no host: never busy-loop, sleep like an idle sensor */
            struct timespec_ ts = { 0, 200000000 };
            nanosleep(&ts, 0);
            continue;
        }
        int idx = index_for_type(rec[0]);
        if (idx < 0 || !(d->active_mask & (1u << idx))) continue;
        struct sensors_event_t *e = out;
        for (unsigned i = 0; i < sizeof(*e) / 4; i++) ((uint32_t *)e)[i] = 0;
        e->version = (int32_t)sizeof(*e);
        e->sensor = sensors[idx].handle;
        e->type = rec[0];
        e->timestamp = now_ns();
        e->data[0] = *(float *)&rec[1];
        e->data[1] = *(float *)&rec[2];
        e->data[2] = *(float *)&rec[3];
        ((int8_t *)&e->data[3])[0] = 3; /* SENSOR_STATUS_ACCURACY_HIGH */
        return 1;
    }
}

static int dev_close(struct hw_device *h) {
    struct poll_device *d = (struct poll_device *)h;
    if (d->fd >= 0) close(d->fd);
    free(d);
    return 0;
}

static int sensors_open(const struct hw_module *m, const char *id, struct hw_device **out) {
    (void)id;
    struct poll_device *d = calloc(1, sizeof(*d));
    if (!d) return -12;
    char sdk[92] = { 0 };
    __system_property_get("ro.build.version.sdk", sdk);
    int api = 0;
    for (int i = 0; sdk[i] >= '0' && sdk[i] <= '9'; i++) api = api * 10 + (sdk[i] - '0');
    d->common.tag = HARDWARE_DEVICE_TAG;
    /* HARDWARE_DEVICE_API_VERSION(major, minor) = (major << 24) | (minor << 16) | header version */
    /* 8.0+: the HIDL wrapper compares with SENSORS_DEVICE_API_VERSION_1_3 exactly, header version (1) included */
    d->common.version = api >= 26 ? ((1u << 24) | (3u << 16) | 1) : api >= 21 ? ((1u << 24) | (3u << 16)) : api >= 19 ? ((1u << 24) | (1u << 16)) : 1;
    d->common.module = (struct hw_module *)m;
    d->common.close = dev_close;
    d->activate = dev_activate;
    d->setDelay = dev_set_delay;
    d->poll = dev_poll;
    d->batch = dev_batch;
    d->flush = dev_flush;
    d->inject_sensor_data = dev_inject;
    d->vendor58 = dev_vendor;
    d->batch_mi = dev_batch_mi;
    d->flush_mi = dev_flush_mi;
    d->fd = -1;
    /* O_RDWR: no EOF when the host has not started writing yet */
    d->fd = open("/dev/aemu_sensors", O_RDWR | O_CLOEXEC);
    *out = &d->common;
    return 0;
}

static struct hw_module_methods methods = { sensors_open };

EXPORT struct sensors_module HMI = {
    .common = {
        .tag = HARDWARE_MODULE_TAG,
        .module_api_version = 1,
        .hal_api_version = 0,
        .id = "sensors",
        .name = "AEmulator sensors",
        .author = "AEmulator",
        .methods = &methods,
    },
    .get_sensors_list = get_list,
};
