"""Local PICO 4 Ultra operator server. Python 3.10+, standard library only."""
import argparse
import hmac
import ipaddress
import json
import secrets
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MODEL = "PICO 4 Ultra"
CATALOG = {"demo": "Demo interactive"}
PAIR_TTL = 600
COMMAND_TTL = 20
OFFLINE_AFTER = 10
MAX_BODY = 8192
MAX_DEVICES = 32


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Arena:
    def __init__(self, operator_token=None, clock=time.time):
        self.operator_token = operator_token or secrets.token_urlsafe(32)
        self.clock = clock
        self.lock = threading.RLock()
        self.devices = {}
        self.invites = {}
        self.events = []

    def event(self, kind, device=None, detail=None):
        self.events.append(dict(at=self.clock(), kind=kind, device=device, detail=detail))
        self.events = self.events[-100:]

    def sweep(self, now):
        for key in list(self.invites):
            if self.invites[key]["expires_at"] <= now:
                del self.invites[key]
        for dev in self.devices.values():
            cmd = dev["pending"]
            if cmd and (cmd["expires_at"] <= now or now - dev["last_seen"] >= OFFLINE_AFTER):
                dev["pending"] = None
                dev["last_result"] = "expired"
                self.event("command_expired", dev["id"], cmd["id"])

    def authorize_operator(self, token):
        if not hmac.compare_digest(token.encode("utf-8"), self.operator_token.encode("utf-8")):
            raise ApiError(401, "Operator authentication required")

    def get_device(self, token):
        for dev in self.devices.values():
            if hmac.compare_digest(token.encode("utf-8"), dev["token"].encode("utf-8")):
                return dev
        raise ApiError(401, "Device authentication required")

    @staticmethod
    def label(value):
        if not isinstance(value, str) or not 1 <= len(value.strip()) <= 60:
            raise ApiError(400, "Device name must be 1–60 characters")
        return value.strip()

    def create_invite(self, name):
        with self.lock:
            now = self.clock()
            self.sweep(now)
            if len(self.devices) + len(self.invites) >= MAX_DEVICES:
                raise ApiError(409, "Device limit reached")
            code = secrets.token_urlsafe(18)
            self.invites[code] = {"name": self.label(name), "expires_at": now + PAIR_TTL}
            self.event("invite_created", detail=self.invites[code]["name"])
            return {"code": code, "expires_at": now + PAIR_TTL}

    def pair(self, body):
        with self.lock:
            now = self.clock()
            self.sweep(now)
            code = body.get("code")
            if body.get("model") != MODEL:
                raise ApiError(400, "Only PICO 4 Ultra is supported")
            if not isinstance(code, str) or code not in self.invites:
                raise ApiError(403, "Invalid or expired pairing code")
            if type(body.get("simulated")) is not bool:
                raise ApiError(400, "simulated must be true or false")
            invite = self.invites.pop(code)
            device_id = secrets.token_hex(8)
            token = secrets.token_urlsafe(32)
            self.devices[device_id] = dict(
                id=device_id, name=invite["name"], model=MODEL,
                simulated=body["simulated"], token=token,
                last_seen=now, activity="idle", battery=None, pending=None,
                last_result=None, last_ack_id=None)
            self.event("paired", device_id)
            return {"id": device_id, "token": token, "name": invite["name"], "protocol": 1}

    def state(self):
        with self.lock:
            now = self.clock()
            self.sweep(now)
            devices = []
            for dev in self.devices.values():
                item = {key: value for key, value in dev.items() if key != "token"}
                item["online"] = now - dev["last_seen"] < OFFLINE_AFTER
                devices.append(item)
            return {"protocol": 1, "model": MODEL, "catalog": CATALOG,
                    "devices": devices, "events": list(reversed(self.events)), "now": now}

    def command(self, body):
        ids, action, content = body.get("devices"), body.get("action"), body.get("content")
        if not isinstance(ids, list) or not ids or len(ids) > MAX_DEVICES or not all(isinstance(i, str) for i in ids):
            raise ApiError(400, "Select a nonempty list of registered devices")
        if len(set(ids)) != len(ids):
            raise ApiError(400, "Duplicate device IDs")
        if action not in ("start", "stop"):
            raise ApiError(400, "Action must be start or stop")
        if action == "start" and (not isinstance(content, str) or content not in CATALOG):
            raise ApiError(400, "Unknown content ID")
        with self.lock:
            now = self.clock()
            self.sweep(now)
            selected = []
            for device_id in ids:
                dev = self.devices.get(device_id)
                if dev is None:
                    raise ApiError(404, "Device not registered")
                if now - dev["last_seen"] >= OFFLINE_AFTER:
                    raise ApiError(409, "A selected device is offline")
                if dev["pending"] and action != "stop":
                    raise ApiError(409, "A selected device has a pending command")
                selected.append(dev)
            # Validate entire batch before making any change. Stop supersedes a pending start.
            group_id = secrets.token_hex(8)
            for dev in selected:
                if dev["pending"]:
                    self.event("command_superseded", dev["id"], dev["pending"]["id"])
                dev["pending"] = dict(id=secrets.token_hex(12), group=group_id,
                                      action=action, content=content if action == "start" else None,
                                      issued_at=now, expires_at=now + COMMAND_TTL)
                dev["last_result"] = "pending"
                self.event("command_queued", dev["id"], action)
            return {"group": group_id, "queued": len(selected)}

    def poll(self, token, body):
        with self.lock:
            now = self.clock()
            self.sweep(now)
            dev = self.get_device(token)
            activity, battery = body.get("activity"), body.get("battery")
            if activity not in ("idle", "demo"):
                raise ApiError(400, "Invalid activity")
            if battery is not None and (type(battery) is not int or not 0 <= battery <= 100):
                raise ApiError(400, "Battery must be null or an integer from 0 to 100")
            ack = body.get("ack")
            if ack is not None:
                if not isinstance(ack, dict) or not isinstance(ack.get("id"), str) or ack.get("result") not in ("ok", "failed"):
                    raise ApiError(400, "Invalid acknowledgement")
                pending = dev["pending"]
                if pending and ack["id"] == pending["id"]:
                    expected = pending["content"] if pending["action"] == "start" else "idle"
                    if ack["result"] == "ok" and activity != expected:
                        raise ApiError(400, "Acknowledgement disagrees with reported activity")
                    dev["pending"] = None
                    dev["last_ack_id"] = ack["id"]
                    dev["last_result"] = ack["result"]
                    self.event("command_" + ack["result"], dev["id"], ack["id"])
                # Stale/duplicate acks do not clear a newer command.
            dev["activity"] = activity
            dev["battery"] = battery
            dev["last_seen"] = now
            cmd = dev["pending"]
            return {"command": dict(cmd) if cmd else None, "server_time": now}

    def revoke(self, device_id):
        with self.lock:
            if not isinstance(device_id, str) or device_id not in self.devices:
                raise ApiError(404, "Device not registered")
            del self.devices[device_id]
            self.event("revoked", device_id)
            return {"revoked": True}


