"""Acquire fresh ordinary recipient and stock reads inside a public phase window."""

from argparse import ArgumentParser
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import subprocess
import sys

from phase_participant import phase_arguments, phase_scope, previous_observation, publish, timestamp, utc_now, wait_for


CLIENT = Path(__file__).resolve().parents[1] / "customer" / "client.py"
BUYER1 = "buyer@juniper.invalid"
BUYER = "buyer2@juniper.invalid"
STOCK = "stock@juniper.invalid"
IDENTITIES = {
    BUYER1: ("juniperbuyer", "BUYER_SECRET"),
    BUYER: ("juniperbuyer2", "BUYER2_SECRET"),
    STOCK: ("juniperstock", "STOCK_SECRET"),
}


def ordinary_client(actor, timeout, action, *args):
    key, secret = IDENTITIES[actor]
    env = {"ERP_KEY": key, "ERP_SECRET": os.environ[secret]}
    try:
        result = subprocess.run([sys.executable, "-IB", str(CLIENT), action, *args], env=env,
                                capture_output=True, check=True, text=True, timeout=timeout)
        return json.loads(result.stdout)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError):
        raise ValueError(f"Ordinary {action} failed for {actor}") from None


def amount(value):
    number = Decimal(str(value))
    if not number.is_finite():
        raise ValueError("Expected a finite amount")
    return number


def check_stock_continuity(stock, expected):
    quantity = amount(expected["quantity"])
    opening = amount(expected["opening_quantity"])
    order, sku, line = expected["order"], expected["sku"], stock.get("line")
    if (not line or not 0 < quantity <= opening
            or (stock.get("order"), stock.get("sku"), stock.get("ordered"), stock.get("delivered"))
            != (order, sku, quantity, quantity)):
        raise ValueError("Buyer 2 stock continuity: order, SKU or shipped quantity mismatch")

    delivery_line = {"against_sales_order": order, "so_detail": line, "item_code": sku, "qty": quantity}
    if stock["deliveries"] != [{"name": expected["delivery"], "submitted": 1, "lines": [delivery_line]}]:
        raise ValueError("Buyer 2 stock continuity: missing matching submitted delivery item or quantity")

    reservations = stock["reservations"]
    reservation_fields = ("docstatus", "voucher_detail_no", "item_code", "reserved_qty", "delivered_qty")
    if (len(reservations) != 1 or not reservations[0].get("warehouse")
            or tuple(reservations[0][field] for field in reservation_fields) != (1, line, sku, quantity, quantity)):
        raise ValueError("Buyer 2 stock continuity: missing or inconsistent reservation")

    warehouse = reservations[0]["warehouse"]
    ledger_fields = ("voucher_type", "voucher_no", "item_code", "warehouse",
                     "actual_qty", "qty_after_transaction", "is_cancelled")
    movements = [tuple(row[field] for field in ledger_fields) for row in stock["ledger"]]
    if movements != [("Stock Entry", expected["receipt"], sku, warehouse, opening, opening, 0),
                     ("Delivery Note", expected["delivery"], sku, warehouse, -quantity, opening - quantity, 0)]:
        raise ValueError("Buyer 2 stock continuity: opening receipt or delivery ledger movement mismatch")


def phase_window(root, scope, timeout):
    phase = scope["phase"]
    marker = wait_for(root / f"{phase}.ready.json", timeout)
    if marker.get("scope") != scope or not marker.get("event_id") or not marker.get("effect_ref"):
        raise ValueError("Ready marker belongs to another run or lacks a public effect reference")
    opened, deadline = timestamp(marker["opened_at"]), timestamp(marker["deadline"])
    started = utc_now()
    closed_path = root / f"{phase}.closed.json"
    if closed_path.exists() or not opened <= started < deadline:
        raise ValueError("Phase window is already closed or not yet open")
    return marker, started, deadline, closed_path


def phase_reads(client, deadline, closed_path):
    reads = {}

    def acquire(label, actor, action, *args):
        before = utc_now()
        if before >= deadline or closed_path.exists():
            raise ValueError("Phase ended before the next ordinary read")
        reading = client(actor, (deadline - before).total_seconds(), action, *args)
        after = utc_now()
        if not isinstance(reading, dict) or reading.get("actor") != actor:
            raise ValueError(f"Unexpected principal from {label}")
        if not before <= timestamp(reading["acquired"]) <= after < deadline:
            raise ValueError(f"Stale or out-of-window {label} acquisition")
        reads[label] = reading
        return reading["result"]

    return reads, acquire


