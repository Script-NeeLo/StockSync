import argparse
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from .engine import Engine
from .http import Application, BODY_LIMIT
from .sessions import Sessions
from .store import Store


class LocalServer(ThreadingMixIn, WSGIServer):
    pass


class LocalHandler(WSGIRequestHandler):
    timeout = 5

    def log_message(self, fmt, *args):
        pass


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
    return make_server("127.0.0.1", port, Application(engine=engine), LocalServer, LocalHandler)


def serve_public(hostname, port, interval):
    from waitress import serve

    sessions = Sessions(interval)
    scheduler = threading.Thread(target=sessions.schedule, name="stocksync-scheduler")
    scheduler.start()
    try:
        serve(Application(sessions=sessions, hostname=hostname), host="0.0.0.0", port=port,
              threads=6, connection_limit=64, channel_timeout=10, cleanup_interval=5,
              max_request_header_size=8192, max_request_body_size=BODY_LIMIT, expose_tracebacks=False)
    finally:
        sessions.stopped.set()
        scheduler.join()
        sessions.close()


def main():
    parser = argparse.ArgumentParser(description="StockSync, симулятор запасов")
    parser.add_argument("--public", action="store_true", help="публичный демостенд с отдельной сессией посетителя")
    parser.add_argument("--port", type=int)
    parser.add_argument("--db", type=Path)
    parser.add_argument("--interval", type=int, default=60, help="интервал автосверки в секундах")
    args = parser.parse_args()
    if not 1 <= args.interval <= 86400:
        parser.error("Интервал должен быть от 1 до 86400 секунд.")
    if args.public:
        if args.port is not None or args.db is not None:
            parser.error("Публичный режим использует PORT и хранит сессии в памяти.")
        try:
            port = int(os.environ.get("PORT", "10000"))
        except ValueError:
            parser.error("PORT должен быть целым числом.")
        if not 1 <= port <= 65535:
            parser.error("PORT должен быть от 1 до 65535.")
        hostname = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").lower()
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.onrender\.com", hostname):
            parser.error("Для публичного режима задайте RENDER_EXTERNAL_HOSTNAME с адресом onrender.com.")
        serve_public(hostname, port, args.interval)
        return
    port = args.port if args.port is not None else 8787
    if not 0 <= port <= 65535:
        parser.error("Порт должен быть от 0 до 65535.")
    path = (args.db or Path(".data/stocksync.sqlite3")).resolve()
    with database_lock(path):
        store = Store(path)
        store.recover()
        engine = Engine(store, args.interval)
        with create_server(engine, port) as server:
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
