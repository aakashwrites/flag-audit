#!/usr/bin/env python3
"""flag_audit.py — find feature-flag references in a codebase and age them.

Scans a directory tree for common feature-flag call patterns, reports each
flag name with the files that reference it, and flags names that look stale
(no reference found outside the flag definition file, or a TODO/expiry marker
whose date has passed).

Usage:
    python3 flag_audit.py ./src
    python3 flag_audit.py ./src --format json
    python3 flag_audit.py ./src --format csv > flags.csv
    python3 flag_audit.py ./src --patterns "flags.is_enabled,feature_flag"
    python3 flag_audit.py ./src --min-references 3
    python3 flag_audit.py ./src --exclude "tests/*" --exclude "*/fixtures/*"
    python3 flag_audit.py ./src --sort-by references
    python3 flag_audit.py ./src --only-stale-days 30
    python3 flag_audit.py ./src --format markdown > flags.md
    python3 flag_audit.py ./src --owner payments-team

--format json emits a stable machine-readable report (schema_version 1):
each flag with its full reference count and up to 20 locations, plus
expired_markers, a summary block, and the filters that were applied
(min_references / exclude), so CI jobs can diff or gate on it safely.
--json is kept as an alias.

--exclude takes glob patterns matched against each file's path relative to
the scan root (repeat the flag for several patterns). Excluded files are
skipped entirely: their flag references do not count and their expiry
markers do not gate --fail-on-expired. Use it to keep test fixtures and
vendored code from inflating reference counts.

--sort-by references orders flags most-referenced first (ties broken by
name, so output stays deterministic); --sort-by name (the default) keeps
the alphabetical order earlier versions used, so existing diffs and JSON
consumers see no change unless they opt in. Sorting applies identically
to text, JSON and CSV output, and JSON echoes it in filters.sort_by.

--only-stale-days N (v0.8) reports only flags whose earliest expiry
marker (in a file referencing the flag) falls on or before today + N
days: already-expired flags plus flags due for removal within N days.
Flags with no expiry marker, or only a later one, are hidden. It is a
triage filter for cleanup sprints; expired_markers and
--fail-on-expired are computed independently and unchanged. Every flag
now also carries expiry_dates / earliest_expiry (additive JSON fields).

--format markdown (v0.9) renders the same report as a GitHub-flavoured
Markdown table (flag, references, single-reference marker, earliest
expiry, first location) plus an expired-markers section, ready to paste
into a pull-request comment, issue or cleanup-sprint note. Pipe and
backtick characters in names/paths are escaped so the table cannot break.
Ordering, filters and the --fail-on-expired exit code behave exactly as
in the other formats.

--owner NAME (v1.0) reports only flags owned by NAME, where ownership is
declared with an "owner: NAME" marker in a file that references the flag
(same convention as expiry markers). Repeat --owner for several teams;
matching is case-insensitive. Every flag now carries an additive
"owners" list. Flags with no owner marker are hidden when --owner is
given, so an unowned flag surfaces in the unfiltered report as cleanup
work rather than silently belonging to nobody. expired_markers and
--fail-on-expired are unchanged.

No dependencies beyond the Python 3 standard library.
"""

import argparse
import csv
import fnmatch
import io
import json
import os
import re
import sys
from collections import defaultdict
from datetime import date, timedelta

DEFAULT_PATTERNS = [
    r"is_enabled\(\s*['\"]([\w.\-]+)['\"]",
    r"feature_flag\(\s*['\"]([\w.\-]+)['\"]",
    r"flags\.get\(\s*['\"]([\w.\-]+)['\"]",
    r"variation\(\s*['\"]([\w.\-]+)['\"]",
    r"getFlag\(\s*['\"]([\w.\-]+)['\"]",
]

EXPIRY_RE = re.compile(r"(?:expiry|expires|remove[- ]by|sunset)\s*[:=]?\s*(\d{4}-\d{2}-\d{2})", re.I)
OWNER_RE = re.compile(r"\bowner\s*[:=]\s*([A-Za-z0-9][\w.\-]*)", re.I)
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
TEXT_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".rb", ".go", ".php", ".cs", ".md", ".txt", ".yaml", ".yml", ".json"}


def iter_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if os.path.splitext(name)[1].lower() in TEXT_EXTS:
                yield os.path.join(dirpath, name)


def _excluded(path, root, exclude):
    """True when path (relative to root) matches any exclude glob.

    Patterns match the relative path with forward slashes, so "tests/*"
    excludes a top-level tests directory and "*/fixtures/*" excludes a
    fixtures directory at any depth. A pattern without a slash also
    matches the bare filename at any depth (e.g. "*.snap").
    """
    if not exclude:
        return False
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    name = os.path.basename(path)
    return any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(name, pat)
               for pat in exclude)


