package app.aemu.stub;

import android.net.LocalServerSocket;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;

import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.OutputStream;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.ArrayDeque;
import java.util.Calendar;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Fake modem behind /dev/socket/rild for the Linux desktop runner.
 *
 * Telephony gets a ready SIM, a registered UMTS network and one data connection, so the
 * framework stops emitting SIM_STATE_CHANGED storms and reports mobile as connected.
 * Wire layout follows the guest's RIL.java (RIL v6 parcels for Android 4.4+).
 *
 * Launched as:
 *   app_process -Djava.class.path=/system/framework/aemu-stubs.jar /system/bin app.aemu.stub.RilStub [imei]
 */
public final class RilStub {
    private static final int RIL_VERSION = 6;
    private static final String IFACE = "rmnet0";
    private static final String OPERATOR_NAME = "mawine-ae";
    private static final int UNSOL_RADIO_STATE_CHANGED = 1000;
    private static final int UNSOL_RESPONSE_CALL_STATE_CHANGED = 1001;
    private static final int UNSOL_RESPONSE_NETWORK_STATE_CHANGED = 1002;
    private static final int UNSOL_RESPONSE_NEW_SMS = 1003;
    private static final int UNSOL_CALL_RING = 1018;
    private static final int UNSOL_RESPONSE_SIM_STATUS_CHANGED = 1019;
    private static final int UNSOL_RIL_CONNECTED = 1034;
    private static final int E_RADIO_NOT_AVAILABLE = 1;
    private static final int E_GENERIC_FAILURE = 2;
    private static final int EF_ICCID = 0x2FE2;
    private static final int SIM_READ_BINARY = 176;
    private static final int SIM_GET_RESPONSE = 192;
    private static final int CALL_ACTIVE = 0;
    private static final int CALL_INCOMING = 4;
    private static final int RIL_REQUEST_GET_SIM_STATUS = 1;
    private static final int RIL_REQUEST_GET_CURRENT_CALLS = 9;
    private static final int RIL_REQUEST_DIAL = 10;
    private static final int RIL_REQUEST_GET_IMSI = 11;
    private static final int RIL_REQUEST_LAST_CALL_FAIL_CAUSE = 18;
    private static final int RIL_REQUEST_SIGNAL_STRENGTH = 19;
    private static final int RIL_REQUEST_VOICE_REGISTRATION_STATE = 20;
    private static final int RIL_REQUEST_DATA_REGISTRATION_STATE = 21;
    private static final int RIL_REQUEST_OPERATOR = 22;
    private static final int RIL_REQUEST_RADIO_POWER = 23;
    private static final int RIL_REQUEST_SEND_SMS = 25;
    private static final int RIL_REQUEST_SEND_SMS_EXPECT_MORE = 26;
    private static final int RIL_REQUEST_SETUP_DATA_CALL = 27;
    private static final int RIL_REQUEST_SIM_IO = 28;
    private static final int RIL_REQUEST_GET_IMEI = 38;
    private static final int RIL_REQUEST_GET_IMEISV = 39;
    private static final int RIL_REQUEST_ANSWER = 40;
    private static final int RIL_REQUEST_QUERY_FACILITY_LOCK = 42;
    private static final int RIL_REQUEST_QUERY_NETWORK_SELECTION_MODE = 45;
    private static final int RIL_REQUEST_BASEBAND_VERSION = 51;
    private static final int RIL_REQUEST_DATA_CALL_LIST = 57;
    private static final int RIL_REQUEST_OEM_HOOK_RAW = 59;
    private static final int RIL_REQUEST_GET_PREFERRED_NETWORK_TYPE = 74;
    private static final int RIL_REQUEST_GET_NEIGHBORING_CELL_IDS = 75;
    private static final int RIL_REQUEST_DEVICE_IDENTITY = 98;
    private static final int RIL_REQUEST_GET_SMSC_ADDRESS = 100;
    private static final int RIL_REQUEST_VOICE_RADIO_TECH = 108;
    private static final String IMEISV = "01";
    private static final String BASEBAND = "mawine-ae";
    private static final int API = 23;

    private final String imei;
    private final String[] operator;
    private final String operatorName;
    private final boolean samsung;
    private final ArrayDeque<Long> connects = new ArrayDeque<Long>();
    private volatile boolean safeMode;
    private volatile OutputStream out;
    private volatile String callNumber;
    private volatile int callState = -1;

    public RilStub(String imei) {
        this.imei = imei;
        this.operator = pickOperator();
        this.operatorName = OPERATOR_NAME;
        this.samsung = readText("/system/build.prop").toLowerCase().contains("ro.product.manufacturer=samsung");
    }

