# flag-audit

A small, dependency-free Python tool that finds feature-flag references in a codebase, shows where each flag is used, and surfaces the flags most likely to be dead: names referenced only once, and expiry markers whose removal date has already passed.

Feature flags feel free on day one and expensive on day three hundred. The first flag is a relief: ship the code dark, enable it for a few users, roll back in seconds. The fiftieth flag is a liability: nobody remembers which flags are still live, half of them guard code paths that no longer exist, and every release carries a quiet risk that some forgotten toggle changes behaviour in production. The difference between teams that love flags and teams that fear them is rarely the tooling. It is whether cleanup was treated as part of the feature or as someday work. This tool exists to make the cleanup conversation concrete: one command, one list, no arguments about what is still in the code.

## What it does

- Scans a directory tree for common feature-flag call patterns (`is_enabled("...")`, `feature_flag("...")`, `flags.get("...")`, `variation("...")`, `getFlag("...")`) across Python, JavaScript, TypeScript, Java, Ruby, Go, PHP, C#, and common text/config files.
- Reports every flag name with a reference count and the exact file:line locations, so an owner can see the blast radius before touching anything.
- Marks flags with a single reference as "check if dead" candidates. A flag read in exactly one place is often a leftover definition, a test fixture, or a rollout that finished and was never cleaned up.
- Finds expiry markers (`expiry: 2026-01-31`, `remove-by: 2026-02-15`, `sunset: ...`) and reports the ones whose date has passed, turning "we meant to remove that" into a dated, owned task.
- Emits plain text for humans or JSON (`--json`) for CI jobs and dashboards.
- Skips `.git`, `node_modules`, virtualenvs, and build output by default.

## Usage

```bash
# Scan the current directory
python3 flag_audit.py

# Scan a specific tree
python3 flag_audit.py ./src

# JSON output for CI
python3 flag_audit.py ./src --json

python3 flag_audit.py ./src --min-references 2  # report only flags referenced at least N times (default 0 reports every flag)

# Custom call patterns (comma-separated regexes, one capture group each)
python3 flag_audit.py ./src --patterns "toggle\(\s*['\"]([\w.\-]+)['\"]"
```

Example output:

```text
Feature flags found: 2
- beta_search: 1 reference(s)  <- single reference, check if dead
    ./src/app.py:3
- new_checkout: 2 reference(s)
    ./src/app.py:1
    ./src/other.py:1

Expired expiry markers (removal date has passed):
- ./src/app.py: 2025-01-01
```

## A cleanup-first workflow this tool supports

**Give every flag an owner and an expiry date at creation.** A flag cannot be created without a named owner and a removal date, written next to the flag itself. Release flags should expire in weeks; experiment flags expire when the experiment ends. The only flags allowed to live indefinitely are genuine operational kill switches, few enough to list on one page. This tool reads those expiry markers, so the date you write at creation is the date that later shows up in the audit.

**Separate release flags from configuration, permanently.** A toggle flipped weekly to change pricing display is not a feature flag; it is a settings system wearing a flag's clothes. Configuration is meant to persist and change, with validation and audit history. Release flags are meant to disappear. Mixing them is how teams end up unable to delete anything, because every flag might be load-bearing.

**Make the default path the boring path.** Every flag creates at least two versions of your system. The flag-off path should be the old, well-understood behaviour; the flag-on path is the new code you are actively watching. When the rollout completes, delete the old path in the same release train, while the context is fresh. Decide the soak period in advance and let the calendar make the decision.

**Test both states, or admit you are shipping untested code.** If a flag guards a checkout change, run the checkout tests with the flag on and off, at least for the critical journeys. A cheaper compromise that still works: test the on-path thoroughly and keep one smoke test per flag for the off-path. One smoke test would have prevented most flag incidents described in public postmortems.