class Handler(BaseHTTPRequestHandler):
    server_version = "ArenaLocal/0.1"
    protocol_version = "HTTP/1.0"

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    # Avoid logging authorization data, request payloads or pairing codes.
    def log_message(self, fmt, *args):
        return

    @property
    def arena(self):
        return self.server.arena

    def send_payload(self, status, payload, kind="application/json; charset=utf-8"):
        if isinstance(payload, dict):
            payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def is_local(self):
        return ipaddress.ip_address(self.client_address[0]).is_loopback

    def bearer(self):
        raw = self.headers.get("Authorization", "")
        return raw[7:] if raw.startswith("Bearer ") else ""

    def require_operator(self):
        if not self.is_local():
            raise ApiError(403, "Operator endpoints are loopback-only")
        self.arena.authorize_operator(self.bearer())

    def read_body(self):
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "Content-Type must be application/json")
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "Transfer-Encoding is not supported")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            raise ApiError(400, "Invalid content length")
        if not 0 < length <= MAX_BODY:
            raise ApiError(413, "Request body outside size limit")
        try:
            body = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError):
            raise ApiError(400, "Invalid JSON")
        if not isinstance(body, dict):
            raise ApiError(400, "Expected JSON object")
        return body

    def do_GET(self):
        try:
            if self.path == "/":
                if not self.is_local():
                    raise ApiError(403, "Operator panel is loopback-only")
                panel = Path(__file__).with_name("panel.html").read_bytes()
                self.send_payload(200, panel, "text/html; charset=utf-8")
            elif self.path == "/api/v1/operator/state":
                self.require_operator()
                self.send_payload(200, self.arena.state())
            elif self.path == "/health":
                self.send_payload(200, {"ok": True, "protocol": 1})
            else:
                raise ApiError(404, "Not found")
        except ApiError as exc:
            self.send_payload(exc.status, {"error": str(exc)})

    def do_POST(self):
        try:
            if self.path.startswith("/api/v1/operator/"):
                self.require_operator()
            body = self.read_body()
            routes = {
                "/api/v1/operator/pair": lambda: self.arena.create_invite(body.get("name")),
                "/api/v1/operator/command": lambda: self.arena.command(body),
                "/api/v1/operator/revoke": lambda: self.arena.revoke(body.get("id")),
                "/api/v1/device/pair": lambda: self.arena.pair(body),
                "/api/v1/device/poll": lambda: self.arena.poll(self.bearer(), body),
            }
            if self.path not in routes:
                raise ApiError(404, "Not found")
            self.send_payload(200, routes[self.path]())
        except ApiError as exc:
            self.send_payload(exc.status, {"error": str(exc)})


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True


def make_server(host="127.0.0.1", port=8765, arena=None, cert=None, key=None):
    if not ipaddress.ip_address(host).is_loopback and not (cert and key):
        raise ValueError("LAN mode requires --cert and --key (TLS)")
    if bool(cert) != bool(key):
        raise ValueError("Provide both --cert and --key")
    if ipaddress.ip_address(host).version != 4:
        raise ValueError("MVP supports IPv4 only")
    server = LocalServer((host, port), Handler)
    server.arena = arena or Arena()
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="IPv4 bind address. Non-loopback requires TLS.")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--cert", help="PEM server certificate")
    parser.add_argument("--key", help="PEM private key (keep private)")
    args = parser.parse_args()
    server = make_server(args.host, args.port, cert=args.cert, key=args.key)
    scheme = "https" if args.cert else "http"
    print(f"Operator panel: {scheme}://127.0.0.1:{server.server_port}/", flush=True)
    print("Operator session token (paste into panel; do not share):", server.arena.operator_token, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
