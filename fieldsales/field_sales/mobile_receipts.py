import base64
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils.file_manager import get_content_hash

from fieldsales.field_sales.access import PILOT
from fieldsales.field_sales.mobile_images import decode_photo, thumbnail
from fieldsales.field_sales.mobile_schema import REPORT


PREFIX = "Bank receipt "
ORDER = "Sales Order"


def attach_receipt(details, order, photo):
	checked = _order(details, order)
	doc = frappe.get_doc(ORDER, checked.name, for_update=True)
	if (doc.docstatus == 2 or doc.owner != frappe.session.user or doc.company != details.scope.company
		or details.policy != PILOT and doc.territory != details.scope.territory):
		_unavailable()
	doc.check_permission("write")
	content, extension = decode_photo(photo)
	filters = {**_order_file_filters(order), "content_hash": get_content_hash(content)}
	existing = frappe.db.get_value("File", filters, "name", for_update=True)
	if existing:
		return {"name": existing}
	file = frappe.get_doc({
		"doctype": "File", "file_name": f"{PREFIX}{uuid4().hex}.{extension}",
		"attached_to_doctype": ORDER, "attached_to_name": order,
		"is_private": 1, "content": content,
	}).insert()
	return {"name": file.name}


def order_receipts(details, order):
	rows = frappe.get_all("File", filters=_order_file_filters(order.name),
		fields=["name", "creation"], order_by="creation desc, name desc")
	evidence = details.find_rows("bank_evidence", {"sales_order": order.name}, limit=100)
	if evidence:
		legacy = frappe.get_all("File", filters={
			"attached_to_doctype": REPORT, "attached_to_name": ["in", [row.name for row in evidence]],
			"attached_to_field": "attachment", "is_private": 1,
		}, fields=["name", "creation", "attached_to_name"], order_by="creation desc, name desc")
		rows.extend(row for row in legacy if (doc := details.document("bank_evidence", row.attached_to_name))
			and doc.get("attachment"))
	return [
		{"name": row.name, "created": str(row.creation), "legacy": bool(row.get("attached_to_name"))}
		for row in rows
	]


def receipt_image(details, order, name, small):
	_order(details, order)
	file = frappe.get_doc("File", name)
	if not file.is_private or not (file.file_url or "").startswith("/private/files/"):
		_unavailable()
	if file.attached_to_doctype == ORDER:
		if file.attached_to_name != order or not file.file_name.startswith(PREFIX):
			_unavailable()
	elif file.attached_to_doctype == REPORT:
		report = details.document("bank_evidence", file.attached_to_name)
		if not report or report.sales_order != order or report.get("attachment") != file.file_url:
			_unavailable()
	else:
		_unavailable()
	file.check_permission("read")
	if (file.file_size or 0) > 4 * 1024 * 1024:
		frappe.throw(_("The receipt is too large to preview in FieldSales."))
	content = file.get_content()
	if not isinstance(content, bytes) or len(content) > 4 * 1024 * 1024:
		frappe.throw(_("The receipt image could not be opened."))
	return {"image": base64.b64encode(thumbnail(content) if small else content).decode("ascii")}


def _order(details, order):
	doc = details.document("orders", order)
	if not doc:
		_unavailable()
	return doc


def _order_file_filters(order):
	return {
		"attached_to_doctype": ORDER, "attached_to_name": order, "is_private": 1,
		"file_name": ["like", f"{PREFIX}%"], "is_folder": 0,
	}


def _unavailable():
	frappe.throw(_("This receipt is unavailable to your Field Sales account."), frappe.PermissionError)
