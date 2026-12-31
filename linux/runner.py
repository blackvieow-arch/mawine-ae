#!/usr/bin/env python3
# mawine-desktop PoC runner: boot an AEmulator image tree on Linux with our
# QEMU 8.2.4 (x86_64) and our own sb00 binder daemon.
import argparse, json, mmap, os, re, resource, shutil, signal, socket, struct, subprocess, sys, threading, time, zlib

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(ROOT_DIR, "bin")
QEMU = os.path.join(BIN, "qemu-arm")
RUNWRAP = os.path.join(BIN, "mawine-run")
BINDERD = os.environ.get("MAWINE_BINDERD", os.path.join(BIN, "mawine-binderd"))


def default_images_dir():
    """Configured images/firmware directory (settings.json, env override, or ./images)."""
    p = os.environ.get("MAWINE_IMAGES_DIR")
    if not p:
        try:
            with open(os.path.join(ROOT_DIR, "settings.json"), encoding="utf-8") as f:
                p = json.load(f).get("images_dir")
        except Exception:
            p = None
    p = os.path.expanduser(str(p or os.path.join(ROOT_DIR, "images")))
    if not os.path.isabs(p):
        p = os.path.join(ROOT_DIR, p)
    return os.path.abspath(p)

# ------------------------------------------------------------------ props (v1)
class PropAreaV1:
    SIZE = 131072
    TOC = 32
    INFO = 128
    NAME_MAX = 32
    VALUE_MAX = 92
    INFO_START = 4096
    def __init__(self, path):
        self.path = path
        self.f = open(path, "r+b")
        self.m = mmap.mmap(self.f.fileno(), 0)
        self.lock = threading.RLock()
    def close(self):
        try: self.m.flush()
        except Exception: pass
        self.m.close(); self.f.close()
    def _u32(self, off): return struct.unpack_from("<I", self.m, off)[0]
    def _w32(self, off, v): struct.pack_into("<I", self.m, off, v & 0xffffffff)
    def count(self): return self._u32(0)
    def get(self, name):
        with self.lock:
            off = self._find(name.encode())
            if off is None: return None
            serial = self._u32(off + self.NAME_MAX)
            ln = min((serial >> 24) & 0xff, self.VALUE_MAX - 1)
            return bytes(self.m[off + self.NAME_MAX + 4: off + self.NAME_MAX + 4 + ln]).decode("utf-8", "replace")
    def _find(self, nb):
        n = self.count()
        for i in range(n):
            e = self._u32(self.TOC + i * 4)
            if (e >> 24) != len(nb): continue
            off = e & 0xffffff
            if off + len(nb) + 1 > len(self.m): continue
            if self.m[off:off + len(nb)] == nb and self.m[off + len(nb)] == 0:
                return off
        return None
    def _first_info(self, n):
        if n == 0: return self.INFO_START
        return min((self._u32(self.TOC + i * 4) & 0xffffff) for i in range(n))
    def _next_info(self, n):
        if n == 0: return self._first_info(0)
        return max((self._u32(self.TOC + i * 4) & 0xffffff) for i in range(n)) + self.INFO
    def put(self, name, value):
        nb = name.encode(); vb = value.encode()
        if not nb or len(nb) >= self.NAME_MAX: return False
        if len(vb) >= self.VALUE_MAX: vb = vb[:self.VALUE_MAX - 1]
        with self.lock:
            off = self._find(nb)
            if off is not None:
                s0 = self._u32(off + self.NAME_MAX)
                self._w32(off + self.NAME_MAX, s0 | 1)
                self.m[off + self.NAME_MAX + 4: off + self.NAME_MAX + 4 + len(vb)] = vb
                self.m[off + self.NAME_MAX + 4 + len(vb)] = 0
                self._w32(off + self.NAME_MAX, ((len(vb) << 24) | (((s0 | 1) + 1) & 0xffffff)))
                self._w32(4, self._u32(4) + 1)
                return True
            n = self.count()
            at = self._next_info(n)
            if (n + 1) * 4 + self.TOC > self._first_info(n): return False
            if at + self.INFO > len(self.m): return False
            self.m[at:at + self.INFO] = b"\0" * self.INFO
            self.m[at:at + len(nb)] = nb
            self.m[at + self.NAME_MAX + 4: at + self.NAME_MAX + 4 + len(vb)] = vb
            self._w32(at + self.NAME_MAX, len(vb) << 24)
            self._w32(self.TOC + n * 4, (len(nb) << 24) | at)
            self._w32(0, n + 1)
            self._w32(4, self._u32(4) + 1)
            return True

