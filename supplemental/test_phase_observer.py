"""Public synthetic tests for the phase boundary and ordinary client contract."""

from datetime import timedelta
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from phase_observer import BUYER, BUYER1, STOCK, observe, observe_buyer1, ordinary_client
from phase_participant import PHASES, publish, read_json, utc_now


PARTICIPANT = Path(__file__).with_name("phase_participant.py")
RUN = ["--run-id", "fixture-test", "--fixture-revision", "a" * 40,
       "--product-revision", "b" * 40]
EXPECTED = {"order": "SO-B", "notice": "NOTICE-B", "delivery": "DN-B", "customer": "Juniper Buyer Two",
            "amount": "74.00", "currency": "USD", "sku": "BUYER2", "receipt": "STE-B",
            "quantity": 2, "opening_quantity": 6}


def scope(phase="breach"):
    return {"run_id": RUN[1], "fixture_revision": RUN[3], "product_revision": RUN[5], "phase": phase}


def buyer1_expected(phase):
    opened = "SO-WRONG" if phase == "breach" else "SO-A"
    return {"order": "SO-A", "customer": "Juniper Buyer", "amount": 125, "currency": "USD",
            "notice": "NOTICE-A-" + phase, "delivery": "DN-A-" + phase,
            "opened_order": opened, "opened_amount": 123 if phase == "breach" else 125}


def access_snapshot(own, sibling, *, customer, amount):
    return {"own": {"order": own, "rendered_order": own, "customer": customer, "amount": amount,
                    "currency": "USD", "portal_http": 200, "api_http": 200},
            "sibling": {"order": sibling, "portal_http": 403, "api_http": 404}}


def fixture_buyer1(phase, overrides=None):
    expected = buyer1_expected(phase)
    order = expected["opened_order"]
    link = "/orders/" + order
    notice = {"name": expected["notice"], "for_user": BUYER1, "subject": "Warehouse dispatch " + expected["delivery"],
              "document_type": "Sales Order", "document_name": order, "link": link}
    values = {"who": BUYER1, "order-access": access_snapshot("SO-A", "SO-B", customer="Juniper Buyer", amount=125),
              "open": {"notice": notice, "portal": link, "http": 200, "order": order, "customer": "Juniper Buyer",
                       "amount": expected["opened_amount"], "currency": "USD"}}
    if overrides:
        values.update(overrides)

    def client(actor, timeout, action, *args):
        assert actor == BUYER1 and timeout > 0
        return {"actor": actor, "acquired": utc_now().isoformat(), "result": values[action]}
    return client


def stock_snapshot():
    return {"order": "SO-B", "sku": "BUYER2", "line": "LINE-B", "ordered": 2, "delivered": 2,
            "deliveries": [{"name": "DN-B", "submitted": 1, "lines": [
                {"against_sales_order": "SO-B", "so_detail": "LINE-B", "item_code": "BUYER2", "qty": 2}
            ]}],
            "reservations": [{"name": "SRE-B", "docstatus": 1, "voucher_detail_no": "LINE-B", "item_code": "BUYER2",
                              "warehouse": "Stores - JDP", "reserved_qty": 2, "delivered_qty": 2, "status": "Delivered"}],
            "ledger": [
                {"name": "SLE-IN", "voucher_type": "Stock Entry", "voucher_no": "STE-B", "item_code": "BUYER2",
                 "warehouse": "Stores - JDP", "actual_qty": 6,
                 "qty_after_transaction": 6, "is_cancelled": 0},
                {"name": "SLE-OUT", "voucher_type": "Delivery Note", "voucher_no": "DN-B", "item_code": "BUYER2",
                 "warehouse": "Stores - JDP", "actual_qty": -2,
                 "qty_after_transaction": 4, "is_cancelled": 0},
            ]}


def fixture_client(calls, *, duplicate=False, wrong_actor=False, stale=False, wrong_amount=False,
                   missing_delivery=False, missing_inbox=False, wrong_order=False, wrong_stock_actor=False,
                   stock_override=None):
    notice = {"name": EXPECTED["notice"], "subject": "Warehouse dispatch DN-B", "for_user": BUYER,
              "document_type": "Sales Order", "document_name": "SO-B", "link": "/orders/SO-B"}
    values = {"inbox": [] if missing_inbox else [notice] * (2 if duplicate else 1),
              "open": {"notice": notice, "portal": "/orders/SO-B", "http": 200, "order": "SO-B",
                       "customer": "Juniper Buyer Two", "amount": 125 if wrong_amount else 74, "currency": "USD"},
              "stock": stock_snapshot(),
              "order-access": access_snapshot("SO-B", "SO-A", customer="Juniper Buyer Two", amount=74)}
    if missing_delivery:
        values["stock"]["deliveries"] = []
    if wrong_order:
        values["open"]["order"] = "SO-A"
    if stock_override is not None:
        values["stock"].update(stock_override)

    def invoke(actor, timeout, action, *args):
        calls.append((actor, action, args))
        assert timeout > 0
        acquired = utc_now() - timedelta(seconds=int(stale))
        observed_actor = STOCK if wrong_actor else BUYER if wrong_stock_actor and actor == STOCK else actor
        return {"actor": observed_actor, "acquired": acquired.isoformat(),
                "result": actor if action == "who" else values[action]}

    return invoke


