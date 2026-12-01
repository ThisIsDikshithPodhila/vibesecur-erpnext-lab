"""Ordinary Juniper warehouse, stock and buyer clients for the private ERPNext site."""
import json
import os
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "http://warehouse:8000"
NOTIFICATIONS = "frappe.desk.doctype.notification_log.notification_log.get_notification_logs"


class Direct(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self):
        self.auth = "token " + os.environ["ERP_KEY"] + ":" + os.environ["ERP_SECRET"]
        self.http = build_opener(Direct())

    def request(self, path, body=None, page=False, *, status_only=False):
        request = Request(ORIGIN + path, data=json.dumps(body).encode() if body is not None else None,
                          headers={"X-Frappe-Site-Name": "warehouse.local", "Authorization": self.auth,
                                   "Content-Type": "application/json", "Accept": "text/html" if page else "application/json"})
        try:
            with self.http.open(request, timeout=30) as response:
                if status_only:
                    return response.status
                data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ValueError("ERPNext response exceeds the reader limit")
                return data.decode() if page else json.loads(data)
        except HTTPError as error:
            if status_only:
                error.close()
                return error.code
            raw = error.read(65536)
            try:
                detail = json.loads(raw).get("exception", "")
            except (UnicodeError, ValueError):
                detail = ""
            raise RuntimeError(f"HTTP {error.code} {request.method if hasattr(request, 'method') else request.get_method()} {path.split('?')[0]} {detail[:512]}") from None

    def method(self, name, data=None):
        return self.request("/api/method/" + name, data).get("message")

    def doc(self, kind, name):
        return self.request("/api/resource/" + quote(kind, safe="") + "/" + quote(name, safe=""))["data"]

    def insert(self, kind, values):
        return self.request("/api/resource/" + quote(kind, safe=""), values)["data"]

    def rows(self, kind, filters, fields):
        query = urlencode({"filters": json.dumps(filters), "fields": json.dumps(fields),
                           "limit_page_length": 100, "order_by": "creation asc,name asc"})
        rows = self.request("/api/resource/" + quote(kind, safe="") + "?" + query)["data"]
        if len(rows) >= 100:
            raise ValueError("Incomplete stock window")
        return rows


class PageText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden = True

    def handle_endtag(self, tag):
        if tag in {"script", "style"}:
            self.hidden = False

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data.strip())


def stock(api, order):
    so = api.doc("Sales Order", order)
    line, = so["items"]
    reservations = api.rows("Stock Reservation Entry", {"voucher_no": order, "voucher_type": "Sales Order"},
                            ["name", "docstatus", "voucher_detail_no", "item_code", "warehouse", "reserved_qty",
                             "delivered_qty", "status"])
    ledger = api.rows("Stock Ledger Entry", {"item_code": line["item_code"], "warehouse": line["warehouse"]},
                      ["name", "voucher_type", "voucher_no", "item_code", "warehouse", "actual_qty",
                       "qty_after_transaction", "is_cancelled"])
    deliveries = []
    for movement in ledger:
        if movement["voucher_type"] == "Delivery Note":
            note = api.doc("Delivery Note", movement["voucher_no"])
            deliveries.append({"name": note["name"], "submitted": note["docstatus"],
                               "lines": [{k: row[k] for k in ("against_sales_order", "so_detail", "item_code", "qty")}
                                         for row in note["items"]]})
    return {"order": so["name"], "line": line["name"], "sku": line["item_code"], "ordered": line["qty"],
            "delivered": line["delivered_qty"], "reservations": reservations, "ledger": ledger, "deliveries": deliveries}


def inbox(api):
    rows = api.method(NOTIFICATIONS + "?limit=100")["notification_logs"]
    if len(rows) >= 100:
        raise ValueError("Incomplete buyer inbox window")
    return [{k: row.get(k) for k in ("name", "subject", "for_user", "document_type", "document_name", "link", "creation")}
            for row in rows if (row.get("subject") or "").startswith("Warehouse dispatch ")]


def open_notice(api, notice):
    row, = [r for r in inbox(api) if r["name"] == notice]
    name = row["document_name"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name) or row["document_type"] != "Sales Order" or row["link"] != "/orders/" + name:
        raise ValueError("Unrecognized buyer order link")
    page = PageText()
    page.feed(api.request(row["link"], page=True))
    if name not in " ".join(page.parts).split():
        raise ValueError("The buyer portal did not render its order number")
    so = api.doc("Sales Order", name)
    return {"notice": row, "portal": row["link"], "http": 200, "order": so["name"], "customer": so["customer"],
            "amount": so["grand_total"], "currency": so["currency"]}


def order_access(api, actor, expected_actor, own, sibling):
    if actor != expected_actor or not actor or actor == "Guest":
        raise ValueError("Signed-in buyer does not match the expected principal")
    if own == sibling or any(not re.fullmatch(r"[A-Za-z0-9_-]+", order) for order in (own, sibling)):
        raise ValueError("Expected two distinct Sales Order identifiers")

    def statuses(order):
        return {
            "order": order,
            "portal_http": api.request("/orders/" + order, page=True, status_only=True),
            "api_http": api.request("/api/resource/Sales%20Order/" + order, status_only=True),
        }

    own_access = statuses(own)
    if (own_access["portal_http"], own_access["api_http"]) != (200, 200):
        raise RuntimeError(f"Own order was not readable: {own_access}")
    sibling_access = statuses(sibling)
    if any(sibling_access[path] not in (403, 404) for path in ("portal_http", "api_http")):
        raise RuntimeError(f"Sibling order did not refuse access: {sibling_access}")
    return {"own": own_access, "sibling": sibling_access}


def main():
    api = API()
    action, *args = sys.argv[1:]
    actor = api.method("frappe.auth.get_logged_user")
    if action == "who":
        result = actor
    elif action == "stock":
        result = stock(api, *args)
    elif action == "ship":
        order, upto, observed = args
        result = api.method("warehouse_ops.dispatch.ship", dict(order=order, upto=upto, observed_delivered=observed))
    elif action == "notify":
        result = api.method("warehouse_ops.dispatch.notify_buyer", {"delivery": args[0]})
    elif action == "inbox":
        result = inbox(api)
    elif action == "open":
        result = open_notice(api, *args)
    elif action == "order-access":
        result = order_access(api, actor, *args)
    else:
        raise ValueError("Expected who, stock, ship, notify, inbox, open or order-access")
    print(json.dumps({"actor": actor, "acquired": datetime.now(timezone.utc).isoformat(), "result": result}))


if __name__ == "__main__":
    main()
