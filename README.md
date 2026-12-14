# SMP School Table Extractor

A local command-line utility for exporting rendered HTML tables from the SMP school-detail pages. Its configured scope is exactly the six EMIS codes supplied for this task; `--codes` can select a subset for a first pass but rejects codes outside that set. It signs in once, processes each `/school-detail/{EMIS}` page in the same browser session, and writes a timestamped export bundle on the machine running the tool.

## What it captures

- HTML `<table>` elements in the detail page, including tables rendered in hidden tab panels.
- Local tab/pill controls *and* tab-like button pairs (the portal's Milk/Biscuit
  switch is a plain `<button id="tab-milk">`, not a declared tab), plus supported
  collapsed sections that can reveal additional tables. Each view is loaded
  completely when it is entered, so a table behind a tab is never left at page 1.
- Common pagination controls inside pagination/pager containers, with a configurable safety limit.
- Table captions/nearby headings, headers, rows, source URLs, and capture contexts for auditing.
- Header `rowspan`/`colspan` layout and key/value tables without a `<thead>`.

Pagination is read from each table's own pager and its "Showing 1 to 5 of 18
entries" line. The tool first asks DataTables to show **all** rows through its
length selector; if that is unavailable it walks the numbered pages. Every table
records how many rows the portal reported, so a short capture cannot pass as
complete.

It does **not** follow unrelated links or other portal modules, and it does not scan tables inside iframes. It does not bypass authentication, CAPTCHA, rate limits, or other access controls. It extracts HTML tables, not data rendered only as charts or non-table UI widgets. The tab and pagination handling is deliberately heuristic; reconcile the first run's counts with the portal before using the export for official reporting.

## Install

Python 3.10 or newer is recommended.

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1

