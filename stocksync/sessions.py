import re
import secrets
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field

from .engine import Engine
from .store import Store


COOKIE = "__Host-stocksync"
SESSION_LIMIT = 64
SESSION_IDLE = 30 * 60
WRITE_LIMIT = 20
WRITE_WINDOW = 60
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


class SessionsFull(RuntimeError):
    pass


@dataclass
class Visitor:
    engine: Engine
    seen: float
    in_use: int = 0
    mutations: deque = field(default_factory=deque)


class Sessions:
    def __init__(self, interval, *, max_sessions=SESSION_LIMIT, idle=SESSION_IDLE, clock=time.monotonic):
        self.interval = interval
        self.max_sessions = max_sessions
        self.idle = idle
        self.clock = clock
        self.lock = threading.Lock()
        self.visitors = {}
        self.stopped = threading.Event()

    def expire(self, current):
        # Вызывается под self.lock. Запущенные операции удерживают сессию до завершения.
        expired = [token for token, visitor in self.visitors.items()
                   if not visitor.in_use and current - visitor.seen >= self.idle]
        for token in expired:
            self.visitors.pop(token).engine.store.close()

    @contextmanager
    def visit(self, cookie, *, create=False):
        with self.lock:
            current = self.clock()
            self.expire(current)
            visitor = self.visitors.get(cookie) if TOKEN.fullmatch(cookie) else None
            issued = None
            if visitor is None and create:
                if len(self.visitors) >= self.max_sessions:
                    raise SessionsFull
                issued = secrets.token_urlsafe(32)
                visitor = Visitor(Engine(Store(history_limit=50), interval=self.interval, clock=self.clock), current)
                self.visitors[issued] = visitor
            if visitor:
                visitor.seen = current
                visitor.in_use += 1
        try:
            yield visitor, issued
        finally:
            if visitor:
                with self.lock:
                    visitor.in_use -= 1

    def allow_write(self, visitor):
        with self.lock:
            current = self.clock()
            writes = visitor.mutations
            while writes and current - writes[0] >= WRITE_WINDOW:
                writes.popleft()
            if len(writes) >= WRITE_LIMIT:
                return False
            writes.append(current)
            return True

    def schedule(self):
        while not self.stopped.wait(1):
            with self.lock:
                self.expire(self.clock())
                keys = tuple(self.visitors)
            for token in keys:
                with self.lock:
                    visitor = self.visitors.get(token)
                    if visitor is None:
                        continue
                    visitor.in_use += 1
                try:
                    visitor.engine.tick()
                finally:
                    with self.lock:
                        visitor.in_use -= 1

    def close(self):
        with self.lock:
            for visitor in self.visitors.values():
                visitor.engine.store.close()
            self.visitors.clear()
