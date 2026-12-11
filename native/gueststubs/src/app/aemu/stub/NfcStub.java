package app.aemu.stub;

import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.util.Log;

import java.lang.reflect.Method;

/**
 * Заглушка службы «nfc» для прошивок 5.0+ (Samsung в первую очередь).
 *
 * NFC-приложение движок убирает с дороги (см. TreeFixer.parkNfc: его watchdog под qemu уходит
 * в вечный цикл падений), но объявление фичи в system/etc/permissions остаётся, и рамка
 * android.nfc.NfcAdapter.getDefaultAdapter() возвращает null. Samsung Settings этого не ждёт:
 * SBeamEnabler.procOnResume зовёт mNfcAdapter.getAdapterState() и роняет весь Settings
 * (а вместе с ним и запуск настроек из лаунчера).
 *
 * Эта служба отвечает на любой вызов INfcAdapter «пусто»: состояние — OFF (1), остальное — 0,
 * строки — "", вложенные интерфейсы — null. Так адаптер существует и честно говорит «NFC нет».
 *
 * Запускается движком до зиготы: app_process -Djava.class.path=/system/framework/aemu-stubs.jar
 * /system/bin app.aemu.stub.NfcStub
 */
public class NfcStub extends Binder {
    private static final String TAG = "aemu-nfc";
    private static final String DESCRIPTOR = "android.nfc.INfcAdapter";

    private static final int FIRST_CALL = 1, LAST_CALL = 0x00ffffff;

    /**
     * Код getState() в INfcAdapter: в AOSP 5.0 это 4-й метод, Samsung вставляет перед ним
     * getNfcAdapterVendorInterface. Пока не знаем точный код, отвечаем 0 (STATE_UNKNOWN) — этом
     * безопасно для любого метода (binder → null, boolean → false). Коды пишутся в журнал,
     * по нему и уточним getState, если Settings будет недоволен нулём.
     */
    @Override
    protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) {
        if (code < FIRST_CALL || code > LAST_CALL) {
            try { return super.onTransact(code, data, reply, flags); } catch (Exception e) { return false; }
        }
        Log.i(TAG, "tx " + code);
        if (reply != null) {
            reply.writeNoException();
            reply.writeInt(0);
            reply.writeInt(0);   // padding for calls that read a string (length 0 + terminator)
        }
        return true;
    }

    @Override
    public String getInterfaceDescriptor() { return DESCRIPTOR; }

    public static void main(String[] args) throws Exception {
        Class<?> sm = Class.forName("android.os.ServiceManager");
        Method check = sm.getMethod("checkService", String.class);
        if (check.invoke(null, "nfc") != null) {
            System.out.println("aemu-nfc: служба nfc уже есть — заглушка не нужна");
            return;
        }
        Method add = sm.getMethod("addService", String.class, IBinder.class);
        add.invoke(null, "nfc", new NfcStub());
        System.out.println("aemu-nfc: служба nfc зарегистрирована");
        Object lock = new Object();
        synchronized (lock) { while (true) lock.wait(); }
    }
}
