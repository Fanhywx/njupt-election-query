#!/usr/bin/env python3
"""One-shot PC-side Cookie refresher for the NJUPT electricity relay.

It briefly enables a local WinINET proxy (current-user setting, no admin),
records JSESSIONID candidates from wxcard.njupt.edu.cn traffic, restores the
proxy, validates a candidate against the school, and POSTs it to the relay's
authenticated /admin/cookie endpoint.

Before running, open the school page in WeChat PC: send this link to
"文件传输助手" and click it:
    http://wxcard.njupt.edu.cn/wechat/url/redirectJkbh.html?jkbh=0014
Then start this script and reload/click the page while it waits. The script
does not open the page by default; the WeChat URL scheme is unreliable here.

Run from the project root:
    python Money-Agent-Say/capture/auto_cookie.py
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import select
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

try:
    import winreg
except ImportError:
    print("This script is for Windows only.")
    sys.exit(2)

TARGET_HOST = "wxcard.njupt.edu.cn"
WX_URL = (
    "weixin://dl/business/webview?url="
    "http%3A%2F%2Fwxcard.njupt.edu.cn%2Fwechat%2Furl%2FredirectJkbh.html%3Fjkbh%3D0014"
)
ADMIN_URL = os.environ.get("BALANCE_ADMIN_URL", "https://relay.example.com/admin/cookie")
PROXY_PORT = int(os.environ.get("BALANCE_CAPTURE_PORT", "18888"))
CAPTURE_SECONDS = float(os.environ.get("BALANCE_CAPTURE_SECONDS", "35"))
INTERNET_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
JSESSIONID_RE = re.compile(r"JSESSIONID=([A-Za-z0-9._-]{8,128})")

_cookie_lock = threading.Lock()
_cookies: list[str] = []
_trace_lock = threading.Lock()
_trace_path = Path(__file__).with_name("auto_cookie_trace.log")


def trace(message: str) -> None:
    try:
        with _trace_lock, _trace_path.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except Exception:
        pass


def record_cookie(value: str) -> None:
    match = JSESSIONID_RE.search(value or "")
    if not match:
        return
    cookie = "JSESSIONID=" + match.group(1)
    with _cookie_lock:
        if cookie not in _cookies:
            _cookies.append(cookie)
            print(f"[capture] candidate {len(_cookies)}", flush=True)


def wininet_refresh() -> None:
    ctypes.windll.wininet.InternetSetOptionW(None, 39, None, 0)
    ctypes.windll.wininet.InternetSetOptionW(None, 37, None, 0)


def read_proxy_settings() -> dict:
    result = {}
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS, 0, winreg.KEY_READ) as key:
        for name in ("ProxyEnable", "ProxyServer", "ProxyOverride", "AutoConfigURL", "AutoDetect"):
            try:
                value, kind = winreg.QueryValueEx(key, name)
                result[name] = (value, kind)
            except FileNotFoundError:
                pass
    return result


def write_proxy_settings(settings: dict) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS, 0, winreg.KEY_SET_VALUE) as key:
        for name, (value, kind) in settings.items():
            winreg.SetValueEx(key, name, 0, kind, value)
    wininet_refresh()


def enable_capture_proxy() -> dict:
    previous = read_proxy_settings()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, f"127.0.0.1:{PROXY_PORT}")
        winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, "<local>")
        try:
            winreg.DeleteValue(key, "AutoConfigURL")
        except FileNotFoundError:
            pass
    wininet_refresh()
    return previous


def restore_proxy_settings(previous: dict) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS, 0, winreg.KEY_SET_VALUE) as key:
        for name in ("ProxyEnable", "ProxyServer", "ProxyOverride", "AutoConfigURL", "AutoDetect"):
            if name in previous:
                value, kind = previous[name]
                winreg.SetValueEx(key, name, 0, kind, value)
            else:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
    wininet_refresh()


def tunnel(src: socket.socket, dst: socket.socket) -> None:
    try:
        while True:
            readable, _, _ = select.select([src, dst], [], [], 60)
            if not readable:
                return
            for sock in readable:
                data = sock.recv(65536)
                if not data:
                    return
                (dst if sock is src else src).sendall(data)
    except Exception:
        return


class ProxyHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        return

    def _target(self):
        if self.path.startswith("http://"):
            parsed = urlsplit(self.path)
            return parsed.hostname or "", parsed.port or 80, (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        return "", 80, self.path

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _forward(self):
        host, port, path = self._target()
        host = host.lower()
        if host:
            trace(f"{self.command} {host}{path}")
        body = self._read_body()
        if host == TARGET_HOST:
            cookie = self.headers.get("Cookie")
            if cookie:
                record_cookie(cookie)
        headers = {}
        for key, value in self.headers.items():
            if key.lower() in ("proxy-connection", "connection", "host", "content-length"):
                continue
            headers[key] = value
        if body:
            headers["Content-Length"] = str(len(body))
        headers["Connection"] = "close"
        try:
            conn = http.client.HTTPConnection(host, port, timeout=35)
            conn.request(self.command, path, body=body if body else None, headers=headers)
            response = conn.getresponse()
            data = response.read()
            conn.close()
        except Exception as exc:
            self.send_error(502, "upstream error")
            return
        if host == TARGET_HOST:
            trace(f"RESP {response.status} {path}")
            for key, value in response.getheaders():
                if key.lower() == "set-cookie":
                    trace("SET-COOKIE captured")
                    record_cookie(value)
        self.send_response(response.status, response.reason)
        for key, value in response.getheaders():
            if key.lower() in ("connection", "transfer-encoding", "content-length"):
                continue
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(data)
        except Exception:
            pass

    def do_GET(self):
        self._forward()

    def do_POST(self):
        self._forward()

    def do_HEAD(self):
        self._forward()

    def do_CONNECT(self):
        trace(f"CONNECT {self.path}")
        host, _, port_text = self.path.partition(":")
        port = int(port_text or 443)
        try:
            dst = socket.create_connection((host, port), timeout=30)
        except Exception as exc:
            self.send_error(502, "connect error")
            return
        self.send_response(200, "Connection Established")
        self.end_headers()
        try:
            tunnel(self.connection, dst)
        finally:
            dst.close()
        self.close_connection = True


class ProxyServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def stop_proxy(server: ProxyServer) -> None:
    try:
        server.shutdown()
        server.server_close()
    except Exception:
        pass


def load_config():
    base = Path(__file__).resolve().parent.parent / "electric-balance-server"
    sys.path.insert(0, str(base))
    import server as relay  # type: ignore
    config_path = base / "config.json"
    cfg = relay.load_config(str(config_path))
    return relay, cfg


def validate(relay, cfg, cookie: str) -> bool:
    import copy
    rooms = relay.configured_rooms(cfg)
    if not rooms:
        return False
    probe = copy.deepcopy(cfg)
    probe["school"]["cookie"] = cookie
    try:
        relay.query_school(probe, rooms[0])
        return True
    except Exception:
        return False


def push(relay, cfg, cookie: str) -> bool:
    raw = json.dumps({"cookie": cookie}, ensure_ascii=False).encode("utf-8")
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(16)
    signature = hmac.new(
        cfg["token"].encode("utf-8"),
        timestamp.encode("ascii") + b"." + nonce.encode("ascii") + b"." + raw,
        hashlib.sha256,
    ).hexdigest()
    request = urllib.request.Request(
        ADMIN_URL,
        data=raw,
        headers={
            "Content-Type": "application/json",
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
            "X-Signature": signature,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8", "replace")
            print(f"[update] {response.status} {payload}")
            return response.status == 200
    except Exception as exc:
        print(f"[update] failed: {exc}")
        return False


def main() -> int:
    relay, cfg = load_config()
    server = ProxyServer(("127.0.0.1", PROXY_PORT), ProxyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    previous = None
    try:
        thread.start()
        previous = enable_capture_proxy()
        print(f"[proxy] local proxy on 127.0.0.1:{PROXY_PORT}; waiting for WeChat electricity page request…", flush=True)
        if os.environ.get("BALANCE_AUTO_OPEN", "0") != "0":
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", f"Start-Process '{WX_URL}'"],
                    check=False,
                    timeout=15,
                )
            except Exception as exc:
                print(f"[open] start failed: {exc}", flush=True)
                os.startfile(WX_URL)
        time.sleep(CAPTURE_SECONDS)
    finally:
        if previous is not None:
            restore_proxy_settings(previous)
        stop_proxy(server)
    with _cookie_lock:
        candidates = list(_cookies)
    print(f"[capture] candidates: {len(candidates)}")
    for cookie in candidates:
        if validate(relay, cfg, cookie):
            print("[validate] valid JSESSIONID found")
            return 0 if push(relay, cfg, cookie) else 1
    print("[validate] no valid JSESSIONID captured")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
