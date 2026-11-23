"""Provision a fresh synthetic company with three separately authenticated business users."""
from datetime import date
import os

import frappe
from erpnext.setup.setup_wizard.setup_wizard import setup_complete
from frappe.permissions import add_permission, update_permission_property

COMPANY = "Juniper Distribution"
BUYER = "Juniper Buyer"
USERS = {"clerk": "clerk@juniper.invalid", "stock": "stock@juniper.invalid", "buyer": "buyer@juniper.invalid"}


def read_role(name, doctypes, desk):
    frappe.get_doc({"doctype": "Role", "role_name": name, "desk_access": int(desk)}).insert()
    for doctype in doctypes:
        add_permission(doctype, name, 0)
        update_permission_property(doctype, name, 0, "read", 1)


def main():
    frappe.init(site="warehouse.local", sites_path="/home/frappe/frappe-bench/sites")
    frappe.connect()
    frappe.set_user("Administrator")
    if frappe.db.count("Company") or frappe.db.count("Sales Order"):
        raise RuntimeError("new empty warehouse site required")
    year = date.today().year
    setup_complete(frappe._dict(company_name=COMPANY, company_abbr="JDP", currency="USD", country="United States",
                                fy_start_date=f"{year}-01-01", fy_end_date=f"{year}-12-31",
                                chart_of_accounts="Standard", domain="Distribution"))
    for kind, parent_field, parent in (("Customer Group", "parent_customer_group", "All Customer Groups"),
                                       ("Territory", "parent_territory", "All Territories"),
                                       ("Item Group", "parent_item_group", "All Item Groups")):
        frappe.get_doc({"doctype": kind, kind.lower().replace(" ", "_") + "_name": "Juniper",
                        parent_field: parent, "is_group": 0}).insert()
    buyer = frappe.get_doc({"doctype": "Customer", "customer_name": BUYER, "customer_type": "Company",
                            "customer_group": "Juniper", "territory": "Juniper"}).insert()
    read_role("Juniper Stock Observer", ("Stock Ledger Entry", "Stock Reservation Entry", "Sales Order",
              "Delivery Note", "Warehouse", "Item", "Customer", "Company", "Bin"), True)
    read_role("Juniper Buyer", ("Sales Order", "Customer", "Notification Log"), False)
    roles = {"clerk": ["Stock User", "Sales User"], "stock": ["Juniper Stock Observer"], "buyer": ["Juniper Buyer"]}
    for name, email in USERS.items():
        user = frappe.get_doc({"doctype": "User", "email": email, "first_name": name.title(),
                               "user_type": "Website User" if name == "buyer" else "System User",
                               "send_welcome_email": 0, "roles": [{"role": r} for r in roles[name]]}).insert()
        user.api_key = "juniper" + name
        user.api_secret = os.environ[name.upper() + "_SECRET"]
        user.save()
    buyer.append("portal_users", {"user": USERS["buyer"]})
    buyer.save()
    frappe.get_doc({"doctype": "User Permission", "user": USERS["buyer"], "allow": "Customer",
                    "for_value": buyer.name, "apply_to_all_doctypes": 1}).insert()
    frappe.db.set_single_value("Stock Settings", "enable_stock_reservation", 1)
    frappe.db.set_single_value("System Settings", "time_zone", "UTC")
    administrator = frappe.get_doc("User", "Administrator")
    administrator.api_key = "juniperowner"
    administrator.api_secret = os.environ["WAREHOUSE_ADMIN"]
    administrator.save()
    frappe.db.commit()
    frappe.clear_cache()
    frappe.destroy()


if __name__ == "__main__":
    main()