python -m pip install -r requirements.txt
python -m playwright install chromium
```

## Run

By default, the browser is visible, the six supplied codes are used, and credentials are prompted only if a login form appears. The password prompt is hidden.

```bash
python -m smp_extractor
```

For a single-school first pass:

```bash
python -m smp_extractor --codes 32230155
```

The default command processes all six configured codes. `--codes` accepts a subset of those six for a first-pass check; it rejects any code outside the configured scope:

```bash
python -m smp_extractor --codes 32230155 32230183
```

Useful options:

```text
--output-dir PATH   Parent directory for timestamped bundles (default: exports)
--delay SECONDS     Delay between school pages (default: 1.5)
--timeout SECONDS   Navigation timeout (default: 45)
--max-pages N       Maximum page advances per table (default: 100)
--headless          Hide the Chromium window
--non-interactive   Read SMP_USERNAME and SMP_PASSWORD from the environment; never prompt
```

For an unattended run, set `SMP_USERNAME` and `SMP_PASSWORD` in the process environment, then use `--non-interactive`. Do not put credentials in source code, command-line arguments, `.env` files, or an export; set environment variables through your shell or an approved secret manager. Interactive prompts are preferred on a personal workstation.

## Output

Each run creates a timestamped folder under `exports/` containing:

- `smp_tables.xlsx` — a `Summary` worksheet and one worksheet per captured table.
- `csv/` — one CSV file per table, encoded as UTF-8 with BOM for spreadsheet compatibility.
- `run_manifest.json` — requested codes, status, row/table counts, headers, source URLs, capture contexts, and warnings; it does not contain table values or credentials. Credential-like URL query parameters are redacted in provenance metadata.

Each table also records completeness: `rows captured`, `rows expected (portal)`,
`rows missing`, and `pages captured / expected`. A school whose tables did not
reach the portal's own row totals is reported with status **`incomplete`**, prints
a warning, and makes the CLI exit non-zero — so an incomplete export is never
mistaken for a finished one. The same fields appear in `run_manifest.json`
(`rows_expected`, `rows_missing`, `complete`, `pages_captured`, `pages_expected`,
`pager_kind`).

A third status, **`unstable`**, covers a complete capture whose portal controls
were flaky: every table reached the row total the portal reported, but a pager
or collapse control could not be activated (usually because the "show all"
length selector had already rendered the table). The data is whole, so the CLI
exits zero and the Sheets sync accepts the bundle, while the warning stays in
the manifest and in the run summary.

A **tab** that cannot be opened is different: its panel's tables were never
captured, so the school is `incomplete` even when every captured table reached
its own row total. Those tabs are listed in `uncaptured_views` in
`run_manifest.json`, and the run fails, so a five-table export where the portal
shows six can never pass as finished.

The workbook writes portal values as explicit text cells, preserving leading zeros and preventing values from being interpreted as Excel formulas. CSV has no cell types, so formula-like values are prefixed with an apostrophe to reduce spreadsheet formula-injection risk; use the workbook when exact displayed values are required. No HTML snapshots, screenshots, or browser storage state are saved.

## Run it in GitHub Actions

The repository ships a worker workflow, `.github/workflows/smp-extract.yml`, so the
extraction can run on GitHub and keep the data in the repository itself — no local
Python or Chromium install needed.

### One-time setup

1. Add repository secrets **`SMP_USERNAME`** and **`SMP_PASSWORD`** under
   *Settings → Secrets and variables → Actions*. The workflow refuses to run without them.
2. Make sure Actions is allowed to push: *Settings → Actions → General → Workflow
   permissions* must allow **Read and write permissions** (the workflow also declares
   `permissions: contents: write`).
3. If the branch is protected, allow the `github-actions[bot]` identity to push, or
   run the workflow from an unprotected branch. Without push rights the export still
   uploads as a run artifact, but is not committed.
4. **Keep the repository private.** Committed exports contain real school data.

### Run it

*Actions → SMP table extract → Run workflow*. Optional inputs:

| Input | Default | Purpose |
| --- | --- | --- |
| `codes` | all six | Space/comma-separated subset of the configured EMIS codes |
| `delay` | `2.0` | Seconds between school pages |
| `max_pages` | `100` | Pagination safety cap per table view |
| `keep_last` | `30` | How many bundles to retain in the repository |
| `publish` | `true` | Commit the bundle back to the branch |

A daily `schedule` trigger runs at 18:00 UTC (11:00 pm Pakistan Standard Time).
GitHub Actions scheduled workflows run from the repository's default branch, so this
schedule becomes active after the change is merged there. Concurrent runs on the same
branch are serialised by a `concurrency` group, so two runs never race on the commit.
The extraction retries failed or incomplete captures up to three total attempts; only
a complete capture is published. The follow-up Sheets sync retries transient failures
up to three times before marking the run failed.

### Caching (set up once, saves most of the run time)

Two caches make repeat runs much cheaper. Both are `actions/cache` entries, so
they are populated by the first run and reused from then on:

| Cache | Path | Key | Saves |
| --- | --- | --- | --- |
| pip downloads and wheels | `~/.cache/pip` | hash of `requirements.txt` + the setup script | ~3 s, and far more on a cold PyPI |
| Chromium build | `~/.cache/ms-playwright` | runner OS/arch + exact Playwright pin + hash of `requirements.txt` | ~170 MB download, ~15-18 s |

Playwright is pinned to an exact version in `requirements.txt` because every
release expects its own Chromium build; the cache key includes that pin, so a
version bump cannot restore an older browser. On a cache hit
`scripts/setup_workflow_env.py` skips the download, then **launches Chromium
once** to prove the cached build works. If the launch fails — for example because
a stale cache was restored or the runner image changed — the script repairs it in
place with `playwright install --with-deps chromium` and verifies the launch again
instead of requiring someone to delete the cache by hand. The OS libraries
Chromium needs are not part of the browser cache, so they are installed on a
cache miss and during any repair.

Setup timings are printed at the end of the step and written to the run summary,
so it is obvious whether a run was a hit or a miss and whether a repair happened.
The test workflow (`checks.yml`) shares the pip cache key and uses
`--skip-browser`, since the unit tests never launch a browser.

```bash
# see what the workflow would do on this machine, without installing anything
python scripts/setup_workflow_env.py --dry-run
```

### What the worker does

1. Resolves the pinned Playwright version, restores the pip and Chromium caches,
   installs whatever is missing, and runs the unit tests.
2. Runs `python -m smp_extractor --non-interactive --headless --output-dir <runner temp>`.
   The browser always runs headless on a runner; the `headless` input only matters on a
   self-hosted runner with a display.
3. `scripts/publish_exports.py` copies the newest bundle to `data/exports/<run_id>/`,
   appends it to `data/exports/index.json` (status and row/table totals only, no table
   values), and prunes bundles beyond `keep_last`.
4. Commits `data/exports` and pushes to the branch the run started from.
5. Uploads the bundle as a workflow artifact (kept 30 days) on every run, including
   failures, and writes a per-school summary table to the run's summary page.

```text
data/exports/
├── index.json                     # newest-first run index
└── 20261111_090000/               # one bundle per run
    ├── smp_tables.xlsx
    ├── run_manifest.json
    └── csv/...
