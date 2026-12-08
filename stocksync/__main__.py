import argparse
import json
import logging
import os
import re
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .engine import Busy, Engine
from .fixtures import SCENARIOS
from .store import Store


WEB = Path(__file__).with_name("web")
STATIC = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
          "/app.js": ("app.js", "text/javascript")}
POLICY = "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"


class LocalServer(ThreadingHTTPServer):
    daemon_threads = False


@contextmanager
def database_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit("Эта база уже открыта другим экземпляром StockSync.") from exc
        yield


def create_server(engine, port):
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, fmt, *args):
            pass

        def send_data(self, status, data, mime="application/json"):
            try:
                self.send_response(status)
                self.send_header("Content-Type", mime + "; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Security-Policy", POLICY)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                self.wfile.write(data)
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def reply(self, status, value):
            self.send_data(status, json.dumps(value, ensure_ascii=False).encode())

        def trusted_host(self):
            port = self.server.server_port
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self):
            if not self.trusted_host():
                self.reply(403, {"error": "Доступен только локальный адрес."})
                return
            path = self.path.partition("?")[0]
            if path in STATIC:
                file, mime = STATIC[path]
                self.send_data(200, (WEB / file).read_bytes(), mime)
            elif path == "/api/state":
                state = engine.store.state()
                state.update(countdown=engine.seconds_left(), scenarios=SCENARIOS)
                self.reply(200, state)
            elif match := re.fullmatch(r"/api/runs/([1-9][0-9]{0,17})", path):
                run = engine.store.run(int(match[1]))
                if run:
                    self.reply(200, run)
                else:
                    self.reply(404, {"error": "Проход не найден."})
            else:
                self.reply(404, {"error": "Страница не найдена."})

        def do_POST(self):
            origin = self.headers.get("Origin")
            if not self.trusted_host() or (origin is not None and origin != "http://" + self.headers["Host"]):
                self.reply(403, {"error": "Запрос отклонён."})
                return
            if self.headers.get_content_type() != "application/json":
                self.reply(415, {"error": "Ожидается тело JSON."})
                return
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 1 <= size <= 2048:
                    raise ValueError("Недопустимый размер запроса.")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("Ожидается объект JSON.")
                path = self.path.partition("?")[0]
                if path == "/api/sync":
                    reply = {"run": engine.run("manual")}
                elif path == "/api/scenario":
                    scenario = payload.get("scenario")
                    if not isinstance(scenario, str):
                        raise ValueError("Выберите сценарий.")
                    engine.set_scenario(scenario)
                    reply = {"ok": True}
                elif path == "/api/automatic":
                    enabled = payload.get("enabled")
                    if type(enabled) is not bool:
                        raise ValueError("Укажите состояние таймера.")
                    engine.set_automatic(enabled)
                    reply = {"ok": True}
                elif path == "/api/stock":
                    engine.set_warehouse(payload.get("sku"), payload.get("quantity"))
                    reply = {"ok": True}
                else:
                    self.reply(404, {"error": "Операция не найдена."})
                    return
                self.reply(200, reply)
            except Busy as exc:
                self.reply(409, {"error": str(exc)})
            except (json.JSONDecodeError, UnicodeDecodeError):
                self.reply(400, {"error": "Проверьте синтаксис JSON."})
            except ValueError as exc:
                self.reply(400, {"error": str(exc)})
            except Exception:
                logging.exception("Ошибка обработки запроса")
                self.reply(500, {"error": "Операция прервана. Откройте историю для сверки."})

    return LocalServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description="StockSync, локальный симулятор запасов")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--db", type=Path, default=Path(".data/stocksync.sqlite3"))
    parser.add_argument("--interval", type=int, default=60, help="интервал автосверки в секундах")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535 or not 1 <= args.interval <= 86400:
        parser.error("Порт должен быть от 0 до 65535, интервал от 1 до 86400 секунд.")
    path = args.db.resolve()
    with database_lock(path):
        store = Store(path)
        store.recover()
        engine = Engine(store, args.interval)
        with create_server(engine, args.port) as server:
            scheduler = threading.Thread(target=engine.schedule, name="stocksync-scheduler")
            scheduler.start()
            print(f"StockSync · http://127.0.0.1:{server.server_port}/", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                engine.stop()
                scheduler.join()


if __name__ == "__main__":
    main()
