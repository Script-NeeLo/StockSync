import logging
import threading
import time

from .fixtures import SCENARIOS
from .store import Marketplace


MAX_ATTEMPTS = 3
MAX_QUANTITY = 100_000


class Busy(RuntimeError):
    pass


class Engine:
    def __init__(self, store, interval=60, clock=time.monotonic, sleep=time.sleep):
        self.store = store
        self.api = Marketplace(store)
        self.interval = interval
        self.clock = clock
        self.sleep = sleep
        self.lock = threading.Lock()
        self.control = threading.Condition()
        self.automatic = bool(store.state()["settings"]["automatic"])
        self.deadline = clock() + interval
        self.closed = False

    def run(self, trigger):
        if not self.lock.acquire(blocking=False):
            raise Busy("Синхронизация уже выполняется.")
        try:
            if trigger == "timer" and not self.automatic:
                return None
            run = self.store.start(trigger)
            try:
                for row in self.store.pending(run):
                    self.sync_position(row)
            except Exception:
                self.store.recover()
                raise
            self.store.finish(run)
            return run
        finally:
            self.lock.release()

    def sync_position(self, row):
        sku, target = row["sku"], row["target"]
        events = []
        market, version, held = self.api.read(sku)
        if held or version != row["version"]:
            self.store.result(row, market, "error", "Остаток изменился. Товар оставлен на сверку.", events)
            return
        for attempt in range(1, MAX_ATTEMPTS + 1):
            outcome = self.api.put(row["run"], sku, version, target)
            market, fresh_version, held = self.api.read(sku)
            if outcome in ("ok", "timeout"):
                if outcome == "timeout":
                    events.append("Ответ потерян. Выполнено контрольное чтение.")
                if market == target:
                    self.store.result(row, market, "updated", "Новое количество подтверждено чтением.", events)
                    return
                detail = "Контрольное чтение не подтвердило запись."
                break
            if outcome == "invalid":
                detail = "Маркетплейс отклонил позицию."
                break
            if outcome == "conflict" or fresh_version != version or held:
                detail = "Количество изменилось во время сверки. Товар оставлен на сверку."
                break
            events.append(f"Попытка {attempt}: ограничение частоты (429).")
            detail = "Лимит не восстановился за три попытки."
            if attempt < MAX_ATTEMPTS:
                self.sleep(0.35 * 2 ** (attempt - 1))
        self.store.result(row, market, "error", detail, events)

    def set_scenario(self, scenario):
        if scenario not in SCENARIOS:
            raise ValueError("Выберите известный сценарий.")
        if not self.lock.acquire(blocking=False):
            raise Busy("Дождитесь завершения синхронизации.")
        try:
            with self.store.session() as db:
                self.store.seed(db, scenario)
            with self.control:
                self.deadline = self.clock() + self.interval
                self.control.notify()
        finally:
            self.lock.release()

    def set_automatic(self, enabled):
        with self.control:
            with self.store.session() as db:
                db.execute("UPDATE settings SET automatic=?", (int(enabled),))
            self.automatic = enabled
            self.deadline = self.clock() + self.interval
            self.control.notify()

    def set_warehouse(self, sku, quantity):
        if not isinstance(sku, str) or type(quantity) is not int or not 0 <= quantity <= MAX_QUANTITY:
            raise ValueError("Введите целый остаток от 0 до 100 000.")
        if not self.lock.acquire(blocking=False):
            raise Busy("Дождитесь завершения синхронизации.")
        try:
            self.store.set_warehouse(sku, quantity)
        finally:
            self.lock.release()

    def seconds_left(self):
        with self.control:
            return max(0, round(self.deadline - self.clock())) if self.automatic else None

    def tick(self):
        with self.control:
            if self.closed or not self.automatic or self.deadline > self.clock():
                return
            self.deadline = self.clock() + self.interval
        try:
            self.run("timer")
        except Busy:
            pass
        except Exception:
            logging.exception("Ошибка автоматического прохода")

    def schedule(self):
        while True:
            with self.control:
                if self.closed:
                    return
                remaining = self.deadline - self.clock()
                if not self.automatic or remaining > 0:
                    self.control.wait(max(0, remaining) if self.automatic else None)
                    continue
            self.tick()

    def stop(self):
        with self.control:
            self.closed = True
            self.control.notify()
