"""Opt-in simulated PICO 4 Ultra client. Executes only its own Demo state."""
import argparse
import getpass
import json
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from server import MODEL


class Client:
    def __init__(self, base_url, ca=None, simulated=True):
        parsed = urlparse(base_url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("Use a server base URL")
        if parsed.scheme == "http" and parsed.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError("Non-loopback HTTP is forbidden; configure TLS")
        self.base = base_url.rstrip("/")
        self.context = ssl.create_default_context(cafile=ca)
        self.simulated = simulated
        self.token = ""
        self.id = ""
        self.activity = "idle"
        self.ack = None
        self.last_id = None
        self.last_poll = time.monotonic()

    def call(self, endpoint, body, authenticated=True):
        headers = {"Content-Type": "application/json"}
        if authenticated:
            headers["Authorization"] = "Bearer " + self.token
        req = Request(self.base + "/api/v1/device/" + endpoint,
                      data=json.dumps(body).encode(), headers=headers)
        with urlopen(req, timeout=5, context=self.context) as response:
            return json.load(response)

    def pair(self, code):
        result = self.call("pair", {"code": code, "model": MODEL, "simulated": self.simulated}, False)
        self.token, self.id = result["token"], result["id"]
        return result

    def safe_idle(self):
        self.activity = "idle"
        self.ack = None
        self.last_id = None

    def poll(self):
        # If connectivity was lost, fail closed locally. Only a fresh command can launch Demo.
        if time.monotonic() - self.last_poll >= 10:
            self.safe_idle()
        response = self.call("poll", {"activity": self.activity, "battery": 85, "ack": self.ack})
        self.last_poll = time.monotonic()
        self.ack = None
        command = response["command"]
        if command and command["id"] != self.last_id:
            self.last_id = command["id"]
            action, content = command["action"], command["content"]
            ok = True
            if command["expires_at"] <= response["server_time"]:
                ok = False
            elif action == "start" and content == "demo":
                self.activity = "demo"
            elif action == "stop":
                self.activity = "idle"
            else:
                ok = False
            self.ack = {"id": command["id"], "result": "ok" if ok else "failed"}
        return self.activity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8765")
    parser.add_argument("--ca", help="Trusted CA PEM for TLS (optional)")
    args = parser.parse_args()
    client = Client(args.url, args.ca)
    invite = getpass.getpass("One-time pairing code: ")
    result = client.pair(invite)
    print(f"Simulated {MODEL} paired: {result['name']} ({client.id})", flush=True)
    previous = None
    try:
        while True:
            try:
                status = client.poll()
                if status != previous:
                    print("Activity:", status, flush=True)
                    previous = status
            except HTTPError as exc:
                if exc.code == 401:
                    client.safe_idle()
                    print("Authorization revoked; reconnect using a new code")
                    break
                print("HTTP error:", exc.code)
            except (URLError, TimeoutError, OSError):
                if time.monotonic() - client.last_poll >= 10:
                    client.safe_idle()
                print("Connection failed; local activity:", client.activity, flush=True)
            time.sleep(1)
    except KeyboardInterrupt:
        client.safe_idle()


if __name__ == "__main__":
    main()