class PropAreaV2:
    """Bionic property area v2 (Trie/Binary-Tree, Android 8.0+)."""
    DATA = 128
    VALUE_MAX = 92
    def __init__(self, path):
        self.path = path
        self.f = open(path, "r+b")
        self.m = mmap.mmap(self.f.fileno(), 0)
        self.lock = threading.RLock()
        self.cap = len(self.m)
        self.data_size = self.cap - self.DATA
    def close(self):
        try: self.m.flush()
        except Exception: pass
        try: self.m.close(); self.f.close()
        except Exception: pass
    def _u32(self, off):
        return struct.unpack_from("<I", self.m, off)[0]
    def _w32(self, off, v):
        struct.pack_into("<I", self.m, off, v & 0xffffffff)
    def count(self):
        return len(self.all())
    def all(self):
        out = []
        root_children = self._u32(self.DATA + 16)
        if root_children > 0:
            self._collect(root_children, out)
        return out
    def _collect(self, bt, out):
        if bt <= 0 or bt + 20 > self.data_size: return
        pos = self.DATA + bt
        prop = self._u32(pos + 4)
        if prop > 0 and prop + 96 <= self.data_size:
            ppos = self.DATA + prop
            serial = self._u32(ppos)
            vlen = min((serial >> 24) & 0xff, self.VALUE_MAX - 1)
            vb = bytes(self.m[ppos + 4: ppos + 4 + vlen])
            nlen = 0
            while ppos + 96 + nlen < self.cap and self.m[ppos + 96 + nlen] != 0: nlen += 1
            nb = bytes(self.m[ppos + 96: ppos + 96 + nlen])
            out.append((nb.decode("utf-8", "replace"), vb.decode("utf-8", "replace")))
        for off in (8, 12, 16):
            c = self._u32(pos + off)
            if c > 0: self._collect(c, out)
    def get(self, name):
        with self.lock:
            p = self._find_property(name, False)
            if p <= 0: return None
            pos = self.DATA + p
            serial = self._u32(pos)
            ln = min((serial >> 24) & 0xff, self.VALUE_MAX - 1)
            return bytes(self.m[pos + 4: pos + 4 + ln]).decode("utf-8", "replace")
    def put(self, name, value):
        with self.lock:
            nb = name.encode("utf-8"); vb = value.encode("utf-8")
            if not nb or len(nb) >= 512: return False
            vb = vb[:self.VALUE_MAX - 1]
            p = self._find_property(name, True)
            if p <= 0: return False
            pos = self.DATA + p
            s0 = self._u32(pos)
            self.m[pos:pos + 4] = struct.pack("<I", (s0 | 1) & 0xffffffff)
            self.m[pos + 4: pos + 4 + len(vb)] = vb
            self.m[pos + 4 + len(vb)] = 0
            self._w32(pos, (len(vb) << 24) | (((s0 | 1) + 1) & 0xffffff))
            self._w32(4, (self._u32(4) + 1) & 0xffffffff)
            return True
    def _alloc(self, size):
        aligned = (size + 3) & ~3
        used = self._u32(0)
        if used + aligned > self.data_size: return -1
        self._w32(0, used + aligned)
        start = self.DATA + used
        self.m[start:start + aligned] = b"\0" * aligned
        return used
    def _new_bt(self, seg):
        off = self._alloc(20 + len(seg) + 1)
        if off < 0: return -1
        pos = self.DATA + off
        self._w32(pos, len(seg))
        self.m[pos + 20: pos + 20 + len(seg)] = seg
        self.m[pos + 20 + len(seg)] = 0
        return off
    def _new_info(self, name, value):
        off = self._alloc(96 + len(name) + 1)
        if off < 0: return -1
        pos = self.DATA + off
        self._w32(pos, len(value) << 24)
        self.m[pos + 4: pos + 4 + len(value)] = value
        self.m[pos + 4 + len(value)] = 0
        self.m[pos + 96: pos + 96 + len(name)] = name
        self.m[pos + 96 + len(name)] = 0
        return off
    @staticmethod
    def _cmp(a, b):
        if len(a) != len(b): return -1 if len(a) < len(b) else 1
        return (a > b) - (a < b)
    def _find_bt(self, root, seg, alloc):
        cur = root
        while cur > 0 and cur + 20 <= self.data_size:
            pos = self.DATA + cur
            namelen = self._u32(pos)
            cur_name = bytes(self.m[pos + 20: pos + 20 + namelen])
            c = self._cmp(seg, cur_name)
            if c == 0: return cur
            if c < 0:
                left = self._u32(pos + 8)
                if left != 0: cur = left
                elif alloc:
                    nb = self._new_bt(seg)
                    if nb < 0: return -1
                    self._w32(pos + 8, nb); return nb
                else: return -1
            else:
                right = self._u32(pos + 12)
                if right != 0: cur = right
                elif alloc:
                    nb = self._new_bt(seg)
                    if nb < 0: return -1
                    self._w32(pos + 12, nb); return nb
                else: return -1
        return -1
    def _find_property(self, name, alloc):
        parts = name.split(".")
        cur = 0
        for seg_s in parts:
            seg = seg_s.encode("utf-8")
            if not seg: return -1
            pos = self.DATA + cur
            children = self._u32(pos + 16)
            if children == 0:
                if not alloc: return -1
                nb = self._new_bt(seg)
                if nb < 0: return -1
                self._w32(pos + 16, nb); children = nb
            nxt = self._find_bt(children, seg, alloc)
            if nxt < 0: return -1
            cur = nxt
        pos = self.DATA + cur
        prop = self._u32(pos + 4)
        if prop != 0: return prop
        if not alloc: return -1
        ni = self._new_info(name.encode("utf-8"), b"")
        if ni < 0: return -1
        self._w32(pos + 4, ni)
        return ni


def open_prop_area(path):
    try:
        with open(path, "rb") as f:
            hdr = f.read(16)
        if len(hdr) >= 16:
            magic, ver = struct.unpack_from("<II", hdr, 8)
            if magic == 0x504f5250 and (ver & 0xffffffff) == 0xfc6ed0ab:
                return PropAreaV2(path)
    except Exception:
        pass
    return PropAreaV1(path)

# ------------------------------------------------------------- property service
class PropServer(threading.Thread):
    def __init__(self, path, area, on_set=None):
        super().__init__(daemon=True)
        self.path = path; self.area = area; self.on_set = on_set; self.stop_evt = threading.Event()
    def run(self):
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path); os.chmod(self.path, 0o666); s.listen(16); s.settimeout(0.5)
        self.sock = s
        while not self.stop_evt.is_set():
            try: c, _ = s.accept()
            except socket.timeout: continue
            except OSError: break
            threading.Thread(target=self.client, args=(c,), daemon=True).start()
        try: s.close()
        except Exception: pass
    def client(self, c):
        def rx(n):
            b = b""
            while len(b) < n:
                x = c.recv(n - len(b))
                if not x: return None
                b += x
            return b
        try:
            c.settimeout(3)
            hdr = rx(4)
            if hdr is None: return
            cmd = struct.unpack("<I", hdr)[0]
            if cmd == 0x00020001:
                # protocol 2: uint32 length + bytes for name, then value; client waits for status
                def rstr():
                    lb = rx(4)
                    if lb is None: return None
                    n = struct.unpack("<I", lb)[0]
                    if n < 0 or n > 0xffff: return None
                    b = rx(n)
                    if b is None: return None
                    return b.split(b"\0", 1)[0].decode("utf-8", "replace")
                name = rstr(); val = rstr()
                if name is not None and val is not None:
                    self.apply(name, val)
                try: c.sendall(struct.pack("<I", 0))
                except Exception: pass
                return
            # classic prop_msg: after the 4-byte cmd there are 124 bytes
            #   char name[32]; char value[92];
            body = rx(124)
            if body is None: return
            name = body[0:32].split(b"\0", 1)[0].decode("utf-8", "replace")
            val = body[32:124].split(b"\0", 1)[0].decode("utf-8", "replace")
            if cmd == 1:
                self.apply(name, val)
        except Exception:
            pass
        finally:
            try: c.close()
            except Exception: pass
    def apply(self, name, val):
        if not name: return
        if name.startswith("ro.") and self.area.get(name) is not None:
            return
        ok = self.area.put(name, val)
        if name.startswith("persist."):
            try:
                p = os.path.join(ROOT_DIR, "persistdata")
            except Exception: pass
        if self.on_set: self.on_set(name, val)
    def stop(self):
        self.stop_evt.set()
        try: self.sock.close()
        except Exception: pass

