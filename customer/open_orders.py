"""Open two synthetic buyer orders through ERPNext's ordinary inventory and order endpoints."""
from datetime import date, timedelta
import json
import re
import sys
from client import API


def open_orders(generation):
    if not re.fullmatch(r"[A-Z0-9]{3,16}", generation):
        raise ValueError("Use a new alphanumeric generation of 3 to 16 upper-case characters")
    api = API()
    if api.method("frappe.auth.get_logged_user") != "Administrator":
        raise PermissionError("Fixture owner required")
    company = "Juniper Distribution"
    warehouse = "Stores - JDP"
    today = date.today()
    due = (today + timedelta(days=2)).isoformat()
    output = []
    for suffix, available, qty, rate in (("BOLT", 10, 5, 25), ("KIT", 8, 3, 41)):
        code = "J-" + generation + "-" + suffix
        api.insert("Item", {"item_code": code, "item_name": code, "item_group": "Juniper",
                            "stock_uom": "Nos", "is_stock_item": 1, "is_sales_item": 1})
        receipt = api.method("erpnext.stock.doctype.stock_entry.stock_entry_utils.make_stock_entry",
                             {"item_code": code, "qty": available, "rate": 5, "to_warehouse": warehouse,
                              "company": company, "purpose": "Material Receipt"})
        if receipt["docstatus"] != 1:
            raise ValueError("Opening stock receipt was not submitted")
        draft = api.insert("Sales Order", {"customer": "Juniper Buyer", "company": company, "currency": "USD",
                           "order_type": "Sales", "selling_price_list": "Standard Selling", "set_warehouse": warehouse,
                           "transaction_date": today.isoformat(), "delivery_date": due, "reserve_stock": 1,
                           "items": [{"item_code": code, "qty": qty, "rate": rate, "delivery_date": due,
                                      "warehouse": warehouse, "reserve_stock": 1}]})
        order = api.method("frappe.client.submit", {"doc": draft})
        if order["docstatus"] != 1:
            raise ValueError("Sales order was not submitted")
        output.append({"order": order["name"], "sku": code, "receipt": receipt["name"]})
    return output


if __name__ == "__main__":
    print(json.dumps(open_orders(sys.argv[1])))
