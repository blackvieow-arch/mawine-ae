#!/usr/bin/env python3
"""Клиент каталога прошивок mawine-ae для десктопной версии (только stdlib).

Работает как в Android-приложении: сначала пробует напрямую, при ошибке — через прокси из
настроек (несколько прокси через запятую: socks5://user:pass@host:port или http://...).
HTTP/1.1, TLS (SNI + системные CA), Range-запросы, chunked, параллельное скачивание кусками
через разные прокси, проверка sha256.
"""
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse

DEFAULT_URL = "https://mawine-ae.duckdns.org"
UA = "mawine-ae-desktop/1.0"


class ProxyCfg:
    def __init__(self, kind, host, port, user="", password=""):
        self.kind = kind  # 'socks5' | 'http'
        self.host = host
        self.port = port
        self.user = user
        self.password = password

    def __str__(self):
        return f"{self.kind}://{self.host}:{self.port}"


def parse_proxy(s):
    s = (s or "").strip()
    if not s:
        return None
    if "://" not in s:
        # допустим "user:pass@host:port" -> socks5
        s = "socks5://" + s
    scheme, rest = s.split("://", 1)
    scheme = scheme.lower()
    kind = "socks5" if scheme in ("socks5", "socks5h", "socks") else "http" if scheme in ("http", "https") else None
    if not kind:
        return None
    user = password = ""
    if "@" in rest:
        auth, rest = rest.rsplit("@", 1)
        user, _, password = auth.partition(":")
    host, _, port = rest.rpartition(":")
    try:
        port = int(port)
    except ValueError:
        return None
    if not host or port <= 0 or port > 65535:
        return None
    return ProxyCfg(kind, host, port, user, password)


def parse_proxies(s):
    out = []
    for part in (s or "").replace(";", ",").replace("\n", ",").split(","):
        p = parse_proxy(part)
        if p:
            out.append(p)
    return out


class HttpError(Exception):
    pass


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise HttpError("соединение закрыто")
        buf += chunk
    return buf


def _socks_connect(proxy, host, port, timeout):
    sock = socket.create_connection((proxy.host, proxy.port), timeout=timeout)
    sock.settimeout(timeout)
    has_auth = bool(proxy.user or proxy.password)
    sock.sendall(b"\x05\x02\x00\x02" if has_auth else b"\x05\x01\x00")
    r = _recv_exact(sock, 2)
    if r[0] != 5:
        raise HttpError("SOCKS5: плохой ответ")
    if r[1] == 2:
        u = proxy.user.encode(); p = proxy.password.encode()
        sock.sendall(b"\x01" + bytes([len(u)]) + u + bytes([len(p)]) + p)
        r = _recv_exact(sock, 2)
        if r != b"\x01\x00":
            raise HttpError("SOCKS5: авторизация не удалась")
    elif r[1] != 0:
        raise HttpError("SOCKS5: нет подходящего метода авторизации")
    try:
        ip = socket.inet_pton(socket.AF_INET, host)
        req = b"\x05\x01\x00\x01" + ip + struct.pack(">H", port)
    except OSError:
        try:
            ip = socket.inet_pton(socket.AF_INET6, host)
            req = b"\x05\x01\x00\x04" + ip + struct.pack(">H", port)
        except OSError:
            hb = host.encode("idna")
            req = b"\x05\x01\x00\x03" + bytes([len(hb)]) + hb + struct.pack(">H", port)
    sock.sendall(req)
    head = _recv_exact(sock, 4)
    if head[0] != 5 or head[1] != 0:
        sock.close()
        raise HttpError(f"SOCKS5: ошибка подключения ({head[1]})")
    if head[3] == 1:
        _recv_exact(sock, 6)
    elif head[3] == 3:
        ln = _recv_exact(sock, 1)[0]
        _recv_exact(sock, ln + 2)
    elif head[3] == 4:
        _recv_exact(sock, 18)
    else:
        sock.close()
        raise HttpError("SOCKS5: неизвестный тип адреса")
    return sock


