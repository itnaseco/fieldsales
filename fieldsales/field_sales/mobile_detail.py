import re

import frappe
from frappe import _
from frappe.utils import strip_html

from fieldsales.field_sales.capture import RECEIPT
from fieldsales.field_sales.mobile_location import outlet_gps_fields
from fieldsales.field_sales.mobile_outlet_distance import outlet_distance_targets
from fieldsales.field_sales.mobile_list_query import RecordListQuery
from fieldsales.field_sales.mobile_records import record_summary, section_filters, summary_fields
from fieldsales.field_sales.mobile_schema import ATTACHMENT, RECORDS, REPORT
from fieldsales.field_sales.mobile_scope import CAPTURES, can_create, customer_filters, read_scope


CUSTOMER_GROUPS = ("orders", "outlets", "contacts", "visits", "complaints", "collections", "deliveries")


FIELDS = {
	"field_events": ("follow_up_owner",),
	"demo_farms": ("plot_label", "item", "quantity"),
	"demo_plots": ("area_acres", "area_m2", "boundary_revision"),
	"demo_cycles": ("planned_crop", "planned_variety", "seed_item", "seed_batch", "planted_on", "area_m2", "recipe_version", "outcome"),
	"bank_evidence": ("customer", "sales_order", "amount", "currency", "reference", "activity_date"),
	"customers": ("customer_primary_contact",),
	"outlets": ("email_id",),
	"contacts": ("designation", "phone"),
	"orders": ("customer", "transaction_date", "delivery_date", "customer_address", "po_no",
		"currency", "total_qty", "net_total", "grand_total", "delivery_status", "billing_status"),
	"customer_intakes": ("customer_name", "channel", "outlet_name", "contact_name", "phone", "landmark",
		"captured_at_utc", "location_status", "latitude", "longitude", "accuracy_m", "location_reason",
		"linked_customer", "linked_address"),
	"visits": ("customer", "outlet", "customer_intake", "purpose", "outcome", "next_action", "captured_at_utc",
		"location_status", "latitude", "longitude", "accuracy_m", "location_reason"),
	"complaints": ("customer", "custom_fs_outlet", "custom_fs_category", "custom_fs_reporter_name",
		"custom_fs_reporter_phone", "custom_fs_dealer_reference", "custom_fs_batch_reference",
		"description", "custom_fs_reported_at", "priority", "response_by", "sla_resolution_by",
		"agreement_status", "resolution_details"),
	"leave": ("leave_approver", "total_leave_days"),
	"advances": ("currency", "paid_amount", "claimed_amount"),
	"attendance": ("attendance_date", "shift", "in_time", "out_time", "working_hours"),
	"expenses": ("posting_date", "currency", "total_claimed_amount", "total_sanctioned_amount"),
	"commissions": ("payroll_date", "salary_component", "incentive_amount", "currency"),
	"stock": ("item_code", "warehouse", "actual_qty", "stock_uom", "reserved_qty", "projected_qty"),
}
LINES = {
	"orders": ("item_code", "item_name", "qty", "uom", "rate", "amount", "delivery_date"),
	"expenses": ("expense_date", "expense_type", "description", "amount", "sanctioned_amount"),
}
REPORT_KIND = {record.report_type: key for key, record in RECORDS.items() if record.report_type}
LINKED_MASTERS = {"outlets", "contacts"}
RELATED_LIMIT = 6


