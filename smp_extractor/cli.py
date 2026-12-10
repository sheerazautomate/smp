from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .collector import (
    DEFAULT_BASE_URL,
    DEFAULT_CODES,
    ExtractionError,
    extract_schools,
)
from .exporters import TOOL_VERSION, write_export_bundle

#: Statuses that mean "a complete bundle". ``unstable`` is a complete capture
#: whose portal controls were flaky; the warnings remain in the manifest.
COMPLETE_STATUSES = frozenset({"ok", "unstable"})


def _validate_codes(codes: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    allowed = set(DEFAULT_CODES)
    for code in codes:
        value = str(code).strip()
        if value not in allowed:
            raise ValueError(
                f"EMIS code {value!r} is outside the six-code scope configured for this tool."
            )
        if value not in seen:
            cleaned.append(value)
            seen.add(value)
    if not cleaned:
        raise ValueError("No EMIS codes were provided.")
    return cleaned


def _validate_base_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Base URL must be a full http:// or https:// URL.")
    if parsed.username or parsed.password:
        raise ValueError("Do not put credentials in the base URL.")
    if parsed.query or parsed.fragment:
        raise ValueError("Base URL must not include a query string or fragment.")
    return value.strip().rstrip("/")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="smp-extractor",
        description=(
            "Sign in to the SMP portal and export rendered school-detail tables "
            "to a local Excel workbook and CSV files."
        ),
    )
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="Portal base URL.")
    parser.add_argument(
        "--codes",
        nargs="+",
        help="Subset of the six configured EMIS codes. Defaults to all six."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("exports"),
        help="Local parent directory for timestamped export bundles (default: exports).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.5,
        help="Seconds to wait between school pages (default: 1.5).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=45,
        help="Navigation timeout in seconds (default: 45).",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=100,
        help="Maximum pagination advances per view (default: 100).",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run Chromium without a visible window. By default, the browser is visible.",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Do not prompt; read SMP_USERNAME and SMP_PASSWORD from the environment.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _write_failure_report(
    output_dir: Path,
    base_url: str,
    codes: list[str],
    exc: BaseException,
) -> None:
    """Record why a hard failure happened so the run artifact keeps evidence.

    When navigation or authentication fails the extractor exits 2 without a
    bundle, and the workflow's artifact upload then has nothing to keep. This
    file is deliberately *not* a bundle directory containing run_manifest.json,
    so ``publish_exports.py`` still reports "no completed export bundle" and
    never commits a failure report into ``data/exports``.
    """
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        report = {
            "tool": "smp-table-extractor",
            "version": TOOL_VERSION,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "base_url": base_url,
            "requested_codes": list(codes),
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        path = output_dir / "failure_report.json"
        path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"Failure report written: {path}", file=sys.stderr)
    except OSError as write_exc:
        print(f"Could not write the failure report: {write_exc}", file=sys.stderr)


def _print_results(results: list, output_dir: Path) -> None:
    print("\nExtraction summary")
    print("=" * 72)
    for result in results:
        expected = result.rows_expected
        rows = f"{result.row_count} row(s)"
        if expected and expected != result.row_count:
            rows = f"{result.row_count} of {expected} row(s) — {expected - result.row_count} missing"
        print(
            f"{result.emis_code}: {result.status} | "
            f"{result.table_count} table(s), {rows}"
        )
        if result.error:
            print(f"  Error: {result.error}")
        for warning in result.warnings:
            print(f"  Note: {warning}")
    print(f"\nExport bundle: {output_dir.resolve()}")
    print(f"Workbook: {output_dir / 'smp_tables.xlsx'}")
    print(f"CSV files: {output_dir / 'csv'}")
    print(f"Manifest: {output_dir / 'run_manifest.json'}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        requested_codes = args.codes if args.codes is not None else list(DEFAULT_CODES)
        codes = _validate_codes(requested_codes)
        base_url = _validate_base_url(args.base_url)
        if args.delay < 0:
            raise ValueError("--delay must be zero or greater.")
        if args.timeout < 1:
            raise ValueError("--timeout must be at least one second.")
        if not 1 <= args.max_pages <= 1000:
            raise ValueError("--max-pages must be between 1 and 1000.")
    except ValueError as exc:
        parser.error(str(exc))

    print(f"Portal: {base_url}")
    print(f"EMIS codes: {', '.join(codes)}")
    print("Credentials are requested only if the portal presents a login form.")
    print("No password is written to the export or source files.\n")

    try:
        results = extract_schools(
            base_url,
            codes,
            delay_seconds=args.delay,
            headless=args.headless,
            timeout_seconds=args.timeout,
            max_pages=args.max_pages,
            non_interactive=args.non_interactive,
        )
        output_dir = write_export_bundle(results, base_url, args.output_dir)
    except (ExtractionError, OSError, ValueError) as exc:
        print(f"Extraction failed: {exc}", file=sys.stderr)
        _write_failure_report(args.output_dir, base_url, codes, exc)
        return 2
    except KeyboardInterrupt:
        print("\nCancelled by user. No further portal requests will be made.", file=sys.stderr)
        return 130

    _print_results(results, output_dir)
    # ``unstable`` means the data is whole but a UI control could not be driven
    # (the table was still completed through another path). Failing the run on
    # that made complete exports look broken; the warning stays in the manifest
    # and in the printout above.
    return 0 if all(result.status in COMPLETE_STATUSES for result in results) else 1
