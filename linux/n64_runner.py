#!/usr/bin/env python3
"""Native arm64 (N64) engine runner on Linux x86_64: qemu-aarch64 + libaemu64_37.so + libbinderd64_37.so.
The guest's own bionic/linker run under qemu-aarch64; libaemu64 redirects paths/devices and the JVM/Qt side
serves properties and input; binderd64 is the userspace binder daemon (same protocol as on the Android app).
"""
import gzip, json, os, resource, shutil, signal, socket, struct, subprocess, threading, time

import runner as rm

BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'bin')



def apex_standin(root, log=lambda m: None):
    import zipfile
    apex = os.path.join(root, 'apex'); parked_dir = os.path.join(root, 'system/.aemu-parked')
    out = os.path.join(apex, '.aemu-apexes')
    if os.path.isfile(out) and os.path.getsize(out) > 0: return
    try: names = sorted(n for n in os.listdir(parked_dir) if n.endswith('.apex') or n.endswith('.capex'))
    except Exception: return
    lines = []; seen = set()
    def varint(b, i):
        v = 0; sh = 0
        while i < len(b):
            c = b[i]; i += 1; v |= (c & 0x7f) << sh; sh += 7
            if not (c & 0x80): break
        return v, i
    for fn in names:
        try:
            with zipfile.ZipFile(os.path.join(parked_dir, fn)) as z:
                b = z.read('apex_manifest.pb')
            i = 0; name = None; ver = 1
            while i < len(b):
                tag, i = varint(b, i)
                wt = tag & 7; fld = tag >> 3
                if wt == 0:
                    v, i = varint(b, i)
                    if fld == 2: ver = v
                elif wt == 2:
                    ln, i = varint(b, i)
                    if fld == 1 and i + ln <= len(b): name = b[i:i+ln].decode('utf-8', 'replace')
                    i += ln
                elif wt == 1: i += 8
                elif wt == 5: i += 4
                else: break
            if not name or name in seen: continue
            if not os.path.isfile(os.path.join(apex, name, 'apex_manifest.pb')): continue
            seen.add(name)
            was = '/' + fn.replace('#', '/')
            lines.append(f"{name}\t/system/.aemu-parked/{fn}\t{was}\t{ver}\n")
        except Exception: pass
    try:
        os.makedirs(apex, exist_ok=True)
        open(out, 'w').writelines(lines)
        log(f'apex stand-in: {len(seen)} modules')
    except Exception as e: log(f'apex stand-in: {e}')


def vendor_rc_services(root):
    import shlex, re
    out = []
    seen = set()
    dirs = [os.path.join(root, x) for x in ('vendor/etc/init', 'odm/etc/init', 'product/etc/init')]
    for d in dirs:
        if not os.path.isdir(d): continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith('.rc'): continue
            try: lines = open(os.path.join(d, fn), errors='replace').read().splitlines()
            except Exception: continue
            for l in lines:
                m = re.match(r'^\s*service\s+(\S+)\s+(\S+)(.*)$', l)
                if not m: continue
                name, prog, rest = m.groups()
                if name in seen: continue
                if not os.path.exists(os.path.join(root, prog.lstrip('/'))): continue
                try: args = shlex.split(rest)
                except Exception: args = rest.split()
                seen.add(name); out.append((name, [prog] + args))
    return out

