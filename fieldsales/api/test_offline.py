"""Offline protocol invariants. No database writes or live credentials required."""
import json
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


class TestDemoPlotStages(TestCase):
	def test_history_priority_and_plot_visibility(self):
		from fieldsales.field_sales import demo_surveys

		plots = [SimpleNamespace(name=str(n), area_m2=n) for n in range(6)]
		cycles = [SimpleNamespace(plot=str(key), status=status) for key, status in (
			(2, "Closed"), (3, "Draft"), (3, "Closed"), (4, "Approved"),
			(4, "Closed"), (4, "Draft"), (5, "In Progress"),
		)]
		with patch.object(demo_surveys, "frappe") as server:
			server.get_all.return_value = cycles
			stages = demo_surveys.plot_stages(plots, {"company": "Company", "territory": "West"})
			self.assertEqual(list(stages.values()), ["unmapped", "ready", "completed", "draft", "active", "active"])
			server.get_all.assert_called_once()
			filters = server.get_all.call_args.kwargs["filters"]
			self.assertNotIn("Cancelled", filters["status"][1])
			self.assertEqual(filters["territory"], "West")
			self.assertEqual(filters["plot"][1], ["1", "2", "3", "4", "5"])


@skipUnless(os.getenv("FIELDSALES_TEST_JOURNEY") == "1", "Opt-in local development transaction")
class TestOfflineJourney(TestCase):
	"""Run from the bench sites directory in a standalone unittest process."""

	def test_officer_order_and_receipt_replay(self):
		self._check_order(self._officer())

	def _officer(self):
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
		return args

	def test_native_issue_capture(self):
		from fieldsales.api import v1

		args = self._officer()
		user = frappe.session.user
		external_id, mutation_id = str(uuid4()), str(uuid4())
		payload = {"captured_at_utc": "2026-12-01T12:30:00+03:00", "category": "Poor Germination",
			"reporter_name": "QA farmer", "description": "Poor <em>emergence</em>", "reporter_phone": "0123",
			"location_status": "GPS", "latitude": 1.2, "longitude": 31.3, "accuracy_m": 6,
			"products": [{"product_name": "Maize", "batch_reference": "QA-5", "quantity": "2", "uom": "kg"},
				{"product_name": "Beans"}],
			"photo": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="}

		def send():
			return v1.submit_capture(**args, kind="complaint", external_id=external_id,
				mutation_id=mutation_id, payload=deepcopy(payload))

		result = send()
		self.assertEqual(send(), result)
		self.assertEqual(result["name"], external_id)
		key = result["issue"]
		self.assertEqual(result["review_status"], "Open")
		doc = frappe.get_doc("Issue", key)
		self.assertFalse(doc.customer)
		self.assertEqual(doc.custom_fs_officer, user)
		self.assertEqual(str(doc.custom_fs_reported_at), "2026-12-01 09:30:00")
		self.assertEqual(len(doc.custom_fs_products), 2)
		self.assertTrue(doc.attachment.startswith("/private/"))
		self.assertEqual(frappe.db.count("Issue", {"custom_fs_external_id": external_id}), 1)
		self.assertEqual(frappe.db.count("File", {"attached_to_name": key}), 1)
		self.assertFalse(doc.has_permission("write"))
		api = offline.mobile
		for ref in (key, external_id):
			detail = api.record_detail("complaints", ref)
			self.assertEqual(detail["name"], key)
			self.assertEqual(detail["external_id"], external_id)
			self.assertEqual(len(detail["lines"]), 2)
		self.assertEqual(api.list_records("complaints", status="Open", category="Poor Germination")["rows"][0]["name"], key)
		self.assertEqual(offline.page(**args, kind="complaints")["rows"][0]["detail"]["name"], key)
		payload["reporter_name"] = "Changed"
		with self.assertRaises(frappe.ValidationError):
			send()
		payload["reporter_name"] = "QA farmer"
		frappe.set_user("Administrator")
		other = frappe.get_doc({"doctype": "Issue", "subject": "Ordinary support", "company": args["company"]}).insert()
		reviewer = frappe.get_doc({
			"doctype": "User", "email": f"qa-{uuid4().hex[:12]}@example.invalid", "first_name": "QA",
			"enabled": 1, "send_welcome_email": 0, "user_type": "System User",
			"roles": [{"role": "Field Sales Quality Reviewer"}],
		}).insert()
		frappe.set_user(reviewer.name)
		scope = frappe._dict(company=args["company"], territory=args["territory"])
		with patch("fieldsales.field_sales.customer_issues.get_assignment", return_value=scope):
			self.assertTrue(frappe.get_doc("Issue", key).has_permission("write"))
			self.assertFalse(frappe.get_doc("Issue", other.name).has_permission("write"))
			self.assertEqual(frappe.get_list("Issue", filters={"name": key}, pluck="name"), [key])
			doc = frappe.get_doc(frappe.parse_json(frappe.get_doc("Issue", key).as_json()))
			doc.status = "Resolved"
			doc.save()
			scope.territory = "Out of scope"
			self.assertFalse(doc.has_permission("read"))
			self.assertFalse(frappe.get_list("Issue", filters={"name": key}, pluck="name"))
		frappe.set_user(user)
		self.assertFalse(other.has_permission("read"))
		self.assertEqual(send()["review_status"], "Resolved")
		self.assertEqual(v1.capture_statuses([{"name": external_id, "kind": "complaint"}])[0]["review_status"], "Resolved")
		self.assertNotIn(other.name, frappe.get_list("Issue", pluck="name"))
		with self.assertRaises(frappe.PermissionError):
			api.record_detail("complaints", other.name)
		frappe.set_user("Administrator")
		frappe.db.set_value("Issue", key, "custom_fs_officer", "Administrator")
		frappe.set_user(user)
		self.assertFalse(frappe.get_list("Issue", filters={"name": key}, pluck="name"))
		with self.assertRaises(frappe.PermissionError):
			api.record_detail("complaints", external_id)
		self.assertEqual(send()["review_status"], "Unavailable")
		frappe.db.rollback()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Issue", key))

	def test_issue_sla_and_assignment(self):
		from fieldsales.api import v1
		from frappe.automation.doctype.assignment_rule.assignment_rule import clear_doctype_map

		args = self._officer()
		user = frappe.session.user
		frappe.set_user("Administrator")
		token = uuid4().hex[:10]
		frappe.db.set_single_value("Support Settings", "track_service_level_agreement", 1)
		self.addCleanup(frappe.cache.delete_value, "doctypes_with_active_sla")
		self.addCleanup(clear_doctype_map, "Assignment Rule", "Issue")
		priority = frappe.db.get_value("Issue Priority", {}, "name")
		sla = frappe.get_doc({
			"doctype": "Service Level Agreement", "document_type": "Issue", "enabled": 1,
			"service_level": token, "condition": "doc.custom_fs_complaint == 1",
			"default_priority": priority, "holiday_list": frappe.db.get_value("Holiday List", {}, "name"),
			"apply_sla_for_resolution": 1, "sla_fulfilled_on": [{"status": "Resolved"}, {"status": "Closed"}],
			"priorities": [{"priority": priority, "default_priority": 1, "response_time": 3600, "resolution_time": 7200}],
			"support_and_resolution": [{"workday": day, "start_time": "00:00:00", "end_time": "23:59:59"}
				for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")],
		}).insert()
		frappe.cache.delete_value("doctypes_with_active_sla")
		rule = frappe.get_doc({
			"doctype": "Assignment Rule", "document_type": "Issue", "description": "QA test",
			"assign_condition": "custom_fs_complaint == 1", "rule": "Round Robin",
			"assignment_days": [{"day": frappe.utils.get_weekday()}],
			"users": [{"user": user}],
		}).insert(set_name="QA-" + token)
		frappe.set_user(user)
		result = v1.submit_capture(**args, kind="complaint", external_id=str(uuid4()), mutation_id=str(uuid4()),
			payload={"captured_at_utc": "2026-12-01T10:00:00Z", "category": "Weevil Infestation",
				"reporter_name": "QA reporter", "batch_reference": "BATCH-0001", "description": "Damaged seed"})
		doc = frappe.get_doc("Issue", result["issue"])
		self.assertEqual(doc.service_level_agreement, sla.name)
		self.assertTrue(doc.response_by)
		self.assertTrue(doc.sla_resolution_by)
		self.assertTrue(frappe.db.exists("ToDo", {"reference_type": "Issue", "reference_name": doc.name,
			"assignment_rule": rule.name, "allocated_to": user}))
		frappe.db.rollback()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Service Level Agreement", sla.name))

	def test_migrate_complaints_once(self):
		from fieldsales.patches.native_customer_issues import migrate_rows

		args = self._officer()
		user = frappe.session.user
		frappe.set_user("Administrator")
		ticket = frappe.get_doc({"doctype": "Issue", "subject": "Existing support ticket",
			"company": args["company"], "status": "On Hold"}).insert()
		rows = []
		for status, linked in (("Rejected", None), ("In Review", ticket.name)):
			key = str(uuid4())
			rows.append(frappe._dict(name=key, external_id=key, owner=user, company=args["company"],
				territory=args["territory"], customer=None, captured_at_utc=frappe.utils.now_datetime(),
				reporter_name="QA", description="Original description", review_notes="Retain this",
				review_status=status, category="Poor Germination", support_issue=linked))
		with self.assertRaises(frappe.ValidationError):
			migrate_rows([rows[1], rows[1]])
		from fieldsales.field_sales.capture import RECEIPT

		mutation = str(uuid4())
		frappe.get_doc({"doctype": RECEIPT, "mutation_id": mutation, "actor": user, "fingerprint": "a" * 64,
			"company": args["company"], "territory": args["territory"], "target_type": "Issue",
			"target_name": ticket.name}).insert()
		# Emulate a pre-upgrade sync receipt even after the original DocType has retired.
		frappe.db.set_value(RECEIPT, mutation, {"target_type": "Field Sales Complaint", "target_name": rows[1].name})
		migrate_rows(rows)
		migrate_rows(rows)
		self.assertEqual(frappe.db.get_value(RECEIPT, mutation, ["target_type", "target_name"]), ("Issue", ticket.name))
		ticket.reload()
		self.assertEqual(ticket.status, "On Hold")
		self.assertEqual(ticket.custom_fs_external_id, rows[1].name)
		self.assertIn("Retain this", ticket.custom_fs_legacy_review)
		self.assertEqual(frappe.db.count("Issue", {"custom_fs_external_id": ["in", [r.name for r in rows]]}), 2)
		self.assertEqual(frappe.db.get_value("Issue", {"custom_fs_external_id": rows[0].name}, "status"), "Closed")

	def test_demo_farms_without_cycles(self):
		args = self._officer()
		api = offline.mobile
		kind = "demo_plots"
		token = uuid4().hex[:10]
		farm = {"plot_name": "Trial " + token, "contact_name": "Host " + token, "location": "West " + token}
		mutation = str(uuid4())

		def register():
			return api.create_record(**args, kind=kind, mutation_id=mutation, payload=farm)

		fields = {field["key"]: field for field in api.form(kind)["fields"]}
		self.assertTrue(all(fields[key]["required"] for key in farm))
		self.assertFalse(fields["farm"]["required"])
		self.assertFalse(fields["boundary"]["required"])
		saved = register()
		self.assertEqual(register()["name"], saved["name"])
		self.assertEqual(saved["status"], "Unmapped")
		plots = api.list_records(kind, q=token, status="Unmapped")["rows"]
		self.assertEqual([row["name"] for row in plots], [saved["name"]])
		detail = api.record_detail(kind, saved["name"])
		self.assertEqual(detail["related"], [])
		self.assertTrue(detail["demo_plot"]["can_map"])
		self.assertFalse(detail["demo_plot"]["farm"])
		self.assertEqual(detail["demo_plot"]["host"], farm["contact_name"])
		self.assertFalse(api.list_records("demo_cycles", parent=saved["name"])["can_create"])
		boundary = json.dumps({"type": "FeatureCollection", "features": [{
			"type": "Feature", "properties": {"capture_method": "drawn"},
			"geometry": {"type": "Polygon", "coordinates": [[
				[32, 1], [32.001, 1], [32.001, 1.001], [32, 1],
			]]},
		}]})
		result = api.save_demo_plot_survey(**args, plot=saved["name"], expected_modified=detail["modified"],
			boundary=boundary)
		self.assertGreater(result["area_acres"], 0)
		self.assertEqual(api.list_records(kind, q=token, status="Unmapped")["rows"], [])
		self.assertEqual(api.list_records(kind, q=farm["contact_name"], status="Ready for planting")["rows"][0]["name"],
			saved["name"])
		page = offline.page(**args, kind=kind)
		row = next(row for row in page["rows"] if row["summary"]["name"] == saved["name"])
		self.assertEqual(row["summary"]["status"], "Ready for planting")
		self.assertEqual(row["detail"]["demo_plot_stage"], "ready")
		self.assertFalse(row["detail"]["related"])
		self.assertEqual(frappe.db.count("Field Sales Report", {"subject": farm["plot_name"]}), 0)
		legacy = api.create_record(**args, kind="demo_farms", mutation_id=str(uuid4()), payload={
			"subject": farm["plot_name"], "contact_name": farm["contact_name"], "location": farm["location"],
			"activity_date": frappe.utils.nowdate(), "notes": "Trial",
		})
		linked = api.create_record(**args, kind=kind, mutation_id=str(uuid4()), payload={
			"plot_name": "Old plot " + token, "farm": legacy["name"], "boundary": boundary,
		})
		self.assertEqual(api.record_detail(kind, linked["name"])["demo_plot"]["host"], farm["contact_name"])
		self.assertEqual(len(api.list_records(kind, q=token)["rows"]), 2)
		self.assertEqual(len(api.list_records(kind, parent=legacy["name"])["rows"]), 1)
		desk = frappe.get_doc({"doctype": "Field Sales Demo Plot", **farm,
			"company": args["company"], "territory": args["territory"]}).insert()
		self.assertEqual(api.record_detail(kind, desk.name)["status"], "Unmapped")
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc({"doctype": "Field Sales Demo Plot", **farm,
				"company": args["company"], "territory": "Out of scope"}).insert()
		frappe.db.rollback()
		frappe.set_user("Administrator")
		self.assertFalse(frappe.db.exists("Field Sales Demo Plot", saved["name"]))

	def _check_order(self, args):
		from frappe.utils import add_days, nowdate

		from fieldsales.field_sales import capture

		user = frappe.session.user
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
