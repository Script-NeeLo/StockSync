import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from .fixtures import FAULTS, PRODUCTS


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    singleton INTEGER PRIMARY KEY CHECK (singleton=1), scenario TEXT, automatic INTEGER, revision INTEGER
);
INSERT OR IGNORE INTO settings VALUES (1, 'normal', 1, 0);
CREATE TABLE IF NOT EXISTS stock (
    sku TEXT PRIMARY KEY, name TEXT, category TEXT, mark TEXT, warehouse INTEGER,
    market INTEGER, version INTEGER DEFAULT 0, held INTEGER DEFAULT 0, fault TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, started TEXT, finished TEXT, trigger TEXT, scenario TEXT, revision INTEGER, status TEXT
);
CREATE TABLE IF NOT EXISTS results (
    run INTEGER REFERENCES runs(id), sku TEXT, target INTEGER, before INTEGER, after INTEGER,
    version INTEGER, status TEXT, detail TEXT DEFAULT '', events TEXT DEFAULT '[]',
    PRIMARY KEY (run,sku)
);
CREATE TABLE IF NOT EXISTS applied (
    run INTEGER, sku TEXT, amount INTEGER, PRIMARY KEY (run,sku)
);
"""


class Store:
    def __init__(self, path=None, *, history_limit=None):
        self.path = path
        self.history_limit = history_limit
        self.memory = None
        self.memory_lock = threading.Lock()
        if path is None:
            self.memory = sqlite3.connect(":memory:", check_same_thread=False)
            self.memory.row_factory = sqlite3.Row
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        with self.session() as db:
            if self.memory is None:
                db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
            if not db.execute("SELECT 1 FROM stock LIMIT 1").fetchone():
                self.seed(db, "normal")

    @contextmanager
    def session(self):
        if self.memory is not None:
            with self.memory_lock, self.memory:
                yield self.memory
            return
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def close(self):
        if self.memory is not None:
            with self.memory_lock:
                self.memory.close()

    @staticmethod
    def seed(db, scenario):
        db.execute("DELETE FROM stock")
        db.executemany("""INSERT INTO stock(sku,name,category,mark,warehouse,market,fault)
                          VALUES (?,?,?,?,?,?,?)""",
                       [(*p, FAULTS[scenario].get(p[0])) for p in PRODUCTS])
        db.execute("UPDATE settings SET scenario=?,revision=revision+1", (scenario,))

    def start(self, trigger):
        with self.session() as db:
            scenario, revision = db.execute("SELECT scenario,revision FROM settings").fetchone()
            cursor = db.execute("INSERT INTO runs(started,trigger,scenario,revision,status) VALUES (?,?,?,?,'running')",
                                (now(), trigger, scenario, revision))
            run = cursor.lastrowid
            db.execute("""INSERT INTO results(run,sku,target,before,after,version,status)
                          SELECT ?,sku,warehouse,market,market,version,
                                 CASE WHEN warehouse=market THEN 'unchanged' ELSE 'pending' END FROM stock""", (run,))
            if self.history_limit is not None:
                cutoff = db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 1 OFFSET ?",
                                    (self.history_limit - 1,)).fetchone()
                if cutoff is not None:
                    for statement in ("DELETE FROM applied WHERE run<?", "DELETE FROM results WHERE run<?",
                                      "DELETE FROM runs WHERE id<?"):
                        db.execute(statement, (cutoff[0],))
            return run

    def set_warehouse(self, sku, quantity):
        with self.session() as db:
            row = db.execute("SELECT warehouse FROM stock WHERE sku=?", (sku,)).fetchone()
            if row is None:
                raise ValueError("Товар не найден.")
            if row["warehouse"] != quantity:
                db.execute("UPDATE stock SET warehouse=?,held=0 WHERE sku=?", (quantity,sku))
                db.execute("UPDATE settings SET revision=revision+1")

    def pending(self, run):
        with self.session() as db:
            return db.execute("SELECT * FROM results WHERE run=? AND status='pending' ORDER BY sku", (run,)).fetchall()

    def result(self, row, after, status, detail, events):
        with self.session() as db:
            db.execute("UPDATE results SET after=?,status=?,detail=?,events=? WHERE run=? AND sku=?",
                       (after, status, detail, json.dumps(events, ensure_ascii=False), row["run"], row["sku"]))

    def finish(self, run):
        with self.session() as db:
            db.execute("""UPDATE runs SET finished=?,status=CASE
                          WHEN EXISTS (SELECT 1 FROM results WHERE run=? AND status='error') THEN 'partial'
                          ELSE 'success' END WHERE id=?""", (now(), run, run))

    def recover(self):
        with self.session() as db:
            db.execute("BEGIN IMMEDIATE")
            for run, in db.execute("SELECT id FROM runs WHERE status='running'").fetchall():
                db.execute("""UPDATE results SET
                    after=(SELECT market FROM stock WHERE stock.sku=results.sku),
                    status=CASE WHEN EXISTS (SELECT 1 FROM applied WHERE applied.run=results.run
                                AND applied.sku=results.sku AND applied.amount=results.target)
                                AND target=(SELECT market FROM stock WHERE stock.sku=results.sku)
                                THEN 'updated' ELSE 'error' END,
                    detail='Проход прерван. Локальный журнал сверен с остатком симулятора.'
                    WHERE run=? AND status='pending'""", (run,))
                db.execute("UPDATE runs SET status='interrupted',finished=? WHERE id=?", (now(), run))

    def state(self):
        with self.session() as db:
            db.execute("BEGIN")
            settings = dict(db.execute("SELECT scenario,automatic,revision FROM settings").fetchone())
            stock = [dict(p) for p in db.execute(
                "SELECT sku,name,category,mark,warehouse,market,held FROM stock ORDER BY rowid")]
            runs = [dict(x) for x in db.execute("""SELECT r.*,
                (SELECT count(*) FROM results WHERE run=r.id AND status='updated') AS updated,
                (SELECT count(*) FROM results WHERE run=r.id AND status='error') AS errors
                FROM runs r ORDER BY id DESC LIMIT 50""")]
            return dict(settings=settings, stock=stock, runs=runs)

    def run(self, run_id):
        with self.session() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                return None
            items = [dict(p) for p in db.execute("SELECT * FROM results WHERE run=? ORDER BY sku", (run_id,))]
            for item in items:
                item["events"] = json.loads(item["events"])
            return dict(row, items=items)


class Marketplace:
    """Локальный API с условной записью и ключом операции."""

    def __init__(self, store):
        self.store = store

    def read(self, sku):
        with self.store.session() as db:
            return db.execute("SELECT market,version,held FROM stock WHERE sku=?", (sku,)).fetchone()

    def put(self, run, sku, expected_version, amount):
        with self.store.session() as db:
            db.execute("BEGIN IMMEDIATE")
            applied = db.execute("SELECT amount FROM applied WHERE run=? AND sku=?", (run, sku)).fetchone()
            if applied:
                return "ok" if applied[0] == amount else "conflict"
            row = db.execute("SELECT version,held,fault FROM stock WHERE sku=?", (sku,)).fetchone()
            if row["held"] or row["version"] != expected_version:
                return "conflict"
            fault = row["fault"]
            if fault == "invalid":
                return fault
            if fault == "limited":
                db.execute("UPDATE stock SET fault=NULL WHERE sku=?", (sku,))
                return fault
            if fault == "sale":
                db.execute("UPDATE stock SET market=MAX(0,market-1),version=version+1,held=1,fault=NULL WHERE sku=?",
                           (sku,))
                return "conflict"
            db.execute("UPDATE stock SET market=?,version=version+1,fault=NULL WHERE sku=?", (amount, sku))
            db.execute("INSERT INTO applied VALUES (?,?,?)", (run, sku, amount))
            return "timeout" if fault == "timeout" else "ok"
