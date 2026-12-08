import io
import json
import unittest
from http.cookies import SimpleCookie
from wsgiref.util import setup_testing_defaults

from stocksync.http import Application
from stocksync.sessions import COOKIE, WRITE_LIMIT, Sessions


HOST = "stocksync-demo.onrender.com"
ORIGIN = "https://" + HOST


class PublicTests(unittest.TestCase):
    def setUp(self):
        self.time = 0
        self.pool = Sessions(60, max_sessions=2, idle=1800, clock=lambda: self.time)
        self.addCleanup(self.pool.close)
        self.app = Application(sessions=self.pool, hostname=HOST)

    def call(self, path, *, payload=None, cookie="", origin=ORIGIN, host=HOST, panel=True, **extra):
        method = "POST" if payload is not None else "GET"
        environ = {}
        setup_testing_defaults(environ)
        body = json.dumps(payload).encode() if payload is not None else b""
        environ.update(REQUEST_METHOD=method, PATH_INFO=path, HTTP_COOKIE=cookie, HTTP_HOST=host,
                       CONTENT_TYPE="application/json", CONTENT_LENGTH=str(len(body)), **extra)
        environ["wsgi.input"] = io.BytesIO(body)
        if origin is not None:
            environ["HTTP_ORIGIN"] = origin
        if panel:
            environ["HTTP_X_STOCKSYNC"] = "1"
        response = []
        data = b"".join(self.app(environ, lambda status, headers: response.extend([status, dict(headers)])))
        return int(response[0].split()[0]), response[1], json.loads(data)

    def open_session(self, *, cookie=""):
        status, headers, state = self.call("/api/state", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertTrue(state["public"])
        return headers["Set-Cookie"].split(";", 1)[0], headers, state

    def test_isolation_for_fields_actions_and_history(self):
        first, headers, _ = self.open_session()
        second, _, _ = self.open_session()
        self.assertNotEqual(first, second)
        c = SimpleCookie(headers["Set-Cookie"])[COOKIE]
        self.assertTrue(c["secure"] and c["httponly"])
        self.assertEqual((c["samesite"], c["path"], c["domain"]), ("Strict", "/", ""))
        self.assertEqual(headers["Cache-Control"], "no-store")
        for path, payload in (("/api/scenario", {"scenario": "retry"}), ("/api/automatic", {"enabled": False}),
                              ("/api/stock", {"sku": "OR-101", "quantity": 97}), ("/api/sync", {})):
            self.assertEqual(self.call(path, payload=payload, cookie=first)[0], 200)
        self.assertEqual(self.call("/api/runs/1", cookie=first)[2]["status"], "success")
        self.assertEqual(self.call("/api/runs/1", cookie=second)[0], 404)
        _, _, main = self.call("/api/state", cookie=first)
        _, _, guest = self.call("/api/state", cookie=second)
        self.assertEqual((main["settings"]["scenario"], main["settings"]["automatic"]), ("retry", 0))
        self.assertEqual((guest["settings"]["scenario"], guest["settings"]["automatic"], guest["runs"]),
                         ("normal", 1, []))
        self.assertEqual((main["stock"][0]["market"], guest["stock"][0]["market"]), (97, 36))

    def test_untrusted_origins_and_hosts_cannot_use_a_session(self):
        cookie, _, _ = self.open_session()
        for origin in (None, "null", "http://" + HOST, "https://other.invalid"):
            self.assertEqual(self.call("/api/sync", payload={}, cookie=cookie, origin=origin)[0], 403)
        self.assertEqual(self.call("/api/state", host="other.invalid", HTTP_X_FORWARDED_HOST=HOST)[0], 403)
        self.assertEqual(self.call("/api/state", origin=None, HTTP_SEC_FETCH_SITE="cross-site")[0], 403)
        self.assertEqual(self.call("/api/state", origin=None, panel=False)[0], 401)
        self.assertEqual(len(self.pool.visitors), 1)
        self.assertEqual(self.call("/api/state", cookie=cookie)[2]["runs"], [])

    def test_only_readiness_works_without_render_host(self):
        status, headers, data = self.call("/healthz", host="internal.invalid", origin=None)
        self.assertEqual((status, data, len(self.pool.visitors)), (200, {"ok": True}, 0))
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(self.call("/api/state", host="internal.invalid", origin=None)[0], 403)

    def test_session_limit_and_expiry_do_not_reuse_supplied_cookie(self):
        bogus = COOKIE + "=" + "A" * 43
        first, _, _ = self.open_session(cookie=bogus)
        self.assertNotEqual(bogus, first)
        self.assertEqual(self.call("/api/sync", payload={}, cookie=bogus)[0], 401)
        self.open_session()
        status, headers, _ = self.call("/api/state")
        self.assertEqual((status, headers["Retry-After"]), (503, "60"))
        self.time += 1800
        replacement, _, state = self.open_session(cookie=first)
        self.assertNotEqual(first, replacement)
        self.assertEqual(state["runs"], [])
        self.assertEqual(self.call("/api/sync", payload={}, cookie=first)[0], 401)

    def test_request_limits_apply_per_session(self):
        first, _, _ = self.open_session()
        second, _, _ = self.open_session()
        for _ in range(WRITE_LIMIT):
            self.assertEqual(self.call("/api/sync", payload={}, cookie=first)[0], 200)
        status, headers, _ = self.call("/api/sync", payload={}, cookie=first)
        self.assertEqual((status, headers["Retry-After"]), (429, "60"))
        self.assertEqual(self.call("/api/sync", payload={}, cookie=second)[0], 200)
        self.time += 60
        self.assertEqual(self.call("/api/sync", payload={}, cookie=first)[0], 200)

    def test_timers_respect_each_visitor_settings(self):
        first, _, _ = self.open_session()
        second, _, _ = self.open_session()
        self.assertEqual(self.call("/api/automatic", payload={"enabled": False}, cookie=second)[0], 200)
        self.time = 60
        for cookie in (first, second):
            with self.pool.visit(cookie.split("=", 1)[1]) as (visitor, _):
                visitor.engine.tick()
        first_runs = self.call("/api/state", cookie=first)[2]["runs"]
        second_runs = self.call("/api/state", cookie=second)[2]["runs"]
        self.assertEqual([(r["trigger"], r["updated"]) for r in first_runs], [("timer", 5)])
        self.assertEqual(second_runs, [])

    def test_history_is_bounded_and_new_process_gets_fresh_data(self):
        first, _, _ = self.open_session()
        with self.pool.visit(first.split("=", 1)[1]) as (visitor, _):
            db = visitor.engine.store
            with db.session() as conn:
                self.assertEqual(conn.execute("PRAGMA database_list").fetchone()[2], "")
            for _ in range(56):
                visitor.engine.run("manual")
            self.assertEqual(len(db.state()["runs"]), 50)
            self.assertIsNone(db.run(1))
            self.assertEqual(db.state()["runs"][0]["id"], 56)
            with db.session() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM results").fetchone()[0], 50 * 8)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM applied").fetchone()[0], 0)
        self.pool = Sessions(60)
        self.addCleanup(self.pool.close)
        self.app = Application(sessions=self.pool, hostname=HOST)
        new, _, state = self.open_session(cookie=first)
        self.assertNotEqual(new, first)
        self.assertEqual((state["runs"], state["stock"][0]["market"]), ([], 36))
