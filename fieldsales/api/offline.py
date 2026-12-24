"""Scoped, restartable downloads. Reuse the same projections as the interactive API."""
import hashlib
import json

import frappe
from frappe import _

from fieldsales.api import mobile
from fieldsales.field_sales.mobile_detail import RecordDetails
from fieldsales.field_sales.mobile_fields import lookup
from fieldsales.field_sales.mobile_scope import can_create, record_type, customer_filters, permitted_warehouses
from fieldsales.field_sales.mobile_schema import RECORDS


def _digest(data):
	return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


@frappe.whitelist(methods=["POST"])
def forms(company: str, territory: str, access_policy: str):
	scope, _policy = mobile._current_scope(company, territory, access_policy)
	forms = {}
	for kind, record in RECORDS.items():
		if can_create(record, scope):
			forms[kind] = mobile.form(kind)
	return {"version": 1, "forms": forms}


@frappe.whitelist(methods=["POST"])
def choices(company: str, territory: str, access_policy: str, kind: str,
	field: str, line: bool = False, context: dict | None = None, start: int = 0):
	scope, policy = mobile._current_scope(company, territory, access_policy)
	record = record_type(kind)
	mobile._require_create(record, scope)
	if start < 0 or start > 1000000:
		frappe.throw(_("Invalid download position."))
	context = context or {}
	# Restrict filters to scalar values. Never accept client query operators.
	if any(k not in ("customer", "item", "item_code") or not isinstance(v, str)
		for k, v in context.items()):
		frappe.throw(_("Invalid lookup context."))
	if field == "warehouse":
		if not any(d.key == field for d in (record.lines if line else record.fields)):
			frappe.throw(_("Unknown linked field."), frappe.PermissionError)
		rows = [{"value": name, "label": name} for name in sorted(permitted_warehouses(scope))[start:start + 201]]
	elif field in ("sales_order", "delivery_note", "batch"):
		rows = _dependent_choices(record, field, line, scope, policy, start)
	else:
		rows = lookup(record, field, line, scope, policy, context, "", start=start, limit=201)
	return {"rows": rows[:200], "next_start": start + 200 if len(rows) > 200 else None}


@frappe.whitelist(methods=["POST"])
def page(company: str, territory: str, access_policy: str, kind: str, start: int = 0,
	known: str = "", parent: str | None = None):
	scope, policy = mobile._current_scope(company, territory, access_policy)
	data = mobile.list_records(kind, start=start, parent=parent)
	if data.get("notice"):
		return {"notice": data["notice"], "can_create": bool(data.get("can_create")), "rows": [], "next_start": None}
	details = RecordDetails(scope, policy)
	rows = []
	for summary in data["rows"]:
		try:
			detail = details.open(kind, summary["name"], None)
		except frappe.PermissionError:
			# A linked master can cease to be visible between listing and opening.
			continue
		if kind == "customers":
			_expand_customer(details, detail)
		rows.append({"summary": summary, "detail": detail})
	# Hash the authorized projection, including child rows, actions and linked changes.
	# Never trust a caller's previous digest as evidence of current access.
	token = _digest([rows, data.get("list_filters"), data.get("next_start")])
	return {
		"token": token, "unchanged": token == known, "next_start": data.get("next_start"),
		"rows": [] if token == known else rows, "list_filters": data.get("list_filters"),
	}


def _expand_customer(details, detail):
	for group in detail["related_groups"]:
		kind = group["kind"]
		while group.get("next_start") is not None:
			more = details.customer_related(detail["name"], kind, group["next_start"])
			group["rows"].extend(more["rows"])
			group["next_start"] = more["next_start"]
		if kind in ("outlets", "contacts"):
			for row in group["rows"]:
				row["offline_detail"] = details.open(kind, row["name"], detail["name"])
	detail.pop("related", None)


def _dependent_choices(record, field, line, scope, policy, start):
	if not any(d.key == field for d in (record.lines if line else record.fields)):
		frappe.throw(_("Unknown linked field."), frappe.PermissionError)
	target = {"sales_order": "Sales Order", "delivery_note": "Delivery Note", "batch": "Batch"}[field]
	if not frappe.has_permission(target, "read"):
		return []
	if field == "batch":
		if not frappe.has_permission("Item", "read"):
			return []
		parent = "item"
		items = frappe.get_list("Item", filters={"disabled": 0}, pluck="name", limit=0)
		filters = {"disabled": 0, "item": ["in", items]}
	else:
		if not frappe.has_permission("Customer", "read"):
			return []
		parent = "customer"
		customers = frappe.get_list("Customer", filters=customer_filters(scope, policy), pluck="name", limit=0)
		filters = {"company": scope.company, "customer": ["in", customers],
			"docstatus": 1 if field == "delivery_note" else ["!=", 2]}
		from fieldsales.field_sales.access import PILOT

		if policy != PILOT:
			filters["territory"] = scope.territory
	rows = frappe.get_list(target, fields=["name", parent], filters=filters,
		order_by="name asc", start=start, limit=201)
	return [{"value": r.name, "label": r.name, "parent": r[parent]} for r in rows]


@frappe.whitelist(methods=["POST"])
def apply_action(company: str, territory: str, access_policy: str, action: str, mutation_id: str, payload: dict):
	"""Commit an edit and its receipt together, including retries after a lost response."""
	from fieldsales.field_sales import capture

	scope, policy = mobile._current_scope(company, territory, access_policy)
	methods = {
		"set_outlet_gps": ("outlets", mobile.set_outlet_gps, {"customer", "outlet", "coordinates", "expected_modified"}),
		"set_default_outlet": ("outlets", mobile.set_default_outlet, {"customer", "outlet", "expected_modified"}),
		"demo_progress": ("demo_cycles", mobile.demo_progress, {"cycle", "action", "expected_modified", "day", "notes", "batch", "stage"}),
	}
	if action not in methods:
		frappe.throw(_("Unsupported offline action."))
	kind, method, fields = methods[action]
	if set(payload) - fields or not payload.get("expected_modified"):
		frappe.throw(_("Reopen this document and check its current version."))
	name = payload.get("cycle" if kind == "demo_cycles" else "outlet")
	if not isinstance(name, str) or (kind == "outlets" and not isinstance(payload.get("customer"), str)):
		frappe.throw(_("Invalid record reference."))
	doc = RecordDetails(scope, policy).document(kind, name, payload.get("customer"))
	if not doc:
		frappe.throw(_("This record is no longer accessible."), frappe.PermissionError)
	key = capture._uuid(mutation_id)
	fingerprint = _digest([action, policy, payload])
	values = {"actor": frappe.session.user, "target_type": doc.doctype, "target_name": name,
		"fingerprint": fingerprint, **scope}
	frappe.db.savepoint("field_sales_action")
	try:
		frappe.get_doc({"doctype": capture.RECEIPT, "mutation_id": key, **values}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point="field_sales_action")
		receipt = frappe.db.get_value(capture.RECEIPT, key, list(values), as_dict=True, for_update=True)
		if not receipt or any(receipt[k] != v for k, v in values.items()):
			frappe.throw(_("This request does not match the original action."), frappe.PermissionError)
	else:
		method(company=company, territory=territory, access_policy=access_policy, **payload)
	return {"name": name}