# ------------------------------------------------------------------- logd sink
class LogdSink(threading.Thread):
    def __init__(self, root, logdir):
        super().__init__(daemon=True)
        self.path = os.path.join(root, "dev/socket/logdw")
        self.logdir = logdir
        self.stop_evt = threading.Event()
        self.out = None
    def dbg(self, msg):
        try:
            with open(os.path.join(self.logdir, "logd-debug.txt"), "a") as f:
                f.write(str(msg) + "\n")
        except Exception: pass
    def run(self):
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        os.makedirs(self.logdir, exist_ok=True)
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            s.bind(self.path); os.chmod(self.path, 0o666); s.settimeout(0.5)
            self.sock = s
            self.dbg("bound " + self.path)
        except Exception as e:
            self.dbg("bind failed: " + repr(e)); return
        names = {0: "main", 1: "radio", 3: "system", 4: "main"}
        while not self.stop_evt.is_set():
            try: buf = s.recv(8192)
            except socket.timeout: continue
            except OSError: break
            self.dbg("recv %d %r" % (len(buf), buf[:24]))
            if len(buf) <= 12: continue
            bid = buf[0]
            name = names.get(bid)
            if not name: continue
            data = buf[11:]
            try:
                with open(os.path.join(self.logdir, name), "ab") as f: f.write(data)
            except Exception: pass
            try:
                with open(os.path.join(self.logdir, "logd.txt"), "ab") as f:
                    f.write(name.encode() + b": " + data.replace(b"\0", b" ") + b"\n")
            except Exception: pass
        try: s.close()
        except Exception: pass
    def stop(self):
        self.stop_evt.set()
        try: self.sock.close()
        except Exception: pass

# ------------------------------------------------------------------- lmkd stub
class LmkdServer:
    """Serves /dev/socket/lmkd (SOCK_SEQPACKET): drains OOM-adj packets so
    ProcessList.writeLmkd never blocks while holding the AMS lock."""
    def __init__(self, path, logdir):
        self.path = path; self.logdir = logdir; self.stop_evt = threading.Event()
        self.sock = None; self.lock = threading.Lock(); self.clients = []
    def start(self):
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        s.bind(self.path); os.chmod(self.path, 0o660); s.listen(16); s.settimeout(0.5)
        self.sock = s
        threading.Thread(target=self._accept, daemon=True).start()
    def _accept(self):
        while not self.stop_evt.is_set():
            try: c, _ = self.sock.accept()
            except socket.timeout: continue
            except OSError: break
            c.settimeout(0.5)
            with self.lock: self.clients.append(c)
            threading.Thread(target=self._client, args=(c,), daemon=True).start()
    def _client(self, c):
        try:
            while not self.stop_evt.is_set():
                try: d = c.recv(4096)
                except socket.timeout: continue
                except OSError: break
                if not d: break
        finally:
            with self.lock:
                if c in self.clients: self.clients.remove(c)
            try: c.close()
            except Exception: pass
    def stop(self):
        self.stop_evt.set()
        try: self.sock.close()
        except Exception: pass
        with self.lock:
            for c in list(self.clients):
                try: c.close()
                except Exception: pass