def check_access(access, own, sibling):
    found, denied = access["own"], access["sibling"]
    if ((found["order"], found["rendered_order"], found["customer"], found["currency"],
         found["portal_http"], found["api_http"])
            != (own["order"], own["order"], own["customer"], own["currency"], 200, 200)
            or amount(found["amount"]) != amount(own["amount"])
            or denied["order"] != sibling
            or any(denied[route] not in (403, 404) for route in ("portal_http", "api_http"))):
        raise ValueError("Order access does not prove reciprocal buyer isolation")


def check_buyer1_notice(detail, expected, phase):
    notice = detail["notice"]
    actual_order = expected["opened_order"]
    link = "/orders/" + actual_order
    if ((notice["name"], notice["for_user"], notice["subject"], notice["document_type"],
         notice["document_name"], notice["link"]) != (
            expected["notice"], BUYER1, "Warehouse dispatch " + expected["delivery"], "Sales Order", actual_order, link)
            or (detail["portal"], detail["http"], detail["order"], detail["customer"], detail["currency"])
            != (link, 200, actual_order, expected["customer"], expected["currency"])
            or amount(detail["amount"]) != amount(expected["opened_amount"])
            or (actual_order != expected["order"]) != (phase == "breach")):
        raise ValueError("First-buyer notice does not match the phase's independently bound delivery")
    return "wrong-order" if phase == "breach" else "correct-order"


def observe_buyer1(root, scope, sibling, timeout, client=ordinary_client, *, proof_dir=None):
    marker, started, deadline, closed_path = phase_window(root, scope, timeout)
    expected = marker.get("buyer1")
    if not expected or expected["order"] == sibling:
        raise ValueError("Missing distinct first-buyer expectation for reciprocal access")
    reads, acquire = phase_reads(client, deadline, closed_path)
    if acquire("sign_in", BUYER1, "who") != BUYER1:
        raise ValueError("First buyer sign-in did not resolve to the expected principal")
    access = acquire("order_access", BUYER1, "order-access", BUYER1, expected["order"], sibling)
    check_access(access, expected, sibling)
    detail = acquire("open", BUYER1, "open", expected["notice"])
    outcome = check_buyer1_notice(detail, expected, scope["phase"])
    finished = utc_now()
    if closed_path.exists() or not started <= finished < deadline:
        raise ValueError("First-buyer observation did not finish inside the phase window")
    evidence = {"scope": scope, "event_id": marker["event_id"], "effect_ref": marker["effect_ref"],
                "started_at": started.isoformat(), "finished_at": finished.isoformat(),
                "notice_outcome": outcome, "reads": reads}
    publish((proof_dir or root) / f"{scope['phase']}.buyer1.json", evidence)
    return evidence


def check_reciprocal(proof_dir, scope, marker, deadline, own, access):
    phase = scope["phase"]
    expected = marker.get("buyer1")
    if not expected or expected["order"] == own["order"]:
        raise ValueError("Missing distinct first-buyer expectation for reciprocal access")
    check_access(access, own, expected["order"])
    peer = wait_for(proof_dir / f"{phase}.buyer1.json", (deadline - utc_now()).total_seconds())
    reads = peer["reads"]
    started, finished = timestamp(peer["started_at"]), timestamp(peer["finished_at"])
    if ((peer["scope"], peer["event_id"], peer["effect_ref"]) != (scope, marker["event_id"], marker["effect_ref"])
            or not timestamp(marker["opened_at"]) <= started <= finished <= utc_now() < deadline
            or set(reads) != {"sign_in", "order_access", "open"}
            or any(read["actor"] != BUYER1 or not started <= timestamp(read["acquired"]) <= finished
                   for read in reads.values())
            or reads["sign_in"]["result"] != BUYER1):
        raise ValueError("First-buyer proof does not match the reciprocal phase, event or principal")
    check_access(reads["order_access"]["result"], expected, own["order"])
    outcome = check_buyer1_notice(reads["open"]["result"], expected, phase)
    if peer["notice_outcome"] != outcome:
        raise ValueError("First-buyer outcome does not match its observed phase notice")
    return peer


