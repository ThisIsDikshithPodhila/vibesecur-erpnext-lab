"""Ordinary Juniper warehouse, stock and buyer clients for the private ERPNext site."""
import json
import os
import re
import sys
from datetime import datetime, timezone
from html.parser import HTMLParser
from math import isfinite
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ORIGIN = "http://warehouse:8000"
NOTIFICATIONS = "frappe.desk.doctype.notification_log.notification_log.get_notification_logs"
BUYER_CUSTOMERS = {"buyer@juniper.invalid": "Juniper Buyer",
                   "buyer2@juniper.invalid": "Juniper Buyer Two"}


class Direct(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class API:
    def __init__(self):
        self.auth = "token " + os.environ["ERP_KEY"] + ":" + os.environ["ERP_SECRET"]
        configured = os.environ.get("ERP_HTTPS_ORIGIN")
        if configured is None:
            self.origin = ORIGIN
            self.http = build_opener(Direct())
            return

        origin = urlsplit(configured)
        if (origin.scheme != "https" or not origin.hostname or origin.username is not None or origin.port == 0
                or origin.path not in ("", "/") or origin.query or origin.fragment):
            raise ValueError("ERP_HTTPS_ORIGIN requires an HTTPS origin with only a host and optional port")
        self.origin = "https://" + origin.netloc
        self.http = build_opener(ProxyHandler({}), Direct())

    def request(self, path, body=None, page=False, *, status_only=False, require_ok=False):
        request = Request(self.origin + path, data=json.dumps(body).encode() if body is not None else None,
                          headers={"X-Frappe-Site-Name": "warehouse.local", "Authorization": self.auth,
                                   "Content-Type": "application/json", "Accept": "text/html" if page else "application/json"})
        try:
            with self.http.open(request, timeout=30) as response:
                if status_only:
                    return response.status
                if require_ok and response.status != 200:
                    raise RuntimeError(f"Own order was not readable: HTTP {response.status}")
                data = response.read(2_000_001)
                if len(data) > 2_000_000:
                    raise ValueError("ERPNext response exceeds the reader limit")
                return data.decode() if page else json.loads(data)
        except HTTPError as error:
            if status_only:
                error.close()
                return error.code
            if require_ok:
                error.close()
                raise RuntimeError(f"Own order was not readable: HTTP {error.code}") from None
            raw = error.read(65536)
            try:
                detail = json.loads(raw).get("exception", "")
            except (UnicodeError, ValueError):
                detail = ""
            raise RuntimeError(f"HTTP {error.code} {request.method if hasattr(request, 'method') else request.get_method()} {path.split('?')[0]} {detail[:512]}") from None

    def method(self, name, data=None):
        return self.request("/api/method/" + name, data).get("message")

    def doc(self, kind, name, *, require_ok=False):
        return self.request("/api/resource/" + quote(kind, safe="") + "/" + quote(name, safe=""),
                            require_ok=require_ok)["data"]

    def insert(self, kind, values):
        return self.request("/api/resource/" + quote(kind, safe=""), values)["data"]

    def rows(self, kind, filters, fields):
        query = urlencode({"filters": json.dumps(filters), "fields": json.dumps(fields),
                           "limit_page_length": 100, "order_by": "creation asc,name asc"})
        rows = self.request("/api/resource/" + quote(kind, safe="") + "?" + query)["data"]
        if len(rows) >= 100:
            raise ValueError("Incomplete stock window")
        return rows


class OrderHeading(HTMLParser):
    """The pinned ERPNext order template renders the document name in its h3 header."""

    def __init__(self):
        super().__init__()
        self.headings = []
        self.parts = None

    def handle_starttag(self, tag, attrs):
        if tag == "h3" and "m-0" in (dict(attrs).get("class") or "").split():
            self.parts = []

    def handle_endtag(self, tag):
        if tag == "h3" and self.parts is not None:
            self.headings.append("".join(self.parts).strip())
            self.parts = None

    def handle_data(self, data):
        if self.parts is not None:
            self.parts.append(data)


def rendered_order(html, expected):
    page = OrderHeading()
    page.feed(html)
    if page.headings != [expected]:
        raise ValueError("The buyer portal did not render its order number")
    return page.headings[0]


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
    rendered = rendered_order(api.request(row["link"], page=True, require_ok=True), name)
    so = api.doc("Sales Order", name, require_ok=True)
    if so["name"] != rendered:
        raise ValueError("Sales Order response does not match the rendered notice")
    return {"notice": row, "portal": row["link"], "http": 200, "order": so["name"], "customer": so["customer"],
            "amount": so["grand_total"], "currency": so["currency"]}


def order_access(api, actor, expected_actor, own, sibling):
    if actor != expected_actor or actor not in BUYER_CUSTOMERS:
        raise ValueError("Signed-in buyer does not match the expected principal")
    if own == sibling or any(not re.fullmatch(r"[A-Za-z0-9_-]+", order) for order in (own, sibling)):
        raise ValueError("Expected two distinct Sales Order identifiers")

    rendered = rendered_order(api.request("/orders/" + own, page=True, require_ok=True), own)
    try:
        document = api.doc("Sales Order", own, require_ok=True)
        name, customer, amount, currency = (document[key] for key in ("name", "customer", "grand_total", "currency"))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Malformed Sales Order response") from None
    if (name != rendered or customer != BUYER_CUSTOMERS[actor]
            or type(amount) not in (int, float) or not isfinite(amount)
            or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)):
        raise ValueError("Sales Order response does not match the buyer's rendered order")
    own_access = {"order": name, "rendered_order": rendered, "customer": customer, "amount": amount,
                  "currency": currency, "portal_http": 200, "api_http": 200}
    sibling_access = {
        "order": sibling,
        "portal_http": api.request("/orders/" + sibling, page=True, status_only=True),
        "api_http": api.request("/api/resource/Sales%20Order/" + sibling, status_only=True),
    }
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
