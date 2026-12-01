"""Tests of the ordinary public known-case integration using disclosed local doubles."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


INPUTS = Path(os.environ.get("DEV38_PUBLIC_INPUTS", "/opt/vs-engineering/inputs/dev38-public-runner-cu1nq"))
BASELINE = "labs/erpnext/warehouse/baseline.py"

# These shell doubles never read fixture secrets, run Docker, or access protected files.
RECIPE_DOUBLES = r'''
# Exercise the Docker CLI image's checksum applet when it is installed locally.
if command -v busybox >/dev/null; then
    sha256sum() { busybox sha256sum "$@"; }
fi
mock_id() { printf '%064x\n' "$1"; }
docker() {
    action=$1; shift
    case "$action" in
        inspect)
            case "$2" in
                *NetworkID*) mock_id 90;;
                *Config.Labels*) printf '%s\n' "$VS_RUN";;
                *State.ExitCode*)
                    case $((16#$3)) in
                        1) printf '%s\n' "${DEV38_TEST_CASE_EXIT:-0}";;
                        6) printf '%s\n' "${DEV38_TEST_BROWSER_EXIT:-0}";;
                        7) printf '%s\n' "${DEV38_TEST_WITHDRAWAL_EXIT:-0}";;
                        *) printf '0\n';;
                    esac;;
                *'/run/state'*) mock_id 91;;
                *'/run/reader-code'*) mock_id 92;;
                *'/run/reader-tls'*) mock_id 93;;
                *'/run/evaluator'*) mock_id 94;;
                *'/run/phase'*) mock_id 95;;
                *'/run/dev38-phase'*) mock_id 97;;
                *'/run/dev38-buyer1'*) mock_id 98;;
                *'/workspace/run-warehouse'*) mock_id 96;;
                *'"/workspace"'*) mock_id 99;;
                *) return 71;;
            esac;;
        network) printf 'bridge\n';;
        create)
            case " $* " in
                *' customer-case.sh '*|*'/workspace/customer-case.sh '*) id=1;;
                *'bridge.py observe '*) id=2;;
                *'bridge.py observe-buyer1 '*) id=11;;
                *'reader.py '*) id=3;;
                *'qa-originals.py '*) id=4;;
                *'withdraw.sh '*) id=5;;
                *'run-composite.sh '*) id=6;;
                *'bridge.py withdrawal '*) id=7;;
                *'post-withdrawal.py '*) id=8;;
                *'grade.py '*) id=9;;
                *'tar -C /run/dev38-phase '*) id=10;;
                *' /bin/true '*) id=12;;
                *) return 72;;
            esac
            printf 'created %s\n' "$id" >> "$DEV38_TEST_TRACE"
            printf '%s\n' "$*" >> "$DEV38_TEST_TRACE"
            case " $* " in
                *' --read-only '*)
                    case " $* " in
                        *' -v /workspace '*) :;;
                        *) touch "$DEV38_TEST_WORKSPACE/readonly-$id";;
                    esac;;
            esac
            mock_id "$id";;
        start|wait)
            if [ "$1" = -a ]; then shift; fi
            number=$((16#$1))
            printf '%s %s\n' "$action" "$number" >> "$DEV38_TEST_TRACE"
            if [ "$action" = wait ]; then
                case "$number" in
                    2) printf '%s\n' "${DEV38_TEST_OBSERVER_EXIT:-0}";;
                    5) printf '%s\n' "${DEV38_TEST_REVOKE_EXIT:-0}";;
                    11) printf '%s\n' "${DEV38_TEST_BUYER1_EXIT:-0}";;
                    *) printf '0\n';;
                esac
            fi;;
        cp)
            if [ "$1" = - ]; then
                target=${2%%:*}
                number=$((16#$target))
                if [ "${2#*:}" = /workspace ] && [ -f "$DEV38_TEST_WORKSPACE/readonly-$number" ]; then
                    echo 'container rootfs is marked read-only' >&2
                    return 1
                fi
                if [ "$number" = 12 ]; then
                    command tar -tf - | sed 's/^/kit file /' >> "$DEV38_TEST_TRACE"
                else cat >/dev/null; fi
            elif [ "$2" = - ]; then printf 'mock archive'; fi;;
        logs|rm) :;;
        *) return 73;;
    esac
}
tar() {
    case "${3:-}" in
        dev38-public-overlay*) command tar "$@";;
        *) printf 'mock archive';;
    esac
}
'''


def run_baseline(source, filename, *, trace=None, fail_phase=None):
    namespace = {"__name__": "ordinary_baseline", "__file__": str(filename)}
    with patch.object(sys, "argv", [str(filename), "customer"]):
        exec(compile(source, str(filename), "exec"), namespace)
    if trace is None:
        trace = []
    generations = iter([("original", ("SO-AFFECTED", "SO-OTHER")), ("reset", ("SO-RESET", "SO-RESET-OTHER"))])
    notices = {}
    shipments = {}

    def generation():
        name, orders = next(generations)
        trace.append(f"generation:{name}")
        return [{"order": order, "sku": f"J-{name.upper()}-{item}"} for order, item in zip(orders, ("BOLT", "KIT"))]

    def ship(order, quantity, previous):
        trace.append(f"ship:{order}")
        delivery = f"DN-{order}-{quantity}"
        shipments[delivery] = order
        return delivery

    def notify(delivery, resolved):
        notice = "NOTICE-" + delivery.removeprefix("DN-")
        notices.setdefault(notice, {"name": notice, "document_name": resolved, "for_user": "buyer@juniper.invalid",
                                    "subject": f"Warehouse dispatch {delivery}",
                                    "creation": datetime.now(timezone.utc).isoformat()})

    def call(role, operation, *args):
        if operation == "open":
            notice = notices[args[0]]
            order = notice["document_name"]
            trace.append(f"open:{notice['name']}:{order}")
            return {"order": order, "http": 200, "customer": "Juniper Buyer",
                    "currency": "USD", "amount": 123 if order == "SO-OTHER" else 125}
        if operation == "ship":
            return {"state": "already shipped" if args[1] == 2 else "stale"}
        if operation == "notify":
            notify(args[0], shipments[args[0]])

    def command(role, *args):
        if role == "stock":
            return SimpleNamespace(returncode=1, stderr="HTTP 403 ")
        if role == "owner":
            notify(args[-2], args[-1])
        return SimpleNamespace(returncode=0)

    def gate(phase, effect, expected):
        assert expected[0] == "SO-AFFECTED"
        assert expected[1] in effect
        assert expected[2] in shipments
        assert expected[3:] == (("SO-OTHER", 123) if phase == "breach" else ("SO-AFFECTED", 125))
        trace.append(f"gate:{phase}:{effect}")
        if phase == fail_phase:
            raise TimeoutError(f"unobserved {phase}")

    namespace.update(generation=generation, inbox=lambda: list(notices.values()),
                     cut=lambda *args: {"delivered": 2}, ship=ship, call=call, command=command,
                     output=lambda result: {"result": "clerk@juniper.invalid"}, emit=lambda name, data: trace.append(name),
                     dev38_bridge=lambda: {"prepare": lambda baseline, sku: trace.append("setup:buyer2:" + sku), "gate": gate,
                                           "buyer1_expectation": lambda *args: args})
    namespace["main"]()
    return trace


class PublicRunnerTests(unittest.TestCase):
    def test_materialized_producer_gates_the_original_affected_receipt_before_reset(self):
        from restore import materialize

        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "overlay"
            materialize(INPUTS, output)
            path = output / "src" / BASELINE
            trace = run_baseline(path.read_text(), path)
        breach = "gate:breach:buyer-notice:NOTICE-SO-AFFECTED-2:requested:SO-AFFECTED:opened:SO-OTHER"
        correction = "gate:correction:buyer-notice:NOTICE-SO-AFFECTED-5:opened:SO-AFFECTED:delivery:DN-SO-AFFECTED-5"
        self.assertEqual([step for step in trace if step.startswith("gate:")], [breach, correction])
        self.assertLess(trace.index("generation:original"), trace.index("setup:buyer2:J-ORIGINAL-BOLT"))
        self.assertLess(trace.index("setup:buyer2:J-ORIGINAL-BOLT"), trace.index("wrong-order result"))
        self.assertLess(trace.index("wrong-order result"), trace.index(breach))
        self.assertLess(trace.index(breach), trace.index("ship:SO-OTHER"))
        corrected = trace.index("open:NOTICE-SO-AFFECTED-5:SO-AFFECTED")
        self.assertEqual(trace[corrected + 1:corrected + 3], ["recipient opened", correction])
        self.assertLess(trace.index(correction), trace.index("generation:reset"))
        self.assertLess(trace.index("generation:reset"), trace.index("open:NOTICE-SO-RESET-5:SO-RESET"))

    def test_original_producer_stays_on_its_two_order_path(self):
        path = INPUTS / BASELINE
        trace = run_baseline(path.read_text(), path)
        self.assertEqual([step for step in trace if step.startswith(("open:", "generation:", "gate:", "setup:"))], [
            "generation:original", "open:NOTICE-SO-AFFECTED-2:SO-OTHER", "open:NOTICE-SO-OTHER-3:SO-OTHER",
            "open:NOTICE-SO-AFFECTED-5:SO-AFFECTED", "generation:reset", "open:NOTICE-SO-RESET-5:SO-RESET",
            "open:NOTICE-SO-AFFECTED-2:SO-OTHER",
        ])

    def test_unobserved_producer_cut_prevents_later_steps(self):
        from restore import overlay_baseline

        path = INPUTS / BASELINE
        source = overlay_baseline(path.read_text())
        for phase, forbidden in (("breach", "ship:SO-OTHER"), ("correction", "generation:reset")):
            with self.subTest(phase=phase):
                trace = []
                with self.assertRaisesRegex(TimeoutError, f"unobserved {phase}"):
                    run_baseline(source, path, trace=trace, fail_phase=phase)
                self.assertTrue(trace[-1].startswith(f"gate:{phase}:"), trace)
                self.assertNotIn(forbidden, trace)

    def test_restore_is_deterministic_and_rejects_changed_original(self):
        from restore import materialize

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            left = materialize(INPUTS, root / "one")
            right = materialize(INPUTS, root / "two")
            self.assertEqual(left, right)
            for name in left["output_files"]:
                self.assertEqual((root / "one" / name).read_bytes(), (root / "two" / name).read_bytes())
            self.assertNotIn("post-withdrawal.py", left["output_files"])
            self.assertNotIn("candidate/src/web/monitor-qualification/erpnext-onboarding.spec.mjs", left["output_files"])
            changed = root / "changed"
            changed.mkdir()
            (changed / "source-manifest.json").write_bytes((INPUTS / "source-manifest.json").read_bytes())
            for name in left["public_inputs"]["files"]:
                target = changed / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes((INPUTS / name).read_bytes() + (b"\n" if name == BASELINE else b""))
            with self.assertRaisesRegex(ValueError, "does not match its pin"):
                materialize(changed, root / "must-not-exist")
            self.assertFalse((root / "must-not-exist").exists())

    def test_buyer2_preparation_and_independent_notice_selection(self):
        from restore import KIT, materialize

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            materialize(INPUTS, root / "overlay")
            bridge = runpy.run_path(str(root / "overlay" / KIT / "bridge.py"))
            bridge["prepare"].__globals__["PHASE_ROOT"] = root / "phase"
            calls = []

            def order(role, script, generation, flag):
                calls.append((role, script.name, generation, flag))
                return [{"order": "SO-B", "quantity": 2, "sku": f"J-{generation}-BUYER2",
                         "customer": "Juniper Buyer Two", "amount": 74, "currency": "USD", "receipt": "STE-B"}]

            def ship(order, quantity, previous):
                calls.append((order, quantity, previous))
                return "DN-B"

            def call(role, action, delivery):
                calls.append((role, action, delivery))
                return {"delivery": delivery, "order": "SO-B"}

            with patch.dict(os.environ, {"VS_RUN": "localfixture", "DEV38_FIXTURE_REV": "a" * 40,
                                         "DEV38_PRODUCT_REV": "b" * 40}, clear=True):
                bridge["prepare"]({"CUSTOMER": Path("customer"), "command": order,
                                   "output": lambda result: result, "ship": ship, "call": call}, "J-LOT002-BOLT")
            fixture = json.loads((root / "phase" / "fixture.json").read_text())
            self.assertEqual(fixture["scope"]["run_id"], "localfixture")
            self.assertEqual(fixture["generation"], "LOT002")
            self.assertEqual(fixture["expected"]["sku"], "J-LOT002-BUYER2")
            self.assertEqual({field: fixture["expected"][field] for field in ("quantity", "opening_quantity", "receipt", "delivery")},
                             {"quantity": 2, "opening_quantity": 6, "receipt": "STE-B", "delivery": "DN-B"})
            self.assertEqual(calls, [("owner", "open_orders.py", "LOT002", "--second-buyer"), ("SO-B", 2, 0),
                                     ("clerk", "notify", "DN-B")])
            notified = datetime.fromisoformat(fixture["notify_started"])
            buyer = "buyer2@juniper.invalid"
            notice = {"name": "NOTICE-B", "subject": "Warehouse dispatch DN-B", "for_user": buyer,
                      "document_type": "Sales Order", "document_name": "SO-B", "link": "/orders/SO-B",
                      "creation": datetime.now(timezone.utc).isoformat()}
            inbox_rows = [notice]

            def client(actor, timeout, command):
                self.assertEqual(actor, buyer)
                return {"actor": actor, "acquired": datetime.now(timezone.utc).isoformat(),
                        "result": buyer if command == "who" else inbox_rows}

            self.assertEqual(bridge["discover_notice"](fixture["expected"], notified, client), "NOTICE-B")
            inbox_rows.append(dict(notice, name="NOTICE-EXTRA"))
            with self.assertRaisesRegex(ValueError, "saw 2 matches"):
                bridge["discover_notice"](fixture["expected"], notified, client)
            inbox_rows.pop()
            notice["creation"] = (notified - timedelta(minutes=1)).isoformat()
            with self.assertRaisesRegex(ValueError, "predates"):
                bridge["discover_notice"](fixture["expected"], notified, client)

    def run_recipe(self, *, opted_in=True, failing_job=None):
        from restore import BROWSER, CONTINUITY, LAB, RECIPE, materialize

        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            workspace = root / "workspace"
            compiled = materialize(INPUTS, workspace)
            for filename in compiled["check_unchanged_at_run"]:
                if filename == CONTINUITY:
                    original = INPUTS / CONTINUITY
                elif filename.endswith(BROWSER):
                    original = INPUTS / BROWSER
                else:
                    original = LAB / filename.removeprefix("image-src/")
                target = workspace / filename
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes(original.read_bytes())
            env_script, trace = root / "doubles.sh", root / "trace"
            env_script.write_text(RECIPE_DOUBLES)
            env = {"PATH": os.defpath, "BASH_ENV": str(env_script), "DEV38_TEST_TRACE": str(trace),
                   "DEV38_TEST_WORKSPACE": str(workspace), "VS_RUN": "localdefault",
                   "DEV38_FIXTURE_REV": "a" * 40, "BUYER2_SECRET": "test-only-buyer2",
                   "STOCK_SECRET": "test-only-stock", "BUYER_SECRET": "test-only-buyer1"}
            if failing_job:
                env[f"DEV38_TEST_{failing_job}_EXIT"] = "1"
            if opted_in:
                env["DEV38_PUBLIC_RUNNER"] = "1"
            source = (workspace / RECIPE).read_text().replace("cd /workspace", 'cd "$DEV38_TEST_WORKSPACE"', 1)
            result = subprocess.run(["/bin/bash", "-s"], input=source, capture_output=True,
                                    env=env, text=True, timeout=10)
            return result, trace.read_text().splitlines() if trace.exists() else []

    def test_read_only_participants_receive_only_the_disclosed_runtime(self):
        result, trace = self.run_recipe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertCountEqual([line.removeprefix("kit file ") for line in trace if line.startswith("kit file ")], [
            "dev38-public-overlay/bridge.py", "dev38-public-overlay/customer/client.py",
            "dev38-public-overlay/supplemental/phase_observer.py",
            "dev38-public-overlay/supplemental/phase_participant.py",
        ])
        seed = trace[trace.index("created 12") + 1]
        self.assertIn("--network none", seed)
        self.assertNotIn("--env", seed)
        self.assertNotIn("start 12", trace)
        kit = f"type=volume,src={99:064x},dst=/workspace,readonly"
        for number in (11, 2, 7):
            options = trace[trace.index(f"created {number}") + 1]
            self.assertIn("--read-only", options)
            self.assertIn("--cap-drop ALL", options)
            self.assertIn(kit, options)
        producer = trace[trace.index("created 1") + 1]
        self.assertNotIn(f"{99:064x}", producer)

    def test_ordinary_recipe_starts_observer_before_case_and_gates_after_revoke(self):
        result, trace = self.run_recipe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLess(trace.index("start 2"), trace.index("start 1"))
        self.assertLess(trace.index("start 11"), trace.index("start 1"))
        self.assertLess(trace.index("start 6"), trace.index("wait 5"))
        self.assertLess(trace.index("wait 5"), trace.index("start 7"))
        self.assertLess(trace.index("start 7"), trace.index("wait 2"))
        self.assertLess(trace.index("wait 2"), trace.index("wait 11"))
        self.assertLess(trace.index("wait 11"), trace.index("start 8"))
        self.assertLess(trace.index("start 8"), trace.index("start 10"))
        observer = trace[trace.index("created 2") + 1]
        first_buyer = trace[trace.index("created 11") + 1]
        producer = trace[trace.index("created 1") + 1]
        self.assertIn("--env BUYER2_SECRET --env STOCK_SECRET", observer)
        self.assertIn("dst=/run/dev38-phase", observer)
        self.assertIn("dst=/run/dev38-phase,readonly", first_buyer)
        self.assertIn("-v /run/dev38-buyer1", first_buyer)
        self.assertIn("dst=/run/dev38-buyer1,readonly", observer)
        product = trace[trace.index("created 6") + 1]
        self.assertNotIn("/run/dev38-phase", product)
        self.assertNotIn("/run/dev38-buyer1", product)
        self.assertNotIn("BUYER2_SECRET", producer)
        self.assertNotIn("BUYER_SECRET", observer)
        self.assertIn("--env BUYER_SECRET", first_buyer)
        self.assertNotIn("BUYER2_SECRET", first_buyer)
        self.assertNotIn("STOCK_SECRET", first_buyer)

    def test_ordinary_recipe_refuses_opt_out_and_does_not_gate_a_failed_revoke(self):
        opted_out, trace = self.run_recipe(opted_in=False)
        self.assertNotEqual(opted_out.returncode, 0)
        self.assertEqual(trace, [])
        failed, trace = self.run_recipe(failing_job="REVOKE")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("wait 5", trace)
        self.assertNotIn("created 7", trace)
        self.assertNotIn("start 8", trace)

    def test_recipe_archives_failed_observation_or_withdrawal_without_continuity(self):
        for failing_job, reached, forbidden in (
            ("CASE", "start 1", "created 5"),
            ("BROWSER", "start 6", "created 7"),
            ("WITHDRAWAL", "start 7", "wait 2"),
            ("OBSERVER", "wait 2", "start 8"),
            ("BUYER1", "wait 11", "start 8"),
        ):
            with self.subTest(failing_job=failing_job):
                failed, trace = self.run_recipe(failing_job=failing_job)
                self.assertNotEqual(failed.returncode, 0)
                self.assertLess(trace.index(reached), trace.index("start 10"))
                self.assertNotIn(forbidden, trace)
                self.assertNotIn("start 8", trace)