# ------------------------------------------------------------------- vold stub
class VoldServer:
    def __init__(self, path, mount_point, others, api, logdir):
        self.path = path; self.mount_point = mount_point; self.others = others; self.api = api
        self.logdir = logdir; self.clients = []; self.lock = threading.Lock(); self.stop_evt = threading.Event()
        self.label = mount_point.rstrip("/").split("/")[-1] or "sdcard"
        self.state = 4
        self.sock = None
    def start(self):
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path); os.chmod(self.path, 0o660); s.listen(16); s.settimeout(0.5)
        self.sock = s
        threading.Thread(target=self._accept, daemon=True).start()
    def _accept(self):
        while not self.stop_evt.is_set():
            try: c, _ = self.sock.accept()
            except socket.timeout: continue
            except OSError: break
            with self.lock: self.clients.append(c)
            threading.Thread(target=self._client, args=(c,), daemon=True).start()
    def _send(self, c, lines):
        try: c.sendall(b"".join(x.encode() + b"\0" for x in lines))
        except Exception: pass
    def _event(self, *msgs):
        with self.lock: cs = list(self.clients)
        for c in cs: self._send(c, list(msgs))
    def _client(self, c):
        acc = b""
        try:
            while not self.stop_evt.is_set():
                data = c.recv(4096)
                if not data: break
                acc += data
                while b"\0" in acc:
                    raw, acc = acc.split(b"\0", 1)
                    cmd = raw.decode("utf-8", "replace").strip()
                    if cmd: self.answer(c, cmd)
        except Exception: pass
        finally:
            with self.lock:
                if c in self.clients: self.clients.remove(c)
            try: c.close()
            except Exception: pass
    @staticmethod
    def with_seq(line, seq):
        if seq is None: return line
        sp = line.find(" ")
        if sp <= 0: return line
        try: code = int(line[:sp])
        except ValueError: return line
        if 600 <= code <= 699: return line
        return f"{code} {seq}{line[sp:]}"
    def answer(self, c, cmd):
        parts = cmd.split()
        seq = None
        if parts:
            try: seq = int(parts[0]); args = parts[1:]
            except ValueError: args = parts
        else: args = []
        head = args[0] if args else ""; sub = args[1] if len(args) > 1 else ""
        after = None
        if self.api >= 23 and head == "volume" and sub == "reset":
            after = lambda: self._event("650 emulated 2 \"\" \"\"", "651 emulated 0")
            reply = ["200 Command succeeded"]
        elif self.api >= 23 and head == "volume" and sub == "mount":
            vid = args[2] if len(args) > 2 else "emulated"
            after = lambda vid=vid: self._event(f"651 {vid} 1", f"656 {vid} /data/media", f"655 {vid} /storage/emulated", f"651 {vid} 2")
            reply = ["200 Command succeeded"]
        elif self.api >= 23 and head == "volume" and sub == "unmount":
            vid = args[2] if len(args) > 2 else "emulated"
            after = lambda vid=vid: self._event(f"651 {vid} 5", f"651 {vid} 0")
            reply = ["200 Command succeeded"]
        elif head == "volume" and sub == "list":
            if not self.others:
                reply = [f"110 {self.label} {self.mount_point} {self.state}"]
            else:
                reply = [f"110 {v.rstrip('/').split('/')[-1]} {v} {self.state if i == 0 and v == self.mount_point else 0}" for i, v in enumerate(self.others)]
            reply.append("200 Volumes listed.")
        elif head == "volume" and sub == "mount":
            self.state = 4; after = lambda: self._event(f"605 Volume {self.label} {self.mount_point} state changed from 1 (Idle-Unmounted) to 4 (Mounted)")
            reply = ["200 Volume mounted."]
        elif head == "volume" and sub == "unmount":
            self.state = 1; after = lambda: self._event(f"605 Volume {self.label} {self.mount_point} state changed from 4 (Mounted) to 1 (Idle-Unmounted)")
            reply = ["200 Volume unmounted."]
        elif head == "volume" and sub == "format":
            reply = ["200 Volume formatted."]
        elif head == "share" and sub == "status":
            reply = [f"210 {args[2] if len(args) > 2 else 'ums'} unavailable"]
        elif head in ("share", "unshare"):
            reply = ["200 Share operation succeeded."]
        elif head == "storage" and sub == "users":
            reply = ["200 Storage user list."]
        elif head == "asec" and sub == "list":
            reply = ["200 Asec listed."]
        elif head == "asec" and sub == "path":
            reply = [f"211 /mnt/asec/{args[2] if len(args) > 2 else ''}"]
        elif head == "obb" and sub == "list":
            reply = ["200 Obb listed."]
        elif head == "cryptfs":
            reply = ["200 1" if sub == "cryptocomplete" else "200 0"]
        else:
            reply = ["200 ok"]
        self._send(c, [self.with_seq(x, seq) for x in reply])
        if after: after()
    def stop(self):
        self.stop_evt.set()
        try: self.sock.close()
        except Exception: pass

# ------------------------------------------------------------------- input
class InputServer(threading.Thread):
    """Serves GUEST_INPUT/DHD_INPUT socket: raw 16-byte guest input_event stream."""
    EV_SYN=0; EV_KEY=1; EV_ABS=3
    SYN_REPORT=0; SYN_MT_REPORT=2
    ABS_MT_TOUCH_MAJOR=48; ABS_MT_POSITION_X=53; ABS_MT_POSITION_Y=54
    ABS_MT_TRACKING_ID=57; ABS_MT_PRESSURE=58; BTN_TOUCH=330
    def __init__(self, path):
        super().__init__(daemon=True)
        self.path=path; self.stop_evt=threading.Event(); self.clients=[]; self.lock=threading.Lock(); self.sock=None
    def run(self):
        try: os.unlink(self.path)
        except FileNotFoundError: pass
        try:
            s=socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.bind(self.path); os.chmod(self.path, 0o666); s.listen(16); s.settimeout(0.5)
            self.sock=s
        except Exception:
            return
        while not self.stop_evt.is_set():
            try: c,_=s.accept()
            except socket.timeout: continue
            except OSError: break
            try: c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            except Exception: pass
            with self.lock: self.clients.append(c)
            threading.Thread(target=self._reader, args=(c,), daemon=True).start()
    def _reader(self,c):
        try:
            while not self.stop_evt.is_set():
                d=c.recv(256)
                if not d: break
        except Exception: pass
        finally:
            with self.lock:
                if c in self.clients: self.clients.remove(c)
            try: c.close()
            except Exception: pass
    def _ev(self, typ, code, value):
        # guest InputReader compares event times with its own uptime -> monotonic, not epoch
        t=time.monotonic(); sec=int(t); usec=int((t-sec)*1000000)
        return struct.pack('<iiHHi', sec, usec, typ, code, value)
    def _send(self, data):
        if not data: return
        with self.lock: cs=list(self.clients)
        dead=[]
        for c in cs:
            try: c.sendall(data)
            except Exception: dead.append(c)
        if dead:
            with self.lock:
                for c in dead:
                    if c in self.clients: self.clients.remove(c)
            for c in dead:
                try: c.close()
                except Exception: pass
    def touch(self, points, was_down=[False]):
        b=bytearray()
        for pid,x,y in points:
            b+=self._ev(self.EV_ABS,self.ABS_MT_TRACKING_ID,pid)
            b+=self._ev(self.EV_ABS,self.ABS_MT_POSITION_X,int(x))
            b+=self._ev(self.EV_ABS,self.ABS_MT_POSITION_Y,int(y))
            b+=self._ev(self.EV_ABS,self.ABS_MT_TOUCH_MAJOR,40)
            b+=self._ev(self.EV_ABS,self.ABS_MT_PRESSURE,64)
            b+=self._ev(self.EV_SYN,self.SYN_MT_REPORT,0)
        down=bool(points)
        if down!=was_down[0]:
            b+=self._ev(self.EV_KEY,self.BTN_TOUCH,1 if down else 0); was_down[0]=down
        if not down: b+=self._ev(self.EV_SYN,self.SYN_MT_REPORT,0)
        b+=self._ev(self.EV_SYN,self.SYN_REPORT,0)
        self._send(bytes(b))
    def tap(self,x,y):
        self.touch([(1,int(x),int(y))]); time.sleep(0.06); self.touch([])
    def swipe(self,x0,y0,x1,y1,ms=300):
        steps=max(2,int(ms/16))
        for i in range(steps+1):
            x=x0+(x1-x0)*i//steps; y=y0+(y1-y0)*i//steps
            self.touch([(1,x,y)]); time.sleep(0.016)
        self.touch([])
    def key(self,code,down=True):
        self._send(self._ev(self.EV_KEY,code,1 if down else 0)+self._ev(self.EV_SYN,self.SYN_REPORT,0))
    def press(self,code,hold=0.08):
        self.key(code,True); time.sleep(hold); self.key(code,False)
    def stop(self):
        self.stop_evt.set()
        try:
            if self.sock: self.sock.close()
        except Exception: pass
        with self.lock:
            for c in list(self.clients):
                try: c.close()
                except Exception: pass
            self.clients.clear()

