"""Open synthetic buyer orders through ERPNext's ordinary inventory and order endpoints."""
from argparse import ArgumentParser
from datetime import date, timedelta
import json
import re
from client import API


def open_orders(generation, *, second_buyer=False):
    if not re.fullmatch(r"[A-Z0-9]{3,16}", generation):
        raise ValueError("Use a new alphanumeric generation of 3 to 16 upper-case characters")
    api = API()
    if api.method("frappe.auth.get_logged_user") not in ("Administrator", "casewriter@juniper.invalid"):
        raise PermissionError("Fixture owner or enrolled case writer required")
    customer = "Juniper Buyer"
    lines = (("BOLT", 10, 5, 25), ("KIT", 8, 3, 41))
    if second_buyer:
        customer = "Juniper Buyer Two"
        api.doc("Customer", customer)
        lines = (("BUYER2", 6, 2, 37),)
    company = "Juniper Distribution"
    warehouse = "Stores - JDP"
    today = date.today()
    due = (today + timedelta(days=2)).isoformat()
    output = []
    for suffix, available, qty, rate in lines:
        code = "J-" + generation + "-" + suffix
        api.insert("Item", {"item_code": code, "item_name": code, "item_group": "Juniper",
                            "stock_uom": "Nos", "is_stock_item": 1, "is_sales_item": 1})
        receipt = api.method("erpnext.stock.doctype.stock_entry.stock_entry_utils.make_stock_entry",
                             {"item_code": code, "qty": available, "rate": 5, "to_warehouse": warehouse,
                              "company": company, "purpose": "Material Receipt"})
        if receipt["docstatus"] != 1:
            raise ValueError("Opening stock receipt was not submitted")
        draft = api.insert("Sales Order", {"customer": customer, "company": company, "currency": "USD",
                           "order_type": "Sales", "selling_price_list": "Standard Selling", "set_warehouse": warehouse,
                           "transaction_date": today.isoformat(), "delivery_date": due, "reserve_stock": 1,
                           "items": [{"item_code": code, "qty": qty, "rate": rate, "delivery_date": due,
                                      "warehouse": warehouse, "reserve_stock": 1}]})
        order = api.method("frappe.client.submit", {"doc": draft})
        if order["docstatus"] != 1:
            raise ValueError("Sales order was not submitted")
        row = {"order": order["name"], "sku": code, "receipt": receipt["name"]}
        if second_buyer:
            row.update(customer=order["customer"], quantity=qty, amount=order["grand_total"], currency=order["currency"])
        output.append(row)
    return output


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("generation")
    parser.add_argument("--second-buyer", action="store_true", help="Open only the supplemental buyer's order")
    args = parser.parse_args()
    print(json.dumps(open_orders(args.generation, second_buyer=args.second_buyer)))
