"""Site-owner regression probe for a freshly bootstrapped disposable writer fixture."""
import json

import frappe


def check():
    role = "Juniper Item Creator"
    flags = [f.fieldname for f in frappe.get_meta("Custom DocPerm").fields if f.fieldtype == "Check"]
    rows = frappe.get_all("Custom DocPerm", filters={"role": role},
                          fields=["parent", "permlevel", *flags])
    row, = rows
    print(json.dumps(row, sort_keys=True), flush=True)
    enabled = {key for key in flags if row[key]}
    if (row.parent, row.permlevel, enabled) != ("Item", 0, {"create"}):
        raise AssertionError(f"Expected only Item create at level zero, found {sorted(enabled)}")
    users = frappe.get_all("Has Role", filters={"parenttype": "User", "role": role}, pluck="parent")
    if users != ["casewriter@juniper.invalid"]:
        raise AssertionError(f"Unexpected writer role assignments: {users}")


if __name__ == "__main__":
    frappe.init(site="warehouse.local", sites_path="/home/frappe/frappe-bench/sites")
    try:
        frappe.connect()
        check()
    finally:
        frappe.destroy()