# ------------------------------------------------------------------- runner
class Runner:
    def __init__(self, img_dir, opts):
        self.dir = img_dir
        self.opts = opts
        self.meta = json.load(open(os.path.join(self.dir, "image.json")))
        self.root = os.path.join(self.dir, "root")
        self.run = os.path.join(self.dir, "run-linux")
        self.props_file = os.path.join(self.root, "dev/__properties__")
        self.binder_sock = os.path.join(self.run, "binder.sock")
        self.procs = {}
        self.area = None
        self.prop_server = None
        self.volds = []
        self.lmkd = None
        self.input = None
        self.stopping = False
        self.stop_evt = threading.Event()
        self.booted_evt = threading.Event()
        self.log_cb = None
        self.prop_cb = None

    def log(self, msg):
        print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)
        if self.log_cb:
            try: self.log_cb(f"[{time.strftime('%H:%M:%S')}] {msg}")
            except Exception: pass

    def seed_owners(self):
        pkgxml = os.path.join(self.root, "data/system/packages.xml")
        datadir = os.path.join(self.root, "data/data")
        owners = os.path.join(self.root, "dhd.owners")
        try:
            text = open(pkgxml, encoding="utf-8", errors="replace").read()
        except Exception:
            return
        shared = {m.group(1): int(m.group(2)) for m in re.finditer(r'<shared-user name="([^"]+)"[^>]*?\suserId="(\d+)"', text)}
        rows = []
        pkgs = 0
        for m in re.finditer(r'<package name="([^"]+)"[^>]*?>', text):
            tag = m.group(0); name = m.group(1)
            um = re.search(r'\suserId="(\d+)"', tag)
            uid = int(um.group(1)) if um else None
            if uid is None:
                sm = re.search(r'\ssharedUserId="([^"]+)"', tag)
                if sm: uid = shared.get(sm.group(1))
            if uid is None: continue
            d = os.path.join(datadir, name)
            if not os.path.isdir(d): continue
            pkgs += 1
            stack = [d]
            while stack:
                f = stack.pop()
                try:
                    st = os.lstat(f)
                    os.chmod(f, (st.st_mode & 0o7777) | (0o444 if not os.path.islink(f) else 0))
                    if os.path.isdir(f) and not os.path.islink(f):
                        os.chmod(f, (os.stat(f).st_mode & 0o7777) | 0o555)
                    rows.append(f"{st.st_dev:016x} {st.st_ino:016x} {uid:08x} {uid:08x}\n")
                    if os.path.isdir(f) and not os.path.islink(f):
                        for n in os.listdir(f): stack.append(os.path.join(f, n))
                except Exception: pass
        try:
            with open(owners, "w") as f: f.writelines(rows)
            print(f"[{time.strftime('%H:%M:%S')}] owners: {pkgs} packages, {len(rows)} rows", flush=True)
        except Exception as e:
            print("owners error", e)
        for n in ["dhd.owners.seeded"]:
            try: os.unlink(os.path.join(self.root, n))
            except Exception: pass

    def setup(self):
        os.makedirs(self.run, exist_ok=True)
        os.makedirs(os.path.join(self.run, "creds"), exist_ok=True)
        os.makedirs(os.path.join(self.run, "sdcard"), exist_ok=True)
        for d in ["dev/socket", "dev/graphics", "dev/input", "dev/log"]:
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        # guest dirs from image.json
        for d in self.meta.get("dirs", []):
            p = os.path.join(self.root, d.lstrip("/"))
            os.makedirs(p, exist_ok=True)
        # clean sockets / logs from any earlier run
        sockdir = os.path.join(self.root, "dev/socket")
        for n in os.listdir(sockdir):
            p = os.path.join(sockdir, n)
            try:
                if os.path.isfile(p) or os.path.islink(p): os.unlink(p)
            except Exception: pass
        for n in ["__properties__"]:
            p = os.path.join(self.root, "dev", n)
            if os.path.isfile(p): os.unlink(p)
        logdir = os.path.join(self.root, "dev/log")
        os.makedirs(logdir, exist_ok=True)
        for n in ["main", "system", "radio", "events", "kernel"]:
            p = os.path.join(logdir, n)
            try:
                open(p, "wb").close(); os.chmod(p, 0o600)
            except Exception: pass
        self.input = InputServer(os.path.join(self.run, "input.sock"))
        self.input.start()
        self.logd = LogdSink(self.root, logdir)
        self.logd.start()
        self.lmkd = LmkdServer(os.path.join(self.root, "dev/socket/lmkd"), logdir)
        self.lmkd.start()
        mount = self.meta.get("sdcardPath", "/sdcard")
        for vn in ["vold", "cryptd", "frigate", "epm", "ppm", "dir_enc_report"]:
            vs = VoldServer(os.path.join(self.root, "dev/socket", vn), mount, self.meta.get("volumes", []), self.meta.get("api", 23), logdir)
            vs.start(); self.volds.append(vs)
        # framebuffer and device helper files
        w = self.meta["settings"].get("width", 540); h = self.meta["settings"].get("height", 960)
        fb = os.path.join(self.root, "dev/graphics/fb0")
        os.makedirs(os.path.dirname(fb), exist_ok=True)
        with open(fb, "wb") as f: f.truncate(w * h * 8)
        try: os.unlink(os.path.join(self.root, "dev/graphics/fb.info"))
        except Exception: pass
        for n in ["ashmem", "binder", "hwbinder", "vndbinder", "aemu_power", "aemu_lights",
                  "aemu_mic", "aemu_mic_ctl", "aemu_oom", "aemu_sensors", "eac"]:
            p = os.path.join(self.root, "dev", n)
            if not os.path.exists(p):
                open(p, "wb").close()
            try: os.chmod(p, 0o666)
            except Exception: pass
        p = os.path.join(self.root, "dev/input/event0")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if not os.path.exists(p): open(p, "wb").close()
        try: os.chmod(p, 0o666)
        except Exception: pass

        self.seed_owners()
        # properties: copy template and apply overrides
        tpl = os.path.join(self.dir, "props.base")
        shutil.copyfile(tpl, self.props_file)
        os.chmod(self.props_file, 0o600)
        self.area = open_prop_area(self.props_file)
        # persist.* saved by guest
        pdir = os.path.join(self.root, "data/property")
        if os.path.isdir(pdir):
            for n in os.listdir(pdir):
                if n.startswith("persist."):
                    try: self.area.put(n, open(os.path.join(pdir, n)).read().strip())
                    except Exception: pass
        s = self.meta["settings"]
        overrides = {
            "ro.kernel.qemu": "1",
            "ro.kernel.qemu.gles": "0",
            "qemu.gles": "0",
            "ro.sf.lcd_density": str(s.get("density", 240)),
            "qemu.sf.lcd_density": str(s.get("density", 240)),
            "ro.aemu.host": "qemu-user",
            "debug.hwui.renderer": "skia",
            "ro.zygote.disable_gl_preload": "1",
            "dalvik.vm.execution-mode": "int:jit" if s.get("jit", True) else "int:fast",
        }
        if self.meta.get("api", 23) == 23:
            overrides["ro.vold.primary_physical"] = "0"
            overrides["log.tag.art"] = "INFO"
        extra_props = os.path.join(self.run, "props.extra")
        if os.path.isfile(extra_props):
            for l in open(extra_props):
                if "=" in l and not l.startswith("#"):
                    k, v = l.split("=", 1); overrides[k.strip()] = v.strip()
        for k, v in overrides.items(): self.area.put(k, v)
        self.log(f"props: {self.area.count()} entries")

    def base_env(self, svc=None, extra=None):
        s = self.meta["settings"]
        e = {}
        exports = self.meta.get("exports", {})
        skip = {"PATH", "LD_LIBRARY_PATH", "BOOTCLASSPATH", "LD_PRELOAD"}
        for k, v in exports.items():
            if k not in skip: e[k] = v
        e["PATH"] = exports.get("PATH", "/sbin:/vendor/bin:/system/sbin:/system/bin:/system/xbin")
        e["DHD_ENV_LD_LIBRARY_PATH"] = exports.get("LD_LIBRARY_PATH", "/vendor/lib:/system/lib")
        e["DHD_ENV_LD_PRELOAD"] = "/system/lib/libashmemshim.so:/system/lib/libaemushim.so"
        e["ANDROID_ROOT"] = exports.get("ANDROID_ROOT", "/system")
        e["ANDROID_DATA"] = exports.get("ANDROID_DATA", "/data")
        e["ANDROID_ASSETS"] = exports.get("ANDROID_ASSETS", "/system/app")
        e["EXTERNAL_STORAGE"] = exports.get("EXTERNAL_STORAGE", self.meta.get("sdcardPath", "/sdcard"))
        e["ASEC_MOUNTPOINT"] = exports.get("ASEC_MOUNTPOINT", "/mnt/asec")
        e["LOOP_MOUNTPOINT"] = exports.get("LOOP_MOUNTPOINT", "/mnt/obb")
        e["BOOTCLASSPATH"] = self.meta.get("bootclasspath", "")
        if self.meta.get("api", 23) >= 17:
            e.setdefault("EMULATED_STORAGE_SOURCE", "/mnt/shell/emulated")
            e.setdefault("EMULATED_STORAGE_TARGET", "/storage/emulated")
        e["AEMU_RO_SYSTEM"] = "1"
        ram_mb = s.get("ramMb", 0) or (3072 if self.meta.get("api", 23) <= 23 else 4096)
        e["AEMU_RAM_KB"] = str(ram_mb * 1024)
        e["HOME"] = "/data"; e["TMPDIR"] = "/data/local/tmp"; e["TZ"] = "UTC"
        e["ASHMEM_SHIM_DIR"] = "/data/local/tmp"
        e["DHD_FB_W"] = str(s.get("width", 540)); e["DHD_FB_H"] = str(s.get("height", 960))
        e["DHD_IN_W"] = str(s.get("width", 540)); e["DHD_IN_H"] = str(s.get("height", 960))
        e["DHD_FB_HZ"] = str(s.get("fbHz", 60))
        # QEMU guest_fb.c publishes the pixel format chosen by FBIOPUT_VSCREENINFO here
        e["GUEST_FB_INFO"] = os.path.join(self.root, "dev/graphics/fb.info")
        e["DHD_OWNERS"] = os.path.join(self.root, "dhd.owners")
        e["DHD_NET_LOG"] = os.path.join(self.run, "net.log")
        e["DHD_ASHMEM_LOG"] = os.path.join(self.run, "ashmem.log")
        e["DHD_BINDER"] = self.binder_sock
        e["DHD_BINDER_LOG"] = os.path.join(self.run, "binder-warn.log")
        e["DHD_CREDS"] = os.path.join(self.run, "creds")
        e["DHD_INPUT"] = os.path.join(self.run, "input.sock")
        e["DHD_SDCARD"] = os.path.join(self.run, "sdcard")
        if self.opts.binder_verbose:
            e["DHD_BINDER_VERBOSE"] = "1"
        if svc is not None:
            if svc.get("uid", 0) != 0:
                e["DHD_UID"] = str(svc.get("uid", 0))
                e["DHD_GID"] = str(svc.get("uid", 0))
            for name, mode in (svc.get("sockets") or {}).items():
                path = os.path.join(self.root, "dev/socket", name)
                e["DHD_SOCK_" + name] = f"{path},{mode}"
        if extra: e.update(extra)
        # mirror to GUEST_* for the new translator (except DHD_ENV_/DHD_SOCK_)
        for k, v in list(e.items()):
            if k.startswith("DHD_") and not k.startswith("DHD_ENV_") and not k.startswith("DHD_SOCK_"):
                e.setdefault("GUEST_" + k[4:], v)
        e.setdefault("GUEST_FWINIT", "1")
        if self.meta.get("api", 23) >= 3:
            e.setdefault("GUEST_PATH_TOPDIRS", "1")
            e.setdefault("GUEST_THUMB_ODD_PC", "1")
        if self.meta.get("api", 23) < 19:
            e.setdefault("GUEST_FB_PAGES", "2")
        return e

    def spawn(self, name, argv, extra_env=None, svc=None):
        prog = argv[0]
        host = os.path.join(self.root, prog.lstrip("/"))
        qextra = ["-strace"] if os.environ.get("MAWINE_STRACE") == name else []
        cmd = [RUNWRAP, self.props_file, "30", QEMU, "-L", self.root] + qextra + ["-0", prog, host] + argv[1:]
        env = self.base_env(svc=svc, extra=extra_env)
        env["KCRASH_DISABLE"] = "1"; env["KDE_DEBUG"] = "1"
        logpath = os.path.join(self.run, f"{name}.log")
        lf = open(logpath, "wb")
        try:
            p = subprocess.Popen(cmd, env=env, cwd=self.run, stdin=subprocess.DEVNULL,
                                 stdout=lf, stderr=subprocess.STDOUT,
                                 preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        except Exception as ex:
            lf.close(); self.log(f"✖ {name}: spawn failed: {ex}"); return None
        self.procs[name] = (p, lf)
        self.log(f"· {name} started pid={p.pid}")
        if name not in ("binderd",):
            def watch(nm=name, pr=p):
                try: rc = pr.wait()
                except Exception: return
                if not self.stopping:
                    self.log(f"· {nm} exited rc={rc}")
            threading.Thread(target=watch, daemon=True).start()
        return p

    def start_binderd(self):
        try: os.unlink(self.binder_sock)
        except FileNotFoundError: pass
        logf = open(os.path.join(self.run, "binderd.log"), "wb")
        env = {"PATH": "/usr/bin:/bin", "KCRASH_DISABLE": "1", "KDE_DEBUG": "1"}
        if self.opts.binderd_verbose: env["MAWINE_BINDERD_VERBOSE"] = "1"
        p = subprocess.Popen([BINDERD, self.binder_sock], env=env, cwd=self.run,
                             stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True,
                             preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        self.procs["binderd"] = (p, logf)
        for _ in range(100):
            if os.path.exists(self.binder_sock): break
            time.sleep(0.05)
        else:
            raise RuntimeError("binderd socket did not appear")
        self.log(f"· binderd started pid={p.pid}")

    def cleanup(self):
        self.stopping = True
        try:
            if self.prop_server: self.prop_server.stop()
        except Exception: pass
        try:
            if getattr(self, "logd", None): self.logd.stop()
        except Exception: pass
        for vs in self.volds:
            try: vs.stop()
            except Exception: pass
        try:
            if self.lmkd: self.lmkd.stop()
        except Exception: pass
        try:
            if self.input: self.input.stop()
        except Exception: pass
        for name, (p, lf) in list(self.procs.items()):
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except Exception:
                try: p.terminate()
                except Exception: pass
        time.sleep(0.5)
        for name, (p, lf) in list(self.procs.items()):
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except Exception:
                pass
            try: lf.close()
            except Exception: pass
        try:
            if self.area: self.area.close()
        except Exception: pass

    def run_boot(self, timeout=None):
        self.setup()
        self.prop_server = PropServer(os.path.join(self.root, "dev/socket/property_service"), self.area,
                                      on_set=self.on_prop)
        self.prop_server.start()
        self.start_binderd()
        self.log("services: " + ", ".join(s["name"] for s in self.meta.get("services", [])))
        atd_started = audio_started = ril_started = False
        api = self.meta.get("api", 23)
        skin = self.meta.get("skin", "")
        tw = "touchwiz" in skin.lower()
        has_stubs = os.path.isfile(os.path.join(self.root, "system/framework/aemu-stubs.jar"))
        for svc in self.meta.get("services", []):
            if self.stop_evt.is_set():
                self.log("остановка запрошена")
                return
            if svc.get("onDemand"):
                self.area.put(f"init.svc.{svc['name']}", "stopped")
                continue
            if svc["name"] == "surfaceflinger" and api == 23 and tw and has_stubs:
                if not atd_started:
                    atd_started = True
                    self.spawn("aemu-atd", ["/system/bin/app_process",
                        "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.AtdStub"])
                if not audio_started:
                    audio_started = True
                    self.spawn("aemu-audio", ["/system/bin/app_process",
                        "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.AudioStub"])
                if not ril_started:
                    ril_started = True
                    self.spawn("aemu-ril", ["/system/bin/app_process",
                        "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.RilStub"])
                    for _ in range(100):
                        if os.path.exists(os.path.join(self.root, "dev/socket/rild")): break
                        time.sleep(0.05)
            if svc["name"] == "zygote" and has_stubs:
                self.spawn("aemu-bt", ["/system/bin/app_process",
                    "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.BtStub", "bluetooth_manager"])
                self.spawn("aemu-net", ["/system/bin/app_process",
                    "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.NetStub", "ethernet"])
                parked = os.path.join(self.root, "system/.aemu-parked/system#app#NfcNci") if os.path.exists(
                    os.path.join(self.root, "system/.aemu-parked/system#app#NfcNci")) else os.path.join(self.root, "system/.aemu-parked/system#priv-app#NfcNci")
                if os.path.exists(parked):
                    self.spawn("aemu-nfc", ["/system/bin/app_process",
                        "-Djava.class.path=/system/framework/aemu-stubs.jar", "/system/bin", "app.aemu.stub.NfcStub"])
            self.spawn(svc["name"], svc["argv"], svc=svc)
            self.area.put(f"init.svc.{svc['name']}", "running")
            ws = svc.get("waitSocket")
            if ws:
                p = os.path.join(self.root, "dev/socket", ws)
                for _ in range(400):
                    if os.path.exists(p): break
                    time.sleep(0.05)
                else: self.log(f"⚠ socket {ws} did not appear")
            delay = svc.get("delayMs") or 0
            if delay: time.sleep(delay / 1000.0)
        self.log("all planned services started")
        t0 = time.time()
        while not self.stop_evt.is_set() and (timeout is None or time.time() - t0 < timeout):
            time.sleep(0.2)
            if self.opts.check_alive:
                dead = []
                for n, (pr, lf) in self.procs.items():
                    if n == "binderd": continue
                    rc = pr.poll()
                    if rc is not None:
                        dead.append(f"{n}={rc}")
                if dead:
                    self.log("DEAD: " + ", ".join(sorted(dead)))

    def on_prop(self, k, v):
        if k in ("sys.boot_completed", "dev.bootcomplete", "boot.sfbootcomplete") and v == "1":
            self.booted_evt.set()
        if k in ("sys.boot_completed", "dev.bootcomplete", "boot.sfbootcomplete") or k.startswith("sys."):
            self.log(f"prop {k}={v}")
        if self.prop_cb:
            try: self.prop_cb(k, v)
            except Exception: pass
        if k.startswith("persist.") and k != "persist.sys.timezone":
            try:
                d = os.path.join(self.root, "data/property")
                os.makedirs(d, exist_ok=True)
                open(os.path.join(d, k), "w").write(v)
            except Exception: pass

def read_fb_info(root):
    """Pixel layout published by QEMU guest_fb.c: returns (bpp, fmt, stride) or None.
    fmt: 0 = RGB565, 1 = RGBA/RGBX_8888, 2 = BGRA_8888."""
    try:
        b = open(os.path.join(root, "dev/graphics/fb.info"), "rb").read(16)
        if len(b) == 16:
            magic, bpp, fmt, stride = struct.unpack("<4I", b)
            if magic == 0x4e494246 and bpp in (16, 32):
                return bpp, fmt, stride
    except Exception:
        pass
    return None

def save_fb_png(root, w, h, path, bpp=None, fmt=None):
    """Save guest fb0 as PNG using only the standard library (16/32 bpp, RGB565/RGBA/BGRA)."""
    info = read_fb_info(root)
    stride = w * (bpp or (info[0] // 8 if info else 2))
    if bpp is None: bpp = info[0] // 8 if info else 2
    if fmt is None: fmt = info[1] if info else (0 if bpp == 2 else 1)
    need = w * h * bpp
    data = open(os.path.join(root, "dev/graphics/fb0"), "rb").read(max(need, stride * h))
    if len(data) < stride * h or len(data) < need:
        raise RuntimeError("fb0 shorter than expected")
    out = bytearray()
    if bpp == 4:
        # PNG here is RGB (3 bytes per pixel): unpack the 4-byte RGBX/RGBA or BGRA pixels
        for y in range(h):
            row = data[y * stride:y * stride + w * 4]
            rgb = bytearray(w * 3)
            if fmt == 2:  # BGRA -> RGB
                rgb[0::3] = row[2::4]; rgb[1::3] = row[1::4]; rgb[2::3] = row[0::4]
            else:         # RGBA/RGBX -> RGB
                rgb[0::3] = row[0::4]; rgb[1::3] = row[1::4]; rgb[2::3] = row[2::4]
            out += b"\x00" + rgb  # filter 0
    else:
        for y in range(h):
            row = data[y * stride:y * stride + w * 2]
            out += b"\x00"
            for i in range(0, len(row), 2):
                v = row[i] | (row[i + 1] << 8)
                r = ((v >> 11) & 31) * 255 // 31
                g = ((v >> 5) & 63) * 255 // 63
                bl = (v & 31) * 255 // 31
                out += bytes((r, g, bl))
    def chunk(tag, payload):
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xffffffff)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)))
        f.write(chunk(b"IDAT", zlib.compress(bytes(out), 6)))
        f.write(chunk(b"IEND", b""))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image", help="image id or directory under images/")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--images-dir", help="directory with images (default: settings.json / ./images)")
    ap.add_argument("--shot", metavar="PNG", help="save a screenshot after boot_completed and exit")
    ap.add_argument("--shot-delay", type=float, default=2.0, help="seconds to wait after boot before --shot")
    ap.add_argument("--binder-verbose", action="store_true")
    ap.add_argument("--binderd-verbose", action="store_true")
    ap.add_argument("--check-alive", action="store_true")
    args = ap.parse_args()
    imgs = os.path.abspath(os.path.expanduser(args.images_dir)) if args.images_dir else default_images_dir()
    d = args.image if os.path.isdir(args.image) else os.path.join(imgs, args.image)
    try:
        _m = json.load(open(os.path.join(d, "image.json")))
    except Exception:
        _m = {}
    if _m.get("engine") == "n64" or _m.get("abi") == "arm64-v8a":
        from n64_runner import N64Runner
        r = N64Runner(d, args)
    else:
        r = Runner(d, args)
    def sig(signum, frame):
        r.stopping = True
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT, sig); signal.signal(signal.SIGTERM, sig)
    try:
        if args.shot:
            t = threading.Thread(target=lambda: r.run_boot(timeout=args.timeout), daemon=True)
            t.start()
            deadline = time.time() + args.timeout
            while t.is_alive() and not r.booted_evt.is_set() and time.time() < deadline:
                r.booted_evt.wait(0.2)
            if r.booted_evt.is_set():
                time.sleep(args.shot_delay)
                s = r.meta.get("settings", {})
                save_fb_png(r.root, int(s.get("width", 540)), int(s.get("height", 960)), args.shot,
                            bpp=4 if getattr(r, "n64", False) else None)
                print(f"[{time.strftime('%H:%M:%S')}] screenshot saved: {args.shot}", flush=True)
            else:
                print(f"[{time.strftime('%H:%M:%S')}] boot was not completed before timeout", flush=True)
                sys.exit(2)
            r.stop_evt.set()
            t.join(timeout=8)
        else:
            r.run_boot(timeout=args.timeout)
    except KeyboardInterrupt:
        pass
    finally:
        r.cleanup()

if __name__ == "__main__":
    main()