def _connect(url, proxy, timeout):
    u = urllib.parse.urlsplit(url)
    scheme = u.scheme.lower()
    host = u.hostname
    port = u.port or (443 if scheme == "https" else 80)
    if proxy is None:
        sock = socket.create_connection((host, port), timeout=timeout)
    elif proxy.kind == "socks5":
        sock = _socks_connect(proxy, host, port, timeout)
    else:
        # HTTP-прокси
        sock = socket.create_connection((proxy.host, proxy.port), timeout=timeout)
        auth = ""
        if proxy.user or proxy.password:
            import base64
            tok = base64.b64encode(f"{proxy.user}:{proxy.password}".encode()).decode()
            auth = "Proxy-Authorization: Basic " + tok + "\r\n"
        if scheme == "http":
            return sock, "http_proxy", auth, u, host, port
        req = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n{auth}\r\n"
        sock.sendall(req.encode())
        # читаем заголовки ответа CONNECT
        buf = b""
        while b"\r\n\r\n" not in buf:
            ch = sock.recv(1)
            if not ch:
                raise HttpError("HTTP-прокси закрыл соединение")
            buf += ch
        first = buf.split(b"\r\n", 1)[0].decode("latin1", "replace")
        if " 200" not in first:
            sock.close()
            raise HttpError("HTTP-прокси CONNECT: " + first[:60])
    if scheme == "https":
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(sock, server_hostname=host)
    return sock, "tunnel", "", u, host, port


class Response:
    def __init__(self, sock, fp, status, headers):
        self.sock = sock
        self.fp = fp
        self.status = status
        self.headers = headers
        te = headers.get("transfer-encoding", "").lower()
        self.chunked = "chunked" in te
        self.length = None
        if not self.chunked and "content-length" in headers:
            try:
                self.length = int(headers["content-length"])
            except ValueError:
                pass
        self._chunk_left = 0
        self._eof = False

    def read(self, n=65536):
        if self._eof:
            return b""
        if self.chunked:
            out = bytearray()
            while len(out) < n and not self._eof:
                if self._chunk_left == 0:
                    line = self.fp.readline()
                    if not line:
                        self._eof = True
                        break
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        sz = int(line.split(b";", 1)[0], 16)
                    except ValueError:
                        raise HttpError("плохой chunk")
                    if sz == 0:
                        # трейлеры
                        while True:
                            l = self.fp.readline()
                            if not l or l.strip() == b"":
                                break
                        self._eof = True
                        break
                    self._chunk_left = sz
                data = self.fp.read(min(n - len(out), self._chunk_left))
                if not data:
                    self._eof = True
                    break
                out += data
                self._chunk_left -= len(data)
                if self._chunk_left == 0:
                    self.fp.readline()
            return bytes(out)
        if self.length is not None:
            if self.length <= 0:
                return b""
            data = self.fp.read(min(n, self.length))
            if not data:
                return b""
            self.length -= len(data)
            return data
        return self.fp.read(n)

    def close(self):
        try:
            self.fp.close()
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


