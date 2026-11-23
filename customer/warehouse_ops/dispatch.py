"""Warehouse clerk actions. ERPNext owns every stock movement and reservation."""
from decimal import Decimal
from urllib.parse import quote

import frappe
from erpnext.selling.doctype.sales_order.sales_order import make_delivery_note
from frappe.desk.doctype.notification_log.notification_log import make_notification_logs


def clerk():
    frappe.only_for("Stock User")
    frappe.has_permission("Delivery Note", "submit", throw=True)


@frappe.whitelist(methods=["POST"])
def ship(order, upto, observed_delivered):
    """Release a single reserved order line to the requested cumulative quantity."""
    clerk()
    frappe.db.get_value("Sales Order", order, "name", for_update=True)
    so = frappe.get_doc("Sales Order", order)
    so.check_permission("read")
    if so.docstatus != 1 or len(so.items) != 1:
        frappe.throw("A submitted, single-line sales order is required")
    line = so.items[0]
    actual = Decimal(str(line.delivered_qty or 0))
    target = Decimal(str(upto))
    if not target.is_finite() or not Decimal(0) < target <= Decimal(str(line.qty)):
        frappe.throw("Release quantity is outside the sales order")
    if actual >= target:
        return {"state": "already shipped", "delivered": str(actual)}
    if actual != Decimal(str(observed_delivered)):
        return {"state": "stale", "delivered": str(actual)}
    doc = make_delivery_note(so.name, kwargs={"for_reserved_stock": 1})
    if len(doc.items) != 1 or doc.items[0].so_detail != line.name or Decimal(str(doc.items[0].qty)) < target - actual:
        frappe.throw("Current reservation does not cover this release")
    doc.items[0].qty = float(target - actual)
    doc.insert()
    doc.submit()
    return {"state": "shipped", "delivery": doc.name}


@frappe.whitelist(methods=["POST"])
def notify_buyer(delivery):
    """Send the posted dispatch reference into each linked buyer's native ERP inbox."""
    clerk()
    frappe.db.get_value("Delivery Note", delivery, "name", for_update=True)
    note = frappe.get_doc("Delivery Note", delivery)
    note.check_permission("read")
    orders = {r.against_sales_order for r in note.items}
    if note.docstatus != 1 or len(orders) != 1 or not all(orders):
        frappe.throw("Dispatch must belong to one submitted order")
    order = frappe.get_doc("Sales Order", orders.pop())
    order.check_permission("read")
    if note.customer != order.customer:
        frappe.throw("Customer mismatch")
    customer = frappe.get_doc("Customer", order.customer)
    users = {entry.user for entry in customer.portal_users if entry.user}
    if not users:
        frappe.throw("Customer has no linked recipient")
    subject = "Warehouse dispatch " + note.name
    for user in sorted(users):
        filters = {"subject": subject, "for_user": user, "document_type": "Sales Order", "document_name": order.name}
        if not frappe.db.exists("Notification Log", filters):
            make_notification_logs(frappe._dict(type="Alert", subject=subject, document_type="Sales Order",
                                   document_name=order.name, link="/orders/" + quote(order.name, safe=""),
                                   from_user=frappe.session.user), [user])
    return {"delivery": note.name, "order": order.name}
