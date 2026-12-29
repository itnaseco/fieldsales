import hashlib
import json

import frappe
from frappe import _
from frappe.utils import nowdate

from fieldsales.field_sales import capture
from fieldsales.field_sales.activity_access import CYCLE, EVENT, PLOT, require_cycle_officer, validate_parent
from fieldsales.field_sales.demo_surveys import STAGE_LABELS, plot_cycle_setup_stage, plot_stages
from fieldsales.field_sales.mobile_fields import prepare_values
from fieldsales.field_sales.mobile_images import decode_photo
from fieldsales.field_sales.mobile_native import build_document
from fieldsales.field_sales.mobile_outlet_distance import outlet_distance_targets
from fieldsales.field_sales.mobile_schema import ATTACHMENT, REPORT
from fieldsales.field_sales.mobile_scope import CAPTURES, can_create, read_scope


PAGE = 30


def list_records(kind, record, scope, policy, start, *, parent_filter=None, list_query=None):
	if not 0 <= start <= 10000:
		frappe.throw(_("Invalid record page."))
	doctype = record.doctype
	creatable = can_create(record, scope)
	filters, notice = read_scope(record, scope, policy)
	if notice:
		return {"rows": [], "can_create": creatable, "notice": notice}
	query = {"fields": summary_fields(kind, record), "order_by": "modified desc, name desc",
		"limit": PAGE + 1, "start": start}
	if doctype in ("Address", "Contact"):
		names = frappe.get_all(
			capture.RECEIPT, filters=dict(scope, actor=frappe.session.user, target_type=doctype),
			pluck="target_name",
		)
		filters = {"name": ["in", names]}
		if list_query:
			filters = list_query.filters(filters)
			query["or_filters"] = list_query.matches
		rows = frappe.get_list(doctype, filters=filters, **query) if names else []
		has_next = len(rows) > PAGE
	else:
		filters = {**section_filters(kind, filters), **(parent_filter or {})}
		if list_query:
			filters = list_query.filters(filters)
			query["or_filters"] = list_query.matches
		read = frappe.get_all if doctype in CAPTURES or kind == "demo_farms" else frappe.get_list
		rows = read(doctype, filters=filters, **query)
		has_next = len(rows) > PAGE
	page = rows[:PAGE]
	stages = plot_stages(page, scope) if doctype == PLOT else {}
	distance_targets = outlet_distance_targets(kind, [row.name for row in page], scope, policy)
	return {
		"rows": [{**record_summary(record, row, stage=stages.get(row.name)), **distance_targets.get(row.name, {})} for row in page],
		"can_create": creatable,
		"next_start": start + PAGE if has_next else None,
	}


def section_filters(kind, filters):
	filters = dict(filters)
	if kind == "followups":
		filters["next_action"] = ["is", "set"]
		filters["review_status"] = ["!=", "Rejected"]
	elif kind == "daily_close":
		filters["activity_date"] = nowdate()
		filters["review_status"] = ["in", ["Pending Review", "In Review"]]
		filters["report_type"] = ["in", [
			"Bank Payment Evidence", "Collection", "Delivery Proof",
			"Return or Discrepancy", "Stock Handover", "Stock Count",
		]]
	return filters


def summary_fields(kind, record):
	fields = ["name", "modified", record.title]
	if record.status:
		fields.append(record.status)
	if frappe.get_meta(record.doctype).is_submittable:
		fields.append("docstatus")
	extras = {
		"demo_plots": ["area_m2", "area_acres", "contact_name", "location", "company", "territory"],
		"stock": ["warehouse", "actual_qty", "stock_uom"],
		"commissions": ["incentive_amount", "currency", "salary_component"],
	}.get(kind, [])
	return list(dict.fromkeys(fields + extras))


def create_record(kind, record, scope, policy, mutation_id, payload):
	if not can_create(record, scope):
		frappe.throw(_("Your account does not have permission to create this record."), frappe.PermissionError)
	mutation_id = capture._uuid(mutation_id)
	try:
		encoded = json.dumps([kind, policy, payload], sort_keys=True, allow_nan=False)
	except (ValueError, TypeError):
		frappe.throw(_("This record contains invalid data."))
	if len(encoded) > 5_650_000:
		frappe.throw(_("The form is too large. Choose a smaller photo."))
	fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
	actor = frappe.session.user
	frappe.db.savepoint("field_sales_document")
	try:
		frappe.get_doc({
			"doctype": capture.RECEIPT, "mutation_id": mutation_id, "actor": actor,
			"fingerprint": fingerprint, "target_type": record.doctype,
			"target_name": mutation_id, **scope,
		}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point="field_sales_document")
		receipt = frappe.db.get_value(
			capture.RECEIPT, mutation_id,
			["actor", "company", "territory", "fingerprint", "target_type", "target_name"],
			as_dict=True, for_update=True,
		)
		return _replay(receipt, record, scope, actor, fingerprint)

	values = prepare_values(record, payload, scope, policy)
	photo = decode_photo(values.pop(ATTACHMENT)) if ATTACHMENT in values else None
	if record.doctype == REPORT:
		_validate_report(kind, values, scope)
		doc = frappe.get_doc({
			"doctype": REPORT, "external_id": mutation_id, **scope, "report_type": record.report_type, **values,
		})
		doc.flags.fieldsales_mobile_report = True
	elif record.doctype in {EVENT, PLOT, CYCLE}:
		if record.doctype == EVENT and values.get("follow_up_due"):
			values["follow_up_owner"] = actor
		doc = frappe.get_doc({"doctype": record.doctype, **scope, **values, "external_id": mutation_id})
		if record.doctype == PLOT:
			doc.flags.fieldsales_plot_survey = True
	else:
		doc = build_document(record, values, scope)
	doc.insert()
	if photo:
		content, extension = photo
		file = frappe.get_doc({
			"doctype": "File", "file_name": f"{doc.name}-evidence.{extension}",
			"content": content, "attached_to_doctype": doc.doctype,
			"attached_to_name": doc.name, "attached_to_field": ATTACHMENT, "is_private": 1,
		}).insert(ignore_permissions=True)
		doc.db_set(ATTACHMENT, file.file_url, update_modified=False)
	frappe.db.set_value(capture.RECEIPT, mutation_id, "target_name", doc.name, update_modified=False)
	return record_summary(record, doc)


