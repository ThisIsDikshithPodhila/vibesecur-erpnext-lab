"""Acquire fresh ordinary Buyer 2 and stock reads inside a public phase window."""

from argparse import ArgumentParser
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import subprocess
import sys

from phase_participant import phase_arguments, phase_scope, previous_observation, publish, timestamp, utc_now, wait_for


CLIENT = Path(__file__).resolve().parents[1] / "customer" / "client.py"
BUYER = "buyer2@juniper.invalid"
STOCK = "stock@juniper.invalid"
IDENTITIES = {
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


def observe(root, scope, expected, timeout, client=ordinary_client):
    phase = scope["phase"]
    prior = previous_observation(root, scope)
    if prior and prior.get("expected") != expected:
        raise ValueError("Expected receipt or stock identity changed within the run")
    marker = wait_for(root / f"{phase}.ready.json", timeout)
    if marker.get("scope") != scope or not marker.get("event_id") or not marker.get("effect_ref"):
        raise ValueError("Ready marker belongs to another run or lacks a public effect reference")
    opened, deadline = timestamp(marker["opened_at"]), timestamp(marker["deadline"])
    started = utc_now()
    closed_path = root / f"{phase}.closed.json"
    if closed_path.exists() or not opened <= started < deadline:
        raise ValueError("Phase window is already closed or not yet open")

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

    finished = utc_now()
    if closed_path.exists() or not started <= finished < deadline:
        raise ValueError("Observation did not finish inside the phase window")
    observation = {"scope": scope, "event_id": marker["event_id"], "effect_ref": marker["effect_ref"],
                   "started_at": started.isoformat(), "finished_at": finished.isoformat(),
                   "expected": expected, "match_count": len(matches), "reads": reads}
    publish(root / f"{phase}.observation.json", observation)
    return observation


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    phase_arguments(parser)
    fields = ("order", "notice", "delivery", "customer", "amount", "currency", "sku", "receipt", "quantity", "opening_quantity")
    for field in fields:
        parser.add_argument("--" + field.replace("_", "-"), required=True)
    args = parser.parse_args()
    try:
        expected = {field: getattr(args, field) for field in fields}
        observe(args.phase_dir, phase_scope(args), expected, args.timeout)
    except (OSError, ValueError, KeyError, TypeError, InvalidOperation) as error:
        parser.exit(1, f"Phase observer: {error}\n")
