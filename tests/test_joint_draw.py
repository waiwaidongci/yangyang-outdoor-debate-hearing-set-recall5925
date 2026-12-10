"""Joint-inspection lottery: fair books, tier economics, lamp evidence and inbound."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
import time
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import joint_draw as jd
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY

SESSION = "closing-joint"

ROSTER_22 = {"session": SESSION, "machines": [
    {"id": "rcv-01", "batch": "batch-alpha"},
    {"id": "rcv-02", "batch": "batch-alpha"},
    {"id": "rcv-03", "batch": "batch-beta"},
    {"id": "rcv-04", "batch": "batch-beta"}]}

ROSTER_211 = {"session": SESSION, "machines": [
    {"id": "rcv-01", "batch": "B1"},
    {"id": "rcv-02", "batch": "B1"},
    {"id": "rcv-03", "batch": "B2"},
    {"id": "rcv-04", "batch": "B3"}]}

ROSTER_1111 = {"session": SESSION, "machines": [
    {"id": "rcv-01", "batch": "b1"},
    {"id": "rcv-02", "batch": "b2"},
    {"id": "rcv-03", "batch": "b3"},
    {"id": "rcv-04", "batch": "b4"}]}

ROSTER_ALL = {"session": SESSION, "machines": [
    {"id": "rcv-01", "batch": "same"},
    {"id": "rcv-02", "batch": "same"},
    {"id": "rcv-03", "batch": "same"},
    {"id": "rcv-04", "batch": "same"}]}


class BookEconomicsTests(unittest.TestCase):
    def test_two_two_partition_has_full_tier_tradeoff_table(self):
        report = jd.plan(ROSTER_22)
        self.assertEqual(report["status"], "ready")
        self.assertEqual(report["selected"]["candidate_book_count"], 28)
        self.assertEqual(report["max_guaranteed_reds"], 12)
        table = {t["tier"]: t for t in report["tiers"]}
        expected_cost = {k: 6 for k in range(0, 7)}
        expected_cost.update({7: 9, 8: 12, 9: 15, 10: 18, 11: 21, 12: 24})
        for level, cost in expected_cost.items():
            with self.subTest(level=level):
                self.assertTrue(table[level]["achievable"])
                self.assertEqual(table[level]["min_worst_withhold"], cost)
        self.assertIsNone(table[0]["marginal_withhold"])
        self.assertEqual([table[k]["marginal_withhold"] for k in range(1, 7)], [0] * 6)
        self.assertEqual([table[k]["marginal_withhold"] for k in range(7, 13)], [3] * 6)
        # Every tier book itself obeys the fairness and guarantee constraints.
        for level, tier in table.items():
            if not tier["achievable"]:
                continue
            slips = tier["book"]
            self.assertEqual(len(slips), 12)
            machine_ids = [m["id"] for m in ROSTER_22["machines"]]
            counts = {machine: 0 for machine in machine_ids}
            reds = {b: 0 for b in ("batch-alpha", "batch-beta")}
            for slip in slips:
                self.assertEqual(len(set(slip["pair"])), 2)
                for machine in slip["pair"]:
                    counts[machine] += 1
                for batch in slip["batches"]:
                    reds[batch] += 1
            self.assertEqual(set(counts.values()), {6})
            self.assertGreaterEqual(min(reds.values()), level)

    def test_chosen_book_is_fair_balanced_and_pareto_optimal(self):
        report = jd.plan(ROSTER_22)
        slips = report["slips"]
        self.assertEqual([s["slip_no"] for s in slips], list(range(1, 13)))
        counts = {m["id"]: 0 for m in ROSTER_22["machines"]}
        for slip in slips:
            self.assertNotEqual(slip["pair"][0], slip["pair"][1])
            for machine in slip["pair"]:
                counts[machine] += 1
        self.assertEqual(counts, {"rcv-01": 6, "rcv-02": 6, "rcv-03": 6, "rcv-04": 6})
        self.assertTrue(report["fairness"]["balanced"])
        # QC-first choice at the top tier spreads copies evenly over cross pairs.
        self.assertEqual(report["selected"]["multiplicities"], [0, 3, 3, 3, 3, 0])
        self.assertTrue(report["selected"]["pareto_optimal"])
        self.assertEqual(report["pareto_front"][0]["multiplicities"],
                         report["selected"]["multiplicities"])
        readback = {row["batch"]: row for row in report["batch_readbacks"]}
        self.assertEqual(readback["batch-alpha"]["red_slip_count"], 12)
        self.assertEqual(readback["batch-alpha"]["withhold_count"], 24)
        self.assertEqual(readback["batch-beta"]["red_slip_count"], 12)
        self.assertEqual(readback["batch-beta"]["withhold_count"], 24)

        # Exhaustive dominance check against every enumerated fair book.
        spec = jd.parse_request(ROSTER_22)
        machine_ids = [m["id"] for m in spec["machines"]]
        ids, edges = jd.build_edges(machine_ids, None)
        _, patterns, _ = jd.enumerate_patterns(ids, edges)
        batch_of = {m["id"]: m["batch"] for m in spec["machines"]}
        batch_ids = ["batch-alpha", "batch-beta"]
        candidates = [jd.evaluate(p, edges, ids, batch_ids, batch_of) for p in patterns]
        chosen = next(c for c in candidates if list(c["multiplicities"]) ==
                      report["selected"]["multiplicities"])

        def dominates(other, candidate):
            return (all(other["reds"][b] >= candidate["reds"][b]
                         and other["withholds"][b] <= candidate["withholds"][b]
                         for b in batch_ids)
                    and any(other["reds"][b] > candidate["reds"][b]
                            or other["withholds"][b] < candidate["withholds"][b]
                            for b in batch_ids))

        self.assertFalse(any(dominates(other, chosen) for other in candidates
                             if other is not chosen))

    def test_two_one_one_partition_caps_guarantee_at_six(self):
        report = jd.plan(ROSTER_211)
        self.assertEqual(report["max_guaranteed_reds"], 6)
        table = {t["tier"]: t for t in report["tiers"]}
        for level in range(0, 7):
            self.assertTrue(table[level]["achievable"])
            self.assertEqual(table[level]["min_worst_withhold"], 12)
        for level in range(7, 13):
            self.assertFalse(table[level]["achievable"])
            self.assertIsNone(table[level]["min_worst_withhold"])
        # Warehouse-first tie-break keeps the pair-batch together and pairs the
        # two singleton batches on the remaining six slips.
        self.assertEqual(report["selected"]["multiplicities"], [6, 0, 0, 0, 0, 6])
        by_batch = {row["batch"]: row for row in report["batch_readbacks"]}
        self.assertEqual(by_batch["B1"]["red_slip_numbers"], list(range(1, 7)))
        self.assertEqual(by_batch["B1"]["withhold_count"], 6)
        self.assertEqual(by_batch["B2"]["red_slip_numbers"], list(range(7, 13)))
        self.assertEqual(by_batch["B2"]["withhold_count"], 12)
        self.assertEqual(by_batch["B3"]["red_slip_numbers"], list(range(7, 13)))
        self.assertEqual(by_batch["B3"]["withhold_count"], 12)

    def test_all_distinct_batches_uses_each_pair_twice(self):
        report = jd.plan(ROSTER_1111)
        self.assertEqual(report["max_guaranteed_reds"], 6)
        self.assertEqual(report["selected"]["multiplicities"], [2, 2, 2, 2, 2, 2])
        by_batch = {row["batch"]: row for row in report["batch_readbacks"]}
        self.assertEqual(by_batch["b1"]["red_slip_numbers"], [1, 2, 3, 4, 5, 6])
        self.assertEqual(by_batch["b2"]["red_slip_numbers"], [1, 2, 7, 8, 9, 10])
        self.assertEqual(by_batch["b3"]["red_slip_numbers"], [3, 4, 7, 8, 11, 12])
        self.assertEqual(by_batch["b4"]["red_slip_numbers"], [5, 6, 9, 10, 11, 12])
        for row in report["batch_readbacks"]:
            self.assertEqual((row["red_slip_count"], row["withhold_count"]), (6, 12))

    def test_single_batch_makes_every_slip_red(self):
        report = jd.plan(ROSTER_ALL)
        self.assertTrue(all(t["achievable"] for t in report["tiers"]))
        self.assertEqual(report["tiers"][12]["min_worst_withhold"], 12)
        row = report["batch_readbacks"][0]
        self.assertEqual(row["red_slip_count"], 12)
        self.assertEqual(row["withhold_count"], 12)
        self.assertEqual(report["selected"]["multiplicities"], [2, 2, 2, 2, 2, 2])

    def test_impossible_when_appearances_cannot_be_even(self):
        roster = {"session": "five", "machines": [
            {"id": f"m{i}", "batch": "b"} for i in range(5)]}
        report = jd.plan(roster)
        self.assertFalse(report["openable"])
        self.assertEqual(report["status"], "impossible")
        self.assertEqual(report["reason"], "appearance_share_not_integer")
        self.assertIn("开不了签", report["message"])

    def test_impossible_when_rack_graph_cannot_balance(self):
        roster = {"session": "rack", "machines": ROSTER_1111["machines"],
                  "allowed_pairs": [["rcv-01", "rcv-02"]]}
        report = jd.plan(roster)
        self.assertFalse(report["openable"])
        self.assertEqual(report["reason"], "no_fair_pair_book")
        self.assertIn("开不了签", report["message"])

    def test_pareto_front_drops_dominated_books_and_keeps_tradeoffs(self):
        def cand(reds, holds):
            return {"reds": reds, "withholds": holds}
        p = cand({"a": 5, "b": 5}, {"a": 10, "b": 10})
        q = cand({"a": 6, "b": 5}, {"a": 10, "b": 10})   # dominates p
        r = cand({"a": 6, "b": 6}, {"a": 9, "b": 9})      # dominates q and p
        trade = cand({"a": 12, "b": 6}, {"a": 24, "b": 12})  # red/hold tradeoff vs r
        front = jd.pareto_front([p, q, r, trade], ["a", "b"])
        self.assertEqual({id(c) for c in front}, {id(r), id(trade)})

    def test_selected_book_is_the_top_tier_optimum_and_never_dominated(self):
        for roster, expected_multiplicity in (
                (ROSTER_22, [0, 3, 3, 3, 3, 0]),
                (ROSTER_211, [6, 0, 0, 0, 0, 6]),
                (ROSTER_1111, [2, 2, 2, 2, 2, 2]),
                (ROSTER_ALL, [2, 2, 2, 2, 2, 2])):
            with self.subTest(roster=roster["session"]):
                report = jd.plan(roster)
                top = report["tiers"][report["max_guaranteed_reds"]]["book"]
                self.assertEqual(report["selected"]["multiplicities"], expected_multiplicity)
                self.assertEqual([s["pair"] for s in report["slips"]],
                                 [s["pair"] for s in top])
                spec = jd.parse_request(roster)
                ids, edges = jd.build_edges([m["id"] for m in spec["machines"]], None)
                _, patterns, _ = jd.enumerate_patterns(ids, edges)
                batch_of = {m["id"]: m["batch"] for m in spec["machines"]}
                batch_ids = report["batches"]
                candidates = [jd.evaluate(p, edges, ids, batch_ids, batch_of)
                              for p in patterns]
                chosen = next(c for c in candidates
                              if list(c["multiplicities"]) == report["selected"]["multiplicities"])
                self.assertFalse(jd.is_dominated(chosen, candidates, batch_ids))

    def test_flexible_input_shapes_and_label_aliases(self):
        roster = {"session": "cn-场",
                  "machines": ["机一", "机二", "机三", "机四"],
                  "batches": {"机一": "批次甲", "机二": "批次甲",
                              "机三": "批次乙", "机四": "批次丙"}}
        report = jd.plan(roster)
        self.assertEqual(report["status"], "ready")
        # Deterministic Unicode code-point ordering of the Chinese labels.
        self.assertEqual(report["batches"], ["批次丙", "批次乙", "批次甲"])
        self.assertEqual(report["fairness"]["appearance_counts"]["机一"], 6)
        self.assertEqual(jd.parse_color("红"), jd.RED)
        self.assertEqual(jd.parse_color("GREEN"), jd.GREEN)
        self.assertEqual(jd.parse_color(True), jd.RED)
        self.assertEqual(jd.slip_number("签-07"), 7)
        with self.assertRaises(ValueError):
            jd.parse_color("blue")
        with self.assertRaises(ValueError):
            jd.slip_number(13)
        with self.assertRaises(ValueError):
            jd.plan({"session": "dup", "machines": [
                {"id": "x", "batch": "b"}, {"id": "x", "batch": "b"}]})


class JointApplicationTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "joint.sqlite3"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)

    def dispatch(self, action, data):
        return self.app.dispatch(action, data)[0]

    def test_preview_does_not_persist_but_open_does(self):
        preview = self.dispatch("plan-joint-draw", ROSTER_211)
        self.assertEqual(preview["status"], "ready")
        with self.assertRaises(ServiceError) as missing:
            self.dispatch("inspect-joint-draw", {"session": SESSION})
        self.assertEqual(missing.exception.code, "joint_session_unknown")
        opened = self.dispatch("create-joint-draw", ROSTER_211)
        self.assertEqual(len(opened["slips"]), 12)
        stored = self.dispatch("query-joint-draw", {"session": SESSION})
        self.assertEqual(stored["session"], SESSION)
        self.assertEqual(stored["slips"], opened["slips"])
        self.assertEqual(stored["registered_count"], 0)

    def test_impossible_open_is_structured_error_and_leaves_no_audit(self):
        before = self.app.recent_actions()
        roster = {"session": "five", "machines": [
            {"id": f"m{i}", "batch": "b"} for i in range(5)]}
        with self.assertRaises(ServiceError) as caught:
            self.dispatch("open-joint-draw", roster)
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.code, "joint_draw_unavailable")
        self.assertIn("开不了签", str(caught.exception))
        self.assertEqual(self.app.recent_actions(), before)

    def test_session_id_reuse_with_different_roster_conflicts(self):
        self.dispatch("create-joint-draw", ROSTER_211)
        with self.assertRaises(ServiceError) as caught:
            self.dispatch("create-joint-draw", ROSTER_22)
        self.assertEqual(caught.exception.code, "joint_session_conflict")
        # Same payload is a replay of the stored sheet.
        again = self.dispatch("create-joint-draw", ROSTER_211)
        self.assertEqual(again["selected"]["multiplicities"], [6, 0, 0, 0, 0, 6])
        # Server/client timestamps do not change the roster identity.
        timed_a = self.dispatch("create-joint-draw", {**ROSTER_211, "created_at": 1796890000})
        timed_b = self.dispatch("create-joint-draw", {**ROSTER_211, "created_at": 1796890099})
        self.assertEqual(timed_a["slips"], timed_b["slips"])

    def test_lamp_registration_idempotent_conflicting_and_validated(self):
        self.dispatch("create-joint-draw", ROSTER_211)
        first = self.dispatch("register-lamp-color",
                              {"session": SESSION, "slip_no": 1, "color": "red"})
        self.assertFalse(first["duplicate"])
        repeat = self.dispatch("record-lamp-color",
                               {"session": SESSION, "slip_number": "1", "lamp": "红"})
        self.assertTrue(repeat["duplicate"])
        with self.assertRaises(ServiceError) as conflict:
            self.dispatch("register-lamp-color",
                          {"session": SESSION, "slip_no": 1, "color": "green"})
        self.assertEqual(conflict.exception.code, "lamp_color_conflict")
        with self.assertRaises(ServiceError) as bad_slip:
            self.dispatch("register-lamp-color",
                          {"session": SESSION, "slip_no": 0, "color": "red"})
        self.assertEqual(bad_slip.exception.status, 422)
        with self.assertRaises(ServiceError) as bad_color:
            self.dispatch("register-lamp-result",
                          {"session": SESSION, "slip_no": 2, "color": "amber"})
        self.assertEqual(bad_color.exception.status, 422)
        view = self.dispatch("inspect-joint-draw", {"session": SESSION})
        self.assertEqual(view["lamp_colors"]["1"], "red")
        self.assertEqual(view["unregistered_slip_numbers"], list(range(2, 13)))

    def test_late_batch_records_all_count_for_the_session(self):
        self.dispatch("create-joint-draw", ROSTER_211)
        records = [{"slip_no": n, "color": "red" if n <= 6 else "green",
                    "observed_at": 1796890000 - n} for n in range(1, 13)]
        result = self.dispatch("register-lamp-records",
                               {"session": SESSION, "records": records})
        self.assertEqual(result["registered_count"], 12)
        history = self.dispatch("list-lamp-records", {"session": SESSION})
        self.assertEqual(len(history["records"]), 12)
        review = self.dispatch("review-batch-inbound", {"session": SESSION})
        self.assertEqual(review["verdict"], "one_batch_confirmed_bad")
        self.assertEqual(review["confirmed_bad_batches"], ["B1"])
        self.assertEqual(review["inbound_batches"], ["B2", "B3"])

    def test_draws_run_without_replacement_and_explicit_replay_is_safe(self):
        self.dispatch("create-joint-draw", ROSTER_1111)
        first = self.dispatch("draw-joint-slip", {"session": SESSION, "slip_no": 3})
        self.assertEqual(first["drawn_slip_no"], 3)
        replay = self.dispatch("draw-joint-slip", {"session": SESSION, "slip_no": 3})
        self.assertTrue(replay["replayed"])
        drawn = {3}
        for seed in range(11):
            result = self.dispatch("pick-joint-slip", {"session": SESSION, "seed": seed})
            drawn.add(result["drawn_slip_no"])
        self.assertEqual(drawn, set(range(1, 13)))
        # Explicit replay after exhaustion still answers instead of erroring.
        exhausted_replay = self.dispatch("draw-joint-slip",
                                         {"session": SESSION, "slip_no": 7})
        self.assertTrue(exhausted_replay["replayed"])
        with self.assertRaises(ServiceError) as exhausted:
            self.dispatch("draw-joint-slip", {"session": SESSION})
        self.assertEqual(exhausted.exception.code, "all_slips_drawn")
        sessions = self.dispatch("list-joint-draws", {})
        self.assertEqual(sessions["sessions"][0]["session"], SESSION)
        self.assertEqual(sessions["sessions"][0]["drawn_count"], 12)

    def test_inbound_distinguishes_confirmed_bad_from_not_yet_inspected(self):
        # 2+1+1 chosen book: slips 1-6 touch B1 only; 7-12 pair B2 with B3.
        self.dispatch("create-joint-draw", ROSTER_211)
        self.dispatch("register-lamp-records", {"session": SESSION, "records": [
            {"slip_no": n, "color": "red" if n <= 6 else "green"} for n in range(1, 13)]})
        confirmed = self.dispatch("inspect-batch-inbound", {"session": SESSION})
        self.assertEqual(confirmed["verdict"], "one_batch_confirmed_bad")
        self.assertIsNotNone(confirmed["only_suspected"])
        self.assertTrue(confirmed["only_suspected"]["determined_bad"])
        self.assertEqual(confirmed["only_suspected"]["certainty"], "confirmed_bad")
        statuses = {b["batch"]: b["status"] for b in confirmed["batches"]}
        self.assertEqual(statuses, {"B1": "confirmed_bad", "B2": "cleared", "B3": "cleared"})

        # A fresh session with only green evidence on slips that never touch B1:
        # B1 is the sole suspect but all-good remains possible -> not inspected.
        pending_roster = {"session": "pending", "machines": ROSTER_211["machines"]}
        self.dispatch("create-joint-draw", pending_roster)
        self.dispatch("register-lamp-records", {"session": "pending", "records": [
            {"slip_no": n, "color": "green"} for n in range(7, 13)]})
        pending = self.dispatch("batch-inbound-review", {"session": "pending"})
        self.assertEqual(pending["verdict"], "one_batch_unverified")
        self.assertEqual(pending["suspected_batches"], ["B1"])
        self.assertEqual(pending["unverified_batches"], ["B1"])
        self.assertEqual(pending["inbound_batches"], ["B2", "B3"])
        self.assertFalse(pending["only_suspected"]["determined_bad"])
        self.assertEqual(pending["only_suspected"]["certainty"], "unverified")

    def test_all_green_evidence_clears_every_batch(self):
        self.dispatch("create-joint-draw", ROSTER_1111)
        self.dispatch("register-lamp-records", {"session": SESSION, "records": [
            {"slip_no": n, "color": "green"} for n in range(1, 13)]})
        review = self.dispatch("review-inbound-batches", {"session": SESSION})
        self.assertEqual(review["verdict"], "all_clear")
        self.assertEqual(review["inbound_batches"], ["b1", "b2", "b3", "b4"])
        self.assertEqual(review["suspected_batches"], [])

    def test_two_clerks_concurrent_queries_all_answer_and_meet_latency_sla(self):
        self.dispatch("create-joint-draw", ROSTER_22)
        for n in range(1, 13):
            self.dispatch("register-lamp-color",
                          {"session": SESSION, "slip_no": n,
                           "color": "red" if n % 2 else "green"})
        latencies = []
        errors = []
        lock = threading.Lock()

        def clerk():
            for _ in range(50):
                started = time.perf_counter()
                try:
                    self.app.dispatch("inspect-joint-draw", {"session": SESSION})
                except Exception as exc:  # noqa: BLE001 - the SLA test wants every answer
                    errors.append(exc)
                finally:
                    elapsed = (time.perf_counter() - started) * 1000
                    with lock:
                        latencies.append(elapsed)

        def late_records():
            # A registrar keeps writing (repeated identical readings are replay).
            for i in range(40):
                self.app.dispatch("register-lamp-color",
                                  {"session": SESSION, "slip_no": (i % 12) + 1,
                                   "color": "red" if ((i % 12) + 1) % 2 else "green"})

        with ThreadPoolExecutor(max_workers=3) as pool:
            f1 = pool.submit(clerk)
            f2 = pool.submit(clerk)
            writer = pool.submit(late_records)
            f1.result()
            f2.result()
            writer.result()

        self.assertEqual(errors, [])
        self.assertEqual(len(latencies), 100)
        within = sum(latency <= 100 for latency in latencies)
        ratio = within / len(latencies)
        if ratio < 0.95:  # report the distribution if the environment is starved
            ordered = sorted(latencies)
            self.fail(f"Only {within}/100 queries within 100ms; "
                      f"median={ordered[50]:.1f} p95={ordered[95]:.1f} max={ordered[-1]:.1f}ms")
        self.assertGreaterEqual(ratio, 0.95)


class JointScenarioFixtureTests(unittest.TestCase):
    def test_joint_draw_fixture_plays_end_to_end(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "scenario.sqlite3", configure, ACTIONS,
                          REPLAY_ACTIONS)
        steps = load_steps(FIXTURE_DIRECTORY / "joint-draw.json")
        result = play(app, steps)
        self.assertEqual(result["passed"], len(steps))
        names = {event["action"] for event in app.recent_actions(100)}
        self.assertIn("create-joint-draw", names)
        self.assertIn("review-batch-inbound", names)


if __name__ == "__main__":
    unittest.main()