def _validate_report(kind, values, scope):
	if kind == "event_participations":
		event = validate_parent(frappe._dict(scope), EVENT, values["field_event"])
		frappe.db.get_value(EVENT, event.name, "name", for_update=True)
		if frappe.db.exists(REPORT, {
			"field_event": event.name, "owner": frappe.session.user, "report_type": "Event Participation",
		}):
			frappe.throw(_("You already recorded your participation in this event."))
		values["event_type"] = event.event_type
		values["location"] = event.venue
	if kind in ("demo_observations", "cycle_observations") and values.get("demo_cycle"):
		cycle = frappe.get_doc(CYCLE, values["demo_cycle"], for_update=True)
		require_cycle_officer(cycle, scope)
		farm = frappe.db.get_value(PLOT, cycle.plot, "farm")
		if values.get("related_report", farm) != farm or cycle.status not in ("Approved", "In Progress"):
			frappe.throw(_("Choose an active demo cycle for this farm."))
		values["related_report"] = farm
		milestone = next((row.stage_name for row in cycle.stages
			if row.stage_name.casefold() == values["milestone"].casefold()), None)
		if not milestone:
			frappe.throw(_("Use the name of a stage in this demo cycle."))
		values["milestone"] = milestone
	if kind == "deliveries":
		order = values["sales_order"]
		if not frappe.db.exists("Sales Order Item", {"parent": order, "item_code": values["item"]}):
			frappe.throw(_("This item is not on the selected sales order."))
		order_outlet = frappe.db.get_value("Sales Order", order, "shipping_address_name")
		if order_outlet and order_outlet != values["outlet"]:
			frappe.throw(_("Choose the delivery outlet on the sales order."))
		if values["quantity"] == 0 and not values.get("notes"):
			frappe.throw(_("Explain what prevented the handover."))
		if values.get("delivery_note") and not frappe.db.exists("Delivery Note Item", {
			"parent": values["delivery_note"], "against_sales_order": order, "item_code": values["item"],
		}):
			frappe.throw(_("This delivery note does not contain the selected order item."))
	elif kind == "returns" and not frappe.db.exists("Delivery Note Item", {
		"parent": values["delivery_note"], "item_code": values["item"],
	}):
		frappe.throw(_("This item is not on the selected delivery note."))
	if kind in ("returns", "stock_handovers") and not values["quantity"]:
		frappe.throw(_("Enter a quantity greater than zero."))


def _replay(receipt, record, scope, actor, fingerprint):
	if (not receipt or receipt.actor != actor or receipt.target_type != record.doctype
		or any(receipt[key] != value for key, value in scope.items())):
		frappe.throw(_("This submission is unavailable to your account."), frappe.PermissionError)
	if receipt.fingerprint != fingerprint:
		frappe.throw(_("This submission already exists. Reopen the list to confirm the result."))
	doc = frappe.get_doc(record.doctype, receipt.target_name)
	doc.check_permission("read")
	return record_summary(record, doc)


def record_summary(record, doc, *, stage=None):
	title = doc.get(record.title) or doc.name
	if record.doctype == PLOT:
		stage = stage or plot_cycle_setup_stage(doc)
		return {
			"name": doc.name, "title": str(title), "modified": str(doc.modified),
			"status": STAGE_LABELS[stage], "demo_plot_stage": stage, "area_acres": doc.area_acres,
			"location": doc.location, "contact_name": doc.contact_name,
		}
	if record.doctype == "Bin":
		status = f"{doc.actual_qty:g} {doc.stock_uom or ''} · {doc.warehouse}"
	elif record.doctype == "Employee Incentive":
		state = "Submitted" if doc.docstatus == 1 else "Draft"
		status = f"{doc.currency} {doc.incentive_amount:g} · {state}"
	elif record.doctype == "Attendance Request":
		status = "Submitted" if doc.docstatus == 1 else "Draft"
	else:
		status = doc.get(record.status) if record.status else None
	return {"name": doc.name, "title": str(title), "status": status, "modified": str(doc.modified)}
