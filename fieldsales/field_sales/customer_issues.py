"""FieldSales intake and row permissions on the native support case."""
import json
import math
from datetime import UTC, datetime
from html import escape

import frappe
from frappe import _
from frappe.utils import flt, get_datetime

from fieldsales.field_sales.access import OFFICER, QUALITY_REVIEWER, get_assignment, _pilot_scope
from fieldsales.field_sales.issue_setup import CATEGORIES


def mobile_filters(scope, user=None):
	return {"custom_fs_complaint": 1, "company": scope.company, "custom_fs_territory": scope.territory,
		"custom_fs_officer": user or frappe.session.user}


def _scopes(user, roles):
	review = get_assignment(user) if QUALITY_REVIEWER in roles else None
	own = (_pilot_scope() if frappe.conf.get("fieldsales_pilot_scope") is not None
		else get_assignment(user)) if OFFICER in roles else None
	return review, own


def _native(roles, permission):
	# A field role must never grant a new privilege on an ordinary support ticket.
	return any(p.role in roles and p.role not in (OFFICER, QUALITY_REVIEWER)
		and not p.permlevel and not p.if_owner and p.get(permission)
		for p in frappe.get_meta("Issue").permissions)


def issue_query(user=None):
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return ""
	review, own = _scopes(user, roles)
	parts = []
	if not roles.intersection({OFFICER, QUALITY_REVIEWER}) or _native(roles, "read"):
		parts.append("coalesce(tabIssue.custom_fs_complaint,0)=0")
	for scope, author in ((review, None), (own, user)):
		if scope:
			fields = {"custom_fs_complaint": 1, "company": scope.company, "custom_fs_territory": scope.territory}
			if author:
				fields["custom_fs_officer"] = author
			parts.append("(" + " and ".join(
				f"tabIssue.{key} = {frappe.db.escape(str(value))}" for key, value in fields.items()
			) + ")")
	return "(" + " or ".join(parts) + ")" if parts else "1=0"


def issue_permission(doc, user=None, ptype=None):
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return True
	if not doc.get("custom_fs_complaint"):
		if roles.intersection({OFFICER, QUALITY_REVIEWER}):
			return _native(roles, ptype or "read")
		return True
	review, own = _scopes(user, roles)
	where = (doc.company, doc.custom_fs_territory)
	if review and where == (review.company, review.territory):
		return ptype in (None, "read", "write", "select", "print", "email")
	return bool(own and where == (own.company, own.territory) and doc.custom_fs_officer == user
		and ptype in (None, "read", "select"))


def validate_issue(doc, method=None):
	prior = doc.get_doc_before_save()
	if prior and bool(prior.get("custom_fs_complaint")) != bool(doc.get("custom_fs_complaint")):
		frappe.throw(_("An existing case cannot be reclassified between Support and Field Sales."))
	if not doc.get("custom_fs_complaint"):
		if doc.get("custom_fs_external_id"):
			frappe.throw(_("The field capture ID is reserved for Field Sales complaints."))
		return
	if doc.flags.fieldsales_intake:
		# Issue.validate can infer a customer from the reporting user's email.
		# A PPO acting for a farmer is not the buyer.
		doc.customer = doc.flags.fieldsales_customer
		doc.contact = doc.lead = None
	if not prior and not doc.flags.fieldsales_intake:
		if "System Manager" not in frappe.get_roles():
			frappe.throw(_("Use the FieldSales capture form for customer complaints."), frappe.PermissionError)
		doc.custom_fs_officer = frappe.session.user
		doc.custom_fs_reported_at = datetime.now(UTC).replace(tzinfo=None)
		doc.custom_fs_external_id = None
	if prior:
		for key in ("company", "custom_fs_territory", "custom_fs_officer", "custom_fs_employee",
			"custom_fs_external_id", "custom_fs_reported_at", "custom_fs_legacy_review"):
			current, original = doc.get(key) or None, prior.get(key) or None
			if key == "custom_fs_reported_at" and current and original:
				# Desk sends a JSON string, while the stored value is a datetime.
				current, original = get_datetime(current), get_datetime(original)
			if current != original:
				frappe.throw(_("The field capture identity, time and scope are fixed."))
	if not doc.company or not doc.custom_fs_territory or not doc.custom_fs_reporter_name or not doc.custom_fs_category:
		frappe.throw(_("Enter a company, territory, reporter and complaint category."))
	if doc.custom_fs_outlet and (not prior or prior.customer != doc.customer or prior.custom_fs_outlet != doc.custom_fs_outlet):
		if not doc.customer:
			frappe.throw(_("An outlet requires a customer."))
		if not frappe.db.exists("Dynamic Link", {"parenttype": "Address", "parent": doc.custom_fs_outlet,
			"link_doctype": "Customer", "link_name": doc.customer}):
			frappe.throw(_("This outlet does not belong to the customer."))
	for row in doc.custom_fs_products or []:
		if row.batch and (not row.item or frappe.db.get_value("Batch", row.batch, "item") != row.item):
			frappe.throw(_("The verified batch must belong to the verified item."))
		if flt(row.quantity) < 0 or (row.quantity and not row.uom_text):
			frappe.throw(_("Check the affected quantity and unit."))