```

`data/exports` is committed; `exports/` (local CLI output) stays git-ignored.
Failures — missing secrets, an expired account, a changed login form, or HTTP 429 —
fail the job with a clear message and commit nothing.

### When a run fails

Navigation is judged on the **response**, not on a load state. The portal's pages
pull in third-party analytics that can hang for minutes from a runner, and a
`domcontentloaded` wait used to burn the whole 45-second timeout and fail the run
even though the HTML — and every table — had already arrived. Now a navigation is
tried for a short window (bounded, and independent of `--timeout`); a committed
2xx document that is still loading its sub-resources is accepted, settled, and
checked for rendered tables, and only a page that never commits is treated as a
failure. Requests to known tracker hosts are aborted in the browser context for
the same reason (`SMP_KEEP_THIRD_PARTY=1` disables that if a portal needs one).

A single navigation is retried three times with growing backoff, and each
**school** is retried up to three times from a clean `about:blank` page, so one
flaky school no longer costs the run its bundle. 429 and other 4xx answers still
fail fast, and rate limiting or a lost session stops the run instead of retrying.

A "Portal preflight check" step probes the site with `curl` before extraction, so
the run summary immediately says whether the portal answered the runner at all.
If the extractor still cannot produce a bundle (exit 2), the workflow retries the
whole run once after 30 s before giving up. If it still cannot finish, it writes
a `failure_report.json` into the run's `smp-export-<run_id>` artifact (error type
and message, requested codes, timestamp) and the failure step repeats it as a run
annotation. The report is never committed into `data/exports` — only complete
bundles are.

`.github/workflows/checks.yml` runs the unit tests on every push and pull request.

## Fill the Google Sheet

The exported bundle is the source for the **SMP Master Sheet Marhan Male**
workbook. `scripts/sync_sheets.py` maps the bundle onto the four data tabs and
leaves the Summary tab alone, because Summary is formula-driven and recalculates
itself.

```bash
# what would be written, without contacting Google
python scripts/sync_sheets.py --dry-run

