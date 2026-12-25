"""Tests for credit_ledger. Run: python3 -m unittest discover -s tests -v"""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import credit_ledger as cl

TODAY = date(2026, 12, 25)
SCRIPT = Path(__file__).resolve().parent.parent / "credit_ledger.py"


def make_entry(ledger, **overrides):
    kwargs = dict(name="Exa OSS credits", provider="Exa", kind="api_credit",
                  face_value=100.0, unit="USD", usable_value=80.0,
                  expires="2027-01-31", source="grant", notes="",
                  today=TODAY)
    kwargs.update(overrides)
    return cl.add_entry(ledger, **kwargs)


class EntryLogicTests(unittest.TestCase):
    def setUp(self):
        self.ledger = cl.empty_ledger()

    def test_add_defaults_usable_to_face(self):
        e = make_entry(self.ledger, usable_value=None)
        self.assertEqual(e["usable_value"], 100.0)
        self.assertEqual(cl.remaining(e), 100.0)
        self.assertEqual(e["id"], 1)

    def test_usable_cannot_exceed_face(self):
        with self.assertRaises(cl.LedgerError):
            make_entry(self.ledger, usable_value=101.0)

    def test_negative_values_rejected(self):
        with self.assertRaises(cl.LedgerError):
            make_entry(self.ledger, face_value=-1.0)
        with self.assertRaises(cl.LedgerError):
            make_entry(self.ledger, usable_value=-1.0)

    def test_bad_date_rejected(self):
        with self.assertRaises(cl.LedgerError):
            make_entry(self.ledger, expires="31-01-2027")

    def test_spend_and_remaining(self):
        e = make_entry(self.ledger)
        cl.spend(self.ledger, e["id"], 30.0, "search calls", TODAY)
        self.assertEqual(cl.remaining(e), 50.0)
        self.assertEqual(e["events"][-1]["type"], "spent")

    def test_overspend_rejected(self):
        e = make_entry(self.ledger)
        with self.assertRaises(cl.LedgerError):
            cl.spend(self.ledger, e["id"], 80.01, "", TODAY)

    def test_spend_expired_rejected(self):
        e = make_entry(self.ledger, expires="2026-12-01")
        with self.assertRaises(cl.LedgerError):
            cl.spend(self.ledger, e["id"], 1.0, "", TODAY)

    def test_expire_defaults_to_remaining(self):
        e = make_entry(self.ledger, expires="2026-12-01")
        cl.expire(self.ledger, e["id"], None, "lapsed", TODAY)
        self.assertEqual(cl.remaining(e), 0.0)
        self.assertEqual(cl.entry_status(e, TODAY), "depleted")

    def test_status_transitions(self):
        soon = make_entry(self.ledger, name="soon", expires="2027-01-10")
        far = make_entry(self.ledger, name="far", expires="2027-12-31")
        past = make_entry(self.ledger, name="past", expires="2026-12-01")
        never = make_entry(self.ledger, name="never", expires=None)
        self.assertEqual(cl.entry_status(soon, TODAY), "expiring_soon")
        self.assertEqual(cl.entry_status(far, TODAY), "active")
        self.assertEqual(cl.entry_status(past, TODAY), "expired")
        self.assertEqual(cl.entry_status(never, TODAY), "active")

    def test_summary_totals_and_warnings(self):
        make_entry(self.ledger, expires="2027-01-10")               # soon
        gpu = make_entry(self.ledger, name="AMD GPU", provider="ModelScope",
                         kind="gpu_hours", face_value=100.0,
                         usable_value=100.0, unit="GPU-hours",
                         expires="2026-12-31")
        cl.spend(self.ledger, gpu["id"], 4.0, "notebook", TODAY)
        make_entry(self.ledger, name="old", expires="2026-12-01")   # expired
        summary = cl.summarize(self.ledger, TODAY)
        self.assertEqual(summary["totals"]["USD"]["face"], 200.0)
        self.assertEqual(summary["totals"]["USD"]["usable"], 160.0)
        self.assertEqual(summary["totals"]["GPU-hours"]["remaining"], 96.0)
        self.assertEqual([e["name"] for e in summary["expiring_soon"]],
                         ["Exa OSS credits", "AMD GPU"])
        self.assertEqual([e["name"] for e in summary["expired_unmarked"]],
                         ["old"])

    def test_markdown_export(self):
        make_entry(self.ledger)
        md = cl.render_markdown(self.ledger, TODAY)
        self.assertIn("# Agent Credit Ledger", md)
        self.assertIn("| 1 | Exa OSS credits | Exa | api_credit | 100 | 80 |",
                      md)
        self.assertIn("## Totals by unit", md)


