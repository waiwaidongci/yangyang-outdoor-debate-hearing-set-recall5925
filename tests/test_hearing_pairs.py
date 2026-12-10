"""Test receiver compatibility, charge coverage and measured stock balance."""
from service.domain import hearing_pairs
from tests.test_domain_workflow import Workbench


class HearingTests(Workbench):
    def setUp(self):
        super().setUp()
        self.catalog = {row["id"]: hearing_pairs.asset(row) for row in self.inventory["rows"][:-1]}
        self.rows = [hearing_pairs.measurement(row) for row in self.initial["measurements"]]
        self.query = {"channels": ["c1", "c2"], "sets": 2, "minimum_charge": 72, "limit": 2}

    def test_available_ports_cover_both_channels(self):
        result = hearing_pairs.rank(self.catalog, self.rows, self.query, self.at)[0]
        self.assertEqual({pair["channel"] for pair in result["pairs"]}, {"c1", "c2"})
        self.assertEqual({pair["cradle"] for pair in result["pairs"]}, {"bank-2"})

    def test_greedy_port_reuse_cannot_allocate_same_last_slot_twice(self):
        self.catalog["bank-2"]["ports"] = 1
        self.assertFalse(hearing_pairs.rank(self.catalog, self.rows, self.query, self.at))

    def test_charge_threshold_is_inclusive_and_disabled_receiver_has_no_candidate(self):
        request = self.query | {"minimum_charge": 85}
        self.assertTrue(hearing_pairs.rank(self.catalog, self.rows, request, self.at))
        self.catalog["hearing-green"]["enabled"] = False
        self.assertFalse(hearing_pairs.rank(self.catalog, self.rows, request, self.at))

    def test_socket_mismatch_derives_pairing_violation(self):
        self.catalog["bank-2"]["socket"] = "mini-b"
        problems = hearing_pairs.analyze(self.catalog, self.rows)
        self.assertEqual([entry["rule"] for entry in problems], ["pairing", "pairing"])

    def test_conservation_residual_audits_amount_not_only_boolean(self):
        first = self.rows[0] | {"issued": 1}
        facts = hearing_pairs.analyze(self.catalog, [first, self.rows[1]])
        residual = next(issue["residual"] for issue in facts if issue["rule"] == "stock_conservation")
        self.assertEqual(residual, 1)

    def test_duplicate_physical_asset_with_empty_row_is_not_silent(self):
        extra = self.rows[0] | {"event": "second-listing", "units": 0, "on_hand": 0}
        issues = hearing_pairs.analyze(self.catalog, [self.rows[0], extra])
        self.assertEqual(issues[0]["rule"], "receiver_duplicate")
