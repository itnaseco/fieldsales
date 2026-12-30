import frappe
from frappe import _
from frappe.utils import add_days, now_datetime

from fieldsales.field_sales.demo_surveys import STAGE_LABELS, plot_stages
from fieldsales.field_sales.mobile_scope import permitted_warehouses


SEARCH_FIELDS = {
	"customers": ("customer_group", "territory"),
	"outlets": ("address_line1", "city"),
	"orders": ("customer", "po_no"),
	"visits": ("customer", "outlet", "purpose"),
	"followups": ("customer", "outlet", "purpose"),
	"complaints": ("customer", "custom_fs_category", "custom_fs_reporter_name", "custom_fs_batch_reference",
		"custom_fs_dealer_reference"),
	"collections": ("customer", "sales_order", "reference"),
	"deliveries": ("customer", "sales_order", "delivery_note", "fulfillment_route", "location", "reference"),
	"returns": ("customer", "delivery_note", "item"),
	"field_events": ("event_type", "venue"),
	"events": ("event_type", "location"),
	"demo_farms": ("location", "contact_name"),
	"demo_plots": ("location", "contact_name"),
	"demo_cycles": ("planned_crop", "planned_variety"),
	"stock": ("warehouse",),
	"stock_handovers": ("item", "warehouse", "reference"),
	"stock_counts": ("item", "warehouse"),
	"attendance_requests": ("reason",),
}
CATEGORIES = {
	"customers": "customer_type",
	"outlets": "address_type",
	"field_events": "event_type",
	"events": "event_type",
	"visits": "purpose",
	"followups": "purpose",
	"complaints": "custom_fs_category",
	"collections": "payment_method",
	"deliveries": "fulfillment_route",
	"attendance_requests": "reason",
	"stock": "warehouse",
}
DRAFT_STATUSES = {"Draft": 0, "Submitted": 1}


class RecordListQuery:
	def __init__(self, kind, record, scope, q="", status="", category="", updated_days=0):
		if updated_days not in (0, 7, 30, 90) or len(q) > 100:
			frappe.throw(_("Invalid record search."))
		meta = frappe.get_meta(record.doctype)
		status_field = meta.get_field(record.status) if record.status else None
		synthetic = kind in ("attendance_requests", "commissions")
		statuses = list(DRAFT_STATUSES) if synthetic else _choices(status_field)
		if kind == "demo_plots":
			statuses = list(STAGE_LABELS.values())
		category_field = meta.get_field(CATEGORIES.get(kind, ""))
		categories = sorted(permitted_warehouses(scope)) if kind == "stock" else _choices(category_field)
		self.options = {
			"statuses": statuses,
			"categories": categories,
			"category_label": _(category_field.label) if category_field and categories else None,
		}
		self.conditions = []
		if status:
			if status not in statuses:
				frappe.throw(_("Unknown record status."))
			if kind == "demo_plots":
				# Match before pagination and retain the ordinary permission-aware list query.
				plots = frappe.get_list(record.doctype, filters=dict(scope), fields=["name", "area_m2"], limit=0)
				stages = plot_stages(plots, scope)
				self.conditions.append(["name", "in", [key for key, stage in stages.items()
					if STAGE_LABELS[stage] == status]])
			else:
				field = "docstatus" if synthetic else record.status
				self.conditions.append([field, "=", DRAFT_STATUSES[status] if synthetic else status])
		if category:
			if category not in categories:
				frappe.throw(_("Unknown filter value."))
			self.conditions.append([CATEGORIES[kind], "=", category])
		if updated_days:
			self.conditions.append(["modified", ">=", add_days(now_datetime(), -updated_days)])
		term = q.strip()
		if term:
			term = "".join(chr(92) + char if char in (chr(92), "%", "_") else char for char in term)
		fields = dict.fromkeys(("name", record.title, *SEARCH_FIELDS.get(kind, ())))
		self.matches = {
			field: ["like", f"%{term}%"] for field in fields
			if term and (field == "name" or meta.has_field(field))
		}

	def filters(self, base_filters):
		if isinstance(base_filters, dict):
			base_filters = [
				[key, *value] if isinstance(value, list) else [key, "=", value]
				for key, value in base_filters.items()
			]
		return [*base_filters, *self.conditions]


def _choices(field):
	if field and field.fieldtype == "Select":
		return [value.strip() for value in (field.options or "").splitlines() if value.strip()]
	return []