class StorageTests(unittest.TestCase):
    def test_round_trip_and_next_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            ledger = cl.empty_ledger()
            make_entry(ledger)
            cl.save_ledger(path, ledger)
            loaded = cl.load_ledger(path)
            self.assertEqual(loaded["entries"][0]["name"], "Exa OSS credits")
            self.assertEqual(loaded["next_id"], 2)

    def test_missing_file_is_empty_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = cl.load_ledger(Path(tmp) / "nope.json")
            self.assertEqual(ledger["entries"], [])

    def test_corrupt_file_raises_clean_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text("{not json", encoding="utf-8")
            with self.assertRaises(cl.LedgerError):
                cl.load_ledger(path)


class ExaSearchTests(unittest.TestCase):
    def test_requires_user_key(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(cl.LedgerError):
                cl.exa_search("anything")

    def test_uses_env_key_and_parses_results(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"results": [
                    {"title": "Example", "url": "https://example.com"}]
                }).encode()

        def fake_opener(request, timeout=None):
            captured["headers"] = dict(request.header_items())
            captured["body"] = json.loads(request.data.decode())
            return FakeResponse()

        with mock.patch.dict(os.environ, {"EXA_API_KEY": "test-key"}):
            results = cl.exa_search("agent credits", 3, opener=fake_opener)
        self.assertEqual(results[0]["title"], "Example")
        self.assertEqual(captured["body"]["numResults"], 3)
        header_values = {k.lower(): v for k, v in captured["headers"].items()}
        self.assertEqual(header_values["x-api-key"], "test-key")


class CliTests(unittest.TestCase):
    def run_cli(self, ledger_path, *args):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--file", str(ledger_path), *args],
            capture_output=True, text=True, timeout=30)

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            r = self.run_cli(path, "add", "--name", "AMD GPU hours",
                             "--provider", "ModelScope", "--kind", "gpu_hours",
                             "--face-value", "100", "--unit", "GPU-hours",
                             "--expires", "2026-12-31",
                             "--source", "developer program")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Added #1", r.stdout)

            r = self.run_cli(path, "spend", "1", "4", "--note", "first run")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("96 GPU-hours remaining", r.stdout)

            r = self.run_cli(path, "list")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("AMD GPU hours", r.stdout)

            r = self.run_cli(path, "summary")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("GPU-hours: 100 / 100 / 4 / 0 / 96", r.stdout)

            out = Path(tmp) / "ledger.md"
            r = self.run_cli(path, "export", "--output", str(out))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("AMD GPU hours", out.read_text(encoding="utf-8"))

            r = self.run_cli(path, "expire", "1")
            self.assertEqual(r.returncode, 0, r.stderr)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["entries"][0]["expired_amount"], 96.0)

    def test_cli_error_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            r = self.run_cli(path, "spend", "99", "1")
            self.assertEqual(r.returncode, 1)
            self.assertIn("error:", r.stderr)

    def test_main_in_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "ledger.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cl.main(["--file", path, "add", "--name", "X",
                                "--provider", "Y", "--face-value", "10"],
                               today=TODAY)
            self.assertEqual(code, 0)
            self.assertIn("Added #1", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