class RecordDetails:
	def __init__(self, scope, policy):
		self.scope = scope
		self.policy = policy
		self._documents = {}

	def open(self, kind, name, customer):
		from fieldsales.field_sales.mobile_flows import record_flows

		doc = self.document(kind, name, customer)
		if doc is None:
			frappe.throw(_("This record is unavailable to your Field Sales account."), frappe.PermissionError)
		actual_kind = REPORT_KIND.get(doc.get("report_type"), kind) if kind == "daily_close" else kind
		if kind == "followups":
			actual_kind = "visits"
		record = RECORDS[actual_kind]
		distance = outlet_distance_targets(kind, [doc.name], self.scope, self.policy)
		return {
			**distance.get(doc.name, {}),
			**({"external_id": doc.custom_fs_external_id} if kind == "complaints" else {}),
			**record_summary(record, doc), "kind": actual_kind,
			"fields": _fields(actual_kind, record, doc), "lines": _lines(actual_kind, record, doc),
			**record_flows(self, actual_kind, doc, customer),
			**self._related_and_receipts(actual_kind, doc),
			**({"contact_channels": _contact_channels(doc, self.scope.company)} if kind == "contacts" else {}),
		}

	def _related_and_receipts(self, kind, doc):
		if kind == "customers":
			groups = [self.customer_related(doc.name, group) for group in CUSTOMER_GROUPS]
			return {
				"related_groups": [group for group in groups if group["count"]],
				"related": [row for group in groups for row in group["rows"]],
			}
		if kind == "field_events":
			from fieldsales.field_sales.mobile_event_files import event_files

			return {"event_files": event_files(doc), "can_attach_event_file": doc.owner == frappe.session.user,
				"related": self.references("event_participations", self.find_rows("event_participations", {"field_event": doc.name}))}
		if kind in ("demo_farms", "demo_plots"):
			target, field = ("demo_plots", "farm") if kind == "demo_farms" else ("demo_cycles", "plot")
			result = {"related": self.references(target, self.find_rows(target, {field: doc.name}))}
			if kind == "demo_farms":
				result["demo_farm_workflow"] = {"can_record_plot": can_create(RECORDS["demo_plots"], self.scope)}
			else:
				from fieldsales.field_sales.demo_surveys import survey_details

				result["demo_plot"] = survey_details(doc)
			return result
		if kind == "demo_cycles":
			from fieldsales.field_sales.demo_planning import cycle_details

			return {**cycle_details(doc), "plot_boundary": doc.boundary_snapshot,
				"related": self.references("cycle_observations", self.find_rows("cycle_observations", {"demo_cycle": doc.name}))}
		if kind == "orders":
			from fieldsales.field_sales.mobile_receipts import order_receipts

			return {"can_attach_bank_receipt": doc.has_permission("write"), "bank_receipts": order_receipts(self, doc)}
		return {}

	def customer_related(self, customer, kind, start=0, *, list_query=None):
		if kind not in CUSTOMER_GROUPS or not 0 <= start <= 10000:
			frappe.throw(_("Invalid Customer related-record page."))
		if not self.document("customers", customer):
			frappe.throw(_("This customer is unavailable to your Field Sales account."), frappe.PermissionError)
		record = RECORDS[kind]
		list_query = list_query or RecordListQuery(kind, record, self.scope)
		filters = self._linked_master_filters(kind, customer) if kind in LINKED_MASTERS else (
			self._record_conditions(kind, {"customer": customer})
		)
		count, rows = 0, []
		if filters is not None:
			options = {}
			if list_query:
				filters = list_query.filters(filters)
				options["or_filters"] = list_query.matches
			fields = summary_fields(kind, record)
			order = "modified desc, name desc"
			if kind == "outlets":
				fields.append("is_shipping_address")
				order = f"is_shipping_address desc, {order}"
			read = frappe.get_all if record.doctype in CAPTURES else frappe.get_list
			rows = read(record.doctype, filters=filters, fields=fields,
				order_by=order, limit=RELATED_LIMIT, start=start, **options)
		if filters is not None and (rows or start):
			total = read(record.doctype, filters=filters, fields=[{"COUNT": "name", "as": "total"}], order_by="", limit=1, **options)
			count = total[0].total if total else 0
		end = start + len(rows)
		return {
			"kind": kind, "count": count, "rows": self.references(kind, rows, customer),
			"next_start": end if rows and end < count else None,
			**({"list_filters": list_query.options} if list_query else {}),
		}

	def document(self, kind, name, customer=None):
		if not name:
			return None
		key = (kind, name, customer)
		if key in self._documents:
			return self._documents[key]
		if kind == "complaints" and re.fullmatch(r"[0-9a-f-]{36}", name):
			found = self.find_rows(kind, {"custom_fs_external_id": name}, limit=1)
			if found:
				name = found[0].name
		elif kind in LINKED_MASTERS:
			found = self.linked_master_rows(kind, customer, name)
		else:
			found = self.find_rows(kind, {"name": name}, limit=1)
		result = None
		if found:
			doctype = RECORDS[kind].doctype
			doc = frappe.get_doc(doctype, name)
			if kind == "demo_farms" or doctype in CAPTURES or doc.has_permission("read"):
				doc.apply_fieldlevel_read_permissions()
				if kind not in LINKED_MASTERS or self.customers(doc, customer):
					result = doc
		self._documents[key] = result
		return result

	def find_rows(self, kind, wanted, limit=RELATED_LIMIT, start=0):
		record = RECORDS[kind]
		conditions = self._record_conditions(kind, wanted)
		if conditions is None:
			return []
		read = frappe.get_all if record.doctype in CAPTURES or kind == "demo_farms" else frappe.get_list
		return read(record.doctype, filters=conditions, fields=summary_fields(kind, record),
			order_by="modified desc, name desc", limit=limit, start=start)

	def _record_conditions(self, kind, wanted):
		record = RECORDS[kind]
		filters, notice = read_scope(record, self.scope, self.policy)
		if notice or filters is None:
			return None
		filters = section_filters(kind, filters)
		return [
			[key, *value] if isinstance(value, list) else [key, "=", value]
			for entries in (filters, wanted) for key, value in entries.items()
		]

	def linked_master_rows(self, kind, customer=None, name=None, start=0):
		doctype = RECORDS[kind].doctype
		filters = self._linked_master_filters(kind, customer, name)
		if filters is None:
			return []
		fields = list(dict.fromkeys(["name", "modified", RECORDS[kind].title]))
		if doctype == "Address":
			fields.append("is_shipping_address")
		order = "is_shipping_address desc, modified desc, name desc" if doctype == "Address" else "modified desc, name desc"
		return frappe.get_list(doctype, filters=filters, fields=fields, order_by=order,
			limit=1 if name else RELATED_LIMIT, start=start)

	def _linked_master_filters(self, kind, customer, name=None):
		doctype = RECORDS[kind].doctype
		if not frappe.has_permission(doctype, "read"):
			return None
		if customer is None and (not name or not frappe.db.exists(
			RECEIPT, dict(self.scope, actor=frappe.session.user, target_type=doctype, target_name=name),
		)):
			return None
		filters = [[doctype, "name", "=", name]] if name else []
		if doctype == "Address":
			filters.append([doctype, "disabled", "=", 0])
		if customer:
			if not self.document("customers", customer):
				return None
			filters.extend([
				["Dynamic Link", "parenttype", "=", doctype],
				["Dynamic Link", "parentfield", "=", "links"],
				["Dynamic Link", "link_doctype", "=", "Customer"],
				["Dynamic Link", "link_name", "=", customer],
			])
		return filters

	def customers(self, doc, customer=None):
		if doc.doctype not in ("Address", "Contact"):
			return []
		names = {
			row.link_name for row in doc.get("links") or []
			if row.link_doctype == "Customer" and (customer is None or row.link_name == customer)
		}
		if not names or not frappe.has_permission("Customer", "read"):
			return []
		return frappe.get_list(
			"Customer", filters={"name": ["in", sorted(names)], **customer_filters(self.scope, self.policy)},
			fields=["name", "customer_name", "modified"], order_by="customer_name asc", limit=RELATED_LIMIT,
		)

	def references(self, kind, rows, customer=None):
		distance = outlet_distance_targets(kind, [row.name for row in rows], self.scope, self.policy)
		return [
			{
				**record_summary(RECORDS[kind], row), "kind": kind, **distance.get(row.name, {}),
				**({"customer": customer} if customer else {}),
				**({"status": _("Default outlet")} if kind == "outlets" and row.get("is_shipping_address") else {}),
			}
			for row in rows
		]