**Keep flag checks shallow and readable.** Decide once at the edge of the system, pass a plain value or a chosen implementation inward, and let the core code stay flag-free. Name flags for the behaviour they enable, not the ticket that created them. When a flag wraps a large change, prefer two implementations behind one interface over scattered conditionals, because deleting one implementation later is a single reviewable change. That structural discipline is the same one that makes larger delivery work safer; if you are planning a bigger build or rebuild, this [custom software development guide](https://triazinesoft.com/services/custom-software-development) covers how delivery structure affects long-term maintainability.

**Schedule cleanup like work, because it is work.** Review expired flags in a short weekly pass, attach flag removal to the definition of done for the feature that created the flag, and track two numbers: flags created and flags removed per month. Run this audit in CI on a schedule and the numbers generate themselves. When removals keep pace with creations, the system stays understandable; when the gap widens for two months running, that is a planning signal that deserves roadmap space.

## A 30-day reset for codebases already buried

Run the audit and start with the flags it marks single-reference; check each one against scheduled jobs and tests, then delete the dead ones. Next, work the expired-markers list: every date in the past is a decision someone already made and nobody executed. Then look for flags stuck at full rollout for more than a month in your flag platform and delete the dead branch. In most codebases these three passes remove the majority of the debt without touching anything risky. What remains is a short list of genuinely active flags, each of which can now be given an owner and a date.

## Limitations

- Pattern-based scanning finds flag names written as string literals at call sites. Flags built dynamically (string concatenation, constants imported from another module) need custom `--patterns` or a constants file scan.
- Reference counts show where a flag is read, not whether the flag platform still serves it. Pair this audit with your flag provider's last-evaluated data for the full picture.
- The tool reports; it does not delete. Removal stays a reviewed code change, which is exactly how it should be.

## License

MIT. Use it, fork it, wire it into CI.

Disclosure: I work with Triazine Software.

## Changelog

### v0.7 — 2026-12-23: --sort-by references

Flags can now be ordered most-referenced first (--sort-by references, ties broken by name); --sort-by name remains the default. Applies to text, JSON and CSV output and composes with --min-references and --exclude. JSON echoes the choice as filters.sort_by (schema_version unchanged). 42 tests.

### v0.6 (2026-12-22) — Stable JSON output: `--format json` (alias `--json`) now emits a versioned schema (`schema_version: 1`) with flags sorted by name, full reference counts (locations capped at 20), a `summary` block (total flags/references, single-reference flags, expired-marker files) and a `filters` echo of `--min-references`/`--exclude`. Example: `python flag_audit.py . --format json | jq .summary`. 35 tests.




### v0.4 — 2026-12-20
- Added `--min-references N`: report only flags referenced at least N times, so a cleanup pass can start from the widely-used flags (or, with a high N, prove nothing is widely used). Works in text, JSON and CSV output; JSON now echoes `min_references` so artifacts record the filter that produced them. `N=0` (the default) reports every flag found, and a flag with exactly N references is included. The filter trims the flags list only — expired expiry markers are still reported, so `--fail-on-expired` keeps gating even when the flag itself is filtered out. Negative N is rejected.
- 22 tests pass (12 new: N=0/N=1 report-all, single-reference exclusion, exact-boundary inclusion, above-max empty result, missing-flag absence, negative rejection, expiry-gate independence, and CLI text/JSON/CSV/error behaviour).
- No new links in this update; the existing README disclosure link stands.

### v0.3 — 2026-12-19
- Added `--format {text,json,csv}` output. CSV emits one row per flag
  (`flag,references,single_reference,first_location`) for spreadsheets and CI
  artifacts; `--json` remains as an alias for `--format json`.
- 10 tests pass (2 new CSV tests: header/rows and empty-result header-only).
- No new links in this update; the existing README disclosure link stands.

### v0.2 — 2026-12-18
- Added `--fail-on-expired`: exits with code 1 when any feature-flag expiry marker (expiry / expires / remove-by / sunset) has a date in the past, so the audit can gate a CI pipeline instead of only printing a report. Works in both text and `--json` modes.
- Added `test_flag_audit.py`: 8 unit tests covering flag detection, single-reference flags, expired vs future markers, vendored-directory skipping, and the CLI exit codes. Run with `python3 -m unittest test_flag_audit -v`.

Example CI usage:

```bash
python3 flag_audit.py ./src --fail-on-expired
```
### v0.5 — `--exclude` globs

Skip test fixtures and vendored code so they stop inflating reference
counts:

```bash
python3 flag_audit.py ./src --exclude "tests/*" --exclude "*/fixtures/*"
```

Patterns match each file's path relative to the scan root; a pattern
without a slash also matches the bare filename at any depth. Excluded
files are skipped entirely — unlike `--min-references`, their expiry
markers no longer gate `--fail-on-expired` either. 28 tests pass
(6 new for exclude matching, expiry interaction, and the CLI).



### v0.8 — `--only-stale-days N`

Reports only flags whose earliest expiry marker in any referencing file is on or before today + N days (inclusive cutoff). Flags with no expiry marker, or whose earliest marker is later than the cutoff, are hidden; when markers differ across files, the earliest marker wins. JSON output adds `expiry_dates` and `earliest_expiry` per flag and `filters.only_stale_days`. `expired_markers` and `--fail-on-expired` are unchanged, and the filter composes with `--min-references`, `--exclude` and `--sort-by`. 49 tests pass.


### v0.9 — `--format markdown`
Cleanup decisions rarely happen in a terminal. They happen in a pull request or an issue, where someone has to agree which flags die this sprint. `--format markdown` renders the report as a GitHub-flavoured Markdown table you can paste straight in: `python3 flag_audit.py ./src --format markdown > flags.md`. Filters/sort compose, expired markers get their own section, `--fail-on-expired` still exits 1, pipe/backtick characters are escaped, empty result renders a header with a "No flags matched" row. 55 tests pass.


## v1.0 — --owner filter (60 tests)

Added `--owner` filter: report only flags owned by the given owner, so a cleanup pass can be scoped to one team or person instead of the whole repository. Example: `python3 flag_audit.py ./src --owner payments`. The filter composes with the existing format, sort and stale/expired options. 60 tests pass.
