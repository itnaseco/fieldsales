import frappe
from frappe import _
from frappe.utils import flt

from fieldsales.field_sales.access import require_officer
from fieldsales.field_sales.mobile_pos import access
from fieldsales.field_sales.mobile_pos_sale import checkout, numeric, quote, receipt_pdf, recent_sales, status


@frappe.whitelist(methods=["GET"])
def state():
	return access().state()


@frappe.whitelist(methods=["GET"])
def customers(term: str = ""):
	return access().customers(term)


@frappe.whitelist(methods=["GET"])
def catalog(term: str = ""):
	return access().catalog(term.strip()[:80])


@frappe.whitelist(methods=["GET"])
def batches(item_code: str):
	return access().batches(item_code)


@frappe.whitelist(methods=["POST"])
def open_shift(cash: int | float):
	return access().open(numeric(cash))


@frappe.whitelist(methods=["POST"])
def price_cart(opening: str, cart: dict):
	return quote(access(), opening, cart)


@frappe.whitelist(methods=["POST"])
def submit_sale(opening: str, cart: dict, quote_key: str, tendered: int | float, mutation_id: str):
	return checkout(access(), opening, cart, quote_key, numeric(tendered), mutation_id)


@frappe.whitelist(methods=["GET"])
def sale_status(mutation_id: str):
	scope, _policy = require_officer()
	return status(scope, mutation_id) or {}


@frappe.whitelist(methods=["GET"])
def recent_invoices():
	scope, _policy = require_officer()
	return recent_sales(scope)


@frappe.whitelist(methods=["GET"])
def print_receipt(mutation_id: str):
	scope, _policy = require_officer()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return receipt_pdf(scope, mutation_id)


@frappe.whitelist(methods=["GET"])
def shift_summary(opening: str):
	pos = access()
	doc = pos.closing(opening)
	return _summary(doc)


@frappe.whitelist(methods=["POST"])
def close_shift(opening: str, counted: int | float, expected: int | float, invoice_count: int):
	numeric(counted)
	pos = access()
	if not pos.can_close():
		frappe.throw(_("Your account cannot close a POS shift. Ask an authorized reviewer to close it in Desk."), frappe.PermissionError)
	pos.lock()
	entry = frappe.get_doc("POS Opening Entry", opening, for_update=True)
	entry.check_permission("read")
	if entry.pos_profile != pos.profile.name or entry.user != pos.user or entry.company != pos.scope.company:
		frappe.throw(_("This POS shift is unavailable."), frappe.PermissionError)
	if entry.pos_closing_entry:
		closed = frappe.get_doc("POS Closing Entry", entry.pos_closing_entry)
		closed.check_permission("read")
		result = _summary(closed)
		if (closed.docstatus == 1 and result["counted"] == counted
			and result["expected"] == expected and result["invoice_count"] == invoice_count):
			for row in closed.sales_invoices:
				linked = frappe.db.get_value("Sales Invoice", row.sales_invoice, "pos_closing_entry", for_update=True)
				if linked and linked != closed.name:
					frappe.throw(_("An invoice belongs to another shift closing. Ask Finance to review it."))
			closed.update_sales_invoices_closing_entry()
			return result
		frappe.throw(_("This shift is already closed. Refresh Field POS."))
	doc = pos.closing(opening)
	summary = _summary(doc)
	if summary["expected"] != expected or summary["invoice_count"] != invoice_count:
		frappe.throw(_("Sales were posted since you counted cash. Refresh the shift summary."))
	payment = doc.payment_reconciliation[0]
	precision = payment.precision("closing_amount")
	payment.closing_amount = flt(counted, precision)
	payment.difference = flt(payment.closing_amount - payment.expected_amount, precision)
	doc.insert()
	doc.submit()
	return _summary(doc)


def _summary(doc):
	row = doc.payment_reconciliation[0]
	return {
		"name": doc.name or None, "expected": row.expected_amount or 0, "opening": row.opening_amount or 0,
		"counted": row.closing_amount or 0, "difference": row.difference or 0,
		"invoice_count": len(doc.sales_invoices),
	}