def _contact_channels(doc, company):
	mobile = _dial_number(doc.get("mobile_no"))
	phone = mobile or _dial_number(doc.get("phone"))
	international = mobile
	if mobile and not mobile.startswith("+") and frappe.db.get_value("Company", company, "country") == "Uganda":
		if re.fullmatch(r"07[0-9]{8}", mobile):
			international = f"+256{mobile[1:]}"
		elif re.fullmatch(r"2567[0-9]{8}", mobile):
			international = f"+{mobile}"
	whatsapp = international[1:] if international and re.fullmatch(r"\+[1-9][0-9]{7,14}", international) else None
	return {"phone": phone, "whatsapp": whatsapp}


def _dial_number(value):
	number = re.sub(r"[() .-]", "", (value or "").strip())
	if number.startswith("00"):
		number = f"+{number[2:]}"
	return number if re.fullmatch(r"\+?[0-9]{5,15}", number) else None


def _fields(kind, record, doc):
	specs = {spec.key: spec.label for spec in record.fields if spec.key != ATTACHMENT and spec.kind != "boundary"}
	if kind == "outlets":
		specs["is_shipping_address"] = "Default outlet"
	if kind == "orders":
		specs["customer_address"] = "Billing address"
	if kind == "deliveries":
		specs["legacy_fulfillment_route"] = None
	for key in FIELDS.get(kind, ()):
		specs.setdefault(key, None)
	if record.doctype in CAPTURES and doc.get("location_status") != "GPS":
		for key in ("latitude", "longitude", "accuracy_m"):
			specs.pop(key, None)
	if record.doctype == REPORT:
		specs["report_type"] = None
	shared_farm = kind == "demo_farms" and not doc.has_permission("read")
	if shared_farm:
		# The scoped farm registry shares setup details with survey officers.
		specs = {key: label for key, label in specs.items()
			if key in {"subject", "contact_name", "location", "activity_date", "report_type"}}
	fields = _values(doc, specs)
	if kind == "complaints" and doc.attachment:
		fields.append({"label": _("Evidence"), "value": _("Photo attached")})
	if kind == "outlets":
		fields.extend(outlet_gps_fields(doc))
	if record.doctype == REPORT and not shared_farm and doc.get(ATTACHMENT):
		fields.append({"label": _("Evidence"), "value": _("Photo attached")})
	return fields


def _lines(kind, record, doc):
	if kind == "complaints":
		keys = dict.fromkeys(("product_name", "batch_reference", "quantity", "uom_text", "item", "batch"))
		return [_values(row, keys) for row in doc.custom_fs_products]
	if not record.line_table:
		return []
	specs = dict.fromkeys(LINES.get(kind, ()))
	return [values for row in doc.get(record.line_table) or [] if (values := _values(row, specs))]


def _values(doc, specs):
	values = []
	for key, label in specs.items():
		df = doc.meta.get_field(key)
		value = doc.get(key)
		if not df or value is None or value == "":
			continue
		if df.fieldtype == "Check":
			value = _("Yes") if value else _("No")
		elif df.fieldtype in ("Text Editor", "HTML Editor"):
			value = strip_html(value)
		if isinstance(value, (str, int, float)):
			values.append({"key": key, "label": _(label or df.label), "value": str(value)})
		elif df.fieldtype in ("Date", "Datetime", "Time"):
			values.append({"key": key, "label": _(label or df.label), "value": str(value)})
	return values