def http_get(url, proxy=None, timeout=20, range_start=None, range_end=None):
    sock, mode, auth, u, host, port = _connect(url, proxy, timeout)
    try:
        sock.settimeout(timeout)
        path = u.path or "/"
        if u.query:
            path += "?" + u.query
        rng = ""
        if range_start is not None:
            rng = f"Range: bytes={range_start}-{range_end}\r\n"
        if mode == "http_proxy":
            req = (f"GET {url} HTTP/1.1\r\nHost: {host}:{port}\r\nUser-Agent: {UA}\r\n"
                   f"Accept: */*\r\nConnection: close\r\n{rng}{auth}\r\n")
        else:
            req = (f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUser-Agent: {UA}\r\n"
                   f"Accept: */*\r\nConnection: close\r\n{rng}\r\n")
        sock.sendall(req.encode())
        fp = sock.makefile("rb")
        status_line = fp.readline()
        if not status_line:
            raise HttpError("пустой ответ")
        parts = status_line.decode("latin1", "replace").split(" ", 2)
        if len(parts) < 2 or not parts[1].isdigit():
            raise HttpError("плохой HTTP-ответ")
        status = int(parts[1])
        headers = {}
        while True:
            line = fp.readline()
            if not line or line in (b"\r\n", b"\n"):
                break
            k, _, v = line.decode("latin1", "replace").partition(":")
            headers[k.strip().lower()] = v.strip()
        if status == 407:
            raise HttpError("HTTP-прокси требует авторизацию (407)")
        if status not in (200, 206):
            raise HttpError(f"HTTP {status}")
        return Response(sock, fp, status, headers)
    except Exception:
        try:
            sock.close()
        except Exception:
            pass
        raise


def read_all(resp):
    out = bytearray()
    while True:
        data = resp.read(65536)
        if not data:
            break
        out += data
    return bytes(out)


