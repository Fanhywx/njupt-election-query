#!/usr/bin/env python3
"""Read-only NJUPT dorm electricity balance relay for QQ Agent.

The school's WeChat page uses a session cookie.  Keep that cookie and the
room identifiers on this server, expose one token-protected JSON endpoint,
and never offer payment/top-up operations.

Run:
    python server.py --config config.json --host 127.0.0.1 --port 8787

Endpoint:
    POST /electricity/balance
    Authorization: Bearer <token>
    Content-Type: application/json
    {}  (or optional campus/building/floor/room strings)

Response:
    {"remainingElectricity":"203.17","unit":"元","room":"...","status":"未缴费", ...}
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

SCHOOL_URL = "http://wxcard.njupt.edu.cn/wechat/basicQuery/queryElecRoomInfo.html"
BALANCE_RE = re.compile(r"当前房间余额为\s*(-?\d+(?:\.\d+)?)\s*(元|度)")
STATUS_RE = re.compile(r"订单状态为\[([^\]]+)\]")
CONFIG_PATH: Optional[str] = None
_COOKIE_UPDATE_LOCK = threading.Lock()


class ConfigError(Exception):
    pass


def load_config(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not isinstance(cfg, dict):
        raise ConfigError("config must be a JSON object")
    return cfg


def normalize_session_cookie(value: Any) -> str:
    """Accept a full Set-Cookie header or a bare JSESSIONID pair."""
    if not isinstance(value, str):
        raise ConfigError("cookie must be a string")
    value = value.strip()
    if not value or "\r" in value or "\n" in value or len(value) > 4096:
        raise ConfigError("cookie is empty or malformed")
    match = re.search(r"JSESSIONID=([A-Za-z0-9._-]{8,128})", value)
    if not match:
        raise ConfigError("cookie does not contain JSESSIONID")
    return "JSESSIONID=" + match.group(1)


def session_cookie_from_headers(headers: Any) -> Optional[str]:
    """Return the newest JSESSIONID in response Set-Cookie headers, if any."""
    found: Optional[str] = None
    for value in headers.get_all("Set-Cookie") or []:
        try:
            candidate = normalize_session_cookie(value)
        except ConfigError:
            continue
        found = candidate
    return found


def maybe_update_session_cookie(cfg: Dict[str, Any], headers: Any) -> bool:
    """Persist a rotated session cookie supplied by a successful school query.

    Some deployments rotate JSESSIONID while serving an authenticated response.
    Only call this after the response has been parsed as a successful balance
    query, so an anonymous error-page cookie cannot overwrite the live session.
    """
    cookie = session_cookie_from_headers(headers)
    if not cookie:
        return False
    school = cfg.get("school")
    if not isinstance(school, dict) or school.get("cookie") == cookie:
        return False
    path = CONFIG_PATH
    if not path:
        return False
    with _COOKIE_UPDATE_LOCK:
        if school.get("cookie") == cookie:
            return False
        try:
            save_config_cookie(path, cfg, cookie)
        except Exception as exc:
            print(f"cookie update failed: {exc}", file=sys.stderr)
            return False
    print("school session cookie updated from Set-Cookie", file=sys.stderr)
    return True


def save_config_cookie(path: str, cfg: Dict[str, Any], cookie: str) -> None:
    """Persist a new school session cookie atomically."""
    target = Path(path)
    document = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ConfigError("config must be a JSON object")
    school = document.get("school")
    if not isinstance(school, dict):
        raise ConfigError("missing setting: school")
    school["cookie"] = cookie
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)
    live_school = cfg.get("school")
    if isinstance(live_school, dict):
        live_school["cookie"] = cookie


def text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"missing or empty setting: {name}")
    if any(ch in value for ch in "\r\n"):
        raise ConfigError(f"setting contains a newline: {name}")
    return value.strip()


def configured_rooms(cfg: Dict[str, Any]) -> list:
    school = cfg.get("school")
    if not isinstance(school, dict):
        raise ConfigError("missing setting: school")
    rooms = school.get("rooms")
    if isinstance(rooms, list) and rooms:
        out = []
        for item in rooms:
            if not isinstance(item, dict):
                raise ConfigError("school.rooms entries must be objects")
            if not item.get("roomid") or not item.get("room"):
                raise ConfigError("school.rooms entry is missing roomid or room")
            out.append(item)
        return out
    room = school.get("room")
    if isinstance(room, dict) and room.get("roomid"):
        return [{"id": "room", "label": str(room.get("room") or ""), **room}]
    raise ConfigError("school.rooms is missing")


def school_fields(cfg: Dict[str, Any], room_cfg: Dict[str, Any]) -> tuple:
    """Return the form fields expected by queryElecRoomInfo.html."""
    school = cfg.get("school")
    if not isinstance(school, dict):
        raise ConfigError("missing setting: school")
    cookie = text(school.get("cookie"), "school.cookie")
    aid = text(school.get("aid"), "school.aid")

    building = school.get("building")
    floor = school.get("floor")
    area = school.get("area", {"area": "", "areaname": ""})
    for name, value in (("building", building), ("floor", floor)):
        if not isinstance(value, dict):
            raise ConfigError(f"school.{name} must be an object")
        if not value.get("buildingid" if name == "building" else "floorid"):
            raise ConfigError(f"school.{name} is missing its id")
    if not room_cfg.get("roomid") or not room_cfg.get("room"):
        raise ConfigError("school room is missing roomid or room")

    return {
        "aid": aid,
        "area": json.dumps(area, ensure_ascii=False, separators=(",", ":")),
        "building": json.dumps(building, ensure_ascii=False, separators=(",", ":")),
        "floor": json.dumps(floor, ensure_ascii=False, separators=(",", ":")),
        "room": json.dumps(
            {"roomid": room_cfg["roomid"], "room": room_cfg["room"]},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }, cookie


def query_school(
    cfg: Dict[str, Any], room_cfg: Dict[str, Any]
) -> Dict[str, Any]:
    fields, cookie = school_fields(cfg, room_cfg)
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        SCHOOL_URL,
        data=data,
        headers={
            "Cookie": cookie,
            "User-Agent": "Mozilla/5.0 (compatible; NJUPT-Balance-Relay/1.0)",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(cfg.get("schoolTimeoutSec", 12))) as resp:
            response_headers = resp.headers
            raw = resp.read(256 * 1024)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"school HTTP {exc.code}") from exc
    except Exception as exc:  # network, DNS, timeout
        raise RuntimeError("school request failed") from exc

    try:
        body = json.loads(raw.decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise RuntimeError("school returned non-JSON") from exc

    retcode = str(body.get("retcode", ""))
    if retcode == "91001":
        raise PermissionError("学校会话已过期，请重新授权")
    message = body.get("errmsg")
    if not isinstance(message, str):
        message = ""
    match = BALANCE_RE.search(message)
    if not match:
        raise RuntimeError("school response has no recognizable balance")
    amount = match.group(1)
    unit = match.group(2)
    # Only rotate after a recognized balance response.  An unauthenticated
    # error page may set a fresh JSESSIONID; that must not overwrite our live
    # school session.
    maybe_update_session_cookie(cfg, response_headers)
    status_match = STATUS_RE.search(message)
    return {
        "id": str(room_cfg.get("id") or room_cfg.get("roomid") or "room"),
        "label": str(room_cfg.get("label") or room_cfg.get("room") or ""),
        "remainingElectricity": amount,
        "unit": unit,
        "room": str(room_cfg.get("room") or ""),
        "status": status_match.group(1) if status_match else "",
        "message": message,
        "retcode": retcode,
        "checkedAt": int(time.time()),
    }


def query_all(cfg: Dict[str, Any]) -> list:
    rooms = configured_rooms(cfg)
    if len(rooms) == 1:
        return [query_school(cfg, rooms[0])]
    # The school endpoint is slow (often >10s).  Query configured rooms in
    # parallel so the background cache refresh does not queue behind 13s x N.
    with ThreadPoolExecutor(max_workers=min(4, len(rooms))) as pool:
        return list(pool.map(lambda room: query_school(cfg, room), rooms))


class BalanceCache:
    """Keep the last good answer so a slow school query never hits the tunnel.

    The school endpoint takes several seconds.  Some free HTTPS tunnels close a
    request after about six seconds, so the HTTP handler must return from cache
    immediately.  A background thread refreshes at a fixed interval and keeps
    serving the last answer through a transient school failure.
    """

    def __init__(self, config: Dict[str, Any], interval_sec: float = 20.0) -> None:
        self.config = config
        self.interval_sec = max(5.0, float(interval_sec))
        self._lock = threading.Lock()
        self._results: Optional[list] = None
        self._checked_at = 0.0
        self._error: Optional[str] = None
        self._error_kind: Optional[str] = None
        self._error_at = 0.0
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        # First fetch before listening, so a freshly started service is usable
        # on the very first plugin request.
        self.refresh()
        self._thread = threading.Thread(target=self._run, name="balance-refresh", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            time.sleep(self.interval_sec)
            self.refresh()

    def refresh(self) -> None:
        try:
            results = query_all(self.config)
        except PermissionError as exc:
            with self._lock:
                self._error = str(exc)
                self._error_kind = "permission"
                self._error_at = time.time()
        except Exception as exc:  # transient network / school error
            with self._lock:
                self._error = str(exc)
                self._error_kind = "transient"
                self._error_at = time.time()
        else:
            with self._lock:
                self._results = results
                self._checked_at = time.time()
                self._error = None
                self._error_kind = None
                self._error_at = 0.0

    def get(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            if self._results is not None:
                rooms = [dict(item) for item in self._results]
                age = max(0, int(now - self._checked_at))
                out: Dict[str, Any] = {
                    "rooms": rooms,
                    "checkedAt": int(self._checked_at),
                    "readAt": int(now),
                    "cacheAgeSec": age,
                    "live": self._error is None,
                    "stale": self._error is not None,
                    "sessionExpired": self._error_kind == "permission",
                }
                if self._error:
                    out["lastError"] = self._error
                if rooms:
                    # keep the old single-room fields for older plugin builds
                    first = rooms[0]
                    for key in ("remainingElectricity", "unit", "room",
                                "status", "message", "retcode"):
                        out[key] = first.get(key)
                return out
            if self._error_kind == "permission":
                raise PermissionError(self._error or "学校会话已过期，请重新授权")
            if self._error:
                raise RuntimeError(self._error)
        raise RuntimeError("服务正在获取学校数据，请稍后再试")

    def status(self) -> Dict[str, Any]:
        with self._lock:
            now = time.time()
            return {
                "cacheReady": self._results is not None,
                "cacheAgeSec": max(0, int(now - self._checked_at)) if self._checked_at else None,
                "refreshIntervalSec": self.interval_sec,
                "sessionExpired": self._error_kind == "permission",
                "lastError": self._error,
            }


class Handler(BaseHTTPRequestHandler):
    server_version = "NJUPTBalanceRelay/1.0"
    config: Dict[str, Any] = {}
    config_path: str = ""
    cache: Optional[BalanceCache] = None
    _nonce_lock = threading.Lock()
    _nonces: Dict[str, float] = {}

    def log_message(self, fmt: str, *args: Any) -> None:
        # Avoid logging Authorization headers or request bodies.
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _authorized(self, raw: bytes) -> bool:
        expected = self.config.get("token")
        if not isinstance(expected, str) or not expected:
            return False
        if self.headers.get("Authorization", "") == f"Bearer {expected}":
            return True
        # HTTP relay (relay.example.com) uses an HMAC signature instead of sending
        # the bearer token over plain HTTP.  HTTPS stays on the simpler header.
        timestamp = self.headers.get("X-Timestamp", "").strip()
        nonce = self.headers.get("X-Nonce", "").strip()
        signature = self.headers.get("X-Signature", "").strip()
        if not timestamp or not nonce or not signature:
            return False
        if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", nonce):
            return False
        if not re.fullmatch(r"[0-9a-fA-F]{64}", signature):
            return False
        try:
            ts = int(timestamp)
        except ValueError:
            return False
        now = time.time()
        if abs(now - ts) > 300:
            return False
        message = timestamp.encode("ascii") + b"." + nonce.encode("ascii") + b"." + raw
        want = hmac.new(expected.encode("utf-8"), message, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature.lower(), want):
            return False
        with self._nonce_lock:
            for key, seen_at in list(self._nonces.items()):
                if now - seen_at > 600:
                    del self._nonces[key]
            if nonce in self._nonces:
                return False
            self._nonces[nonce] = now
        return True

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/health":
            payload: Dict[str, Any] = {"ok": True, "service": "njupt-electric-balance"}
            if self.cache is not None:
                payload.update(self.cache.status())
            self._send(200, payload)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = self.path.rstrip("/")
        if path not in ("/electricity/balance", "/admin/cookie"):
            self._send(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length > 16 * 1024:
            self._send(413, {"error": "request body too large"})
            return
        raw = self.rfile.read(length) if length else b"{}"
        if not self._authorized(raw):
            self._send(401, {"error": "unauthorized"})
            return
        try:
            body = json.loads(raw.decode("utf-8"))
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            self._send(400, {"error": "invalid JSON body"})
            return
        if path == "/admin/cookie":
            try:
                cookie = normalize_session_cookie(body.get("cookie"))
                if not self.config_path:
                    raise ConfigError("config path is not configured")
                save_config_cookie(self.config_path, self.config, cookie)
            except ConfigError as exc:
                self._send(400, {"error": str(exc)})
                return
            except Exception:
                self._send(500, {"error": "could not save cookie"})
                return
            if self.cache is not None:
                threading.Thread(target=self.cache.refresh, name="cookie-refresh", daemon=True).start()
            self._send(200, {"ok": True, "cookieUpdated": True, "refreshStarted": True})
            return
        try:
            if self.cache is not None:
                result = self.cache.get()
            else:
                rooms = query_all(self.config)
                now = time.time()
                result = {
                    "rooms": rooms,
                    "checkedAt": int(now),
                    "readAt": int(now),
                    "cacheAgeSec": 0,
                    "live": True,
                    "stale": False,
                    "sessionExpired": False,
                }
        except PermissionError as exc:
            self._send(401, {"error": str(exc), "sessionExpired": True})
        except ConfigError as exc:
            self._send(500, {"error": f"server config error: {exc}"})
        except RuntimeError as exc:
            self._send(502, {"error": str(exc)})
        except Exception:
            self._send(500, {"error": "internal error"})
        else:
            self._send(200, result)


def main() -> int:
    global CONFIG_PATH
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).with_name("config.json")))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--check", action="store_true", help="query school once and exit")
    args = ap.parse_args()
    try:
        cfg = load_config(args.config)
    except Exception as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    CONFIG_PATH = str(Path(args.config).resolve())
    if args.check:
        try:
            print(json.dumps({"rooms": query_all(cfg)}, ensure_ascii=False))
            return 0
        except Exception as exc:
            print(f"check failed: {exc}", file=sys.stderr)
            return 1
    Handler.config = cfg
    Handler.config_path = CONFIG_PATH
    cache = BalanceCache(cfg, float(cfg.get("refreshIntervalSec", 20)))
    Handler.cache = cache
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    # Bind first: /health is reachable immediately while the first school
    # refresh warms in the background.  A slow school must not make the relay
    # process look dead and block restarts due to an occupied port.
    threading.Thread(target=cache.start, name="balance-warm", daemon=True).start()
    print("warming cache...", flush=True)
    print(f"listening http://{args.host}:{args.port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
