import base64
import hashlib
import json
import math

import frappe
from frappe import _
from frappe.utils import flt, nowdate

from fieldsales.field_sales import capture


def quote(pos, opening, cart):
	pos.require_opening(opening, today_only=True)
	doc = _invoice(pos, cart, lock=False)
	return _quote(doc)


def checkout(pos, opening, cart, quote_key, tendered, mutation_id):
	mutation_id = capture._uuid(mutation_id)
	request_key = _hash([opening, cart, quote_key, tendered])
	pos.lock()
	if saved := _receipt(pos.scope, mutation_id, request_key, lock=True):
		return saved
	pos.require_opening(opening, today_only=True, lock=True)
	doc = _invoice(pos, cart, lock=True)
	current = _quote(doc)
	if current["quote_key"] != quote_key:
		frappe.throw(_("The invoice total or item pricing changed. Refresh the quote before accepting payment."))
	precision = doc.precision("rounded_total") if doc.rounded_total else doc.precision("grand_total")
	cash = flt(tendered, precision)
	if tendered != cash:
		frappe.throw(_("Use the invoice currency precision for cash received."))
	if cash < current["total"]:
		frappe.throw(_("Count enough cash to cover the invoice total."))
	payment = next((row for row in doc.payments if row.mode_of_payment == pos.cash), None)
	if not payment:
		frappe.throw(_("The POS cash account is unavailable."))
	payment.amount = cash
	doc.paid_amount = cash
	doc.change_amount = flt(cash - current["total"], precision)
	if doc.change_amount and not doc.account_for_change_amount:
		frappe.throw(_("Configure a cash change account for this POS profile."))

	frappe.db.savepoint("fieldsales_pos_sale")
	try:
		receipt = frappe.get_doc({
			"doctype": capture.RECEIPT, "mutation_id": mutation_id, "actor": pos.user,
			"fingerprint": request_key, "target_type": "Sales Invoice", "target_name": mutation_id, **pos.scope,
		}).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point="fieldsales_pos_sale")
		saved = _receipt(pos.scope, mutation_id, request_key, lock=True)
		if not saved:
			frappe.throw(_("This checkout could not be recovered. Refresh its status."))
		return saved
	doc.insert()
	if _quote(doc)["quote_key"] != quote_key:
		frappe.throw(_("ERPNext changed the invoice pricing. Review the quote again."))
	frappe.db.set_value(capture.RECEIPT, receipt.name, "target_name", doc.name, update_modified=False)
	doc.submit()
	if (doc.docstatus != 1 or not doc.update_stock or flt(doc.outstanding_amount, precision) != 0
		or flt(doc.rounded_total or doc.grand_total, precision) != current["total"]):
		frappe.throw(_("ERPNext could not post the quoted, fully paid stock invoice."))
	return _outcome(doc)


def status(scope, mutation_id):
	return _receipt(scope, capture._uuid(mutation_id))


def recent_sales(scope):
	rows = frappe.get_all(capture.RECEIPT, filters=dict(scope, actor=frappe.session.user, target_type="Sales Invoice"),
		fields=["name", "target_name"], order_by="creation desc, name desc", limit=20)
	result = []
	for row in rows:
		try:
			doc = frappe.get_doc("Sales Invoice", row.target_name)
		except frappe.DoesNotExistError:
			continue
		if doc.has_permission("read") and doc.company == scope.company and doc.is_created_using_pos:
			result.append({**_outcome(doc), "mutation_id": row.name, "date": str(doc.posting_date)})
	return result


def receipt_pdf(scope, mutation_id):
	result = status(scope, mutation_id)
	if not result or result["status"] != "submitted":
		frappe.throw(_("The submitted Field POS invoice is unavailable."), frappe.PermissionError)
	doc = frappe.get_doc("Sales Invoice", result["name"])
	doc.check_permission("print")
	format_name = frappe.db.get_value("POS Profile", doc.pos_profile, "print_format") or "Standard"
	try:
		content = frappe.get_print(doc.doctype, doc.name, print_format=format_name, as_pdf=True)
	except OSError:
		frappe.throw(_("The site could not render this invoice PDF. Open the invoice in Desk."))
	if not isinstance(content, bytes) or not content.startswith(b"%PDF"):
		frappe.throw(_("The invoice PDF could not be generated. Open the invoice in Desk."))
	return {"name": doc.name, "pdf": base64.b64encode(content).decode("ascii")}


