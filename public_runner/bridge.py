"""Run the known-case producer checkpoints and separate ordinary observer."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sys
import time


# The pinned producer may load this file from an isolated Python interpreter.
sys.path.insert(0, str(Path(__file__).resolve().parent / "supplemental"))
from phase_observer import BUYER, observe, observe_buyer1, ordinary_client
from phase_participant import PHASES, participate, publish, read_json, timestamp, utc_now, wait_for


PHASE_ROOT = Path("/run/dev38-phase")
BUYER1_PROOF = Path("/run/dev38-buyer1")
PRODUCER_WAIT = 1200
PHASE_TIMEOUT = 90
# Opening stock seeded by the pinned ordinary open_orders.py --second-buyer path.
BUYER2_OPENING_QUANTITY = 6


def scope(phase):
    run = os.environ["VS_RUN"]
    fixture, product = (os.environ[key] for key in ("DEV38_FIXTURE_REV", "DEV38_PRODUCT_REV"))
    if not re.fullmatch(r"[a-z0-9]+", run) or not all(re.fullmatch(r"[0-9a-f]{40}", rev) for rev in (fixture, product)):
        raise ValueError("Expected the ordinary run ID and full fixture and product Git revisions")
    return {"run_id": run, "fixture_revision": fixture, "product_revision": product, "phase": phase}


def prepare(baseline, first_sku):
    """Open, deliver and notify one Buyer 2 order using the ordinary producer roles."""
    identity = scope("breach")
    PHASE_ROOT.mkdir(exist_ok=True)
    if (PHASE_ROOT / "fixture.json").exists():
        raise ValueError("The public phase volume already has a fixture binding")
    match = re.fullmatch(r"J-([A-Z0-9]{3,16})-BOLT", first_sku)
    if not match:
        raise ValueError("Expected the original first-buyer SKU")
    generation = match[1]
    command, output = baseline["command"], baseline["output"]
    order, = output(command("owner", baseline["CUSTOMER"] / "open_orders.py", generation, "--second-buyer"))
    if order["customer"] != "Juniper Buyer Two" or order["sku"] != f"J-{generation}-BUYER2":
        raise ValueError("The submitted order does not belong to the new Buyer 2 fixture")
    delivery = baseline["ship"](order["order"], order["quantity"], 0)
    notify_started = utc_now()
    notified = baseline["call"]("clerk", "notify", delivery)
    if notified != {"delivery": delivery, "order": order["order"]}:
        raise ValueError("Ordinary Buyer 2 notification did not resolve to the submitted delivery")
    expected = {field: order[field] for field in ("order", "customer", "amount", "currency", "sku", "receipt", "quantity")}
    expected.update(delivery=delivery, opening_quantity=BUYER2_OPENING_QUANTITY)
    publish(PHASE_ROOT / "fixture.json", {"scope": identity, "generation": generation,
            "expected": expected, "notify_started": notify_started.isoformat()})


def buyer1_expectation(order, notice, delivery, opened_order, opened_amount):
    # These amounts and the Customer are the accepted baseline's fixture expectations.
    return {"order": order, "customer": "Juniper Buyer", "amount": 125, "currency": "USD",
            "notice": notice, "delivery": delivery, "opened_order": opened_order, "opened_amount": opened_amount}


def gate(phase, effect, buyer1):
    participate(PHASE_ROOT, scope(phase), effect, PHASE_TIMEOUT, buyer1)


def discover_notice(expected, notify_started, client=ordinary_client):
    def acquire(action, timeout):
        started = utc_now()
        reading = client(BUYER, timeout, action)
        if reading["actor"] != BUYER or not started <= timestamp(reading["acquired"]) <= utc_now():
            raise ValueError("Buyer 2 setup reads did not come from a fresh independent session")
        return reading["result"]

    if acquire("who", 30) != BUYER:
        raise ValueError("Unexpected identity for Buyer 2 setup")
    subject = f"Warehouse dispatch {expected['delivery']}"
    notification_deadline = time.monotonic() + 45
    while (remaining := notification_deadline - time.monotonic()) > 0:
        rows = acquire("inbox", min(30, remaining))
        matches = [row for row in rows if row["subject"] == subject or row["document_name"] == expected["order"]]
        if len(matches) > 1 or any(row["for_user"] != BUYER for row in rows):
            raise ValueError(f"Expected one own Buyer 2 notice, saw {len(matches)} matches")
        if matches:
            break
        time.sleep(min(0.2, max(0, notification_deadline - time.monotonic())))
    else:
        raise TimeoutError("Native Buyer 2 notification did not arrive")
    notice, = matches
    if ((notice["subject"], notice["document_type"], notice["document_name"], notice["link"])
            != (subject, "Sales Order", expected["order"], f"/orders/{expected['order']}")):
        raise ValueError("Buyer 2 notice does not target its own submitted order")
    created = datetime.fromisoformat(notice["creation"])
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    if not notify_started - timedelta(seconds=2) <= created <= utc_now() + timedelta(seconds=2):
        raise ValueError("Buyer 2 notice predates this run's delivery notification")
    return notice["name"]


def fixture_binding():
    fixture = wait_for(PHASE_ROOT / "fixture.json", PRODUCER_WAIT)
    if fixture["scope"] != scope("breach"):
        raise ValueError("Public fixture binding is for another run or revision")
    return fixture


def observer_buyer1():
    """Run in a separate container supplied by the first buyer's identity owner."""
    sibling = fixture_binding()["expected"]["order"]
    for phase in PHASES:
        observe_buyer1(PHASE_ROOT, scope(phase), sibling, PRODUCER_WAIT, proof_dir=BUYER1_PROOF)


def observer():
    """Run in the separate observer container with only the ordinary Buyer 2 and stock keys."""
    fixture = fixture_binding()
    expected = fixture["expected"]
    expected["notice"] = discover_notice(expected, datetime.fromisoformat(fixture["notify_started"]))
    for phase in PHASES:
        observed = observe(PHASE_ROOT, scope(phase), expected, PRODUCER_WAIT, proof_dir=BUYER1_PROOF)
        # In the producer's process, receipt of this observation closes the cut.
        closed = wait_for(PHASE_ROOT / f"{phase}.closed.json", PHASE_TIMEOUT)
        if (closed["scope"], closed["event_id"], closed["outcome"]) != (scope(phase), observed["event_id"], "observed"):
            raise ValueError(f"Producer did not acknowledge the {phase} observation")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["observe"]:
            observer()
        elif sys.argv[1:] == ["observe-buyer1"]:
            observer_buyer1()
        elif len(sys.argv) == 3 and sys.argv[1] == "withdrawal" and re.fullmatch(r"[0-9a-f]{64}", sys.argv[2]):
            if not Path("/run/phase/revoked").is_file():
                raise ValueError("The ordinary withdrawal marker is missing after the revoke job")
            correction = read_json(PHASE_ROOT / "correction.ready.json")
            if correction["scope"] != scope("correction"):
                raise ValueError("Cannot bind withdrawal to another run's correction")
            gate("withdrawal", "completed-revoke-job:" + sys.argv[2], correction["buyer1"])
        else:
            raise ValueError("Expected observe or withdrawal with the completed revoke job ID")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise SystemExit(f"DEV-38 public runner: {error}") from None
