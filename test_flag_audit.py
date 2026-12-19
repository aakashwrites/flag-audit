#!/usr/bin/env python3
"""Unit tests for flag_audit.py. Run: python3 -m unittest test_flag_audit -v"""

import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flag_audit

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "flag_audit.py")


def make_tree(files):
    tmp = tempfile.mkdtemp()
    for rel, content in files.items():
        path = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(content)
    return tmp


class AuditTests(unittest.TestCase):
    def test_finds_flag_references(self):
        root = make_tree({
            "app.py": "if is_enabled('new-checkout'):\n    pass\n",
            "other.py": "x = feature_flag('beta-search')\n",
        })
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        names = {f["flag"] for f in result["flags"]}
        self.assertEqual(names, {"new-checkout", "beta-search"})
        self.assertEqual(result["total_flags"], 2)

    def test_single_reference_flagged(self):
        root = make_tree({"app.py": "is_enabled('only-once')\n"})
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        self.assertTrue(result["flags"][0]["single_reference"])

    def test_expired_marker_detected(self):
        root = make_tree({
            "flags.py": "# expiry: 2020-01-01\nis_enabled('old-flag')\n",
        })
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        self.assertTrue(result["expired_markers"])

    def test_future_marker_not_expired(self):
        root = make_tree({
            "flags.py": "# remove-by: 2999-01-01\nis_enabled('future-flag')\n",
        })
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        self.assertEqual(result["expired_markers"], {})

    def test_skips_vendored_dirs(self):
        root = make_tree({
            "node_modules/pkg/index.js": "is_enabled('vendored')\n",
            "src/app.js": "is_enabled('real')\n",
        })
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        names = {f["flag"] for f in result["flags"]}
        self.assertEqual(names, {"real"})


class CliTests(unittest.TestCase):
    def run_cli(self, root, *extra):
        return subprocess.run(
            [sys.executable, SCRIPT, root, *extra],
            capture_output=True, text=True,
        )

    def test_fail_on_expired_exit_code(self):
        root = make_tree({"flags.py": "# sunset: 2021-06-30\nis_enabled('gone')\n"})
        proc = self.run_cli(root, "--fail-on-expired")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL", proc.stdout)

    def test_clean_tree_exit_zero(self):
        root = make_tree({"app.py": "is_enabled('fresh')\n"})
        proc = self.run_cli(root, "--fail-on-expired")
        self.assertEqual(proc.returncode, 0)

    def test_json_mode_with_failure(self):
        root = make_tree({"flags.py": "# expires: 2019-12-31\nis_enabled('stale')\n"})
        proc = self.run_cli(root, "--json", "--fail-on-expired")
        self.assertEqual(proc.returncode, 1)
        self.assertIn('"total_flags": 1', proc.stdout)


if __name__ == "__main__":
    unittest.main()


class TestCsvFormat(unittest.TestCase):
    def test_csv_header_and_rows(self):
        from flag_audit import to_csv
        result = {"flags": [
            {"flag": "new_checkout", "references": 3, "locations": ["a.py:1", "b.py:2"], "single_reference": False},
            {"flag": "old_banner", "references": 1, "locations": ["c.py:9"], "single_reference": True},
        ], "expired_markers": {}, "total_flags": 2}
        lines = to_csv(result).strip().splitlines()
        self.assertEqual(lines[0], "flag,references,single_reference,first_location")
        self.assertEqual(lines[1], "new_checkout,3,no,a.py:1")
        self.assertEqual(lines[2], "old_banner,1,yes,c.py:9")

    def test_csv_empty_result_is_header_only(self):
        from flag_audit import to_csv
        out = to_csv({"flags": [], "expired_markers": {}, "total_flags": 0})
        self.assertEqual(out.strip(), "flag,references,single_reference,first_location")
