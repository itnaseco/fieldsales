"""Offline protocol invariants. No database writes or live credentials required."""
import os
from copy import deepcopy
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

import frappe

from fieldsales.api import offline


class TestOfflineProtocol(TestCase):
	def setUp(self):
		self.mobile = self.enterContext(patch.object(offline, "mobile"))
		self.details = self.enterContext(patch.object(offline, "RecordDetails")).return_value
		self.scope = {"company": "Company", "territory": "West"}
		self.mobile._current_scope.return_value = (self.scope, "assigned")
		self.args = {**self.scope, "access_policy": "assigned"}

	def test_recheck_visibility_and_child_content_before_unchanged(self):
		self.mobile.list_records.return_value = {"rows": [{"name": "SO"}]}
		self.details.open.return_value = {"lines": [{"qty": 1}]}
		first = offline.page(**self.args, kind="orders")
		self.assertTrue(offline.page(**self.args, kind="orders", known=first["token"])["unchanged"])
		self.details.open.return_value = {"lines": [{"qty": 2}]}
		second = offline.page(**self.args, kind="orders", known=first["token"])
		self.assertFalse(second["unchanged"])
		self.details.open.side_effect = frappe.PermissionError
		removed = offline.page(**self.args, kind="orders", known=second["token"])
		self.assertFalse(removed["unchanged"])
		self.assertEqual(removed["rows"], [])
		self.assertEqual(self.mobile._current_scope.call_count, 4)

	def test_scope_change_stops_download_and_action(self):
		self.mobile._current_scope.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			offline.page(**self.args, kind="customers", known="old")
		with self.assertRaises(frappe.PermissionError):
			offline.apply_action(**self.args, action="set_default_outlet", mutation_id=str(uuid4()), payload={})
		self.mobile.list_records.assert_not_called()
		self.mobile.set_default_outlet.assert_not_called()

	def test_action_replay_requires_identical_actor_and_payload(self):
		self.details.document.return_value = SimpleNamespace(doctype="Address")
		key = str(uuid4())
		payload = {"outlet": "A", "customer": "C", "expected_modified": "version"}
		def send():
			return offline.apply_action(**self.args, action="set_default_outlet", mutation_id=key, payload=payload)

		def reject(message, error=ValueError):
			raise error(message)

		with patch.object(offline, "frappe") as server, patch.object(offline, "_", lambda s: s):
			server.DuplicateEntryError = frappe.DuplicateEntryError
			server.PermissionError = frappe.PermissionError
			server.throw.side_effect = reject
			server.session.user = "ppo"
			self.assertEqual(send(), {"name": "A"})
			server.db.get_value.return_value = server.get_doc.call_args.args[0]
			server.get_doc.return_value.insert.side_effect = frappe.DuplicateEntryError
			self.assertEqual(send(), {"name": "A"})
			payload["expected_modified"] = "other"
			with self.assertRaises(frappe.PermissionError):
				send()
			payload["expected_modified"] = "version"
			server.session.user = "other"
			with self.assertRaises(frappe.PermissionError):
				send()
			payload["unauthorized"] = "x"
			with self.assertRaises(ValueError):
				send()
			self.mobile.set_default_outlet.assert_called_once()


