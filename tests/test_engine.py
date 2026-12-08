import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from stocksync.engine import Busy, Engine
from stocksync.store import Marketplace, Store


class EngineTests(unittest.TestCase):
    def setUp(self):
        work = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(work) / "demo.sqlite")
        self.waits = []
        self.engine = Engine(self.store, sleep=self.waits.append)

    def run_demo(self, scenario=None):
        if scenario:
            self.engine.set_scenario(scenario)
        run = self.store.run(self.engine.run("manual"))
        items = {row["sku"]: row for row in run["items"]}
        return run, items

    def test_normal_run_matches_warehouse_and_confirms_zero(self):
        run, items = self.run_demo()
        self.assertEqual(run["status"], "success")
        self.assertEqual(sum(row["status"] == "updated" for row in items.values()), 5)
        self.assertEqual((items["ST-520"]["before"], items["ST-520"]["after"]), (9, 0))
        _, second = self.run_demo()
        self.assertTrue(all(row["status"] == "unchanged" for row in second.values()))

    def test_rate_limit_retries_and_timeout_verifies_without_second_put(self):
        with patch.object(self.engine.api, "put", wraps=self.engine.api.put) as puts:
            run, items = self.run_demo("retry")
        self.assertEqual(run["status"], "success")
        self.assertEqual(self.waits, [0.35])
        self.assertIn("429", items["OR-101"]["events"][0])
        self.assertIn("Ответ потерян", items["GV-415"]["events"][0])
        self.assertEqual([x.args[1] for x in puts.call_args_list].count("GV-415"), 1)

    def test_persistent_rate_limit_stays_bounded(self):
        with patch.object(self.engine.api, "put", return_value="limited") as puts:
            run, items = self.run_demo()
        self.assertEqual(run["status"], "partial")
        self.assertEqual(puts.call_count, 15)
        self.assertEqual(items["OR-101"]["after"], items["OR-101"]["before"])
        self.assertEqual(len(items["OR-101"]["events"]), 3)

    def test_bad_item_does_not_hold_other_positions(self):
        run, items = self.run_demo("invalid")
        self.assertEqual(run["status"], "partial")
        self.assertEqual(items["OR-101"]["status"], "error")
        self.assertEqual(items["ST-520"]["status"], "updated")

    def test_sale_is_not_overwritten_on_later_runs(self):
        _, items = self.run_demo("sale")
        self.assertEqual((items["OR-101"]["after"], items["OR-101"]["status"]), (35, "error"))
        _, items = self.run_demo()
        self.assertEqual((items["OR-101"]["after"], items["OR-101"]["status"]), (35, "error"))

    def test_marketplace_validates_version_and_reuses_same_operation(self):
        api = Marketplace(self.store)
        _, version, _ = api.read("OR-101")
        self.assertEqual(api.put(1, "OR-101", version, 48), "ok")
        self.assertEqual(api.put(1, "OR-101", version, 48), "ok")
        self.assertEqual(api.put(2, "OR-101", version, 99), "conflict")
        self.assertEqual(api.read("OR-101")[0:2], (48, version + 1))

    def test_recovery_reconciles_applied_records(self):
        run = self.store.start("manual")
        self.engine.api.put(run, "OR-101", 0, 48)
        restarted = Store(self.store.path)
        restarted.recover()
        restored = restarted.run(run)
        self.assertEqual(restored["status"], "interrupted")
        items = {p["sku"]: p for p in restored["items"]}
        self.assertEqual(items["OR-101"]["status"], "updated")
        self.assertEqual(items["GV-415"]["status"], "error")
        self.assertEqual(self.engine.api.read("GV-415")[0], 12)

    def test_overlap_with_manual_run_or_scenario_is_rejected(self):
        with self.engine.lock:
            with self.assertRaises(Busy):
                self.engine.run("manual")
            with self.assertRaises(Busy):
                self.engine.set_scenario("normal")
            with self.assertRaises(Busy):
                self.engine.set_warehouse("OR-101", 50)
        self.assertEqual(self.store.state()["runs"], [])

    def test_scheduler_uses_same_pass_and_can_pause(self):
        event = threading.Event()
        engine = Engine(self.store, interval=1, sleep=lambda _: None)
        engine.set_automatic(False)
        self.assertIsNone(engine.run("timer"))
        original = engine.run

        def signal(trigger):
            result = original(trigger)
            event.set()
            return result

        with patch.object(engine, "run", side_effect=signal) as run:
            engine.set_automatic(True)
            thread = threading.Thread(target=engine.schedule)
            thread.start()
            try:
                self.assertTrue(event.wait(3))
                run.assert_called_once_with("timer")
            finally:
                engine.stop()
                thread.join(3)
        self.assertEqual(self.store.state()["runs"][0]["trigger"], "timer")

    def test_reloading_same_scenario_advances_revision(self):
        first, _ = self.run_demo()
        self.engine.set_scenario("normal")
        self.assertGreater(self.store.state()["settings"]["revision"], first["revision"])
        self.assertEqual(self.store.state()["runs"][0]["id"], first["id"])

    def test_edit_changes_only_warehouse_until_next_pass(self):
        self.run_demo()
        self.engine.set_warehouse("OR-101", 53)
        self.assertEqual(self.engine.api.read("OR-101")[0], 48)
        _, items = self.run_demo()
        self.assertEqual((items["OR-101"]["before"], items["OR-101"]["after"]), (48, 53))
        self.assertEqual(sum(row["status"] == "updated" for row in items.values()), 1)

    def test_only_a_changed_warehouse_quantity_releases_sale_hold(self):
        self.run_demo("sale")
        self.engine.set_warehouse("OR-101", 48)
        self.assertEqual(self.engine.api.read("OR-101")["held"], 1)
        self.engine.set_warehouse("OR-101", 41)
        _, items = self.run_demo()
        self.assertEqual(items["OR-101"]["after"], 41)