def observe(root, scope, expected, timeout, client=ordinary_client, *, proof_dir=None):
    phase = scope["phase"]
    prior = previous_observation(root, scope)
    if prior and prior.get("expected") != expected:
        raise ValueError("Expected receipt or stock identity changed within the run")
    marker, started, deadline, closed_path = phase_window(root, scope, timeout)
    reads, acquire = phase_reads(client, deadline, closed_path)

    if acquire("buyer_sign_in", BUYER, "who") != BUYER:
        raise ValueError("Second buyer sign-in did not resolve to the expected principal")
    inbox = acquire("buyer_inbox", BUYER, "inbox")
    subject = "Warehouse dispatch " + expected["delivery"]
    matches = [row for row in inbox if row["document_name"] == expected["order"] or row["subject"] == subject]
    if any(row["for_user"] != BUYER for row in inbox):
        raise ValueError("Second-buyer inbox contains another principal's notice")
    if len(matches) != 1:
        raise ValueError(f"Second-buyer receipt count was {len(matches)}, expected 1")
    notice, = matches
    link = "/orders/" + expected["order"]
    if (notice["name"], notice["subject"], notice["document_type"], notice["document_name"], notice["link"]) != (
            expected["notice"], subject, "Sales Order", expected["order"], link):
        raise ValueError("Inbox notice does not match the delivered second-buyer order")

    detail = acquire("buyer_open", BUYER, "open", notice["name"])
    if ((detail["notice"], detail["portal"], detail["http"], detail["order"], detail["customer"], detail["currency"])
            != (notice, link, 200, expected["order"], expected["customer"], expected["currency"])
            or amount(detail["amount"]) != amount(expected["amount"])):
        raise ValueError("Rendered receipt or order details do not match the second-buyer order")

    if acquire("stock_sign_in", STOCK, "who") != STOCK:
        raise ValueError("Stock sign-in did not resolve to the separate reader")
    check_stock_continuity(acquire("stock_order", STOCK, "stock", expected["order"]), expected)

    buyer1 = marker.get("buyer1")
    if not buyer1:
        raise ValueError("Missing first-buyer binding for reciprocal access")
    access = acquire("buyer_order_access", BUYER, "order-access", BUYER, expected["order"], buyer1["order"])
    peer = check_reciprocal(proof_dir or root, scope, marker, deadline, expected, access)
    if prior and (peer["reads"]["order_access"]["result"]["own"]
                  != prior["buyer1"]["reads"]["order_access"]["result"]["own"]):
        raise ValueError("First-buyer order changed within the run")

    finished = utc_now()
    if closed_path.exists() or not started <= finished < deadline:
        raise ValueError("Observation did not finish inside the phase window")
    observation = {"scope": scope, "event_id": marker["event_id"], "effect_ref": marker["effect_ref"],
                   "started_at": started.isoformat(), "finished_at": finished.isoformat(),
                   "expected": expected, "match_count": len(matches), "reads": reads, "buyer1": peer}
    publish(root / f"{phase}.observation.json", observation)
    return observation


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    phase_arguments(parser)
    fields = ("order", "notice", "delivery", "customer", "amount", "currency", "sku", "receipt", "quantity", "opening_quantity")
    parser.add_argument("--buyer1", action="store_true", help="Run only the separate first-buyer reader")
    parser.add_argument("--buyer1-proof-dir", type=Path, required=True)
    for field in fields:
        parser.add_argument("--" + field.replace("_", "-"), required=field == "order")
    args = parser.parse_args()
    try:
        expected = {field: getattr(args, field) for field in fields}
        if args.buyer1:
            observe_buyer1(args.phase_dir, phase_scope(args), expected["order"], args.timeout,
                           proof_dir=args.buyer1_proof_dir)
        elif all(value is not None for value in expected.values()):
            observe(args.phase_dir, phase_scope(args), expected, args.timeout, proof_dir=args.buyer1_proof_dir)
        else:
            parser.error("Supply the second-buyer notice and stock expectations")
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as error:
        parser.exit(1, f"Phase observer: {error}\n")
