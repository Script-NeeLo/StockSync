import json
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path

from stocksync.__main__ import create_server
from stocksync.engine import Engine
from stocksync.store import Store


class HTTPTests(unittest.TestCase):
    def setUp(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "http.sqlite"
        self.server = self.enterContext(create_server(Engine(Store(path), sleep=lambda _: None), 0))
        worker = threading.Thread(target=self.server.serve_forever)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.server.shutdown)

    def call(self, method, route, payload=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            connection.request(method, route, body=json.dumps(payload) if payload is not None else None,
                               headers={"Content-Type": "application/json", **(headers or {})})
            reply = connection.getresponse()
            return reply.status, reply.read()
        finally:
            connection.close()

    def test_dashboard_and_manual_sync(self):
        self.assertIn(b"StockSync", self.call("GET", "/")[1])
        self.assertEqual(self.call("GET", "/style.css")[0], 200)
        self.assertEqual(self.call("GET", "/app.js")[0], 200)
        code, body = self.call("POST", "/api/sync", {})
        self.assertEqual(code, 200)
        run = json.loads(body)["run"]
        detail = json.loads(self.call("GET", f"/api/runs/{run}")[1])
        self.assertEqual(detail["status"], "success")
        self.assertEqual(len(detail["items"]), 8)

    def test_origin_security_and_input_validation(self):
        self.assertEqual(self.call("POST", "/api/sync", {}, {"Origin": "http://other.invalid"})[0], 403)
        self.assertEqual(self.call("GET", "/api/state", headers={"Host": "other.invalid"})[0], 403)
        self.assertEqual(self.call("POST", "/api/scenario", {"scenario": ["invalid"]})[0], 400)
        self.assertEqual(self.call("POST", "/api/automatic", {"enabled": "false"})[0], 400)
        self.assertEqual(self.call("POST", "/api/stock", {"sku": "OR-101", "quantity": True})[0], 400)
        self.assertEqual(self.call("POST", "/api/stock", {"sku": "missing", "quantity": 0})[0], 400)
        self.assertEqual(self.call("GET", "/api/runs/0")[0], 404)
        self.assertEqual(self.call("GET", "/../store.py")[0], 404)
        self.assertEqual(json.loads(self.call("GET", "/api/state")[1])["runs"], [])