def _invoice(pos, cart, lock):
	if (not isinstance(cart, dict) or set(cart) != {"customer", "items"}
		or not _is_name(cart["customer"]) or not isinstance(cart["items"], list)
		or not 1 <= len(cart["items"]) <= 30):
		frappe.throw(_("Select a customer and add between one and 30 item lines."))
	customer = pos.customer(cart["customer"])
	rows = []
	seen = set()
	for line in cart["items"]:
		if not isinstance(line, dict) or set(line) - {"item_code", "qty", "batch"} or not _is_name(line.get("item_code")):
			frappe.throw(_("A cart item is invalid."))
		item = pos.item(line["item_code"])
		qty = numeric(line.get("qty"), 100_000, minimum=0.000001)
		batch = line.get("batch")
		if batch is not None and not _is_name(batch):
			frappe.throw(_("Select a valid batch."))
		key = (item.name, batch)
		if key in seen:
			frappe.throw(_("Combine repeated lines for the same item and batch."))
		seen.add(key)
		rows.append((item, qty, batch))
	pos.check_stock(rows, lock)
	doc = frappe.new_doc("Sales Invoice")
	doc.check_permission("create")
	doc.update({
		"customer": customer, "company": pos.scope.company,
		"territory": frappe.db.get_value("Customer", customer, "territory"),
		"posting_date": nowdate(), "due_date": nowdate(),
		"pos_profile": pos.profile.name, "is_pos": 1, "is_created_using_pos": 1,
		"update_stock": 1, "set_warehouse": pos.profile.warehouse,
	})
	for item, qty, batch in rows:
		doc.append("items", {
			"item_code": item.name, "qty": qty, "uom": item.stock_uom, "warehouse": pos.profile.warehouse,
			**({"batch_no": batch, "use_serial_batch_fields": 1} if batch else {}),
		})
	doc.set("sales_team", [{"sales_person": pos.sales_person, "allocated_percentage": 100}])
	doc.set_missing_values()
	doc.calculate_taxes_and_totals()
	if any(row.warehouse != pos.profile.warehouse or row.conversion_factor != 1 for row in doc.items):
		frappe.throw(_("Use the assigned custody warehouse and the item's stock unit for Field POS."))
	return doc


def _quote(doc):
	total = flt(doc.rounded_total or doc.grand_total)
	if total <= 0 or any(flt(row.rate) <= 0 for row in doc.items):
		frappe.throw(_("Every cart item needs an approved selling price."))
	rows = [
		{"item_code": row.item_code, "title": row.item_name, "qty": row.qty, "uom": row.uom,
			"rate": row.rate, "amount": row.amount, "batch": row.batch_no}
		for row in doc.items
	]
	return {
		"total": total, "currency": doc.currency, "items": rows,
		"precision": doc.precision("rounded_total") if doc.rounded_total else doc.precision("grand_total"),
		"tax": doc.total_taxes_and_charges, "rounding": doc.rounding_adjustment,
		"quote_key": _hash([doc.company, doc.pos_profile, doc.customer, doc.currency, rows,
			doc.total_taxes_and_charges, total]),
	}


def _receipt(scope, mutation_id, fingerprint=None, lock=False):
	row = frappe.db.get_value(capture.RECEIPT, mutation_id,
		["actor", "company", "territory", "target_type", "target_name", "fingerprint"],
		as_dict=True, for_update=lock)
	if not row:
		return None
	if (row.actor != frappe.session.user or row.target_type != "Sales Invoice"
		or any(row[key] != value for key, value in scope.items())):
		frappe.throw(_("This checkout is unavailable to your account."), frappe.PermissionError)
	if fingerprint and row.fingerprint != fingerprint:
		frappe.throw(_("This checkout reference belongs to a different payment. Check its status."))
	doc = frappe.get_doc("Sales Invoice", row.target_name)
	doc.check_permission("read")
	if doc.company != scope.company or not doc.is_created_using_pos:
		frappe.throw(_("This checkout is unavailable to your account."), frappe.PermissionError)
	return _outcome(doc)


def _outcome(doc):
	return {
		"name": doc.name, "status": "submitted" if doc.docstatus == 1 else "cancelled",
		"customer": doc.customer_name or doc.customer, "total": flt(doc.rounded_total or doc.grand_total),
		"currency": doc.currency, "cash": doc.paid_amount, "change": doc.change_amount,
	}


def numeric(value, maximum=1_000_000_000, minimum=0):
	if type(value) not in (float, int) or not minimum <= value <= maximum or not math.isfinite(value):
		frappe.throw(_("Enter a valid positive quantity or cash amount."))
	return value


def _is_name(value):
	return isinstance(value, str) and 0 < len(value) <= 140 and value == value.strip()


def _hash(value):
	try:
		text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
	except (ValueError, TypeError):
		frappe.throw(_("The POS request contains invalid data."))
	return hashlib.sha256(text.encode()).hexdigest()
