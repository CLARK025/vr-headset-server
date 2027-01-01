"""Integration tests against a real loopback HTTP server. No Pico hardware required."""
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from server import Arena, MODEL, make_server
from simulator import Client

class Clock:
    def __init__(self):
        self.now = 1700000000
    def __call__(self):
        return self.now
    def advance(self, seconds):
        self.now += seconds


class Integration(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.arena = Arena(clock=self.clock)
        self.server = make_server(port=0, arena=self.arena)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.worker.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join(timeout=2)

    def call(self, endpoint, body=None, token=None):
        headers = {}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        req = Request(self.url + endpoint, data=None if body is None else json.dumps(body).encode(), headers=headers)
        try:
            with urlopen(req, timeout=2) as r:
                return r.status, json.load(r)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def op(self, route, body=None):
        return self.call("/api/v1/operator/" + route, body, self.arena.operator_token)

    def client(self, name="Test headset"):
        status, invite = self.op("pair", {"name": name})
        self.assertEqual(status, 200)
        c = Client(self.url)
        c.pair(invite["code"])
        return c

    def snapshot(self):
        status, data = self.op("state")
        self.assertEqual(status, 200)
        return data

    def queue(self, devices, action="start", content="demo"):
        return self.op("command", {"devices": [d.id for d in devices], "action": action, "content": content})

    def test_operator_panel_and_health(self):
        with urlopen(self.url, timeout=2) as response:
            html = response.read().decode()
            self.assertEqual(response.status, 200)
            self.assertIn("Панель оператора", html)
            self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
            self.assertNotIn(self.arena.operator_token, html)
        self.assertEqual(self.call("/health"), (200, {"ok": True, "protocol": 1}))

    def test_auth_required_and_roles_distinct(self):
        self.assertEqual(self.call("/api/v1/operator/state")[0], 401)
        self.assertEqual(self.call("/api/v1/operator/state", token="bad")[0], 401)
        c = self.client()
        self.assertEqual(self.call("/api/v1/operator/state", token=c.token)[0], 401)
        self.assertEqual(self.call("/api/v1/device/poll", {"activity":"idle","battery":None}, self.arena.operator_token)[0], 401)
        self.assertNotIn(c.token, json.dumps(self.snapshot()))

    def test_wrong_model_and_single_use_pairing(self):
        _, invite = self.op("pair", {"name":"Headset 01"})
        payload = {"model": "Quest", "simulated": False, "code": invite["code"]}
        self.assertEqual(self.call("/api/v1/device/pair", payload)[0], 400)
        payload["model"] = MODEL
        self.assertEqual(self.call("/api/v1/device/pair", payload)[0], 200)
        self.assertEqual(self.call("/api/v1/device/pair", payload)[0], 403)

    def test_expired_pairing(self):
        _, invite = self.op("pair", {"name":"Expired"})
        self.clock.advance(601)
        self.assertEqual(self.call("/api/v1/device/pair", {"code":invite["code"],"model":MODEL,"simulated":True})[0], 403)

    def test_group_start_ack_and_stop(self):
        a,b = self.client("A"), self.client("B")
        a.poll(); b.poll()
        status, queued = self.queue([a,b])
        self.assertEqual(status, 200)
        self.assertEqual(queued["queued"],2)
        self.assertEqual(a.poll(),"demo")
        self.assertEqual(b.poll(),"demo")
        a.poll(); b.poll()
        state = self.snapshot()
        self.assertTrue(all(d["activity"]=="demo" and d["last_result"]=="ok" and d["pending"] is None for d in state["devices"]))
        self.assertEqual(self.queue([a,b],"stop",None)[0], 200)
        self.assertEqual(a.poll(),"idle")
        self.assertEqual(b.poll(),"idle")
        a.poll(); b.poll()
        self.assertTrue(all(d["activity"]=="idle" for d in self.snapshot()["devices"]))

    def test_group_is_atomic_when_one_offline(self):
        a,b=self.client("A"),self.client("B")
        self.clock.advance(11)
        a.poll()
        self.assertEqual(self.queue([a,b])[0],409)
        self.assertTrue(all(d["pending"] is None for d in self.snapshot()["devices"]))

    def test_reconnect_drops_old_command(self):
        c=self.client()
        self.assertEqual(self.queue([c])[0],200)
        self.clock.advance(11)
        self.assertEqual(c.poll(),"idle")
        self.assertEqual(self.snapshot()["devices"][0]["last_result"],"expired")
        self.assertEqual(self.queue([c])[0],200)
        self.assertEqual(c.poll(),"demo")

    def test_command_ack_isolated_and_validated(self):
        a,b=self.client("A"),self.client("B")
        self.queue([a,b])
        state=self.snapshot()["devices"]
        aid=next(d["pending"]["id"] for d in state if d["id"]==a.id)
        bid=next(d["pending"]["id"] for d in state if d["id"]==b.id)
        self.assertEqual(self.call("/api/v1/device/poll",{"activity":"idle","battery":None,"ack":{"id":aid,"result":"ok"}},b.token)[0],200)
        self.assertEqual(next(d["pending"]["id"] for d in self.snapshot()["devices"] if d["id"]==b.id),bid)
        self.assertEqual(self.call("/api/v1/device/poll",{"activity":"idle","battery":None,"ack":{"id":bid,"result":"ok"}},b.token)[0],400)

    def test_stop_supersedes_start_and_stale_ack_does_not_clear_stop(self):
        c=self.client()
        self.queue([c])
        self.assertEqual(c.poll(),"demo")
        start_id=c.ack["id"]
        self.assertEqual(self.queue([c],"stop",None)[0],200)
        self.assertNotEqual(self.snapshot()["devices"][0]["pending"]["id"], start_id)
        self.assertEqual(c.poll(),"idle")
        c.poll()
        self.assertIsNone(self.snapshot()["devices"][0]["pending"])

    def test_unknown_content_and_invalid_telemetry_rejected(self):
        c=self.client()
        self.assertEqual(self.queue([c],"start","arbitrary.package")[0],400)
        self.assertEqual(self.call("/api/v1/device/poll",{"activity":"idle","battery":101},c.token)[0],400)
        self.assertEqual(self.call("/api/v1/device/poll",{"activity":"anything","battery":50},c.token)[0],400)
        self.assertIsNone(self.snapshot()["devices"][0]["pending"])

    def test_revocation(self):
        c=self.client()
        self.assertEqual(self.op("revoke",{"id":c.id})[0],200)
        with self.assertRaises(HTTPError) as error:
            c.poll()
        self.assertEqual(error.exception.code,401)

    def test_lan_without_tls_refused(self):
        with self.assertRaises(ValueError):
            make_server(host="0.0.0.0",port=0)
        with self.assertRaises(ValueError):
            Client("http://192.168.1.25:8765")


if __name__ == "__main__":
    unittest.main(verbosity=2)