def audit(root, patterns, min_references=0, exclude=(), sort_by="name",
          only_stale_days=None, today=None, owners=()):
    """Scan root and report flags referenced at least min_references times.

    min_references=0 (the default) reports every flag found: a flag only
    enters the report when it has at least one reference, so 0 and 1 behave
    identically. The filter applies to the flags list (and total_flags)
    only; expired_markers is computed independently, so --fail-on-expired
    still gates on expiry markers even for flags the filter hides.

    exclude is a sequence of glob patterns (see _excluded). Excluded files
    are skipped entirely: neither their references nor their expiry
    markers are counted, unlike min_references which hides flags but
    keeps the expiry gate.

    sort_by="name" (default) orders flags alphabetically, as before.
    sort_by="references" orders most-referenced first, ties by name,
    which surfaces the flags whose removal would touch the most code.
    """
    if min_references < 0:
        raise ValueError("min_references must be >= 0")
    if sort_by not in ("name", "references"):
        raise ValueError("sort_by must be 'name' or 'references'")
    if only_stale_days is not None and only_stale_days < 0:
        raise ValueError("only_stale_days must be >= 0")
    compiled = [re.compile(p) for p in patterns]
    refs = defaultdict(set)
    expiries = {}
    file_owners = {}
    for path in iter_files(root):
        if _excluded(path, root, exclude):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as fh:
                for lineno, line in enumerate(fh, 1):
                    for rx in compiled:
                        for m in rx.finditer(line):
                            refs[m.group(1)].add(f"{path}:{lineno}")
                    em = EXPIRY_RE.search(line)
                    if em:
                        expiries.setdefault(path, []).append(em.group(1))
                    om = OWNER_RE.search(line)
                    if om:
                        file_owners.setdefault(path, []).append(om.group(1))
        except OSError:
            continue
    today_date = today or date.today()
    today = today_date.isoformat()
    cutoff = None
    if only_stale_days is not None:
        cutoff = (today_date + timedelta(days=only_stale_days)).isoformat()
    report = []
    for flag in sorted(refs):
        locations = sorted(refs[flag])
        if len(locations) < min_references:
            continue
        flag_files = {loc.rsplit(":", 1)[0] for loc in locations}
        expiry_dates = sorted({d for f in flag_files
                               for d in expiries.get(f, [])})
        earliest = expiry_dates[0] if expiry_dates else None
        flag_owners = sorted({o for f in flag_files
                              for o in file_owners.get(f, [])},
                             key=str.lower)
        if owners and not ({o.lower() for o in flag_owners}
                           & {o.lower() for o in owners}):
            continue
        if cutoff is not None and (earliest is None or earliest > cutoff):
            continue
        report.append({
            "flag": flag,
            "references": len(locations),
            "locations": locations[:20],
            "single_reference": len(locations) == 1,
            "expiry_dates": expiry_dates,
            "earliest_expiry": earliest,
            "owners": flag_owners,
        })
    if sort_by == "references":
        report.sort(key=lambda f: (-f["references"], f["flag"]))
    expired = {p: [d for d in ds if d < today] for p, ds in expiries.items()}
    expired = {p: ds for p, ds in expired.items() if ds}
    return {"flags": report, "expired_markers": expired,
            "total_flags": len(report), "min_references": min_references,
            "exclude": list(exclude), "sort_by": sort_by,
            "only_stale_days": only_stale_days,
            "owners": list(owners)}


def to_json(result):
    """Render the audit result as stable JSON (schema_version 1).

    The top-level keys from earlier versions (flags, expired_markers,
    total_flags, min_references, exclude) are kept unchanged for
    backwards compatibility. v0.6 adds schema_version, a summary block
    (total reference count, single-reference flag count, expired-marker
    file count) and a filters block echoing the min_references/exclude
    filters the report was produced under, so a stored JSON artifact
    says how it was filtered. Flags are sorted by name by default, or
    most-referenced first with --sort-by references (v0.7, echoed as
    filters.sort_by); each flag's
    "references" is the full count even though "locations" is capped
    at 20 entries.
    """
    flags = result["flags"]
    payload = {
        "schema_version": 1,
        "flags": flags,
        "expired_markers": {path: result["expired_markers"][path]
                            for path in sorted(result["expired_markers"])},
        "total_flags": result["total_flags"],
        "min_references": result["min_references"],
        "exclude": list(result["exclude"]),
        "summary": {
            "total_flags": result["total_flags"],
            "total_references": sum(f["references"] for f in flags),
            "single_reference_flags": sum(1 for f in flags if f["single_reference"]),
            "expired_marker_files": len(result["expired_markers"]),
        },
        "filters": {
            "min_references": result["min_references"],
            "exclude": list(result["exclude"]),
            "sort_by": result.get("sort_by", "name"),
            "only_stale_days": result.get("only_stale_days"),
            "owners": list(result.get("owners", [])),
        },
    }
    return json.dumps(payload, indent=2)


