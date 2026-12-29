import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import account_setup_web as web


class FakeSetup:
    def __init__(self, owner_id):
        self.owner_id = owner_id

    def start(self, api_id, api_hash, phone):
        assert api_hash == "secret-hash"
        return {"stage": "code"}

    def submit_code(self, code):
        return {"stage": "password"} if code == "12345" else (_ for _ in ()).throw(ValueError("bad"))

    def submit_password(self, password):
        return {"stage": "done"}

    def close(self):
        pass


class SetupWebTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = [1000.0]
        self.store = web.SetupStore(Path(self.tmp.name) / "link.json", clock=lambda: self.clock[0])
        self.token = self.store.issue(request_id="r1", owner_id=1001)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(self.store, FakeSetup))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/setup/{self.token}"

    def tearDown(self):
        self.server.shutdown()
        self.tmp.cleanup()

    def post(self, payload):
        req = urllib.request.Request(
            self.base, data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json", "X-Setup-CSRF": self.token})
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_token_hash_only_expiry_and_single_use(self):
        raw = Path(self.tmp.name, "link.json").read_text()
        self.assertNotIn(self.token, raw)
        self.assertIn("api_id", urllib.request.urlopen(self.base).read().decode())
        self.assertEqual(self.post({"stage": "credentials", "api_id": 1, "api_hash": "secret-hash", "phone": "+10000000000"})[1], {"stage": "code"})
        self.assertEqual(self.post({"stage": "code", "code": "12345"})[1], {"stage": "password"})
        self.assertEqual(self.post({"stage": "password", "password": "pw"})[1], {"stage": "done"})
        self.assertEqual(self.store.load()["status"], "completed")
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(self.base)

    def test_attempt_limit_and_expiry(self):
        for _ in range(web.MAX_ATTEMPTS):
            self.post({"stage": "credentials", "api_id": 1, "api_hash": "wrong", "phone": "+10000000000"})
        self.assertEqual(self.store.load()["status"], "invalidated")
        token = self.store.issue(request_id="r2", owner_id=1001)
        self.clock[0] += web.TOKEN_TTL_SECONDS + 1
        self.assertIsNone(self.store.valid(token))

    def test_no_secret_in_state(self):
        self.post({"stage": "credentials", "api_id": 1, "api_hash": "secret-hash", "phone": "+10000000000"})
        self.assertNotIn("secret-hash", Path(self.tmp.name, "link.json").read_text())


if __name__ == "__main__":
    unittest.main()
