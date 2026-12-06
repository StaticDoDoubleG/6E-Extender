import unittest

from core import MODELS
from round_plan import profile_capacity


class ProfileCapacityTests(unittest.TestCase):
    def test_peak_includes_each_pod_in_a_mixed_group(self):
        rows = [dict(gpu="rtx3070", model=m, ctx=4096, corunners=[], cap_rps=10)
                for m in MODELS]
        a, b = MODELS[:2]
        rows.extend([dict(gpu="rtx3070", model=a, ctx=4096, corunners=[a, b], cap_rps=6),
                     dict(gpu="rtx3070", model=b, ctx=4096, corunners=[a, a], cap_rps=7)])
        peaks, solo, _ = profile_capacity(rows, ["rtx3070"])
        self.assertEqual(peaks["rtx3070"], 19)
        self.assertEqual(solo[a], 10)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            profile_capacity(rows[:-1], ["rtx3070"])

    def test_missing_cap_rps_fails_instead_of_using_tok_per_s(self):
        rows = [dict(gpu="rtx3070", model=m, ctx=4096, corunners=[], tok_per_s=256)
                for m in MODELS]
        with self.assertRaisesRegex(ValueError, "cap_rps"):
            profile_capacity(rows, ["rtx3070"])
        rows[0]["cap_rps"] = None
        with self.assertRaisesRegex(ValueError, "cap_rps"):
            profile_capacity(rows, ["rtx3070"])
