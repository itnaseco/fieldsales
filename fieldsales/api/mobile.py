import frappe
from frappe import _

from fieldsales.field_sales.access import require_officer
from fieldsales.field_sales.mobile_detail import RecordDetails
from fieldsales.field_sales.mobile_fields import describe_form, lookup
from fieldsales.field_sales.mobile_outlets import set_preferred_outlet, update_outlet_gps
from fieldsales.field_sales.mobile_receipts import attach_receipt, receipt_image
from fieldsales.field_sales.mobile_records import create_record as save_record
from fieldsales.field_sales.mobile_records import list_records as get_records
from fieldsales.field_sales.mobile_scope import can_create, record_type


@frappe.whitelist(methods=["GET"])
def list_records(kind: str, start: int = 0):
	scope, policy = require_officer()
	return get_records(kind, record_type(kind), scope, policy, start)


@frappe.whitelist(methods=["GET"])
def record_detail(kind: str, name: str, customer: str | None = None):
	scope, policy = require_officer()
	record_type(kind)
	return RecordDetails(scope, policy).open(kind, name, customer)


@frappe.whitelist(methods=["GET"])
def customer_related(customer: str, kind: str, start: int = 0):
	scope, policy = require_officer()
	return RecordDetails(scope, policy).customer_related(customer, kind, start)


@frappe.whitelist(methods=["POST"])
def attach_bank_receipt(order: str, company: str, territory: str, access_policy: str, photo: str):
	scope, policy = _current_scope(company, territory, access_policy)
	return attach_receipt(RecordDetails(scope, policy), order, photo)


@frappe.whitelist(methods=["GET"])
def bank_receipt_image(order: str, name: str, thumbnail: bool = False):
	scope, policy = require_officer()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return receipt_image(RecordDetails(scope, policy), order, name, thumbnail)


@frappe.whitelist(methods=["GET"])
def form(kind: str):
	scope, policy = require_officer()
	record = record_type(kind)
	_require_create(record, scope)
	return describe_form(record, scope, policy)


@frappe.whitelist(methods=["POST"])
def link_options(kind: str, field: str, term: str = "", context: dict | None = None, line: bool = False):
	scope, policy = require_officer()
	record = record_type(kind)
	_require_create(record, scope)
	return lookup(record, field, line, scope, policy, context or {}, term)


@frappe.whitelist(methods=["POST"])
def create_record(
	kind: str, company: str, territory: str, access_policy: str, mutation_id: str, payload: dict,
):
	scope, policy = _current_scope(company, territory, access_policy)
	return save_record(kind, record_type(kind), scope, policy, mutation_id, payload)


@frappe.whitelist(methods=["POST"])
def set_default_outlet(customer: str, outlet: str, company: str, territory: str, access_policy: str):
	scope, policy = _current_scope(company, territory, access_policy)
	set_preferred_outlet(customer, outlet, scope, policy)
	return {"name": outlet}


@frappe.whitelist(methods=["POST"])
def set_outlet_gps(
	customer: str, outlet: str, company: str, territory: str, access_policy: str,
	expected_modified: str, coordinates: dict,
):
	scope, policy = _current_scope(company, territory, access_policy)
	update_outlet_gps(customer, outlet, expected_modified, coordinates, scope, policy)
	return {"name": outlet}


def _current_scope(company, territory, access_policy):
	scope, policy = require_officer()
	if (company, territory, access_policy) != (scope.company, scope.territory, policy):
		frappe.throw(_("Your Field Sales access changed. Reopen this form and try again."), frappe.PermissionError)
	return scope, policy


def _require_create(record, scope):
	if not can_create(record, scope):
		frappe.throw(_("Your account does not have permission to create this record."), frappe.PermissionError)
