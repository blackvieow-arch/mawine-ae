package app.aemu.stub;

import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;

import java.io.InputStream;

/**
 * Заглушка AT-мультиплексора (DDEXE/Rmc) для Samsung 6.0.
 *
 * at_distributor при старте ищет локальные сокеты DDEXE и Rmc (AT-поток модема) и, если их нет,
 * крутит connect() с ECONNREFUSED, так и не создав свои серверы AtdToolApp / ATDMultiClient /
 * SatsService. Тогда SatsServiceData в system_server каждые 4 с пишет "Failed to connect daemon",
 * а SettingsProvider.isChangeAllowed зависает и не даёт системе завершить загрузку.
 *
 * Эта служба заранее слушает эти имена (abstract namespace) и принимает соединения, вычитывая
 * то, что в неё пишут. at_distributor считает, что AT-поток есть, и идёт дальше.
 *
 * Запускается движком до at_distributor: app_process -Djava.class.path=/system/framework/aemu-stubs.jar
 * /system/bin app.aemu.stub.AtdStub
 */
public class AtdStub {
    private static final String[] NAMES = {"DDEXE", "Rmc"};
    private static final java.util.ArrayList<LocalSocket> KEEP = new java.util.ArrayList<LocalSocket>();

    public static void main(String[] args) throws Exception {
        for (String name : NAMES) {
            try {
                LocalSocket ls = new LocalSocket(LocalSocket.SOCKET_STREAM);
                KEEP.add(ls);
                ls.bind(new LocalSocketAddress(name, LocalSocketAddress.Namespace.ABSTRACT));
                final LocalServerSocket server = new LocalServerSocket(ls.getFileDescriptor());
                System.out.println("aemu-atd: слушаю " + name);
                Thread t = new Thread(new Runnable() {
                    @Override public void run() {
                        while (true) {
                            try {
                                LocalSocket c = server.accept();
                                drain(c);
                            } catch (Exception e) {
                                return;
                            }
                        }
                    }
                }, "atd-" + name);
                t.setDaemon(true);
                t.start();
            } catch (Exception e) {
                System.out.println("aemu-atd: " + name + ": " + e);
            }
        }
        Object lock = new Object();
        synchronized (lock) { while (true) lock.wait(); }
    }

    private static void drain(final LocalSocket c) {
        Thread t = new Thread(new Runnable() {
            @Override public void run() {
                try {
                    InputStream in = c.getInputStream();
                    byte[] b = new byte[256];
                    while (in.read(b) >= 0) { /* AT-поток: содержимое не нужно */ }
                } catch (Exception ignored) {
                } finally {
                    try { c.close(); } catch (Exception ignored) { }
                }
            }
        }, "atd-conn");
        t.setDaemon(true);
        t.start();
    }
}
