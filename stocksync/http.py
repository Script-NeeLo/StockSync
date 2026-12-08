import json
import logging
import re
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
from pathlib import Path

from .engine import Busy
from .fixtures import SCENARIOS
from .sessions import COOKIE, SessionsFull


WEB = Path(__file__).with_name("web")
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}
POLICY = "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
BODY_LIMIT = 2048
MUTATIONS = {"/api/sync", "/api/scenario", "/api/automatic", "/api/stock"}
RUN_PATH = re.compile(r"/api/runs/([1-9][0-9]{0,17})")


def cookie_token(header):
    cookies = SimpleCookie()
    try:
        cookies.load(header)
    except CookieError:
        return ""
    if COOKIE in cookies:
        return cookies[COOKIE].value
    return ""


class Application:
    def __init__(self, *, engine=None, sessions=None, hostname=None):
        self.engine = engine
        self.sessions = sessions
        self.hostname = hostname

    def __call__(self, environ, start_response):
        public = self.sessions is not None
        method, path = environ["REQUEST_METHOD"], environ["PATH_INFO"]
        headers = [("Cache-Control", "no-store"), ("Content-Security-Policy", POLICY),
                   ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")]
        if public:
            headers.append(("Strict-Transport-Security", "max-age=31536000"))
            if path.startswith("/api/"):
                headers.append(("Vary", "Cookie"))

        def send(status, value, mime="application/json"):
            data = json.dumps(value, ensure_ascii=False).encode() if mime == "application/json" else value
            start_response(f"{status} {HTTPStatus(status).phrase}", [
                *headers, ("Content-Type", mime + "; charset=utf-8"), ("Content-Length", str(len(data)))])
            return [b"" if method == "HEAD" else data]

        if path == "/healthz" and method in ("GET", "HEAD"):
            return send(200, {"ok": True})

        host = environ.get("HTTP_HOST", "").lower()
        port = environ.get("SERVER_PORT")
        allowed = {self.hostname, self.hostname + ":443"} if public else {f"127.0.0.1:{port}", f"localhost:{port}"}
        if host not in allowed:
            return send(403, {"error": "Запрос отклонён."})
        if method in ("GET", "HEAD") and path in STATIC:
            file, mime = STATIC[path]
            return send(200, (WEB / file).read_bytes(), mime)

        run = RUN_PATH.fullmatch(path)
        if not (path == "/api/state" or run or path in MUTATIONS):
            return send(404, {"error": "Страница не найдена."})
        verb = "POST" if path in MUTATIONS else "GET"
        if method != verb:
            headers.append(("Allow", verb))
            return send(405, {"error": "Метод не поддерживается."})
        expected_origin = "https://" + self.hostname if public else "http://" + host
        origin = environ.get("HTTP_ORIGIN")
        if (origin is not None and origin != expected_origin) or (public and verb == "POST" and not origin):
            return send(403, {"error": "Запрос отклонён."})
        if public and environ.get("HTTP_SEC_FETCH_SITE") not in (None, "same-origin", "none"):
            return send(403, {"error": "Запрос отклонён."})
        if verb == "POST" and environ.get("CONTENT_TYPE", "").split(";", 1)[0].strip().lower() != "application/json":
            return send(415, {"error": "Ожидается тело JSON."})

        try:
            payload = self.read_body(environ) if verb == "POST" else None
            if not public:
                status, result = self.dispatch(self.engine, path, run, payload)
                return send(status, result)
            # Только запрос панели может создать сессию. Запись всегда требует существующую cookie.
            create = path == "/api/state" and environ.get("HTTP_X_STOCKSYNC") == "1"
            with self.sessions.visit(cookie_token(environ.get("HTTP_COOKIE", "")), create=create) as (visitor, issued):
                if visitor is None:
                    if run:
                        return send(404, {"error": "Проход не найден."})
                    return send(401, {"error": "Сессия истекла. Обновите страницу."})
                if verb == "POST" and not self.sessions.allow_write(visitor):
                    headers.append(("Retry-After", "60"))
                    return send(429, {"error": "Слишком много операций. Повторите через минуту."})
                status, result = self.dispatch(visitor.engine, path, run, payload)
                if issued:
                    headers.append(("Set-Cookie", f"{COOKIE}={issued}; Secure; HttpOnly; SameSite=Strict; Path=/"))
                return send(status, result)
        except SessionsFull:
            headers.append(("Retry-After", "60"))
            return send(503, {"error": "Все места демонстрации заняты. Повторите через минуту."})
        except Busy as exc:
            return send(409, {"error": str(exc)})
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return send(400, {"error": "Проверьте синтаксис JSON."})
        except ValueError as exc:
            return send(400, {"error": str(exc)})
        except Exception:
            logging.exception("Ошибка обработки запроса")
            return send(500, {"error": "Операция прервана. Откройте историю для сверки."})

    @staticmethod
    def read_body(environ):
        size = int(environ.get("CONTENT_LENGTH") or "0")
        if not 1 <= size <= BODY_LIMIT:
            raise ValueError("Недопустимый размер запроса.")
        payload = json.loads(environ["wsgi.input"].read(size))
        if not isinstance(payload, dict):
            raise ValueError("Ожидается объект JSON.")
        return payload

    def dispatch(self, engine, path, run, payload):
        if path == "/api/state":
            state = engine.store.state()
            state.update(countdown=engine.seconds_left(), scenarios=SCENARIOS, public=self.sessions is not None)
            return 200, state
        if run:
            result = engine.store.run(int(run[1]))
            return (200, result) if result else (404, {"error": "Проход не найден."})
        if path == "/api/sync":
            return 200, {"run": engine.run("manual")}
        if path == "/api/scenario":
            scenario = payload.get("scenario")
            if not isinstance(scenario, str):
                raise ValueError("Выберите сценарий.")
            engine.set_scenario(scenario)
        elif path == "/api/automatic":
            enabled = payload.get("enabled")
            if type(enabled) is not bool:
                raise ValueError("Укажите состояние таймера.")
            engine.set_automatic(enabled)
        elif path == "/api/stock":
            engine.set_warehouse(payload.get("sku"), payload.get("quantity"))
        return 200, {"ok": True}
