#!/usr/bin/env python3
"""Unit tests for flag_audit.py. Run: python3 -m unittest test_flag_audit -v"""

import json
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


class MinReferencesTests(unittest.TestCase):
    """v0.4: --min-references N reports only flags referenced at least N times."""

    def tree(self):
        # hot: 3 references, warm: 2, cold: 1
        return make_tree({
            "a.py": "is_enabled('hot')\nis_enabled('warm')\nis_enabled('cold')\n",
            "b.py": "feature_flag('hot')\nfeature_flag('warm')\n",
            "c.py": "flags.get('hot')\n",
        })

    def names(self, result):
        return {f["flag"] for f in result["flags"]}

    def test_min_zero_reports_all(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=0)
        self.assertEqual(self.names(result), {"hot", "warm", "cold"})
        self.assertEqual(result["total_flags"], 3)
        self.assertEqual(result["min_references"], 0)

    def test_min_one_reports_all(self):
        # Every reported flag has >= 1 reference by construction, so 1 == 0.
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=1)
        self.assertEqual(self.names(result), {"hot", "warm", "cold"})

    def test_min_two_excludes_single_reference(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=2)
        self.assertEqual(self.names(result), {"hot", "warm"})
        self.assertEqual(result["total_flags"], 2)

    def test_exact_boundary_is_included(self):
        # warm has exactly 2 references; >= N must include it, N+1 must not.
        at = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=2)
        self.assertIn("warm", self.names(at))
        above = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=3)
        self.assertEqual(self.names(above), {"hot"})

    def test_min_above_max_returns_empty(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=99)
        self.assertEqual(result["flags"], [])
        self.assertEqual(result["total_flags"], 0)

    def test_missing_flag_not_reported(self):
        # A flag name with no references anywhere is simply absent, filtered or not.
        root = make_tree({"app.py": "is_enabled('present')\n"})
        for n in (0, 1, 5):
            result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS, min_references=n)
            self.assertNotIn("absent-flag", self.names(result))
        empty = flag_audit.audit(make_tree({"app.py": "x = 1\n"}),
                                 flag_audit.DEFAULT_PATTERNS, min_references=2)
        self.assertEqual(empty["flags"], [])
        self.assertEqual(empty["total_flags"], 0)

    def test_negative_min_references_rejected(self):
        with self.assertRaises(ValueError):
            flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, min_references=-1)

    def test_filter_does_not_hide_expired_markers(self):
        # The filter trims the flags list only; the expiry gate must still see
        # markers belonging to flags the filter removed.
        root = make_tree({"flags.py": "# expiry: 2020-01-01\nis_enabled('cold')\n"})
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS, min_references=5)
        self.assertEqual(result["flags"], [])
        self.assertTrue(result["expired_markers"])

    def test_cli_min_references_text(self):
        proc = subprocess.run(
            [sys.executable, SCRIPT, self.tree(), "--min-references", "2"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("Feature flags found: 2 (min-references=2)", proc.stdout)
        self.assertIn("hot", proc.stdout)
        self.assertNotIn("cold", proc.stdout)

    def test_cli_min_references_json_and_csv(self):
        proc = subprocess.run(
            [sys.executable, SCRIPT, self.tree(), "--min-references", "3", "--format", "json"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn('"total_flags": 1', proc.stdout)
        self.assertIn('"min_references": 3', proc.stdout)
        proc = subprocess.run(
            [sys.executable, SCRIPT, self.tree(), "--min-references", "2", "--format", "csv"],
            capture_output=True, text=True)
        lines = proc.stdout.strip().splitlines()
        self.assertEqual(len(lines), 3)  # header + hot + warm
        self.assertTrue(any(line.startswith("hot,3,") for line in lines))

    def test_cli_negative_min_references_errors(self):
        proc = subprocess.run(
            [sys.executable, SCRIPT, self.tree(), "--min-references", "-1"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--min-references must be >= 0", proc.stderr)

    def test_cli_filter_keeps_fail_on_expired_gate(self):
        root = make_tree({"flags.py": "# sunset: 2021-06-30\nis_enabled('gone')\n"})
        proc = subprocess.run(
            [sys.executable, SCRIPT, root, "--min-references", "5", "--fail-on-expired"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL", proc.stdout)


class ExcludeTests(unittest.TestCase):
    def tree(self):
        return make_tree({
            "app.py": "is_enabled('checkout-v2')\n",
            "tests/test_app.py": "is_enabled('checkout-v2')\nis_enabled('test-only-flag')\n",
            "pkg/fixtures/data.py": "is_enabled('fixture-flag')\n",
        })

    def names(self, result):
        return {f["flag"] for f in result["flags"]}

    def test_no_exclude_counts_everything(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS)
        self.assertEqual(self.names(result), {"checkout-v2", "test-only-flag", "fixture-flag"})
        self.assertEqual(result["exclude"], [])

    def test_exclude_directory_glob(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  exclude=["tests/*"])
        self.assertEqual(self.names(result), {"checkout-v2", "fixture-flag"})
        checkout = next(f for f in result["flags"] if f["flag"] == "checkout-v2")
        self.assertEqual(checkout["references"], 1)

    def test_exclude_nested_glob_and_filename_glob(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  exclude=["*/fixtures/*", "test_*.py"])
        self.assertEqual(self.names(result), {"checkout-v2"})

    def test_exclude_also_skips_expiry_markers(self):
        root = make_tree({
            "app.py": "is_enabled('live')\n",
            "tests/old.py": "# expiry: 2020-01-01\nis_enabled('dead')\n",
        })
        kept = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS)
        self.assertTrue(kept["expired_markers"])
        skipped = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS, exclude=["tests/*"])
        self.assertEqual(skipped["expired_markers"], {})
        self.assertEqual(self.names(skipped), {"live"})

    def test_cli_exclude_repeatable(self):
        proc = subprocess.run(
            [sys.executable, SCRIPT, self.tree(),
             "--exclude", "tests/*", "--exclude", "*/fixtures/*", "--format", "json"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn('"total_flags": 1', proc.stdout)
        self.assertIn('"tests/*"', proc.stdout)

    def test_cli_exclude_disarms_fail_on_expired(self):
        root = make_tree({
            "app.py": "is_enabled('live')\n",
            "tests/old.py": "# sunset: 2021-06-30\nis_enabled('dead')\n",
        })
        proc = subprocess.run(
            [sys.executable, SCRIPT, root, "--exclude", "tests/*", "--fail-on-expired"],
            capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("FAIL", proc.stdout)


class JsonFormatTests(unittest.TestCase):
    """v0.6: stable --format json schema (schema_version 1).

    JSON output existed before, but as an undocumented dump of the
    internal dict. These tests pin the documented contract: flag list
    with full reference counts, summary, applied filters, and the
    existing --min-references / --exclude / --fail-on-expired behaviour.
    """

    def tree(self):
        # hot: 3 references, warm: 2, cold: 1, plus a test-only flag
        return make_tree({
            "a.py": "is_enabled('hot')\nis_enabled('warm')\nis_enabled('cold')\n",
            "b.py": "feature_flag('hot')\nfeature_flag('warm')\n",
            "c.py": "flags.get('hot')\n",
            "tests/test_a.py": "is_enabled('test-only')\n",
        })

    def run_json(self, root, *extra):
        proc = subprocess.run(
            [sys.executable, SCRIPT, root, "--format", "json", *extra],
            capture_output=True, text=True)
        return proc, json.loads(proc.stdout) if proc.stdout.strip() else None

    def test_json_schema_and_reference_counts(self):
        proc, data = self.run_json(self.tree())
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["total_flags"], 4)
        counts = {f["flag"]: f["references"] for f in data["flags"]}
        self.assertEqual(counts, {"hot": 3, "warm": 2, "cold": 1, "test-only": 1})
        # Flags are sorted by name for stable diffs.
        self.assertEqual([f["flag"] for f in data["flags"]],
                         sorted(counts))
        self.assertEqual(data["summary"], {
            "total_flags": 4, "total_references": 7,
            "single_reference_flags": 2, "expired_marker_files": 0})
        self.assertEqual(data["filters"], {"min_references": 0, "exclude": [], "sort_by": "name", "only_stale_days": None, "owners": []})
        # Backwards-compatible top-level keys are still present.
        self.assertEqual(data["min_references"], 0)
        self.assertEqual(data["exclude"], [])
        self.assertEqual(data["expired_markers"], {})

    def test_json_respects_min_references(self):
        proc, data = self.run_json(self.tree(), "--min-references", "2")
        self.assertEqual(proc.returncode, 0)
        self.assertEqual({f["flag"] for f in data["flags"]}, {"hot", "warm"})
        self.assertEqual(data["summary"]["total_references"], 5)
        self.assertEqual(data["filters"]["min_references"], 2)

    def test_json_respects_exclude(self):
        proc, data = self.run_json(self.tree(), "--exclude", "tests/*")
        self.assertEqual(proc.returncode, 0)
        self.assertNotIn("test-only", {f["flag"] for f in data["flags"]})
        self.assertEqual(data["total_flags"], 3)
        self.assertEqual(data["filters"]["exclude"], ["tests/*"])

    def test_json_alias_matches_format_json(self):
        root = self.tree()
        a = subprocess.run([sys.executable, SCRIPT, root, "--format", "json"],
                           capture_output=True, text=True)
        b = subprocess.run([sys.executable, SCRIPT, root, "--json"],
                           capture_output=True, text=True)
        self.assertEqual(a.returncode, b.returncode)
        self.assertEqual(json.loads(a.stdout), json.loads(b.stdout))

    def test_json_empty_tree(self):
        proc, data = self.run_json(make_tree({"app.py": "x = 1\n"}))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(data["flags"], [])
        self.assertEqual(data["summary"]["total_references"], 0)

    def test_json_fail_on_expired_still_gates(self):
        root = make_tree({"flags.py": "# expiry: 2020-01-01\nis_enabled('stale')\n"})
        proc, data = self.run_json(root, "--fail-on-expired")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(data["summary"]["expired_marker_files"], 1)
        self.assertTrue(data["expired_markers"])

    def test_to_json_locations_capped_but_count_full(self):
        result = flag_audit.audit(
            make_tree({f"f{i}.py": "is_enabled('everywhere')\n" for i in range(25)}),
            flag_audit.DEFAULT_PATTERNS)
        data = json.loads(flag_audit.to_json(result))
        self.assertEqual(data["flags"][0]["references"], 25)
        self.assertEqual(len(data["flags"][0]["locations"]), 20)
        self.assertEqual(data["summary"]["total_references"], 25)


class SortByTests(unittest.TestCase):
    """v0.7: --sort-by references (most-referenced first, ties by name)."""

    def tree(self):
        # zeta: 3 references, alpha: 2, beta: 2, gamma: 1
        return make_tree({
            "a.py": "is_enabled('zeta')\nis_enabled('alpha')\nis_enabled('beta')\nis_enabled('gamma')\n",
            "b.py": "feature_flag('zeta')\nfeature_flag('alpha')\nfeature_flag('beta')\n",
            "c.py": "flags.get('zeta')\n",
        })

    def order(self, result):
        return [f["flag"] for f in result["flags"]]

    def test_default_is_name_order(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS)
        self.assertEqual(self.order(result), ["alpha", "beta", "gamma", "zeta"])
        self.assertEqual(result["sort_by"], "name")

    def test_references_order_with_name_tiebreak(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  sort_by="references")
        # zeta(3) first; alpha/beta tie at 2 broken by name; gamma(1) last.
        self.assertEqual(self.order(result), ["zeta", "alpha", "beta", "gamma"])

    def test_invalid_sort_by_rejected(self):
        with self.assertRaises(ValueError):
            flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS, sort_by="age")

    def test_sort_composes_with_min_references(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  min_references=2, sort_by="references")
        self.assertEqual(self.order(result), ["zeta", "alpha", "beta"])

    def test_cli_sort_by_text_json_csv(self):
        root = self.tree()
        proc = subprocess.run([sys.executable, SCRIPT, root, "--sort-by", "references"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        lines = [l for l in proc.stdout.splitlines() if l.startswith("- ")]
        self.assertTrue(lines[0].startswith("- zeta: 3"))
        proc = subprocess.run([sys.executable, SCRIPT, root, "--sort-by", "references",
                               "--format", "json"], capture_output=True, text=True)
        data = json.loads(proc.stdout)
        self.assertEqual([f["flag"] for f in data["flags"]],
                         ["zeta", "alpha", "beta", "gamma"])
        self.assertEqual(data["filters"]["sort_by"], "references")
        proc = subprocess.run([sys.executable, SCRIPT, root, "--sort-by", "references",
                               "--format", "csv"], capture_output=True, text=True)
        rows = proc.stdout.strip().splitlines()
        self.assertTrue(rows[1].startswith("zeta,3,"))
        self.assertTrue(rows[4].startswith("gamma,1,"))

    def test_cli_invalid_sort_by_errors(self):
        proc = subprocess.run([sys.executable, SCRIPT, self.tree(), "--sort-by", "age"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)

    def test_sort_does_not_change_expiry_gate(self):
        root = make_tree({"flags.py": "# expiry: 2020-01-01\nis_enabled('old')\n"})
        proc = subprocess.run([sys.executable, SCRIPT, root, "--sort-by", "references",
                               "--fail-on-expired"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("FAIL", proc.stdout)


class OnlyStaleDaysTests(unittest.TestCase):
    """v0.8: --only-stale-days N keeps expired / due-within-N-days flags."""

    TODAY = flag_audit.date(2026, 12, 24)

    def tree(self):
        return make_tree({
            "a.py": "# expiry: 2026-12-01\nis_enabled('already-expired')\n",
            "b.py": "# remove-by: 2027-01-10\nis_enabled('due-soon')\n",
            "c.py": "# expiry: 2027-01-23\nis_enabled('due-at-cutoff')\n",
            "d.py": "# expiry: 2027-06-01\nis_enabled('due-later')\n",
            "e.py": "is_enabled('no-marker')\n",
        })

    def names(self, result):
        return {f["flag"] for f in result["flags"]}

    def test_default_reports_all_with_expiry_fields(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  today=self.TODAY)
        self.assertEqual(self.names(result), {"already-expired", "due-soon",
                         "due-at-cutoff", "due-later", "no-marker"})
        by_name = {f["flag"]: f for f in result["flags"]}
        self.assertEqual(by_name["due-soon"]["earliest_expiry"], "2027-01-10")
        self.assertIsNone(by_name["no-marker"]["earliest_expiry"])
        self.assertEqual(result["only_stale_days"], None)

    def test_within_30_days_includes_boundary_excludes_later_and_unmarked(self):
        # Cutoff = 2026-12-24 + 30 days = 2027-01-23, inclusive.
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  only_stale_days=30, today=self.TODAY)
        self.assertEqual(self.names(result),
                         {"already-expired", "due-soon", "due-at-cutoff"})

    def test_zero_days_means_expired_only(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  only_stale_days=0, today=self.TODAY)
        self.assertEqual(self.names(result), {"already-expired"})
        # expired_markers is independent of the filter.
        self.assertTrue(result["expired_markers"])

    def test_earliest_marker_across_files_wins(self):
        root = make_tree({
            "a.py": "# expiry: 2028-01-01\nis_enabled('shared')\n",
            "b.py": "# expiry: 2020-01-01\nfeature_flag('shared')\n",
        })
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS,
                                  only_stale_days=0, today=self.TODAY)
        self.assertEqual(self.names(result), {"shared"})
        self.assertEqual(result["flags"][0]["expiry_dates"],
                         ["2020-01-01", "2028-01-01"])

    def test_negative_rejected(self):
        with self.assertRaises(ValueError):
            flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                             only_stale_days=-1, today=self.TODAY)

    def test_cli_text_json_and_gate(self):
        root = make_tree({
            "a.py": "# expiry: 2020-01-01\nis_enabled('gone')\n",
            "b.py": "# expiry: 2999-01-01\nis_enabled('future')\n",
            "c.py": "is_enabled('unmarked')\n",
        })
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--only-stale-days", "0"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("gone", proc.stdout)
        self.assertIn("earliest expiry: 2020-01-01", proc.stdout)
        self.assertNotIn("future", proc.stdout)
        self.assertNotIn("unmarked", proc.stdout)
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--only-stale-days", "0", "--format", "json",
                               "--fail-on-expired"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        data = json.loads(proc.stdout)
        self.assertEqual(data["filters"]["only_stale_days"], 0)
        self.assertEqual([f["flag"] for f in data["flags"]], ["gone"])

    def test_cli_negative_errors(self):
        proc = subprocess.run([sys.executable, SCRIPT, self.tree(),
                               "--only-stale-days", "-1"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("--only-stale-days must be >= 0", proc.stderr)


class MarkdownFormatTests(unittest.TestCase):
    """v0.9: --format markdown renders a PR-ready table."""

    def tree(self):
        return make_tree({
            "a.py": "# expiry: 2020-01-01\nis_enabled('old-flag')\nis_enabled('old-flag')\n",
            "b.py": "is_enabled('lonely')\n",
        })

    def test_table_rows_and_expiry(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS)
        out = flag_audit.to_markdown(result)
        self.assertIn("## Feature flags found: 2", out)
        self.assertIn("| Flag | References |", out)
        self.assertIn("`old-flag` | 2 | no | 2020-01-01", out)
        self.assertIn("`lonely` | 1 | yes | -", out)

    def test_expired_markers_section(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS)
        out = flag_audit.to_markdown(result)
        self.assertIn("### Expired expiry markers", out)
        self.assertIn("2020-01-01", out)

    def test_empty_report_still_renders(self):
        result = flag_audit.audit(make_tree({"a.py": "x = 1\n"}),
                                  flag_audit.DEFAULT_PATTERNS)
        out = flag_audit.to_markdown(result)
        self.assertIn("Feature flags found: 0", out)
        self.assertIn("No flags matched", out)

    def test_pipe_and_backtick_escaped(self):
        result = {"flags": [{"flag": "a|b`c", "references": 1,
                             "single_reference": True,
                             "earliest_expiry": None,
                             "locations": ["x|y.py:1"]}],
                  "expired_markers": {}, "total_flags": 1}
        out = flag_audit.to_markdown(result)
        self.assertIn(r"a\|b\`c", out)
        self.assertIn(r"x\|y.py:1", out)

    def test_sort_and_filter_apply(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  sort_by="references", min_references=2)
        out = flag_audit.to_markdown(result)
        self.assertIn("old-flag", out)
        self.assertNotIn("lonely", out)

    def test_cli_markdown_and_gate(self):
        root = self.tree()
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--format", "markdown"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("| Flag |", proc.stdout)
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--format", "markdown", "--fail-on-expired"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)


class OwnerFilterTests(unittest.TestCase):
    """v1.0: --owner NAME keeps flags with an owner marker in a referencing file."""

    def tree(self):
        return make_tree({
            "pay.py": "# owner: payments-team\nis_enabled('new-checkout')\n",
            "search.py": "# Owner: Search-Team\nis_enabled('beta-search')\n",
            "misc.py": "is_enabled('unowned-flag')\n",
        })

    def names(self, result):
        return {f["flag"] for f in result["flags"]}

    def test_default_reports_all_with_owners_field(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS)
        self.assertEqual(self.names(result),
                         {"new-checkout", "beta-search", "unowned-flag"})
        by = {f["flag"]: f for f in result["flags"]}
        self.assertEqual(by["new-checkout"]["owners"], ["payments-team"])
        self.assertEqual(by["unowned-flag"]["owners"], [])
        self.assertEqual(result["owners"], [])

    def test_owner_filter_case_insensitive_and_hides_unowned(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  owners=["PAYMENTS-TEAM"])
        self.assertEqual(self.names(result), {"new-checkout"})

    def test_multiple_owners_union(self):
        result = flag_audit.audit(self.tree(), flag_audit.DEFAULT_PATTERNS,
                                  owners=["payments-team", "search-team"])
        self.assertEqual(self.names(result), {"new-checkout", "beta-search"})

    def test_unknown_owner_empty_and_gate_unchanged(self):
        root = make_tree({"a.py": "# owner: team-a\n# expiry: 2020-01-01\nis_enabled('old')\n"})
        result = flag_audit.audit(root, flag_audit.DEFAULT_PATTERNS,
                                  owners=["nobody"])
        self.assertEqual(result["flags"], [])
        self.assertTrue(result["expired_markers"])

    def test_cli_owner_text_and_json(self):
        root = self.tree()
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--owner", "payments-team"],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0)
        self.assertIn("owner=payments-team", proc.stdout)
        self.assertIn("[owner: payments-team]", proc.stdout)
        self.assertNotIn("unowned-flag", proc.stdout)
        proc = subprocess.run([sys.executable, SCRIPT, root,
                               "--owner", "search-team", "--format", "json"],
                              capture_output=True, text=True)
        data = json.loads(proc.stdout)
        self.assertEqual(data["filters"]["owners"], ["search-team"])
        self.assertEqual([f["flag"] for f in data["flags"]], ["beta-search"])
        self.assertEqual(data["flags"][0]["owners"], ["Search-Team"])