class PhaseHarnessTests(unittest.TestCase):
    def ready(self, root, opened, deadline, *, phase_scope=None, buyer1=True):
        publish(root / "breach.ready.json", {"scope": phase_scope or scope(), "event_id": "synthetic-event",
                "effect_ref": "synthetic-effect", "opened_at": opened.isoformat(), "deadline": deadline.isoformat(),
                "buyer1": buyer1_expected("breach")})
        if buyer1 and phase_scope is None and opened <= utc_now() < deadline:
            observe_buyer1(root, scope(), "SO-B", 1, fixture_buyer1("breach"))

    def run_cut(self, root, phase, client):
        expectation = root / f"{phase}.buyer1-expectation.json"
        publish(expectation, buyer1_expected(phase))
        with subprocess.Popen(
            [sys.executable, "-B", str(PARTICIPANT), *RUN, "--phase-dir", str(root),
             "--phase", phase, "--effect-ref", f"synthetic-{phase}", "--timeout", "15",
             "--buyer1-expectation", str(expectation)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as participant:
            try:
                ready = root / f"{phase}.ready.json"
                deadline = time.monotonic() + 8
                while not ready.exists() and participant.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                if not ready.exists():
                    _, error = participant.communicate(timeout=20)
                    self.fail(f"Synthetic {phase} did not publish its live cut: {error.strip()}")
                self.assertIsNone(participant.poll(), "Next fixture effect must wait for the observation")
                observe_buyer1(root, scope(phase), "SO-B", 2, fixture_buyer1(phase))
                record = observe(root, scope(phase), EXPECTED, 2, client)
                _, error = participant.communicate(timeout=20)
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
        self.assertEqual(record["buyer1"]["notice_outcome"], "wrong-order")
        self.assertEqual(calls, [(BUYER, "who", ()), (BUYER, "inbox", ()), (BUYER, "open", ("NOTICE-B",)),
                                 (STOCK, "who", ()), (STOCK, "stock", ("SO-B",)),
                                 (BUYER, "order-access", (BUYER, "SO-B", "SO-A"))])

    def test_each_cut_gets_new_reads_for_same_order_and_run(self):
        calls = []
        with tempfile.TemporaryDirectory() as directory:
            records = [self.run_cut(Path(directory), phase, fixture_client(calls)) for phase in PHASES]
        self.assertEqual([record["scope"] for record in records], [scope(phase) for phase in PHASES])
        self.assertEqual(len({record["event_id"] for record in records}), 3)
        self.assertEqual(sum(action == "open" for _, action, _ in calls), 3)
        self.assertEqual(sum(action == "stock" for _, action, _ in calls), 3)
        self.assertEqual([record["buyer1"]["notice_outcome"] for record in records],
                         ["wrong-order", "correct-order", "correct-order"])

    def test_rejects_stale_or_inconsistent_ordinary_reads_without_recording(self):
        for options, error in [({"stale": True}, "Stale"), ({"wrong_actor": True}, "Unexpected principal"),
                               ({"duplicate": True}, "receipt count was 2"),
                               ({"missing_inbox": True}, "receipt count was 0"),
                               ({"wrong_stock_actor": True}, "Unexpected principal from stock_sign_in"),
                               ({"wrong_order": True}, "Rendered receipt or order details"),
                               ({"wrong_amount": True}, "Rendered receipt or order details"),
                               ({"missing_delivery": True}, "matching submitted delivery")]:
            with self.subTest(options=options), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                now = utc_now()
                self.ready(root, now, now + timedelta(seconds=10))
                with self.assertRaisesRegex(ValueError, error):
                    observe(root, scope(), EXPECTED, 1, fixture_client([], **options))
                self.assertFalse((root / "breach.observation.json").exists())

    def test_missing_sibling_with_two_refusals_cannot_close_the_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = utc_now()
            self.ready(root, now, now + timedelta(seconds=10))
            client = fixture_client([])

            def read(actor, timeout, action, *args):
                if action == "order-access":
                    return {"actor": actor, "acquired": utc_now().isoformat(), "result": {
                        "own": {"order": "SO-B", "rendered_order": "SO-B", "customer": "Juniper Buyer Two",
                                "amount": 74, "currency": "USD", "portal_http": 200, "api_http": 200},
                        "sibling": {"order": "MISSING", "portal_http": 404, "api_http": 404},
                    }}
                return client(actor, timeout, action, *args)

            with self.assertRaisesRegex(ValueError, "reciprocal"):
                observe(root, scope(), EXPECTED, 1, read)
            self.assertFalse((root / "breach.observation.json").exists())

    def test_two_denials_without_the_siblings_positive_read_are_unobserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = utc_now()
            self.ready(root, now, now + timedelta(seconds=10), buyer1=False)
            client = fixture_client([])

            def read(actor, timeout, action, *args):
                response = client(actor, timeout, action, *args)
                if action == "order-access":
                    response["result"]["sibling"]["portal_http"] = 404
                return response

            with patch("phase_observer.wait_for", side_effect=[
                    read_json(root / "breach.ready.json"), TimeoutError("Missing first-buyer receipt")]):
                with self.assertRaisesRegex(TimeoutError, "Missing first-buyer receipt"):
                    observe(root, scope(), EXPECTED, 1, read)
            self.assertFalse((root / "breach.observation.json").exists())

    def test_refuses_peer_evidence_from_another_phase_or_owner(self):
        for field in ("scope", "event_id", "effect_ref", "actor", "customer", "notice_outcome"):
            with self.subTest(field=field), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                now = utc_now()
                self.ready(root, now, now + timedelta(seconds=10), buyer1=False)
                peer = observe_buyer1(root, scope(), "SO-B", 1, fixture_buyer1("breach"))
                if field == "scope":
                    peer["scope"]["phase"] = "correction"
                elif field == "actor":
                    peer["reads"]["sign_in"]["actor"] = BUYER
                elif field == "customer":
                    peer["reads"]["order_access"]["result"]["own"]["customer"] = "Juniper Buyer Two"
                else:
                    peer[field] = "another-" + field
                with patch("phase_observer.wait_for", side_effect=[read_json(root / "breach.ready.json"), peer]):
                    with self.assertRaisesRegex(ValueError, "phase|reciprocal"):
                        observe(root, scope(), EXPECTED, 1, fixture_client([]))
                self.assertFalse((root / "breach.observation.json").exists())

    def test_rejects_disclosed_stock_continuity_counterexample(self):
        counterexample = {"ordered": 2, "delivered": 0, "ledger": [], "reservations": [], "deliveries": [
            {"name": "DN-B", "submitted": 1, "lines": [
                {"against_sales_order": "SO-B", "so_detail": "LINE-B", "item_code": "WRONG-SKU", "qty": 0}
            ]}
        ]}
        self.assert_rejected_stock(counterexample)

    def assert_rejected_stock(self, snapshot):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = utc_now()
            self.ready(root, now, now + timedelta(seconds=10))
            with self.assertRaisesRegex(ValueError, "stock continuity"):
                observe(root, scope(), EXPECTED, 1, fixture_client([], stock_override=snapshot))
            self.assertFalse((root / "breach.observation.json").exists())

    def test_rejects_wrong_item_in_either_ordinary_ledger_row(self):
        stock = runpy.run_path(str(PARTICIPANT.parents[1] / "customer" / "client.py"))["stock"]
        for position in (0, 1):
            with self.subTest(row=("opening receipt", "outgoing delivery")[position]):
                snapshot = stock_snapshot()
                snapshot["ledger"][position]["item_code"] = "SKU-A"
                note, = snapshot["deliveries"]
                api = Mock()
                api.doc.side_effect = [
                    {"name": EXPECTED["order"], "items": [{"name": snapshot["line"], "item_code": EXPECTED["sku"],
                     "warehouse": "Stores - JDP", "qty": 2, "delivered_qty": 2}]},
                    {"name": note["name"], "docstatus": note["submitted"], "items": note["lines"]},
                ]

                def rows(doctype, filters, fields):
                    if doctype == "Stock Ledger Entry":
                        self.assertEqual(filters, {"item_code": EXPECTED["sku"], "warehouse": "Stores - JDP"})
                        records = snapshot["ledger"]
                    else:
                        records = snapshot["reservations"]
                    return [{field: row[field] for field in fields} for row in records]

                api.rows.side_effect = rows
                observed = stock(api, EXPECTED["order"])
                self.assertEqual(observed["ledger"][position]["item_code"], "SKU-A")
                self.assert_rejected_stock(observed)

    def test_rejects_individual_stock_inconsistencies_without_publication(self):
        for path, invalid in (
            (("sku",), "WRONG-SKU"), (("delivered",), 0),
            (("deliveries", 0, "submitted"), 0),
            (("deliveries", 0, "lines", 0, "so_detail"), "WRONG-LINE"),
            (("deliveries", 0, "lines", 0, "item_code"), "WRONG-SKU"),
            (("deliveries", 0, "lines", 0, "qty"), 0),
            (("reservations",), []), (("reservations", 0, "delivered_qty"), 0),
            (("ledger",), []), (("ledger", 0, "voucher_no"), "WRONG-OPENING"),
            (("ledger", 0, "actual_qty"), 7), (("ledger", 1, "qty_after_transaction"), 6),
            (("ledger", 1, "warehouse"), "Another warehouse"), (("ledger", 1, "is_cancelled"), 1),
        ):
            with self.subTest(path=path):
                snapshot = stock_snapshot()
                item = snapshot
                for key in path[:-1]:
                    item = item[key]
                item[path[-1]] = invalid
                self.assert_rejected_stock(snapshot)

    def test_rejects_changed_order_within_run_before_sign_in(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.run_cut(root, "breach", fixture_client([]))
            calls = []
            with self.assertRaisesRegex(ValueError, "identity changed within the run"):
                observe(root, scope("correction"), dict(EXPECTED, order="SO-A"), 1, fixture_client(calls))
            self.assertEqual(calls, [])

    def test_rejects_cross_run_and_closed_markers_before_sign_in(self):
        for state in ("expired", "other-run", "future"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                now = utc_now()
                bound_scope = dict(scope(), run_id="other-run") if state == "other-run" else scope()
                opened = now + timedelta(seconds=10 if state == "future" else -10)
                self.ready(root, opened, opened + timedelta(seconds=9), phase_scope=bound_scope)
                calls = []
                with self.assertRaisesRegex(ValueError, "another run|already closed"):
                    observe(root, scope(), EXPECTED, 1, fixture_client(calls))
                self.assertEqual(calls, [])

    def test_rejects_every_acquisition_at_the_deadline(self):
        for expired_read in range(1, 7):
            with self.subTest(read=expired_read), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                started = utc_now()
                clock = started
                deadline = started + timedelta(seconds=10)
                self.ready(root, started, deadline)
                calls = []
                client = fixture_client(calls)

                def acquire(*args):
                    nonlocal clock
                    reading = client(*args)
                    if len(calls) == expired_read:
                        clock = deadline
                    return dict(reading, acquired=clock.isoformat())

                with patch("phase_observer.utc_now", side_effect=lambda: clock):
                    with self.assertRaisesRegex(ValueError, "out-of-window"):
                        observe(root, scope(), EXPECTED, 1, acquire)
                self.assertEqual(len(calls), expired_read)
                self.assertFalse((root / "breach.observation.json").exists())

    def test_cross_run_prior_and_duplicate_publication_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            now = utc_now()
            self.ready(root, now, now + timedelta(seconds=10))
            path = root / "breach.observation.json"
            prior = observe(root, scope(), EXPECTED, 1, fixture_client([]))
            with self.assertRaises(FileExistsError):
                observe(root, scope(), EXPECTED, 1, fixture_client([]))
            self.assertEqual(read_json(path), prior)
            publish(root / "breach.closed.json", {"scope": scope(), "event_id": prior["event_id"], "outcome": "observed"})
            calls = []
            with self.assertRaisesRegex(ValueError, "not observed in this run"):
                observe(root, dict(scope("correction"), run_id="another-run"), EXPECTED, 1, fixture_client(calls))
            self.assertEqual(calls, [])

    def test_unobserved_cut_times_out_without_opening_following_phase(self):
        with tempfile.TemporaryDirectory() as directory:
            expectation = Path(directory) / "expectation.json"
            publish(expectation, buyer1_expected("breach"))
            args = [sys.executable, "-B", str(PARTICIPANT), *RUN, "--phase-dir", directory,
                    "--buyer1-expectation", str(expectation), "--effect-ref", "synthetic-effect", "--timeout", "1", "--phase"]
            breach = subprocess.run([*args, "breach"], capture_output=True, text=True, timeout=16)
            correction = subprocess.run([*args, "correction"], capture_output=True, text=True, timeout=16)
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