    private static String readText(String path) {
        try {
            File f = new File(path);
            if (!f.isFile() || f.length() > 8 * 1024 * 1024) return "";
            ByteArrayOutputStream b = new ByteArrayOutputStream();
            FileInputStream in = new FileInputStream(f);
            try {
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) > 0) b.write(buf, 0, n);
            } finally { in.close(); }
            return new String(b.toByteArray(), "UTF-8");
        } catch (Exception e) { return ""; }
    }

    private static String attr(String a, String n) {
        Matcher m = Pattern.compile("\\b" + n + "\\s*=\\s*\"([^\"]*)\"").matcher(a);
        return m.find() ? m.group(1) : null;
    }

    private static String[] pickOperator() {
        try {
            String xml = readText("/system/etc/apns-conf.xml");
            Matcher m = Pattern.compile("<apn\\b([^>]*)>", Pattern.DOTALL).matcher(xml);
            while (m.find()) {
                String a = m.group(1);
                String mcc = attr(a, "mcc");
                String mnc = attr(a, "mnc");
                if (mcc == null || mnc == null) continue;
                if (attr(a, "mvno_type") != null) continue;
                String type = attr(a, "type");
                if (type == null || type.contains("default") || type.equals("*")) return new String[]{mcc, mnc};
            }
        } catch (Exception ignored) { }
        return new String[]{"310", "260"};
    }

    private static byte[] le(int v) {
        return ByteBuffer.allocate(4).order(ByteOrder.LITTLE_ENDIAN).putInt(v).array();
    }

    private static byte[] cat(byte[]... parts) {
        int n = 0;
        for (byte[] p : parts) n += p.length;
        byte[] r = new byte[n];
        int off = 0;
        for (byte[] p : parts) { System.arraycopy(p, 0, r, off, p.length); off += p.length; }
        return r;
    }

    private static byte[] ints(int... v) {
        byte[] r = new byte[4 + 4 * v.length];
        ByteBuffer b = ByteBuffer.wrap(r).order(ByteOrder.LITTLE_ENDIAN);
        b.putInt(v.length);
        for (int x : v) b.putInt(x);
        return r;
    }

    private static byte[] str(String s) {
        if (s == null) return le(-1);
        int chars = (s.length() + 1) * 2;
        int padded = (chars + 3) / 4 * 4;
        ByteBuffer b = ByteBuffer.allocate(4 + padded).order(ByteOrder.LITTLE_ENDIAN);
        b.putInt(s.length());
        for (int i = 0; i < s.length(); i++) b.putChar(s.charAt(i));
        return b.array();
    }

    private static byte[] strs(String... v) {
        byte[][] parts = new byte[v.length + 1][];
        parts[0] = le(v.length);
        for (int i = 0; i < v.length; i++) parts[i + 1] = str(v[i]);
        return cat(parts);
    }

    private static void frame(OutputStream out, byte[] payload) throws Exception {
        synchronized (out) {
            out.write(ByteBuffer.allocate(4).order(ByteOrder.BIG_ENDIAN).putInt(payload.length).array());
            out.write(payload);
            out.flush();
        }
    }

    private static void unsol(OutputStream out, int code, byte[] data) {
        try { frame(out, cat(le(1), le(code), data)); } catch (Exception ignored) { }
    }

    private String iccid() {
        String digits = ("89" + operator[0] + imei.replaceAll("[^0-9]", "") + "0000000000");
        if (digits.length() > 20) digits = digits.substring(0, 20);
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i + 1 < digits.length(); i += 2) sb.append(digits.charAt(i + 1)).append(digits.charAt(i));
        return sb.toString();
    }

    private byte[] simStatus() {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        try {
            b.write(le(1)); b.write(le(0));              // card present, PIN unknown
            b.write(le(0)); b.write(le(-1));             // GSM/UMTS app 0, no CDMA
            b.write(le(-1));                            // no IMS app (4.1+)
            b.write(le(1));                             // one application
            b.write(le(2));                             // USIM (API >= 14)
            b.write(le(5));                             // APPSTATE_READY
            b.write(le(0));                             // perso substate
            b.write(str(null)); b.write(str(null));      // aid, label
            b.write(le(0)); b.write(le(0)); b.write(le(0)); // pin1 replaced, pin1, pin2
        } catch (Exception ignored) { }
        return b.toByteArray();
    }

    private byte[] dataCall(boolean single) {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        try {
            b.write(le(RIL_VERSION)); b.write(le(1));
            b.write(le(0)); b.write(le(-1));             // status OK, no retry
            b.write(le(1)); b.write(le(2));              // cid, active + link up
            b.write(str("IP")); b.write(str(IFACE)); b.write(str("10.0.2.15/24"));
            b.write(str("8.8.8.8 1.1.1.1")); b.write(str("10.0.2.2"));
        } catch (Exception ignored) { }
        return b.toByteArray();
    }

    private byte[] callList() {
        if (callState < 0) return le(0);
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        try {
            b.write(le(1));
            b.write(le(callState)); b.write(le(1)); b.write(le(129));
            b.write(le(0)); b.write(le(1)); b.write(le(0));
            b.write(le(1));
            b.write(le(0));
            if (samsung && API >= 18) b.write(le(0));
            b.write(str(callNumber)); b.write(le(0));
            b.write(str(null)); b.write(le(2));
            b.write(le(0));
        } catch (Exception ignored) { }
        return b.toByteArray();
    }

    private byte[] simIo(ByteBuffer b) {
        byte[] notFound = cat(le(0x6A), le(0x82), str(null));
        int command = 0, file = 0;
        try { command = b.getInt(); file = b.getInt(); } catch (Exception e) { return notFound; }
        if (file != EF_ICCID) return notFound;
        if (command == SIM_GET_RESPONSE)
            return cat(le(0x90), le(0), str("0000000a2fe204000fa0aa01020000"));
        if (command == SIM_READ_BINARY)
            return cat(le(0x90), le(0), str(iccid()));
        return notFound;
    }

    private static boolean isQcomHook(byte[] body) {
        byte[] tag = "QOEMHOOK".getBytes();
        if (body.length < 12 + tag.length) return false;
        for (int i = 0; i < tag.length; i++) if (body[12 + i] != tag[i]) return false;
        return true;
    }

    private byte[] handle(int req) {
        String mcc = operator[0], mnc = operator[1];
        boolean smsLike = req == RIL_REQUEST_SEND_SMS || req == RIL_REQUEST_SEND_SMS_EXPECT_MORE;
        boolean hangup = req == 12 || req == 13 || req == 14 || req == 17;
        if (req == RIL_REQUEST_GET_SIM_STATUS) return simStatus();
        if (req == RIL_REQUEST_GET_CURRENT_CALLS) return callList();
        if (req == RIL_REQUEST_ANSWER) { if (callState >= 0) callState = CALL_ACTIVE; return new byte[0]; }
        if (hangup) { callState = -1; callNumber = null; return new byte[0]; }
        if (req == RIL_REQUEST_LAST_CALL_FAIL_CAUSE) return ints(16);
        if (req == RIL_REQUEST_GET_IMSI) {
            String imsi = mcc + mnc + "0123456789";
            if (imsi.length() > 15) imsi = imsi.substring(0, 15);
            return str(imsi);
        }
        if (req == RIL_REQUEST_SIGNAL_STRENGTH) return ints(20, 99, -1, -1, -1, -1, -1, 99, -1, -1, -1, -1, -1);
        if (req == RIL_REQUEST_VOICE_REGISTRATION_STATE) return strs("1", "0001", "00000001", "3");
        if (req == RIL_REQUEST_DATA_REGISTRATION_STATE) return strs("1", "0001", "00000001", "3", "0", "1");
        if (req == RIL_REQUEST_OPERATOR) return strs(operatorName, operatorName, mcc + mnc);
        if (req == RIL_REQUEST_SETUP_DATA_CALL) return dataCall(true);
        if (req == RIL_REQUEST_DATA_CALL_LIST) return dataCall(false);
        if (req == RIL_REQUEST_GET_IMEI) return str(imei);
        if (req == RIL_REQUEST_GET_IMEISV) return str(IMEISV);
        if (req == RIL_REQUEST_BASEBAND_VERSION) return str(BASEBAND);
        if (req == RIL_REQUEST_DEVICE_IDENTITY) return strs(imei, IMEISV, "", "");
        if (req == RIL_REQUEST_QUERY_NETWORK_SELECTION_MODE) return ints(0);
        if (req == RIL_REQUEST_GET_PREFERRED_NETWORK_TYPE) return ints(0);
        if (req == RIL_REQUEST_GET_NEIGHBORING_CELL_IDS) return le(0);
        if (req == RIL_REQUEST_VOICE_RADIO_TECH) return ints(3);
        if (req == RIL_REQUEST_GET_SMSC_ADDRESS) return str("+10000000000");
        if (req == RIL_REQUEST_QUERY_FACILITY_LOCK) return ints(0);
        if (smsLike) return cat(le(1), str(null), le(-1));
        if (req == RIL_REQUEST_DIAL) return new byte[0];
        if (req >= 114 && req <= 117) return new byte[0];
        return cat(le(4), new byte[32]);
    }

    private void afterPower(OutputStream o, ByteBuffer b) {
        boolean on = true;
        try { b.position(12); on = b.getInt() != 0; } catch (Exception ignored) { }
        unsol(o, UNSOL_RADIO_STATE_CHANGED, le(on ? 10 : 0));
        if (on) {
            unsol(o, UNSOL_RESPONSE_SIM_STATUS_CHANGED, new byte[0]);
            unsol(o, UNSOL_RESPONSE_NETWORK_STATE_CHANGED, new byte[0]);
        }
    }

    private void serveUnavailable(LocalSocket c, OutputStream o) {
        unsol(o, UNSOL_RADIO_STATE_CHANGED, le(0));
        try {
            DataInputStream din = new DataInputStream(c.getInputStream());
            while (true) {
                int len;
                try { len = din.readInt(); } catch (Exception e) { break; }
                if (len <= 0 || len > (1 << 20)) break;
                byte[] body = new byte[len];
                din.readFully(body);
                if (len < 8) continue;
                ByteBuffer b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN);
                int req = b.getInt(), serial = b.getInt();
                byte[] data = null;
                if (req == RIL_REQUEST_GET_IMEI) data = str(imei);
                else if (req == RIL_REQUEST_GET_IMEISV) data = str(IMEISV);
                else if (req == RIL_REQUEST_BASEBAND_VERSION) data = str(BASEBAND);
                else if (req == RIL_REQUEST_DEVICE_IDENTITY) data = strs(imei, IMEISV, "", "");
                int err = (req == RIL_REQUEST_RADIO_POWER || data != null) ? 0 : E_RADIO_NOT_AVAILABLE;
                frame(o, cat(le(0), le(serial), le(err), data == null ? new byte[0] : data));
            }
        } catch (Exception ignored) { }
    }

    private void serveOne(LocalSocket c) {
        try {
            OutputStream o = c.getOutputStream();
            long now = System.currentTimeMillis();
            synchronized (connects) {
                connects.addLast(now);
                while (!connects.isEmpty() && now - connects.peekFirst() > 60000) connects.removeFirst();
                if (!safeMode && connects.size() > 5) {
                    safeMode = true;
                    System.out.println("aemu-ril: telephony keeps reconnecting, switching to radio unavailable");
                }
            }
            if (safeMode) { serveUnavailable(c, o); return; }
            out = o;
            unsol(o, UNSOL_RIL_CONNECTED, ints(RIL_VERSION));
            unsol(o, UNSOL_RADIO_STATE_CHANGED, le(0));
            System.out.println("aemu-ril: telephony connected, operator " + operator[0] + operator[1]);
            System.out.flush();
            DataInputStream din = new DataInputStream(c.getInputStream());
            while (true) {
                int len;
                try { len = din.readInt(); } catch (Exception e) { break; }
                if (len <= 0 || len > (1 << 20)) break;
                byte[] body = new byte[len];
                din.readFully(body);
                if (len < 8) continue;
                ByteBuffer b = ByteBuffer.wrap(body).order(ByteOrder.LITTLE_ENDIAN);
                int req = b.getInt(), serial = b.getInt();
                int err = 0;
                byte[] payload;
                if (req == RIL_REQUEST_SIM_IO) {
                    payload = simIo(b);
                } else if (req == RIL_REQUEST_OEM_HOOK_RAW && isQcomHook(body)) {
                    err = E_GENERIC_FAILURE; payload = new byte[0];
                } else if (req == RIL_REQUEST_DIAL || (req >= 114 && req <= 117)) {
                    err = E_GENERIC_FAILURE; payload = new byte[0];
                } else {
                    payload = handle(req);
                }
                frame(o, cat(le(0), le(serial), le(err), payload));
                if (req == RIL_REQUEST_RADIO_POWER) afterPower(o, b);
                if (req == RIL_REQUEST_ANSWER || req == 12 || req == 13 || req == 14 || req == 17)
                    unsol(o, UNSOL_RESPONSE_CALL_STATE_CHANGED, new byte[0]);
            }
        } catch (Exception e) {
            System.out.println("aemu-ril: connection ended: " + e);
        } finally {
            try { c.close(); } catch (Exception ignored) { }
        }
    }

    public static void main(String[] args) throws Exception {
        String imei = args.length > 0 ? args[0] : "356000000000000";
        final RilStub stub = new RilStub(imei);
        LocalSocket ls = new LocalSocket(LocalSocket.SOCKET_STREAM);
        ls.bind(new LocalSocketAddress("/dev/socket/rild", LocalSocketAddress.Namespace.FILESYSTEM));
        final LocalServerSocket server = new LocalServerSocket(ls.getFileDescriptor());
        System.out.println("aemu-ril: listening on /dev/socket/rild");
        System.out.flush();
        while (true) {
            final LocalSocket c = server.accept();
            Thread t = new Thread(new Runnable() {
                @Override public void run() { stub.serveOne(c); }
            }, "ril-client");
            t.setDaemon(true);
            t.start();
        }
    }
}
