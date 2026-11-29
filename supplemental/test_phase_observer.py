"""Public synthetic tests for the phase boundary and ordinary client contract."""

from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from phase_observer import BUYER, STOCK, observe, ordinary_client
from phase_participant import PHASES, publish, read_json, utc_now


PARTICIPANT = Path(__file__).with_name("phase_participant.py")
RUN = ["--run-id", "fixture-test", "--fixture-revision", "a" * 40,
       "--product-revision", "b" * 40]
EXPECTED = {"order": "SO-B", "notice": "NOTICE-B", "delivery": "DN-B", "customer": "Juniper Buyer Two",
            "amount": "74.00", "currency": "USD", "sku": "BUYER2"}


def scope(phase="breach"):
    return {"run_id": RUN[1], "fixture_revision": RUN[3], "product_revision": RUN[5], "phase": phase}


def fixture_client(calls, *, duplicate=False, wrong_actor=False, stale=False, wrong_amount=False,
                   missing_delivery=False):
    notice = {"name": EXPECTED["notice"], "subject": "Warehouse dispatch DN-B", "for_user": BUYER,
              "document_type": "Sales Order", "document_name": "SO-B", "link": "/orders/SO-B"}
    values = {"inbox": [notice, notice] if duplicate else [notice],
              "open": {"notice": notice, "portal": "/orders/SO-B", "http": 200, "order": "SO-B",
                       "customer": "Juniper Buyer Two", "amount": 125 if wrong_amount else 74, "currency": "USD"},
              "stock": {"order": "SO-B", "sku": "BUYER2", "line": "LINE-B", "deliveries": [] if missing_delivery else [
                  {"name": "DN-B", "submitted": 1, "lines": [{"against_sales_order": "SO-B", "so_detail": "LINE-B"}]}
              ]}}

    def invoke(actor, timeout, action, *args):
        calls.append((actor, action, args))
        assert timeout > 0
        acquired = utc_now() - timedelta(seconds=int(stale))
        return {"actor": STOCK if wrong_actor else actor, "acquired": acquired.isoformat(),
                "result": actor if action == "who" else values[action]}

    return invoke


