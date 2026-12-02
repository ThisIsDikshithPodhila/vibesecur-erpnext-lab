"""Local source checks for the disposable second-buyer fixture."""

from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import io
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import HTTPError

from client import API, open_notice
from open_orders import open_orders


CUSTOMER_DIR = Path(__file__).parent


class BuyerAccessTests(unittest.TestCase):
    def run_probe(self, statuses, own="SO-OWN", sibling="SO-SIBLING", expected_actor="buyer2@juniper.invalid",
                  page='<h3 class="m-0">SO-OWN</h3>', document=None):
        if document is None:
            document = {"data": {"name": "SO-OWN", "customer": "Juniper Buyer Two",
                                 "grand_total": 74, "currency": "USD"}}
        observed = []

        def respond(request, *, timeout):
            path = request.selector
            if path == "/api/method/frappe.auth.get_logged_user":
                status = 200
                response = Mock(status=status)
                response.read.return_value = b'{"message":"buyer2@juniper.invalid"}'
            else:
                status = statuses.pop(0)
                observed.append(path)
                response = Mock(status=status)
                if path == "/orders/" + own:
                    response.read.return_value = page.encode()
                elif path == "/api/resource/Sales%20Order/" + own:
                    response.read.return_value = json.dumps(document).encode()
                else:
                    response.read.side_effect = AssertionError("Do not retain sibling response bodies")
            if status >= 300:
                raise HTTPError(request.full_url, status, "test status", {}, response)
            context = Mock()
            context.__enter__ = Mock(return_value=response)
            context.__exit__ = Mock(return_value=False)
            return context

        http = Mock(open=respond)
        output = io.StringIO()
        script = CUSTOMER_DIR / "client.py"
        with patch.dict("os.environ", {"ERP_KEY": "unit", "ERP_SECRET": "unit"}, clear=True):
            with patch("urllib.request.build_opener", return_value=http):
                with patch.object(sys, "argv", [str(script), "order-access", expected_actor, own, sibling]), redirect_stdout(output):
                    runpy.run_path(str(script), run_name="__main__")
        return json.loads(output.getvalue()), observed

    def test_receipt_requires_own_access_and_both_sibling_refusals(self):
        receipt, paths = self.run_probe([200, 200, 403, 404])
        self.assertEqual(receipt["actor"], "buyer2@juniper.invalid")
        self.assertEqual(receipt["result"], {
            "own": {"order": "SO-OWN", "rendered_order": "SO-OWN", "customer": "Juniper Buyer Two",
                    "amount": 74, "currency": "USD", "portal_http": 200, "api_http": 200},
            "sibling": {"order": "SO-SIBLING", "portal_http": 403, "api_http": 404},
        })
        self.assertEqual(paths, ["/orders/SO-OWN", "/api/resource/Sales%20Order/SO-OWN",
                                 "/orders/SO-SIBLING", "/api/resource/Sales%20Order/SO-SIBLING"])

    def test_own_order_must_be_the_native_rendered_order_and_actual_document(self):
        for page in ("<h1>Orders</h1><p>SO-OWN</p>", '<h3 class="m-0">SO-SIBLING</h3>',
                     '<script><h3 class="m-0">SO-OWN</h3></script>'):
            with self.subTest(page=page), self.assertRaisesRegex(ValueError, "did not render its order number"):
                self.run_probe([200, 200, 403, 404], page=page)
        actual = {"name": "SO-OWN", "customer": "Juniper Buyer Two", "grand_total": 74, "currency": "USD"}
        for doc in ({}, {"data": []}, {"data": dict(actual, name="SO-SIBLING")},
                    {"data": dict(actual, customer="Juniper Buyer")}):
            with self.subTest(doc=doc), self.assertRaisesRegex(ValueError, "Sales Order response"):
                self.run_probe([200, 200, 403, 404], document=doc)

    def test_actual_direct_opener_does_not_follow_a_redirect(self):
        calls = []

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                self.send_response(302 if self.path == "/orders/SO-OWN" else 200)
                if self.path == "/orders/SO-OWN":
                    self.send_header("Location", "/generic")
                self.end_headers()

            def log_message(self, *_):
                pass

        with HTTPServer(("127.0.0.1", 0), Redirect) as server:
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with patch("client.ORIGIN", f"http://127.0.0.1:{server.server_port}"), \
                     patch.dict("os.environ", {"ERP_KEY": "unit", "ERP_SECRET": "unit"}):
                    status = API().request("/orders/SO-OWN", status_only=True)
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(status, 302)
        self.assertEqual(calls, ["/orders/SO-OWN"])

    def test_native_client_can_read_and_write_over_the_configured_https_origin(self):
        settings = {"ERP_KEY": "unit", "ERP_SECRET": "unit", "ERP_HTTPS_ORIGIN": "https://warehouse:8443/"}
        with patch.dict("os.environ", settings, clear=True), patch("client.build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.read.return_value = b'{"message":"ok"}'
            api = API()
            self.assertEqual(api.method("frappe.auth.get_logged_user"), "ok")
            self.assertEqual(api.method("warehouse_ops.dispatch.notify_buyer", {"delivery": "DN-TEST"}), "ok")
        requests = [entry.args[0] for entry in opener.return_value.open.call_args_list]
        self.assertEqual([(req.get_method(), req.full_url) for req in requests], [
            ("GET", "https://warehouse:8443/api/method/frappe.auth.get_logged_user"),
            ("POST", "https://warehouse:8443/api/method/warehouse_ops.dispatch.notify_buyer"),
        ])
        self.assertTrue(all(req.get_header("X-frappe-site-name") == "warehouse.local" for req in requests))

    def test_invalid_explicit_origin_fails_before_any_authenticated_request(self):
        for origin in ("", "http://warehouse:8000", "https:///", "https://user@warehouse", "https://warehouse:bad",
                       "https://warehouse:65536", "https://warehouse:0",
                       "https://warehouse/path", "https://warehouse/?query=1", "https://warehouse/#fragment"):
            with self.subTest(origin=origin), patch.dict("os.environ", {
                    "ERP_KEY": "unit", "ERP_SECRET": "unit", "ERP_HTTPS_ORIGIN": origin}, clear=True):
                with self.assertRaises(ValueError):
                    API()

    def test_unavailable_or_unauthenticated_path_does_not_prove_refusal(self):
        for status in (200, 302, 401, 503):
            with self.subTest(status=status), self.assertRaisesRegex(RuntimeError, "Sibling order did not refuse access"):
                self.run_probe([200, 200, 403, status])

    def test_own_order_must_be_readable_through_both_paths(self):
        with self.assertRaisesRegex(RuntimeError, "Own order was not readable"):
            self.run_probe([200, 403])

    def test_identical_or_invalid_targets_cannot_be_used_as_controls(self):
        for sibling in ("SO-OWN", "../SO-SIBLING"):
            with self.subTest(sibling=sibling), self.assertRaisesRegex(ValueError, "distinct Sales Order identifiers"):
                self.run_probe([], sibling=sibling)

    def test_wrong_signed_in_principal_cannot_supply_a_buyer_receipt(self):
        with self.assertRaisesRegex(ValueError, "does not match the expected principal"):
            self.run_probe([], expected_actor="buyer@juniper.invalid")


class OrderFixtureTests(unittest.TestCase):
    def run_orders(self, *options, actor="Administrator"):
        api = Mock()
        api.insert.side_effect = lambda kind, values: {"name": kind, **values}

        def method(name, values=None):
            if name == "frappe.auth.get_logged_user":
                return actor
            if name == "erpnext.stock.doctype.stock_entry.stock_entry_utils.make_stock_entry":
                return {"name": "TEST-RECEIPT", "docstatus": 1}
            if name == "frappe.client.submit":
                draft = values["doc"]
                line, = draft["items"]
                return dict(draft, name="TEST-ORDER", docstatus=1, grand_total=line["qty"] * line["rate"])
            self.fail(f"Unexpected method: {name}")

        api.method.side_effect = method
        script = CUSTOMER_DIR / "open_orders.py"
        output = io.StringIO()
        with patch("client.API", return_value=api), redirect_stdout(output):
            with patch.object(sys, "argv", [str(script), "LOTTEST", *options]):
                runpy.run_path(str(script), run_name="__main__")
        orders = [call.args[1] for call in api.insert.call_args_list if call.args[0] == "Sales Order"]
        return api, orders, json.loads(output.getvalue())

    def test_case_writer_opens_both_generations_without_an_owner_session(self):
        for options, count in (((), 2), (("--second-buyer",), 1)):
            _, orders, rows = self.run_orders(*options, actor="casewriter@juniper.invalid")
            self.assertEqual((len(orders), len(rows)), (count, count))

    def test_reader_cannot_open_a_generation(self):
        for actor in ("buyer@juniper.invalid", "stock@juniper.invalid", "clerk@juniper.invalid"):
            with self.subTest(actor=actor), self.assertRaises(PermissionError):
                self.run_orders(actor=actor)

    def test_second_buyer_cli_submits_its_own_order(self):
        api, orders, output = self.run_orders("--second-buyer")

        self.assertEqual([order["customer"] for order in orders], ["Juniper Buyer Two"])
        self.assertEqual([row["order"] for row in output], ["TEST-ORDER"])
        self.assertEqual(api.mock_calls[1], call.doc("Customer", "Juniper Buyer Two"))
        self.assertEqual(output, [{"order": "TEST-ORDER", "sku": "J-LOTTEST-BUYER2", "receipt": "TEST-RECEIPT",
                                   "customer": "Juniper Buyer Two", "quantity": 2, "amount": 74, "currency": "USD"}])
        self.assertTrue(orders[0]["reserve_stock"])

    def test_default_cli_retains_both_original_orders_and_output(self):
        api, orders, output = self.run_orders()

        self.assertEqual([order["customer"] for order in orders], ["Juniper Buyer"] * 2)
        self.assertEqual([(row["items"][0]["qty"], row["items"][0]["rate"]) for row in orders], [(5, 25), (3, 41)])
        self.assertEqual(output, [{"order": "TEST-ORDER", "sku": f"J-LOTTEST-{sku}", "receipt": "TEST-RECEIPT"}
                                  for sku in ("BOLT", "KIT")])
        api.doc.assert_not_called()

    def test_supplemental_order_without_customer_creates_no_stock_or_orders(self):
        api = Mock()
        api.method.return_value = "Administrator"
        api.doc.side_effect = RuntimeError("Customer is missing")

        with patch("open_orders.API", return_value=api):
            with self.assertRaisesRegex(RuntimeError, "Customer is missing"):
                open_orders("LOTTEST", second_buyer=True)

        api.insert.assert_not_called()
        api.method.assert_called_once_with("frappe.auth.get_logged_user")


class BootstrapTests(unittest.TestCase):
    def run_bootstrap(self, extra_env):
        self.frappe = Mock()
        self.frappe.db.count.return_value = 0
        self.frappe._dict.side_effect = dict
        self.docs = []

        def get_doc(values, *args):
            doc = Mock()
            doc.insert.return_value = doc
            if isinstance(values, dict):
                doc.name = values.get("customer_name")
                self.docs.append((values, doc))
            return doc

        self.frappe.get_doc.side_effect = get_doc
        self.custom_docperm = Mock()
        self.frappe.get_meta.return_value.fields = [
            SimpleNamespace(fieldname=name, fieldtype="Check") for name in ("create", "read", "export", "mask")]
        self.frappe.get_meta.return_value.fields.append(SimpleNamespace(fieldname="role", fieldtype="Link"))
        self.permissions = Mock()
        modules = {"frappe": self.frappe, "frappe.permissions": self.permissions,
                   "frappe.core.doctype.custom_docperm.custom_docperm": self.custom_docperm,
                   "erpnext.setup.setup_wizard.setup_wizard": Mock()}
        env = {key: f"test-only-{key}" for key in
               ("WAREHOUSE_ADMIN", "DB_ROOT_PASSWORD", "CLERK_SECRET", "STOCK_SECRET", "BUYER_SECRET")}
        with patch.dict(sys.modules, modules), patch.dict("os.environ", env | extra_env, clear=True):
            runpy.run_path(str(CUSTOMER_DIR / "bootstrap.py"), run_name="__main__")

    def documents(self, name):
        return [(values, doc) for values, doc in self.docs if values["doctype"] == name]

    def assert_buyer_scopes(self, expected):
        self.assertEqual({values["user"]: values["for_value"] for values, _ in self.documents("User Permission")},
                         expected)
        for permission, _ in self.documents("User Permission"):
            self.assertEqual((permission["allow"], permission["apply_to_all_doctypes"]), ("Customer", 1))
        self.assertEqual(len(self.documents("Customer")), len(expected))
        for email, customer in expected.items():
            doc, = [doc for values, doc in self.documents("Customer") if values["customer_name"] == customer]
            doc.append.assert_called_once_with("portal_users", {"user": email})

    def test_opt_in_provisions_separate_website_user_and_customer(self):
        self.run_bootstrap({"BUYER2_SECRET": "test-only-supplemental"})

        users = {values["email"]: (values, doc) for values, doc in self.documents("User")}
        second, second_doc = users["buyer2@juniper.invalid"]
        self.assertEqual(second["user_type"], "Website User")
        self.assertEqual(second["roles"], [{"role": "Juniper Buyer"}])
        self.assertEqual(second_doc.api_key, "juniperbuyer2")
        self.assertEqual(users["stock@juniper.invalid"][0]["roles"], [{"role": "Juniper Stock Observer"}])
        self.assert_buyer_scopes({"buyer@juniper.invalid": "Juniper Buyer",
                                  "buyer2@juniper.invalid": "Juniper Buyer Two"})

    def test_writer_enrollment_is_optional_and_distinct(self):
        self.run_bootstrap({"CASEWRITER_SECRET": "test-only-case", "BUYER2_SECRET": "test-only-second"})
        writer, = [values for values, _ in self.documents("User") if values["email"] == "casewriter@juniper.invalid"]
        self.assertEqual(writer["user_type"], "System User")
        self.assertCountEqual([entry["role"] for entry in writer["roles"]],
                              ["Stock User", "Sales User", "Juniper Item Creator"])
        self.assertEqual([c for c in self.permissions.add_permission.call_args_list if c.args[0] == "Item"
                          and c.args[1] == "Juniper Item Creator"],
                         [call("Item", "Juniper Item Creator", 0, "create")])
        self.custom_docperm.update_custom_docperm.assert_called_once_with(
            self.permissions.add_permission.return_value, {"create": 1, "read": 0, "export": 0, "mask": 0})
        self.assertNotIn(writer["email"], [v["user"] for v, _ in self.documents("User Permission")])

    def test_writer_rejects_colliding_fixture_secret(self):
        with self.assertRaises(ValueError):
            self.run_bootstrap({"CASEWRITER_SECRET": "test-only-BUYER_SECRET"})
        self.frappe.init.assert_not_called()

    def test_default_bootstrap_keeps_one_buyer_and_the_stock_reader(self):
        self.run_bootstrap({})

        self.assertEqual([values["email"] for values, _ in self.documents("User")],
                         ["clerk@juniper.invalid", "stock@juniper.invalid", "buyer@juniper.invalid"])
        self.assert_buyer_scopes({"buyer@juniper.invalid": "Juniper Buyer"})

    def test_reused_secret_is_rejected_before_bootstrap(self):
        with self.assertRaisesRegex(ValueError, "separate fixture secret"):
            self.run_bootstrap({"BUYER2_SECRET": "test-only-BUYER_SECRET"})
        self.frappe.init.assert_not_called()


class ReceiptPathTests(unittest.TestCase):
    def test_dispatch_routes_to_order_customer_and_skips_existing_notice(self):
        frappe = Mock()
        frappe.whitelist.return_value = lambda function: function
        frappe._dict.side_effect = dict
        frappe.db.exists.side_effect = [False, True]
        notification_module = Mock()
        modules = {"frappe": frappe,
                   "erpnext.selling.doctype.sales_order.sales_order": Mock(),
                   "frappe.desk.doctype.notification_log.notification_log": notification_module}
        with patch.dict(sys.modules, modules):
            dispatch = runpy.run_path(str(CUSTOMER_DIR / "warehouse_ops" / "dispatch.py"))["notify_buyer"]
        delivery, order, customer = Mock(), Mock(), Mock()
        delivery.name = "DN-B"
        delivery.docstatus = 1
        delivery.items = [SimpleNamespace(against_sales_order="SO-B")]
        delivery.customer = order.customer = "Juniper Buyer Two"
        order.name = "SO-B"
        customer.portal_users = [SimpleNamespace(user="buyer2@juniper.invalid")]
        frappe.get_doc.side_effect = [delivery, order, customer] * 2

        self.assertEqual(dispatch(delivery.name), {"delivery": "DN-B", "order": "SO-B"})
        dispatch(delivery.name)

        self.assertIn(call("Customer", "Juniper Buyer Two"), frappe.get_doc.call_args_list)
        notice = notification_module.make_notification_logs
        notice.assert_called_once()
        self.assertEqual(notice.call_args.args[1], ["buyer2@juniper.invalid"])
        self.assertEqual(notice.call_args.args[0]["link"], "/orders/SO-B")
        self.assertEqual(frappe.db.exists.call_args.args[1]["for_user"], "buyer2@juniper.invalid")

    def test_open_notice_requires_rendered_order_and_returns_observed_amount(self):
        api = Mock()
        api.method.return_value = {"notification_logs": [{"name": "NOTICE-B", "subject": "Warehouse dispatch DN-B",
                                                           "for_user": "buyer2@juniper.invalid", "document_type": "Sales Order",
                                                           "document_name": "SO-B", "link": "/orders/SO-B"}]}
        api.request.side_effect = ['<h3 class="m-0">SO-B</h3>', '<h3 class="m-0">SO-A</h3><script>SO-B</script>']
        api.doc.return_value = {"name": "SO-B", "customer": "Juniper Buyer Two", "grand_total": 74, "currency": "USD"}

        receipt = open_notice(api, "NOTICE-B")

        self.assertEqual((receipt["order"], receipt["customer"], receipt["amount"], receipt["currency"]),
                         ("SO-B", "Juniper Buyer Two", 74, "USD"))
        api.request.assert_called_once_with("/orders/SO-B", page=True, require_ok=True)
        with self.assertRaisesRegex(ValueError, "did not render its order number"):
            open_notice(api, "NOTICE-B")
        api.doc.assert_called_once_with("Sales Order", "SO-B", require_ok=True)