def validate_payload(payload, values):
	from fieldsales.field_sales.capture import _text

	if payload.get("category") not in CATEGORIES:
		frappe.throw(_("Choose a valid complaint category."))
	values["category"] = payload["category"]
	if not values["reporter_name"] or not values["description"]:
		frappe.throw(_("Enter the reporter and what happened."))
	if payload.get("location_status") == "GPS":
		values["location_status"] = "GPS"
		for key, low, high in (("latitude", -90, 90), ("longitude", -180, 180), ("accuracy_m", 0, 100000)):
			value = payload.get(key)
			if type(value) not in (float, int) or not low <= value <= high:
				frappe.throw(_("Check the GPS coordinates and accuracy."))
			values[key] = value
	if "photo" in payload:
		values["photo"] = _text(payload, "photo", 5_600_000)
	if "products" in payload:
		rows = payload["products"]
		if not isinstance(rows, list) or len(rows) > 20:
			frappe.throw(_("Record up to 20 affected products."))
		values["products"] = []
		for row in rows:
			if not isinstance(row, dict) or set(row) - {"product_name", "batch_reference", "quantity", "uom"}:
				frappe.throw(_("Invalid affected product."))
			name, lot, unit = (_text(row, key, 140) for key in ("product_name", "batch_reference", "uom"))
			qty = row.get("quantity")
			if qty not in ("", None):
				try:
					qty = float(qty) if not isinstance(qty, bool) else -1
				except (TypeError, ValueError, OverflowError):
					qty = -1
				if not math.isfinite(qty) or not 0 < qty <= 1e12 or not unit:
					frappe.throw(_("Enter a positive affected quantity and its unit."))
			if not name:
				frappe.throw(_("Enter the reported product or variety."))
			values["products"].append({"product_name": name, "batch_reference": lot,
				"quantity": qty or None, "uom_text": unit})
	if set(payload) - set(values):
		frappe.throw(_("The complaint contains unsupported fields."))
	return values


def field_values(scope, actor, external_id, data):
	employees = frappe.get_all("Employee", filters={"company": scope.company, "user_id": actor, "status": "Active"},
		pluck="name", limit=2)
	fields = {
		"custom_fs_complaint": 1, "custom_fs_officer": actor, "custom_fs_territory": scope.territory,
		"custom_fs_employee": employees[0] if len(employees) == 1 else None,
		"custom_fs_external_id": external_id, "custom_fs_reported_at": data["captured_at_utc"],
		"custom_fs_intake": data.get("customer_intake") or None,
	}
	for key in ("category", "outlet", "reporter_name", "reporter_phone", "dealer_reference", "batch_reference"):
		fields["custom_fs_" + key] = data.get(key) or None
	if data.get("location_status") == "GPS":
		fields["custom_fs_location"] = json.dumps({"type": "FeatureCollection", "features": [{
			"type": "Feature", "properties": {}, "geometry": {"type": "Point",
				"coordinates": [data["longitude"], data["latitude"]]},
		}]})
		fields["custom_fs_accuracy_m"] = data["accuracy_m"]
	return fields


def insert_issue(scope, actor, external_id, data, *, history=None):
	from fieldsales.field_sales.mobile_images import decode_photo

	photo = decode_photo(data["photo"]) if data.get("photo") else None
	fields = field_values(scope, actor, external_id, data)
	issue = frappe.get_doc({
		"doctype": "Issue", "company": scope.company, "customer": data.get("customer") or None,
		"subject": f"{data['category']} - {data['reporter_name']}"[:140],
		"description": escape(data["description"]).replace("\n", "<br>"), "raised_by": actor,
		"custom_fs_products": data.get("products", []), **fields, **(history or {}),
	})
	if frappe.db.exists("Issue Type", data["category"]):
		issue.issue_type = data["category"]
	issue.flags.fieldsales_intake = True
	issue.flags.fieldsales_customer = data.get("customer") or None
	issue.insert(ignore_permissions=True)
	if photo:
		content, extension = photo
		file = frappe.get_doc({"doctype": "File", "attached_to_doctype": "Issue",
			"attached_to_name": issue.name, "attached_to_field": "attachment", "is_private": 1,
			"file_name": f"{issue.name}-evidence.{extension}", "content": content}).insert(ignore_permissions=True)
		issue.db_set("attachment", file.file_url, update_modified=False)
	return issue