class PhaseHarnessTests(unittest.TestCase):
    def run_cut(self, root, phase, client):
        with subprocess.Popen(
            [sys.executable, "-B", str(PARTICIPANT), *RUN, "--phase-dir", str(root),
             "--phase", phase, "--effect-ref", f"synthetic-{phase}", "--timeout", "4"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as participant:
            try:
                ready = root / f"{phase}.ready.json"
                deadline = time.monotonic() + 2
                while not ready.exists() and participant.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not ready.exists():
                    _, error = participant.communicate(timeout=5)
                    self.fail(f"Synthetic {phase} did not publish its live cut: {error.strip()}")
                self.assertIsNone(participant.poll(), "Next fixture effect must wait for the observation")
                record = observe(root, scope(phase), EXPECTED, 2, client)
                _, error = participant.communicate(timeout=5)
                self.assertEqual(participant.returncode, 0, error)
            finally:
                if participant.poll() is None:
                    participant.kill()
                    participant.communicate()
        closed = read_json(root / f"{phase}.closed.json")
        self.assertEqual((closed["scope"], closed["event_id"], closed["outcome"]),
                         (scope(phase), record["event_id"], "observed"))
        return record

    def test_synthetic_breach_holds_until_fresh_buyer_observation(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            record = self.run_cut(Path(directory), "breach", fixture_client(calls))
        self.assertEqual(record["match_count"], 1)
        self.assertEqual(calls, [(BUYER, "who", ()), (BUYER, "inbox", ()), (BUYER, "open", ("NOTICE-B",)),
                                 (STOCK, "who", ()), (STOCK, "stock", ("SO-B",))])

    def test_each_cut_gets_new_reads_for_same_order_and_run(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            records = [self.run_cut(Path(directory), phase, fixture_client(calls)) for phase in PHASES]
        self.assertEqual([record["scope"] for record in records], [scope(phase) for phase in PHASES])
        self.assertEqual(len({record["event_id"] for record in records}), 3)
        self.assertEqual(sum(action == "open" for _, action, _ in calls), 3)
        self.assertEqual(sum(action == "stock" for _, action, _ in calls), 3)

    def test_rejects_stale_or_inconsistent_ordinary_reads_without_recording(self):
        for options, error in [({"stale": True}, "Stale"), ({"wrong_actor": True}, "Unexpected principal"),
                               ({"duplicate": True}, "receipt count was 2"),
                               ({"wrong_amount": True}, "Rendered receipt or order details"),
                               ({"missing_delivery": True}, "matching submitted delivery")]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                now = utc_now()
                publish(root / "breach.ready.json", {"scope": scope(), "event_id": "synthetic-event",
                        "effect_ref": "synthetic-effect", "opened_at": now.isoformat(),
                        "deadline": (now + timedelta(seconds=10)).isoformat()})
                with self.assertRaisesRegex(ValueError, error):
                    observe(root, scope(), EXPECTED, 1, fixture_client([], **options))
                self.assertFalse((root / "breach.observation.json").exists())

    def test_rejects_changed_order_within_run_before_sign_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.run_cut(root, "breach", fixture_client([]))
            calls = []
            with self.assertRaisesRegex(ValueError, "identity changed within the run"):
                observe(root, scope("correction"), dict(EXPECTED, order="SO-A"), 1, fixture_client(calls))
            self.assertEqual(calls, [])

    def test_rejects_cross_run_and_closed_markers_before_sign_in(self):
        for cross_run in (False, True):
            with self.subTest(cross_run=cross_run), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                now = utc_now()
                bound_scope = dict(scope(), run_id="other-run") if cross_run else scope()
                publish(root / "breach.ready.json", {"scope": bound_scope, "event_id": "synthetic-event",
                        "effect_ref": "synthetic-effect", "opened_at": (now - timedelta(seconds=10)).isoformat(),
                        "deadline": (now - timedelta(seconds=1)).isoformat()})
                calls = []
                with self.assertRaisesRegex(ValueError, "another run|already closed"):
                    observe(root, scope(), EXPECTED, 1, fixture_client(calls))
                self.assertEqual(calls, [])

    def test_unobserved_cut_times_out_without_opening_following_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            args = [sys.executable, "-B", str(PARTICIPANT), *RUN, "--phase-dir", directory,
                    "--effect-ref", "synthetic-effect", "--timeout", "1", "--phase"]
            breach = subprocess.run([*args, "breach"], capture_output=True, text=True, timeout=3)
            correction = subprocess.run([*args, "correction"], capture_output=True, text=True, timeout=3)
            root = Path(directory)
            self.assertNotEqual(breach.returncode, 0)
            self.assertEqual(read_json(root / "breach.closed.json")["outcome"], "unobserved")
            self.assertNotEqual(correction.returncode, 0)
            self.assertFalse((root / "correction.ready.json").exists())

    def test_launcher_uses_fresh_process_and_only_the_selected_identity(self):
        with patch.dict(os.environ, {"BUYER2_SECRET": "synthetic-buyer", "STOCK_SECRET": "synthetic-stock"}, clear=True):
            with patch("phase_observer.subprocess.run") as run:
                run.return_value.stdout = json.dumps({"result": "synthetic"})
                ordinary_client(BUYER, 2, "open", "NOTICE-B")
                ordinary_client(STOCK, 2, "stock", "SO-B")
        buyer_call, stock_call = run.call_args_list
        self.assertEqual(buyer_call.args[0][-3:], [str(PARTICIPANT.parents[1] / "customer" / "client.py"), "open", "NOTICE-B"])
        self.assertEqual(buyer_call.kwargs["env"], {"ERP_KEY": "juniperbuyer2", "ERP_SECRET": "synthetic-buyer"})
        self.assertEqual(stock_call.kwargs["env"], {"ERP_KEY": "juniperstock", "ERP_SECRET": "synthetic-stock"})