@skipUnless(os.getenv("FIELDSALES_TEST_JOURNEY") == "1", "Opt-in local development transaction")
class TestOfflineJourney(TestCase):
	"""Run from the bench sites directory in a standalone unittest process."""

	def test_officer_order_and_receipt_replay(self):
		from frappe.utils import add_days, nowdate

		from fieldsales.field_sales import capture

		frappe.init(site="naseco.local")
		self.addCleanup(frappe.destroy)
		frappe.connect()
		self.addCleanup(frappe.db.rollback)
		self.assertEqual(frappe.local.site, "naseco.local")
		frappe.flags.mute_emails = True
		frappe.db.before_commit.add(lambda: self.fail("Simulation must never commit"))
		user = f"fieldsales-qa-{uuid4().hex[:10]}@example.invalid"
		officer = frappe.get_doc({
			"doctype": "User", "email": user, "first_name": "QA", "last_name": "Officer",
			"enabled": 1, "send_welcome_email": 0, "user_type": "System User",
			"roles": [{"role": role} for role in ("Field Sales Officer", "Sales User")],
		})
		officer.flags.no_welcome_mail = True
		officer.insert()
		frappe.set_user(user)
		self.assertNotIn("System Manager", frappe.get_roles())
		scope, policy = offline.mobile.require_officer()
		args = {**scope, "access_policy": policy}
		forms = offline.forms(**args)["forms"]
		self.assertTrue({"customers", "outlets", "orders"} <= forms.keys())
		self.assertNotIn("demo_cycles", forms)
		tracked = [("User", user)]

		def choose(kind, field, line=False):
			return offline.choices(**args, kind=kind, field=field, line=line)["rows"][0]["value"]

		def create(kind, **payload):
			key = str(uuid4())

			def send():
				return offline.mobile.create_record(**args, kind=kind, mutation_id=key, payload=deepcopy(payload))["name"]

			name = send()
			tracked.extend([(offline.RECORDS[kind].doctype, name), (capture.RECEIPT, key)])
			for _ in range(2):
				self.assertEqual(send(), name)
			return name

		tag = f"Offline QA {uuid4().hex[:9]}"
		customer = create(
			"customers", customer_name=tag, customer_type="Company",
			customer_group=choose("customers", "customer_group"), territory=choose("customers", "territory"),
		)
		address = create(
			"outlets", customer=customer, address_title=tag, address_type="Shipping",
			address_line1="Test lane", city="Kampala", country="Uganda",
		)
		product = choose("orders", "item_code", True)
		uom = frappe.db.get_value("Item", product, "stock_uom")
		order = create(
			"orders", customer=customer, shipping_address_name=address, delivery_date=add_days(nowdate(), 7),
			items=[{"item_code": product, "qty": 2, "uom": uom}],
		)
		self.assertEqual(frappe.db.get_value("Sales Order", order, "docstatus"), 0)
		self.assertEqual(frappe.db.count("Sales Order", {"customer": customer}), 1)
		self.assertEqual(frappe.db.count("Sales Order Item", {"parent": order}), 1)
		action = {
			"customer": customer, "outlet": address, "coordinates": {"latitude": 0.3, "longitude": 32.5},
			"expected_modified": str(frappe.db.get_value("Address", address, "modified")),
		}
		key = str(uuid4())
		for _ in range(2):
			result = offline.apply_action(**args, action="set_outlet_gps", mutation_id=key, payload=action)
			self.assertEqual(result["name"], address)
		tracked.append((capture.RECEIPT, key))
		pixel = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
		upload = offline.mobile.attach_bank_receipt
		file = upload(**args, order=order, photo=pixel)["name"]
		tracked.append(("File", file))
		self.assertTrue(frappe.get_doc("File", file).is_private)
		self.assertEqual(upload(**args, order=order, photo=pixel)["name"], file)
		self.assertEqual(frappe.db.count("File", {"attached_to_doctype": "Sales Order", "attached_to_name": order}), 1)
		detail = offline.mobile.record_detail("customers", customer, expand=True)
		groups = {group["kind"]: group["rows"] for group in detail["related_groups"]}
		self.assertTrue(any(r["offline_detail"]["name"] == address for r in groups["outlets"]))
		self.assertTrue(any(r["name"] == order for r in groups["orders"]))
		orders = offline.page(**args, kind="orders")["rows"]
		self.assertTrue(any(r["detail"]["lines"] and r["summary"]["name"] == order for r in orders))
		frappe.db.rollback()
		frappe.set_user("Administrator")
		for doctype, name in tracked:
			self.assertFalse(frappe.db.exists(doctype, name))