class N64Runner:
    def __init__(self, img_dir, opts):
        self.dir = img_dir
        self.opts = opts
        self.meta = json.load(open(os.path.join(img_dir, 'image.json')))
        self.root = os.path.join(img_dir, 'root')
        self.run = os.path.join(img_dir, 'run-linux')
        self.api = int(self.meta.get('api', 37))
        self.n64 = True
        self.settings = self.meta.get('settings', {})
        self.w = int(self.settings.get('width', 540)); self.h = int(self.settings.get('height', 960))
        self.qemu = os.path.join(BIN, 'qemu-aarch64')
        self.aemu = os.path.join(BIN, f'libaemu64_{self.api}.so')
        self.binderd = os.path.join(BIN, f'libbinderd64_{self.api}.so')
        self.props = os.path.join(self.root, 'dev/__properties__')
        self.procs = {}
        self.stop_evt = threading.Event()
        self.stopping = False
        self.log_cb = None
        self.prop_cb = None
        self.booted_evt = threading.Event()
        self.derived = {}
        self.area = None; self.prop = None; self.input = None
        self._lock = threading.Lock()

    def log(self, msg):
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        print(line, flush=True)
        if self.log_cb:
            try: self.log_cb(line)
            except Exception: pass

    def _open_area(self):
        return rm.open_prop_area(self.props)

    def _prepare(self):
        os.makedirs(self.run, exist_ok=True); os.makedirs(os.path.join(self.run, 'sdcard'), exist_ok=True)
        for d in ('dev/socket', 'dev/graphics', 'dev/input', 'dev/log', 'linkerconfig'):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        for n in ('binderd', 'hwbinderd', 'vndbinderd', 'property_service', 'aemu_input'):
            p = os.path.join(self.root, 'dev/socket', n)
            try:
                if os.path.exists(p) or os.path.islink(p): os.unlink(p)
            except Exception: pass
        shutil.copyfile(os.path.join(self.dir, 'props.base'), self.props)
        if os.path.getsize(self.props) < 512 * 1024:
            with open(self.props, 'r+b') as f: f.truncate(512 * 1024)
        a = self._open_area()
        overrides = {
            'ro.kernel.qemu': '1', 'qemu.gles': '2', 'ro.kernel.qemu.gles': '2', 'ro.hardware.egl': 'swiftshader',
            'ro.treble.enabled': 'false', 'bpf.progs_loaded': '1', 'ro.product.first_api_level': '27',
            'debug.stagefright.c2inputsurface': '1', 'ro.vendor.api_level': '27', 'ro.apex.updatable': 'false',
            'dalvik.vm.jdwp-provider': 'none', 'ro.property_service.version': '2',
            'persist.zygote.app_data_isolation': 'false', 'pm.dexopt.first-boot': 'extract', 'pm.dexopt.boot': 'extract', 'ro.hw_timeout_multiplier': '10',
            'ro.frp.pst': '', 'debug.renderengine.backend': 'gles', 'service.sf.prime_shader_cache': '0',
            'ro.cp_system_other_odex': '0', 'init.svc.mdnsd_netbpfload': 'stopped',
            'ro.hardware.sound_trigger.primary': 'aemu', 'dalvik.vm.dex2oat-threads': '2',
            'dalvik.vm.background-dex2oat-threads': '1', 'dalvik.vm.boot-dex2oat-threads': '2',
            'ro.vndk.version': '34', 'ro.vendor.build.security_patch': '2023-12-05',
            'ro.zygote': 'zygote64', 'ro.product.cpu.abilist': 'arm64-v8a', 'ro.product.cpu.abilist64': 'arm64-v8a',
            'ro.product.cpu.abilist32': '', 'ro.aemu.host': 'native',
            'ro.sf.lcd_density': str(self.settings.get('density', 240)),
            'qemu.sf.lcd_density': str(self.settings.get('density', 240)),
            'ro.zygote.disable_gl_preload': '1', 'persist.sys.binary_xml': 'true',
            'debug.hwui.renderer': 'skia', 'dalvik.vm.execution-mode': 'int:jit',
        }
        for k, v in overrides.items():
            if a.get(k) != v: a.put(k, v)
        self.log(f'props: {a.count()} entries')
        a.close()

    def _env(self, extra=None):
        exp = self.meta.get('exports', {})
        e = {}
        for k in ('ANDROID_STORAGE', 'ANDROID_I18N_ROOT', 'ANDROID_DATA', 'ANDROID_ROOT', 'ANDROID_ART_ROOT',
                  'ASEC_MOUNTPOINT', 'DOWNLOAD_CACHE', 'ANDROID_TZDATA_ROOT', 'ANDROID_BOOTLOGO',
                  'EXTERNAL_STORAGE', 'ANDROID_ASSETS'):
            if k in exp: e[k] = exp[k]
        e.setdefault('ANDROID_ROOT', '/system'); e.setdefault('ANDROID_DATA', '/data')
        e.setdefault('ANDROID_ASSETS', '/system/app')
        e.setdefault('EXTERNAL_STORAGE', self.meta.get('sdcardPath', '/storage/emulated/0'))
        e.setdefault('PATH', '/system/bin:/system/xbin:/vendor/bin:/sbin')
        e.setdefault('LD_LIBRARY_PATH', '/vendor/lib64:/system/lib64')
        e['BOOTCLASSPATH'] = self.derived.get('BOOTCLASSPATH', self.meta.get('bootclasspath', ''))
        e.update(self.derived)
        e.setdefault('EMULATED_STORAGE_SOURCE', '/mnt/shell/emulated')
        e.setdefault('EMULATED_STORAGE_TARGET', '/storage/emulated')
        e.setdefault('ASEC_MOUNTPOINT', '/mnt/asec'); e.setdefault('ANDROID_BOOTLOGO', '1')
        e.setdefault('ANDROID_STORAGE', '/storage'); e.setdefault('DOWNLOAD_CACHE', '/data/cache')
        if 'SYSTEMSERVERCLASSPATH' not in e:
            jars = [j for j in ('services.jar', 'ethernet-service.jar', 'wifi-service.jar')
                    if os.path.isfile(os.path.join(self.root, 'system/framework', j))]
            if jars: e['SYSTEMSERVERCLASSPATH'] = ':'.join('/system/framework/' + j for j in jars)
        e['HOME'] = '/data'; e['TMPDIR'] = '/data/local/tmp'; e['TZ'] = 'UTC'
        e['AEMU64_ROOT'] = self.root; e['AEMU64_PROPS'] = self.props
        e['AEMU64_BINDER'] = os.path.join(self.root, 'dev/socket/binderd')
        e['AEMU64_HWBINDER'] = os.path.join(self.root, 'dev/socket/hwbinderd')
        e['AEMU64_VNDBINDER'] = os.path.join(self.root, 'dev/socket/vndbinderd')
        e['AEMU64_INPUT'] = os.path.join(self.root, 'dev/socket/aemu_input')
        e['AEMU64_FB'] = f'{self.w}x{self.h}'
        e['AEMU64_SDCARD'] = os.path.join(self.run, 'sdcard')
        e['AEMU64_UNDER_QEMU'] = '1'; e['AEMU64_HOST_UID'] = str(os.getuid())
        for k, v in (extra or {}).items():
            if k.startswith('SOCK:'): e['AEMU64_SOCK_' + k[5:]] = v
            elif k == 'UID': e['AEMU64_ID'] = v
            else: e[k] = v
        return e

    def _spawn(self, name, argv, extra=None, logname=None, raw=False):
        logp = os.path.join(self.run, (logname or name) + '.log')
        lf = open(logp, 'wb')
        env = self._env(extra) if not raw else {'PATH': '/system/bin'}
        cmd = argv if raw else [self.qemu, '-L', self.root, self.aemu, argv[0]] + argv
        # zygote/system_server are forked through Android's FileDescriptorAllowlist: a host log-file path is not
        # allowed there, /dev/null is; all guest logs still come through the logd socket
        if name == 'zygote':
            p = subprocess.Popen(cmd, env=env, cwd=self.run, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        else:
            p = subprocess.Popen(cmd, env=env, cwd=self.run, stdin=subprocess.DEVNULL,
                                 stdout=lf, stderr=subprocess.STDOUT,
                                 preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        with self._lock: self.procs[name] = (p, lf, logp)
        self.log(f'· {name} started pid={p.pid}')
        return p

    def _spawn_binder(self, name, guest_sock):
        logp = os.path.join(self.run, name + '.log'); lf = open(logp, 'wb')
        p = subprocess.Popen([self.qemu, '-L', self.root, self.binderd, guest_sock], env={'PATH': '/system/bin'},
                             cwd=self.run, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                             preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_CORE, (0, 0)))
        with self._lock: self.procs[name] = (p, lf, logp)
        self.log(f'· {name} started pid={p.pid}')

    def _run_sync(self, name, argv, extra=None, timeout=60):
        logp = os.path.join(self.run, name + '.log'); lf = open(logp, 'wb')
        env = self._env(extra or {})
        p = subprocess.Popen([self.qemu, '-L', self.root, self.aemu, argv[0]] + argv, env=env, cwd=self.run,
                             stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT)
        try: rc = p.wait(timeout=timeout)
        except Exception: p.kill(); rc = -9
        lf.close()
        return rc, open(logp, 'rb').read().decode('utf-8', 'replace')

    def _apex_info(self):
        apexdir = os.path.join(self.root, 'apex')
        if not os.path.isdir(apexdir): return
        mods = sorted(n for n in os.listdir(apexdir) if '@' not in n and os.path.isfile(os.path.join(apexdir, n, 'apex_manifest.pb')))
        if not mods: return
        pre = os.listdir(os.path.join(self.root, 'system/apex')) if os.path.isdir(os.path.join(self.root, 'system/apex')) else []
        out = ['<?xml version="1.0" encoding="utf-8"?>\n<apex-info-list>\n']
        for m in mods:
            b = open(os.path.join(apexdir, m, 'apex_manifest.pb'), 'rb').read()
            i = 0; version = 1
            def varint():
                nonlocal i
                v = 0; sh = 0
                while i < len(b):
                    c = b[i]; i += 1; v |= (c & 0x7f) << sh; sh += 7
                    if not (c & 0x80): break
                return v
            while i < len(b):
                tag = varint()
                if (tag & 7) == 0:
                    vv = varint()
                    if (tag >> 3) == 2: version = vv
                elif (tag & 7) == 2:
                    ln = varint(); i += ln
                elif (tag & 7) == 1: i += 8
                elif (tag & 7) == 5: i += 4
                else: break
            f = m
            for p0 in pre:
                if p0 == m or p0.rsplit('.', 1)[0] == m or p0.startswith(m + '.'):
                    f = p0; break
            out.append(f'  <apex-info moduleName="{m}" modulePath="/system/apex/{f}" preinstalledModulePath="/system/apex/{f}" versionCode="{version}" versionName="" isFactory="true" isActive="true" />\n')
        out.append('</apex-info-list>\n')
        open(os.path.join(apexdir, 'apex-info-list.xml'), 'w').writelines(out)

    def _prep_linker(self):
        self._apex_info()
        lc = '/apex/com.android.runtime/bin/linkerconfig'
        if os.path.isfile(os.path.join(self.root, lc.lstrip('/'))):
            lcprops = os.path.join(self.run, 'props.linkerconfig')
            shutil.copyfile(self.props, lcprops)
            a = rm.open_prop_area(lcprops); a.put('ro.treble.enabled', 'true'); a.close()
            os.makedirs(os.path.join(self.root, 'linkerconfig'), exist_ok=True)
            rc, out = self._run_sync('linkerconfig', [lc, '--target', '/linkerconfig'], {'AEMU64_PROPS': lcprops})
            if rc != 0 or not os.path.isfile(os.path.join(self.root, 'linkerconfig/ld.config.txt')):
                self.log(f'⚠ linkerconfig: exit {rc} {out.strip()[-300:]}')
            else: self.log('linkerconfig: ok')
        dc = '/apex/com.android.sdkext/bin/derive_classpath'
        if os.path.isfile(os.path.join(self.root, dc.lstrip('/'))):
            rc, out = self._run_sync('derive_classpath', [dc, '/data/system/environ/classpath'])
            cp = os.path.join(self.root, 'data/system/environ/classpath')
            if rc == 0 and os.path.isfile(cp):
                self.derived = {}
                for l in open(cp, errors='replace'):
                    t = l.strip().split(' ', 2)
                    if len(t) == 3 and t[0] == 'export': self.derived[t[1]] = t[2]
                self.log('derive_classpath: ok')
            else: self.log(f'⚠ derive_classpath: exit {rc} {out.strip()[-300:]}')

    def _guest_exists(self, argv):
        if not argv: return False
        return os.path.exists(os.path.join(self.root, argv[0].lstrip('/')))

    def _stub(self, name, cls, *args):
        argv = ['/system/bin/app_process', '-Djava.class.path=/system/framework/aemu-stubs.jar', '/system/bin',
                'app.aemu.stub.' + cls] + list(args)
        if self._guest_exists(argv): self._spawn(name, argv)

    def _start_services(self):
        self._spawn_binder('binderd', '/dev/socket/binderd')
        self._spawn_binder('hwbinderd', '/dev/socket/hwbinderd')
        self._spawn_binder('vndbinderd', '/dev/socket/vndbinderd')
        time.sleep(0.4)
        self._prep_linker()
        if self._guest_exists(['/apex/com.android.art/bin/artd']):
            self._spawn('artd', ['/apex/com.android.art/bin/artd'])
        for svc in self.meta.get('services', []):
            if self.stop_evt.is_set(): break
            nm = svc['name']; argv = svc.get('argv') or []
            if svc.get('onDemand') or not argv: continue
            if nm == 'zygote_secondary':   # pure arm64 PoC: no 32-bit translator yet
                continue
            if nm == 'surfaceflinger':
                self._stub('aemu-vold', 'VoldStub', 'userstart')
            if nm == 'zygote':
                self._stub('aemu-net', 'NetStub')
                apex_standin(self.root, self.log)
                self._stub('aemu-apex', 'ApexStub')
                self._stub('aemu-standin', 'StandIn', 'android.hardware.power.IPower/default')
            if not self._guest_exists(argv):
                self.log(f'· {nm}: {argv[0]} missing, skipping'); continue
            try:
                with open(os.path.join(self.root, argv[0].lstrip('/')), 'rb') as f: hdr = f.read(5)
                if len(hdr) == 5 and hdr[0] == 0x7f and hdr[4] == 1:
                    self.log(f'· {nm}: 32-bit program, skipped by arm64 runner'); continue
            except Exception: pass
            extra = {}
            for sn, mode in (svc.get('sockets') or {}).items():
                typ = ',seqpacket' if sn in ('lmkd',) else (',dgram' if sn == 'logdw' else '')
                extra['SOCK:' + sn] = os.path.join(self.root, 'dev/socket', sn) + ',' + str(mode) + typ
            if svc.get('uid', 0) != 0:
                extra['UID'] = f"{svc.get('uid', 0)},{svc.get('gid', svc.get('uid', 0))}"
            self._spawn(nm, argv, extra)
            if nm == 'hwservicemanager':
                for vn, vargv in vendor_rc_services(self.root):
                    if vn in self.procs: continue
                    try:
                        with open(os.path.join(self.root, vargv[0].lstrip('/')), 'rb') as f: hh = f.read(5)
                        if len(hh) == 5 and hh[0] == 0x7f and hh[4] == 2:
                            x = {}
                            lp=[]
                            if 'audio' in vn or 'audio' in vargv[0]:
                                if os.path.isdir(os.path.join(self.root,'vendor/lib64/aemu-audio')): lp.append('/vendor/lib64/aemu-audio')
                            elif os.path.isdir(os.path.join(self.root,'vendor/lib64/aemu-vndk')): lp.append('/vendor/lib64/aemu-vndk')
                            if lp: x['AEMU64_LIBPATH']=':'.join(lp)
                            self._spawn(vn, vargv, x)
                    except Exception: pass
            try:
                a = self._open_area(); a.put(f'init.svc.{nm}', 'running'); a.close()
            except Exception: pass
            delay = svc.get('delayMs') or 0
            if delay: time.sleep(min(delay / 1000.0, 1.0))

    def _on_set(self, k, v):
        if k in ('sys.boot_completed', 'dev.bootcomplete', 'boot.sfbootcomplete') and v == '1':
            self.booted_evt.set()
        if k in ('sys.boot_completed', 'dev.bootcomplete', 'boot.sfbootcomplete') or k.startswith('sys.'):
            self.log(f'prop {k}={v}')
        if self.prop_cb:
            try: self.prop_cb(k, v)
            except Exception: pass

    def run_boot(self, timeout=None):
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
            want = 65536 if hard in (resource.RLIM_INFINITY, -1) else min(hard, 65536)
            if soft != resource.RLIM_INFINITY and soft < want:
                resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
        except Exception:
            pass
        self._prepare()
        try:
            self.logd = rm.LogdSink(self.root, os.path.join(self.root, 'dev/log')); self.logd.start()
        except Exception:
            self.logd = None
        self.prop = rm.PropServer(os.path.join(self.root, 'dev/socket/property_service'), self._open_area(), on_set=self._on_set)
        self.prop.start()
        self.input = rm.InputServer(os.path.join(self.root, 'dev/socket/aemu_input'))
        self.input.start()
        try:
            self._start_services()
        except Exception as e:
            self.log(f'start error: {e}')
        self.log('all planned services started')
        t0 = time.time()
        while not self.stop_evt.is_set() and (timeout is None or time.time() - t0 < timeout):
            time.sleep(0.2)
            if self.opts.check_alive:
                dead = []
                with self._lock: items = list(self.procs.items())
                for n, (pr, lf, lp) in items:
                    if n in ('binderd', 'hwbinderd', 'vndbinderd'): continue
                    if pr.poll() is not None: dead.append(f'{n}={pr.returncode}')
                if dead: self.log('DEAD: ' + ', '.join(sorted(dead)))

    def cleanup(self):
        self.stopping = True
        try:
            if getattr(self, 'logd', None): self.logd.stop()
        except Exception: pass
        try:
            if self.prop: self.prop.stop()
        except Exception: pass
        try:
            if self.input: self.input.stop()
        except Exception: pass
        with self._lock: items = list(self.procs.items())
        for n, (p, lf, lp) in items:
            try: p.terminate()
            except Exception: pass
        time.sleep(0.5)
        for n, (p, lf, lp) in items:
            try:
                if p.poll() is None: p.kill()
            except Exception: pass
            try: lf.close()
            except Exception: pass
