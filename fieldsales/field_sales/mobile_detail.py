import re

import frappe
from frappe import _
from frappe.utils import strip_html

from fieldsales.field_sales.capture import RECEIPT
from fieldsales.field_sales.mobile_location import outlet_gps_fields
from fieldsales.field_sales.mobile_records import record_summary, section_filters, summary_fields
from fieldsales.field_sales.mobile_schema import ATTACHMENT, RECORDS, REPORT
from fieldsales.field_sales.mobile_scope import CAPTURES, customer_filters, read_scope


FIELDS = {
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
	"complaints": ("customer", "outlet", "customer_intake", "category", "reporter_name", "reporter_phone",
		"dealer_reference", "batch_reference", "description", "captured_at_utc", "support_issue"),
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
		return {
			**record_summary(record, doc), "kind": actual_kind,
			"fields": _fields(actual_kind, record, doc), "lines": _lines(actual_kind, record, doc),
			**record_flows(self, actual_kind, doc, customer),
			**({"contact_channels": _contact_channels(doc, self.scope.company)} if kind == "contacts" else {}),
		}

	def document(self, kind, name, customer=None):
		if not name:
			return None
		key = (kind, name, customer)
		if key in self._documents:
			return self._documents[key]
		if kind in LINKED_MASTERS:
			found = self.linked_master_rows(kind, customer, name)
		else:
			found = self.find_rows(kind, {"name": name}, limit=1)
		result = None
		if found:
			doctype = RECORDS[kind].doctype
			doc = frappe.get_doc(doctype, name)
			if doctype in CAPTURES or doc.has_permission("read"):
				doc.apply_fieldlevel_read_permissions()
				if kind not in LINKED_MASTERS or self.customers(doc, customer):
					result = doc
		self._documents[key] = result
		return result

	def find_rows(self, kind, wanted, limit=RELATED_LIMIT):
		record = RECORDS[kind]
		filters, notice = read_scope(record, self.scope, self.policy)
		if notice or filters is None:
			return []
		filters = section_filters(kind, filters)
		conditions = [
			[key, *value] if isinstance(value, list) else [key, "=", value]
			for entries in (filters, wanted) for key, value in entries.items()
		]
		read = frappe.get_all if record.doctype in CAPTURES else frappe.get_list
		return read(record.doctype, filters=conditions, fields=summary_fields(kind, record),
			order_by="modified desc", limit=limit)

	def linked_master_rows(self, kind, customer=None, name=None):
		doctype = RECORDS[kind].doctype
		if not frappe.has_permission(doctype, "read"):
			return []
		if customer is None and (not name or not frappe.db.exists(
			RECEIPT, dict(self.scope, actor=frappe.session.user, target_type=doctype, target_name=name),
		)):
			return []
		filters = [[doctype, "name", "=", name]] if name else []
		if doctype == "Address":
			filters.append([doctype, "disabled", "=", 0])
		if customer:
			if not self.document("customers", customer):
				return []
			filters.extend([
				["Dynamic Link", "parenttype", "=", doctype],
				["Dynamic Link", "parentfield", "=", "links"],
				["Dynamic Link", "link_doctype", "=", "Customer"],
				["Dynamic Link", "link_name", "=", customer],
			])
		fields = list(dict.fromkeys(["name", "modified", RECORDS[kind].title]))
		if doctype == "Address":
			fields.append("is_shipping_address")
		order = "is_shipping_address desc, modified desc" if doctype == "Address" else "modified desc"
		return frappe.get_list(doctype, filters=filters, fields=fields, order_by=order,
			limit=1 if name else RELATED_LIMIT)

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
		return [
			{
				**record_summary(RECORDS[kind], row), "kind": kind,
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
	specs = {spec.key: spec.label for spec in record.fields if spec.key != ATTACHMENT}
	if kind == "outlets":
		specs["is_shipping_address"] = "Default outlet"
	if kind == "orders":
		specs["customer_address"] = "Billing address"
	for key in FIELDS.get(kind, ()):
		specs.setdefault(key, None)
	if record.doctype in CAPTURES and doc.get("location_status") != "GPS":
		for key in ("latitude", "longitude", "accuracy_m"):
			specs.pop(key, None)
	if record.doctype == REPORT:
		specs["report_type"] = None
	fields = _values(doc, specs)
	if kind == "outlets":
		fields.extend(outlet_gps_fields(doc))
	if record.doctype == REPORT and doc.get(ATTACHMENT):
		fields.append({"label": _("Evidence"), "value": _("Photo attached")})
	return fields


def _lines(kind, record, doc):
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
			values.append({"label": _(label or df.label), "value": str(value)})
		elif df.fieldtype in ("Date", "Datetime", "Time"):
			values.append({"label": _(label or df.label), "value": str(value)})
	return values