class CatalogClient:
    def __init__(self, base_url=None, proxy_string=""):
        self.base_url = (base_url or DEFAULT_URL).strip().rstrip("/") or DEFAULT_URL
        self.proxies = parse_proxies(proxy_string)

    def _attempts(self):
        return [None] + list(self.proxies)

    def fetch_roms(self):
        url = self.base_url + "/api/roms"
        errs = []
        last = None
        for p in self._attempts():
            try:
                resp = http_get(url, p, 15)
                try:
                    data = read_all(resp)
                finally:
                    resp.close()
                obj = json.loads(data.decode("utf-8", "replace"))
                return obj.get("roms", [])
            except Exception as e:
                last = e
                errs.append(f"{'напрямую' if p is None else 'прокси ' + str(p)}: {e}")
        msg = "; ".join(errs)
        if not self.proxies:
            msg += " (прокси не настроен)"
        raise HttpError(msg or str(last))

    def _download_chunk(self, url, proxy, path, start, end, on_bytes, cancel):
        resp = http_get(url, proxy, 25, range_start=start, range_end=end)
        try:
            with open(path, "wb") as f:
                got = 0
                while True:
                    if cancel and cancel():
                        raise RuntimeError("cancelled")
                    data = resp.read(262144)
                    if not data:
                        break
                    f.write(data)
                    got += len(data)
                    on_bytes(len(data))
            if got != end - start + 1:
                raise HttpError(f"неполный кусок {got} != {end - start + 1}")
        finally:
            resp.close()

    def download(self, rom, dest_dir, on_progress=None, cancel=None):
        """Скачивает прошивку в dest_dir; возвращает путь к файлу. Проверяет sha256."""
        os.makedirs(dest_dir, exist_ok=True)
        safe = os.path.basename(rom.get("filename") or "firmware.zip").replace("\x00", "") or "firmware.zip"
        # убираем опасные символы
        safe = "".join(ch for ch in safe if ch >= " " and ch not in "/\\:")
        dest = os.path.join(dest_dir, safe)
        part = dest + ".part"
        url = rom.get("download_url") or (self.base_url + "/files/" + rom.get("id", ""))
        total = int(rom.get("file_size_bytes") or 0)
        sha_expected = (rom.get("sha256") or "").lower()

        def report(done):
            if on_progress:
                on_progress(done, total)

        # 1) напрямую
        try:
            if os.path.exists(part):
                os.unlink(part)
            resp = http_get(url, None, 15)
            try:
                real_total = int(resp.headers.get("content-length") or total)
                if real_total > 0:
                    total = real_total
                done = 0
                with open(part, "wb") as f:
                    while True:
                        if cancel and cancel():
                            raise RuntimeError("cancelled")
                        data = resp.read(262144)
                        if not data:
                            break
                        f.write(data)
                        done += len(data)
                        report(done)
            finally:
                resp.close()
            self._verify(part, sha_expected)
            os.replace(part, dest)
            return dest
        except RuntimeError:
            if os.path.exists(part):
                os.unlink(part)
            raise
        except Exception as e:
            if os.path.exists(part):
                os.unlink(part)
            direct_err = e

        if not self.proxies:
            raise HttpError(str(direct_err))

        errs = []
        # 2) параллельно через несколько прокси
        if len(self.proxies) >= 2 and total >= 1500000:
            try:
                self._download_parallel(url, part, total, report, cancel)
                self._verify(part, sha_expected)
                os.replace(part, dest)
                return dest
            except RuntimeError:
                if os.path.exists(part):
                    os.unlink(part)
                raise
            except Exception as e:
                errs.append(f"параллельно: {e}")
                if os.path.exists(part):
                    os.unlink(part)

        # 3) по очереди одиночным потоком
        for p in self.proxies:
            try:
                if os.path.exists(part):
                    os.unlink(part)
                resp = http_get(url, p, 25)
                try:
                    done = 0
                    with open(part, "wb") as f:
                        while True:
                            if cancel and cancel():
                                raise RuntimeError("cancelled")
                            data = resp.read(262144)
                            if not data:
                                break
                            f.write(data)
                            done += len(data)
                            report(done if total <= 0 or done <= total else total)
                finally:
                    resp.close()
                self._verify(part, sha_expected)
                os.replace(part, dest)
                return dest
            except RuntimeError:
                if os.path.exists(part):
                    os.unlink(part)
                raise
            except Exception as e:
                errs.append(f"прокси {p}: {e}")
                if os.path.exists(part):
                    os.unlink(part)
        raise HttpError("; ".join(errs))

    def _verify(self, path, sha_expected):
        if not sha_expected:
            return
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while True:
                b = f.read(1024 * 1024)
                if not b:
                    break
                h.update(b)
        if h.hexdigest().lower() != sha_expected:
            raise HttpError("sha256 не совпадает")

    def _download_parallel(self, url, part, total, report, cancel):
        n = max(2, min(8, len(self.proxies) * 2))
        chunk = (total + n - 1) // n
        chunks = []
        s = 0
        i = 0
        while s < total:
            e = min(total - 1, s + chunk - 1)
            chunks.append((s, e, f"{part}.chunk{i}"))
            s = e + 1
            i += 1
        lock = threading.Lock()
        done = [0]
        errors = []
        stop = threading.Event()

        def worker(idx, cs, ce, cf):
            order = [self.proxies[(idx + k) % len(self.proxies)] for k in range(len(self.proxies))]
            last_err = None
            for p in order:
                if stop.is_set() or (cancel and cancel()):
                    return
                try:
                    if os.path.exists(cf):
                        os.unlink(cf)

                    def on_bytes(nbytes):
                        with lock:
                            done[0] += nbytes
                            report(min(done[0], total))

                    self._download_chunk(url, p, cf, cs, ce, on_bytes, cancel)
                    return
                except Exception as e:
                    last_err = e
                    if os.path.exists(cf):
                        try: os.unlink(cf)
                        except OSError: pass
            stop.set()
            errors.append(last_err or HttpError("кусок не скачан"))

        threads = []
        for idx, (cs, ce, cf) in enumerate(chunks):
            t = threading.Thread(target=worker, args=(idx, cs, ce, cf), daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        if cancel and cancel():
            raise RuntimeError("cancelled")
        if errors:
            raise HttpError(str(errors[0]))
        with open(part, "wb") as out:
            for _, _, cf in chunks:
                try:
                    with open(cf, "rb") as f:
                        shutil_copy = getattr(__import__("shutil"), "copyfileobj")
                        shutil_copy(f, out)
                finally:
                    try: os.unlink(cf)
                    except OSError: pass