def to_csv(result):
    """Render the audit result as CSV: one row per flag, for spreadsheets and CI artifacts."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["flag", "references", "single_reference", "first_location"])
    for item in result["flags"]:
        writer.writerow([
            item["flag"],
            item["references"],
            "yes" if item["single_reference"] else "no",
            item["locations"][0] if item["locations"] else "",
        ])
    return buf.getvalue()



def _md_escape(text):
    """Escape characters that would break a Markdown table cell."""
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("`", "\\`").replace("\n", " ")


def to_markdown(result):
    """Render the audit result as a Markdown table for PRs/issues (v0.9).

    One row per flag in the report's existing order (so --sort-by and the
    filters apply unchanged), then an expired-markers section when any
    exist. An empty report still renders the header and a "No flags"
    line, so a pasted comment never looks like a failed run.
    """
    lines = [
        f"## Feature flags found: {result['total_flags']}",
        "",
        "| Flag | References | Single reference | Earliest expiry | First location |",
        "| --- | ---: | :---: | --- | --- |",
    ]
    if not result["flags"]:
        lines.append("| _No flags matched._ |  |  |  |  |")
    for item in result["flags"]:
        lines.append(
            "| `{flag}` | {refs} | {single} | {expiry} | `{loc}` |".format(
                flag=_md_escape(item["flag"]),
                refs=item["references"],
                single="yes" if item["single_reference"] else "no",
                expiry=item.get("earliest_expiry") or "-",
                loc=_md_escape(item["locations"][0]) if item["locations"] else "-",
            ))
    if result["expired_markers"]:
        lines += ["", "### Expired expiry markers", ""]
        for path in sorted(result["expired_markers"]):
            dates = ", ".join(result["expired_markers"][path])
            lines.append(f"- `{_md_escape(path)}`: {dates}")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser(description="Audit feature-flag references in a codebase.")
    ap.add_argument("root", nargs="?", default=".", help="Directory to scan (default: current directory)")
    ap.add_argument("--format", choices=["text", "json", "csv", "markdown"], default="text",
                    help="Output format: text (default), json, csv (one row per flag), "
                         "or markdown (table for PRs/issues)")
    ap.add_argument("--json", action="store_true", help="Emit JSON instead of text (alias for --format json)")
    ap.add_argument("--patterns", help="Comma-separated regex patterns with one capture group for the flag name")
    ap.add_argument("--fail-on-expired", action="store_true",
                    help="Exit with code 1 when any expiry marker date has passed (for CI gates)")
    ap.add_argument("--min-references", type=int, default=0, metavar="N",
                    help="Only report flags referenced at least N times (default: 0, report all)")
    ap.add_argument("--sort-by", choices=["name", "references"], default="name",
                    help="Flag order: name (default, alphabetical) or references "
                         "(most-referenced first, ties by name)")
    ap.add_argument("--only-stale-days", type=int, default=None, metavar="N",
                    help="Only report flags whose earliest expiry marker is on or "
                         "before today + N days (expired or due within N days)")
    ap.add_argument("--owner", action="append", default=[], metavar="NAME",
                    help="Only report flags with an 'owner: NAME' marker in a "
                         "referencing file (repeatable, case-insensitive)")
    ap.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                    help="Skip files whose path relative to the scan root matches GLOB "
                         "(repeatable, e.g. --exclude 'tests/*')")
    args = ap.parse_args()
    if args.min_references < 0:
        ap.error("--min-references must be >= 0")
    if args.only_stale_days is not None and args.only_stale_days < 0:
        ap.error("--only-stale-days must be >= 0")
    patterns = args.patterns.split(",") if args.patterns else DEFAULT_PATTERNS
    result = audit(args.root, patterns, min_references=args.min_references,
                   exclude=args.exclude, sort_by=args.sort_by,
                   only_stale_days=args.only_stale_days, owners=args.owner)
    failed = bool(args.fail_on_expired and result["expired_markers"])
    fmt = "json" if args.json else args.format
    if fmt == "json":
        print(to_json(result))
        return 1 if failed else 0
    if fmt == "csv":
        print(to_csv(result), end="")
        return 1 if failed else 0
    if fmt == "markdown":
        print(to_markdown(result), end="")
        return 1 if failed else 0
    suffix = f" (min-references={args.min_references})" if args.min_references > 0 else ""
    if args.only_stale_days is not None:
        suffix += f" (only-stale-days={args.only_stale_days})"
    if args.owner:
        suffix += f" (owner={','.join(args.owner)})"
    print(f"Feature flags found: {result['total_flags']}{suffix}")
    for item in result["flags"]:
        note = "  <- single reference, check if dead" if item["single_reference"] else ""
        if item.get("earliest_expiry"):
            note += f"  [earliest expiry: {item['earliest_expiry']}]"
        if item.get("owners"):
            note += f"  [owner: {', '.join(item['owners'])}]"
        print(f"- {item['flag']}: {item['references']} reference(s){note}")
        for loc in item["locations"][:5]:
            print(f"    {loc}")
    if result["expired_markers"]:
        print("\nExpired expiry markers (removal date has passed):")
        for path, ds in result["expired_markers"].items():
            print(f"- {path}: {', '.join(ds)}")
    if failed:
        print("\nFAIL: expired feature-flag markers found (--fail-on-expired).")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
