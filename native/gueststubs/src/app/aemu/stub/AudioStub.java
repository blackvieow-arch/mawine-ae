package app.aemu.stub;

import android.os.Binder;
import android.os.IBinder;
import android.os.Parcel;
import android.util.Log;

import java.lang.reflect.Method;

/**
 * Заглушки служб аудио для Samsung 6.0.
 *
 * mediaserver этой прошивки падает в libbinder (6.0) под qemu, поэтому AudioFlinger не публикуется.
 * system_server в AudioService.readPersistedSettings вызывает AudioSystem.muteMicrophone() —
 * нативный вызов уходит в AudioFlinger и висит навсегда: загрузка замирает на "Audio Service".
 *
 * Эта служба регистрирует "media.audio_flinger" и "media.audio_policy" до mediaserver и отвечает
 * на любой вызов "пусто" (int 0 / false / null). AudioService получает ответ и идёт дальше.
 *
 * Запускается движком до mediaserver.
 */
public class AudioStub extends Binder {
    private final String descriptor;

    AudioStub(String descriptor) { this.descriptor = descriptor; }

    private static final int FIRST_CALL = 1, LAST_CALL = 0x00ffffff;

    @Override
    protected boolean onTransact(int code, Parcel data, Parcel reply, int flags) {
        if (code < FIRST_CALL || code > LAST_CALL) {
            try { return super.onTransact(code, data, reply, flags); } catch (Exception e) { return false; }
        }
        Log.i("aemu-audio", "tx " + code);
        if (reply != null) {
            reply.writeNoException();
            reply.writeInt(0);
            reply.writeInt(0);
        }
        return true;
    }

    @Override
    public String getInterfaceDescriptor() { return descriptor; }

    public static void main(String[] args) throws Exception {
        String[][] services = {
            {"media.audio_flinger", "android.media.IAudioFlinger"},
            {"media.audio_policy", "android.media.IAudioPolicyService"},
        };
        Class<?> sm = Class.forName("android.os.ServiceManager");
        Method check = sm.getMethod("checkService", String.class);
        Method add = sm.getMethod("addService", String.class, IBinder.class);
        for (String[] s : services) {
            if (check.invoke(null, s[0]) != null) {
                System.out.println("aemu-audio: служба " + s[0] + " уже есть");
                continue;
            }
            add.invoke(null, s[0], new AudioStub(s[1]));
            System.out.println("aemu-audio: служба " + s[0] + " зарегистрирована");
        }
        Object lock = new Object();
        synchronized (lock) { while (true) lock.wait(); }
    }
}
