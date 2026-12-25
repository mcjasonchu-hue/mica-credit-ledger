#!/usr/bin/env python3
"""Agent Credit Ledger.

A zero-dependency CLI for tracking API credits, GPU hours, platform
balances and subscription perks: face value vs. usable value, expiry
dates, consumption and expirations, with Markdown export.

Data is stored in a local JSON file (default: ~/.credit-ledger.json,
override with --file or the CREDIT_LEDGER_FILE environment variable).

An optional Exa search helper is included. It only runs when the user
provides their own key via the EXA_API_KEY environment variable; no
key is ever stored in the ledger or hard-coded here.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

SCHEMA_VERSION = 1
KINDS = ("api_credit", "gpu_hours", "platform_balance", "subscription", "other")
DEFAULT_FILE = os.environ.get("CREDIT_LEDGER_FILE", "~/.credit-ledger.json")
EXA_SEARCH_URL = "https://api.exa.ai/search"


class LedgerError(Exception):
    """User-facing error with a clean message."""


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def empty_ledger() -> dict:
    return {"schema_version": SCHEMA_VERSION, "next_id": 1, "entries": []}


def load_ledger(path: Path) -> dict:
    if not path.exists():
        return empty_ledger()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise LedgerError(f"Ledger file {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or "entries" not in data:
        raise LedgerError(f"Ledger file {path} has an unexpected format.")
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("next_id", 1 + max((e["id"] for e in data["entries"]), default=0))
    return data


def save_ledger(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(ledger, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------
# Entry logic
# --------------------------------------------------------------------------

def parse_date(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise LedgerError(f"Invalid date {value!r}; expected YYYY-MM-DD.") from exc


def remaining(entry: dict) -> float:
    return round(entry["usable_value"] - entry["consumed"] - entry["expired_amount"], 6)


def entry_status(entry: dict, today: date, soon_days: int = 30) -> str:
    if remaining(entry) <= 0:
        return "depleted"
    expires = parse_date(entry.get("expires"))
    if expires is None:
        return "active"
    if expires < today:
        return "expired"
    if expires <= today + timedelta(days=soon_days):
        return "expiring_soon"
    return "active"


def add_entry(ledger: dict, *, name: str, provider: str, kind: str,
              face_value: float, unit: str, usable_value: float | None,
              expires: str | None, source: str, notes: str,
              today: date) -> dict:
    if kind not in KINDS:
        raise LedgerError(f"Unknown kind {kind!r}; choose one of {', '.join(KINDS)}.")
    if face_value < 0:
        raise LedgerError("Face value cannot be negative.")
    if usable_value is None:
        usable_value = face_value
    if usable_value < 0:
        raise LedgerError("Usable value cannot be negative.")
    if usable_value > face_value:
        raise LedgerError(
            "Usable value cannot exceed face value; "
            "record the amount you can actually spend.")
    parse_date(expires)  # validate format early
    entry = {
        "id": ledger["next_id"],
        "name": name,
        "provider": provider,
        "kind": kind,
        "face_value": face_value,
        "usable_value": usable_value,
        "unit": unit,
        "consumed": 0.0,
        "expired_amount": 0.0,
        "expires": expires,
        "source": source,
        "notes": notes,
        "created": today.isoformat(),
        "events": [{"date": today.isoformat(), "type": "added",
                    "amount": usable_value, "note": source}],
    }
    ledger["entries"].append(entry)
    ledger["next_id"] += 1
    return entry


def find_entry(ledger: dict, entry_id: int) -> dict:
    for entry in ledger["entries"]:
        if entry["id"] == entry_id:
            return entry
    raise LedgerError(f"No entry with id {entry_id}.")


def spend(ledger: dict, entry_id: int, amount: float, note: str,
          today: date) -> dict:
    entry = find_entry(ledger, entry_id)
    if amount <= 0:
        raise LedgerError("Spend amount must be positive.")
    if entry_status(entry, today) == "expired":
        raise LedgerError(
            f"Entry {entry_id} expired on {entry['expires']}; "
            "record it with the expire command instead.")
    if amount > remaining(entry):
        raise LedgerError(
            f"Cannot spend {amount} {entry['unit']}; "
            f"only {remaining(entry)} remains.")
    entry["consumed"] = round(entry["consumed"] + amount, 6)
    entry["events"].append({"date": today.isoformat(), "type": "spent",
                             "amount": amount, "note": note})
    return entry


def expire(ledger: dict, entry_id: int, amount: float | None, note: str,
           today: date) -> dict:
    entry = find_entry(ledger, entry_id)
    if amount is None:
        amount = remaining(entry)
    if amount <= 0:
        raise LedgerError("Expire amount must be positive (nothing left to expire?).")
    if amount > remaining(entry):
        raise LedgerError(
            f"Cannot expire {amount} {entry['unit']}; "
            f"only {remaining(entry)} remains.")
    entry["expired_amount"] = round(entry["expired_amount"] + amount, 6)
    entry["events"].append({"date": today.isoformat(), "type": "expired",
                             "amount": amount, "note": note})
    return entry


def summarize(ledger: dict, today: date, soon_days: int = 30) -> dict:
    totals: dict[str, dict] = {}
    expiring, expired_unmarked = [], []
    for entry in ledger["entries"]:
        key = entry["unit"]
        bucket = totals.setdefault(key, {"face": 0.0, "usable": 0.0,
                                         "consumed": 0.0, "expired": 0.0,
                                         "remaining": 0.0})
        bucket["face"] += entry["face_value"]
        bucket["usable"] += entry["usable_value"]
        bucket["consumed"] += entry["consumed"]
        bucket["expired"] += entry["expired_amount"]
        bucket["remaining"] += remaining(entry)
        status = entry_status(entry, today, soon_days)
        if status == "expiring_soon":
            expiring.append(entry)
        elif status == "expired":
            expired_unmarked.append(entry)
    for bucket in totals.values():
        for field in bucket:
            bucket[field] = round(bucket[field], 6)
    return {"totals": totals, "expiring_soon": expiring,
            "expired_unmarked": expired_unmarked}


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def fmt(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{value:,.0f}"


def render_list(entries: list[dict], today: date) -> str:
    if not entries:
        return "No entries."
    lines = [f"{'ID':>3}  {'Name':<28} {'Provider':<16} {'Kind':<16} "
             f"{'Remaining':>14}  {'Expires':<10}  Status"]
    for e in entries:
        lines.append(
            f"{e['id']:>3}  {e['name'][:28]:<28} {e['provider'][:16]:<16} "
            f"{e['kind']:<16} {fmt(remaining(e)) + ' ' + e['unit']:>14}  "
            f"{e['expires'] or '-':<10}  {entry_status(e, today)}")
    return "\n".join(lines)


def render_summary(summary: dict, soon_days: int) -> str:
    lines = ["Totals by unit (face / usable / consumed / expired / remaining):"]
    if not summary["totals"]:
        lines.append("  (empty ledger)")
    for unit, b in sorted(summary["totals"].items()):
        lines.append(f"  {unit}: {fmt(b['face'])} / {fmt(b['usable'])} / "
                     f"{fmt(b['consumed'])} / {fmt(b['expired'])} / "
                     f"{fmt(b['remaining'])}")
    if summary["expiring_soon"]:
        lines.append(f"\nExpiring within {soon_days} days:")
        for e in summary["expiring_soon"]:
            lines.append(f"  #{e['id']} {e['name']} ({e['provider']}): "
                         f"{fmt(remaining(e))} {e['unit']} left, "
                         f"expires {e['expires']}")
    if summary["expired_unmarked"]:
        lines.append("\nExpired but not yet written off (run `expire <id>`):")
        for e in summary["expired_unmarked"]:
            lines.append(f"  #{e['id']} {e['name']} ({e['provider']}): "
                         f"{fmt(remaining(e))} {e['unit']} expired {e['expires']}")
    return "\n".join(lines)


def render_markdown(ledger: dict, today: date) -> str:
    summary = summarize(ledger, today)
    lines = [f"# Agent Credit Ledger",
             "",
             f"Exported {today.isoformat()}. "
             "Face value is the advertised amount; usable value is what can "
             "actually be spent. Only received, unexpired, spendable value "
             "counts as principal.",
             "",
             "| ID | Name | Provider | Kind | Face | Usable | Consumed | "
             "Expired | Remaining | Unit | Expires | Status | Source |",
             "|---:|---|---|---|---:|---:|---:|---:|---:|---|---|---|---|"]
    for e in ledger["entries"]:
        lines.append(
            f"| {e['id']} | {e['name']} | {e['provider']} | {e['kind']} | "
            f"{fmt(e['face_value'])} | {fmt(e['usable_value'])} | "
            f"{fmt(e['consumed'])} | {fmt(e['expired_amount'])} | "
            f"{fmt(remaining(e))} | {e['unit']} | {e['expires'] or '-'} | "
            f"{entry_status(e, today)} | {e['source']} |")
    lines += ["", "## Totals by unit", "",
              "| Unit | Face | Usable | Consumed | Expired | Remaining |",
              "|---|---:|---:|---:|---:|---:|"]
    for unit, b in sorted(summary["totals"].items()):
        lines.append(f"| {unit} | {fmt(b['face'])} | {fmt(b['usable'])} | "
                     f"{fmt(b['consumed'])} | {fmt(b['expired'])} | "
                     f"{fmt(b['remaining'])} |")
    lines.append("")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Optional Exa integration (user-supplied key only)
# --------------------------------------------------------------------------

def exa_search(query: str, num_results: int = 5, api_key: str | None = None,
               opener=urllib.request.urlopen) -> list[dict]:
    """Search via Exa using the caller's own API key.

    The key comes from the EXA_API_KEY environment variable unless passed
    explicitly. It is never written to the ledger.
    """
    key = api_key or os.environ.get("EXA_API_KEY")
    if not key:
        raise LedgerError(
            "EXA_API_KEY is not set. Export your own Exa API key first; "
            "this tool never stores keys.")
    payload = json.dumps({"query": query, "numResults": num_results}).encode()
    request = urllib.request.Request(
        EXA_SEARCH_URL, data=payload, method="POST",
        headers={"Content-Type": "application/json", "x-api-key": key})
    try:
        with opener(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.URLError as exc:
        raise LedgerError(f"Exa request failed: {exc}") from exc
    return data.get("results", [])


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="credit-ledger",
        description="Track API credits, GPU hours and platform balances: "
                    "face value vs usable value, expiry, consumption.")
    parser.add_argument("--file", default=DEFAULT_FILE,
                        help="ledger JSON path (default: %(default)s)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add", help="record newly received credits/balance")
    p.add_argument("--name", required=True)
    p.add_argument("--provider", required=True)
    p.add_argument("--kind", default="api_credit", choices=KINDS)
    p.add_argument("--face-value", type=float, required=True,
                   help="advertised amount")
    p.add_argument("--usable-value", type=float, default=None,
                   help="amount actually spendable (default: face value)")
    p.add_argument("--unit", default="USD", help="e.g. USD, CNY, GPU-hours, credits")
    p.add_argument("--expires", default=None, help="YYYY-MM-DD")
    p.add_argument("--source", default="", help="where it came from")
    p.add_argument("--notes", default="")

    p = sub.add_parser("list", help="list entries")
    p.add_argument("--expiring-within", type=int, default=None, metavar="DAYS",
                   help="only entries expiring within DAYS (incl. expired)")
    p.add_argument("--active-only", action="store_true",
                   help="hide depleted and expired entries")

    p = sub.add_parser("spend", help="record consumption")
    p.add_argument("id", type=int)
    p.add_argument("amount", type=float)
    p.add_argument("--note", default="")

    p = sub.add_parser("expire", help="write off expired value")
    p.add_argument("id", type=int)
    p.add_argument("amount", type=float, nargs="?", default=None,
                   help="default: all remaining")
    p.add_argument("--note", default="")

    p = sub.add_parser("summary", help="totals plus expiry warnings")
    p.add_argument("--soon-days", type=int, default=30)

    p = sub.add_parser("export", help="export a Markdown ledger")
    p.add_argument("--output", default=None, help="file path (default: stdout)")

    p = sub.add_parser("exa-search",
                       help="optional: search Exa with your own EXA_API_KEY")
    p.add_argument("query")
    p.add_argument("--num-results", type=int, default=5)
    return parser


def main(argv: list[str] | None = None, today: date | None = None) -> int:
    args = build_parser().parse_args(argv)
    today = today or date.today()
    path = Path(args.file).expanduser()
    try:
        if args.command == "exa-search":
            for result in exa_search(args.query, args.num_results):
                print(f"- {result.get('title', '(untitled)')}\n  {result.get('url', '')}")
            return 0

        ledger = load_ledger(path)

        if args.command == "add":
            entry = add_entry(
                ledger, name=args.name, provider=args.provider, kind=args.kind,
                face_value=args.face_value, unit=args.unit,
                usable_value=args.usable_value, expires=args.expires,
                source=args.source, notes=args.notes, today=today)
            save_ledger(path, ledger)
            print(f"Added #{entry['id']}: {entry['name']} "
                  f"({fmt(entry['usable_value'])} {entry['unit']} usable, "
                  f"expires {entry['expires'] or 'never'})")
        elif args.command == "list":
            entries = ledger["entries"]
            if args.expiring_within is not None:
                cutoff = today + timedelta(days=args.expiring_within)
                entries = [e for e in entries
                           if e["expires"] and parse_date(e["expires"]) <= cutoff
                           and remaining(e) > 0]
            if args.active_only:
                entries = [e for e in entries
                           if entry_status(e, today) in ("active", "expiring_soon")]
            print(render_list(entries, today))
        elif args.command == "spend":
            entry = spend(ledger, args.id, args.amount, args.note, today)
            save_ledger(path, ledger)
            print(f"Spent {fmt(args.amount)} {entry['unit']} from "
                  f"#{entry['id']} {entry['name']}; "
                  f"{fmt(remaining(entry))} {entry['unit']} remaining.")
        elif args.command == "expire":
            entry = expire(ledger, args.id, args.amount, args.note, today)
            save_ledger(path, ledger)
            print(f"Wrote off expired value on #{entry['id']} {entry['name']}; "
                  f"{fmt(remaining(entry))} {entry['unit']} remaining.")
        elif args.command == "summary":
            print(render_summary(summarize(ledger, today, args.soon_days),
                                 args.soon_days))
        elif args.command == "export":
            markdown = render_markdown(ledger, today)
            if args.output:
                Path(args.output).expanduser().write_text(markdown, encoding="utf-8")
                print(f"Wrote {args.output}")
            else:
                print(markdown)
    except LedgerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
