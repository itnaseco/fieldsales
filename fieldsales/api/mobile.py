import frappe
from frappe import _

from fieldsales.field_sales.access import require_officer
from fieldsales.field_sales.demo_planning import capture_plot_boundary, log_progress
from fieldsales.field_sales.demo_surveys import update_survey_boundary
from fieldsales.field_sales.mobile_attendance import attendance_month
from fieldsales.field_sales.mobile_event_files import (
	TRAINING_TYPES, attendance_required, event_file_content, finish_event, upload_event_file,
)
from fieldsales.field_sales.mobile_detail import RecordDetails
from fieldsales.field_sales.mobile_fields import describe_form, lookup
from fieldsales.field_sales.mobile_list_query import RecordListQuery
from fieldsales.field_sales.mobile_outlets import set_preferred_outlet, update_outlet_gps
from fieldsales.field_sales.mobile_receipts import attach_receipt, receipt_image
from fieldsales.field_sales.mobile_records import create_record as save_record
from fieldsales.field_sales.mobile_records import list_records as get_records
from fieldsales.field_sales.mobile_scope import can_create, record_type


@frappe.whitelist(methods=["GET"])
def list_records(kind: str, start: int = 0, parent: str | None = None,
	q: str = "", status: str = "", category: str = "", updated_days: int = 0):
	scope, policy = require_officer()
	record = record_type(kind)
	query = RecordListQuery(kind, record, scope, q, status, category, updated_days)
	if parent is None:
		return {**get_records(kind, record, scope, policy, start, list_query=query), "list_filters": query.options}
	parent_types = {"demo_plots": ("demo_farms", "farm"), "demo_cycles": ("demo_plots", "plot")}
	if kind not in parent_types:
		frappe.throw(_("This list does not support a parent record."))
	parent_kind, field = parent_types[kind]
	if not RecordDetails(scope, policy).document(parent_kind, parent):
		frappe.throw(_("This demo record is unavailable to your account."), frappe.PermissionError)
	return {
		**get_records(kind, record, scope, policy, start, parent_filter={field: parent}, list_query=query),
		"parent": parent, "list_filters": query.options,
	}


@frappe.whitelist(methods=["GET"])
def record_detail(kind: str, name: str, customer: str | None = None, expand: bool = False):
	scope, policy = require_officer()
	record_type(kind)
	details = RecordDetails(scope, policy)
	result = details.open(kind, name, customer)
	if expand and kind == "customers":
		from fieldsales.api.offline import _expand_customer

		_expand_customer(details, result)
	return result


@frappe.whitelist(methods=["GET"])
def customer_related(customer: str, kind: str, start: int = 0,
	q: str = "", status: str = "", category: str = "", updated_days: int = 0):
	scope, policy = require_officer()
	query = RecordListQuery(kind, record_type(kind), scope, q, status, category, updated_days)
	return RecordDetails(scope, policy).customer_related(customer, kind, start, list_query=query)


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
	return {
		**describe_form(record, scope, policy),
		**({"attendance_required_for": sorted(kind for kind in TRAINING_TYPES if attendance_required(kind))}
			if kind == "field_events" else {}),
	}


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
def set_default_outlet(customer: str, outlet: str, company: str, territory: str, access_policy: str, expected_modified: str | None = None):
	scope, policy = _current_scope(company, territory, access_policy)
	set_preferred_outlet(customer, outlet, scope, policy, expected_modified)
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



@frappe.whitelist(methods=["POST"])
def upload_field_event_file(event: str, upload_id: str, display_name: str, category: str,
	data: str, company: str, territory: str, access_policy: str):
	scope, _policy = _current_scope(company, territory, access_policy)
	return upload_event_file(event, scope, upload_id, display_name, category, data)


@frappe.whitelist(methods=["POST"])
def submit_field_event(event: str, upload_ids: list, company: str, territory: str, access_policy: str):
	scope, _policy = _current_scope(company, territory, access_policy)
	return finish_event(event, scope, upload_ids)


@frappe.whitelist(methods=["GET"])
def field_event_file(event: str, name: str):
	scope, _policy = require_officer()
	frappe.local.response_headers["Cache-Control"] = "private, no-store"
	return event_file_content(event, name, scope)


@frappe.whitelist(methods=["POST"])
def demo_progress(cycle: str, action: str, expected_modified: str, company: str, territory: str,
	access_policy: str, day: str | None = None, notes: str | None = None, batch: str | None = None,
	stage: str | None = None):
	scope, _policy = _current_scope(company, territory, access_policy)
	return log_progress(cycle, scope, action, day, notes, batch, stage, expected_modified)


@frappe.whitelist(methods=["POST"])
def save_demo_boundary(cycle: str, expected_modified: str, boundary: str, company: str, territory: str,
	access_policy: str):
	scope, _policy = _current_scope(company, territory, access_policy)
	return capture_plot_boundary(cycle, scope, expected_modified, boundary)


@frappe.whitelist(methods=["GET"])
def my_attendance_month(month: str):
	scope, _policy = require_officer()
	return attendance_month(month, scope)


@frappe.whitelist(methods=["POST"])
def save_demo_plot_survey(plot: str, expected_modified: str, boundary: str, company: str, territory: str,
	access_policy: str):
	scope, _policy = _current_scope(company, territory, access_policy)
	return update_survey_boundary(plot, scope, expected_modified, boundary)