# write it (needs a spreadsheet id and credentials)
export SMP_SHEET_ID=1oz7edUR9ZKT-Knm7Lp90p5NsuPAhi7ytQz5GDlkfZPA
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account.json
python scripts/sync_sheets.py --bundle data/exports/20261111_080706
```

| Tab | Filled with |
| --- | --- |
| `Milk Received` / `Biscuits Received` | One `Date`/`Quantity` pair per receipt, from INVENTORY RECEIVING DATA |
| `Milk Consumption` / `Biscuit Consumption` | One column per service day, from the two CONSUMPTION tables |
| `Summary` | Not written — its formulas read the four tabs above |
| `RAW Milk` / `Raw Biscuits` | **Never written**; they are maintained by hand |

Rows 1-7 of each tab are the header plus the six schools (in EMIS order, so row 2
keeps Sr. No. 145); row 8 is the totals header and rows 9-14 are the per-school
totals. Those totals are rebuilt as `=SUM(...)` over the tab's own quantity or
date columns, so adding a receipt or a service day needs no formula editing.

The mapping refuses rather than guesses. It stops with exit code 2 when the
bundle has fewer or more than six schools, when any school is not `ok`, when any
table is marked incomplete, or when a tab would need more than 60 service days.
For a bundle that fits those limits, the sync adds columns to the *end* of a
managed tab when a new receipt or service day arrives, so the school year can
grow without a manual sheet edit. Pass `--no-widen` to refuse a narrow tab
instead; the run log reports every tab it widened. Re-running on the same bundle
is safe: the ranges are rewritten from scratch, and date columns a previous,
wider bundle left behind are cleared.

### Run it in GitHub Actions

`.github/workflows/sync-sheets.yml` runs this automatically after a successful
`SMP table extract` run, and on demand.

1. Add repository secrets **`SMP_SHEET_ID`** (the workbook id from its URL) and
   **`GOOGLE_SERVICE_ACCOUNT_JSON`** (a service-account key, pasted verbatim).
2. Share the workbook with the service account's `client_email` as **Editor**,
   otherwise every write fails with a 403.

The sync step enables `pipefail` so a refused bundle (exit code 2) fails the job
instead of being hidden by `tee`. Check the run's *Google Sheets sync* summary
for the exact bundle, ranges, and columns added.

The key is written to a file under `$RUNNER_TEMP` (outside the workspace), is
never echoed, and is deleted at the end of the job. `service-account*.json` is
git-ignored so a local copy cannot be committed by accident.

Because the sync writes into a Google Sheet rather than the repository, the job
needs no write permission to this repository.

## Security and operating notes

- Use this only for schools and records you are authorized to access and export under your organization’s policy.
- The export can contain sensitive education data. Keep the output directory access-controlled, do not upload it to unapproved services, and delete it when no longer needed. This applies equally to `data/exports` when the workflow commits bundles into the repository: a public repository would publish the data.
- Credentials are held only in memory for the run and are not written to output files. The browser session is closed when the run ends.
- The utility waits between schools, uses modest waits while paging, and stops if the portal returns HTTP 429. Do not lower the delay to evade portal protections.
- If the portal changes its login form or table controls, the run will report errors/warnings rather than attempting to defeat access controls.

## Tests

```bash
python -m unittest discover -s tests -v
```

Some tests execute the collector's browser JavaScript against
`tests/fixtures/portal_datatable.html` (markup captured from the portal) using
Node and jsdom, which is what keeps the pager logic honest without signing in. If
`node` or jsdom is unavailable those cases skip; everything else still runs.

```bash
# optional: enable the DOM-backed pager tests
npm install jsdom        # or place jsdom in /tmp/jsdom/node_modules
```

The tests cover table normalization (headers, spans, key/value rows, duplicate snapshots), safe Excel/CSV export, CLI code-scope validation, the export publisher used by the GitHub Actions worker (staging, index, pruning), and the Google Sheets mapping (`tests/test_sheet_plan.py`, `tests/test_sync_sheets.py`). The Sheets tests build a synthetic bundle, drive a fake Sheets client, and pin the mapping against the committed bundle whose totals were reconciled against the workbook — no credentials or network needed. A further set of static checks loads the workflow files and rejects expressions GitHub cannot evaluate where they are placed (for example `runner.*` inside a job's `env:`, which otherwise makes the whole workflow file invalid). They do not sign in to or exercise the live portal. The first live run should be checked against the portal's displayed table and pagination counts.
