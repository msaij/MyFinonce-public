import unittest

from app import costs_data


class CostDataTests(unittest.TestCase):
    def test_scheme_without_official_source_is_unknown(self):
        specs = costs_data.get_scheme_cost_specs(1, "360 One Balanced Hybrid Fund", "", "Direct")
        self.assertIsNone(specs["expense_ratio"])
        self.assertEqual(specs["ter_status"], costs_data.STATUS_UNKNOWN)
        self.assertNotEqual(specs["ter_status"], costs_data.STATUS_OFFICIAL)
        self.assertNotEqual(specs["ter_status"], costs_data.STATUS_LEGACY)

    def test_unmatched_scheme_ter_is_unknown(self):
        specs = costs_data.get_scheme_cost_specs(2, "Definitely Not A Real Scheme Name Xyz", "", "Direct")
        self.assertIsNone(specs["expense_ratio"])
        self.assertEqual(specs["ter_status"], costs_data.STATUS_UNKNOWN)

    def test_estimate_current_ter_drag(self):
        # Average holding value * TER% * (days / 365.25) -- 365.25, not 365, so 365
        # days is very slightly under "1 year" and the result is a hair below the
        # naive 105000 * 1% = 1050.0.
        drag = costs_data.estimate_current_ter_drag(100000, 110000, 365, 1.0)
        expected = 105000 * 0.01 * (365 / 365.25)
        self.assertAlmostEqual(drag, expected, places=6)

    def test_estimate_current_ter_drag_requires_a_ter(self):
        self.assertIsNone(costs_data.estimate_current_ter_drag(100000, 110000, 365, None))

    def test_the_plan_and_what_follows_it_are_dropped_from_the_name_key(self):
        n = costs_data.normalize_scheme_name
        for name in ("HDFC Top 100 Fund - Direct Plan - Growth Option", "HDFC Top 100 Fund - Regular Plan - IDCW",
                     "HDFC Top 100 Fund Direct Growth", "HDFC Top 100 Fund"):
            self.assertEqual(n(name), "hdfc top 100 fund", name)

    def test_regular_savings_is_a_fund_name_not_a_plan(self):
        """The key used to stop at the first "Regular": every Regular Savings Fund became
        just its fund house ("hdfc", "uti"), a key any other scheme cut short the same way
        would have matched in the TER sync."""
        n = costs_data.normalize_scheme_name
        self.assertEqual(n("HDFC Regular Savings Fund - Direct Plan - Growth Option"), "hdfc regular savings fund")
        self.assertEqual(n("HDFC Regular Savings Fund - Regular Option - Normal Dividend Option"), "hdfc regular savings fund")
        self.assertEqual(n("UTI - Regular Saving Fund"), "uti regular saving fund")
        self.assertNotEqual(n("Sundaram Regular Savings Fund - GROWTH"), n("Sundaram Large Cap Fund - Regular Plan"))


if __name__ == "__main__":
    unittest.main()
