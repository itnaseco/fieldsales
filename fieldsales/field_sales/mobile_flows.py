from fieldsales.field_sales.mobile_outlets import can_set_preferred_outlet, can_update_outlet_gps
from fieldsales.field_sales.mobile_schema import RECORDS
from fieldsales.field_sales.mobile_scope import can_create


CAPTURE_ACTIONS = {"visits", "complaints"}
HANDOVER_FIELDS = ("warehouse", "item", "uom", "batch")


def record_flows(details, kind, doc, customer_context):
	flows = _RecordFlows(details)
	customer, outlet = flows.customer_and_outlet(kind, doc, customer_context)
	customer_values = {"customer": customer.name} if customer else {}
	outlet_values = {**customer_values, "outlet": outlet.name} if outlet else customer_values
	source_label = " · ".join(part for part in (
		customer.get("customer_name") if customer else None,
		outlet.get("address_title") if outlet else None,
	) if part)

	if kind in ("customers", "outlets") and customer:
		flows.customer_actions(kind, customer, outlet, source_label)
	if kind == "orders" and customer:
		values = {**customer_values, "sales_order": doc.name}
		flows.action("collections", values)
		flows.action("deliveries", {**outlet_values, "sales_order": doc.name})
	elif kind == "deliveries" and customer and doc.get("delivery_note"):
		values = {**outlet_values, **_present(doc, ("delivery_note", "item", "batch", "uom"))}
		flows.action("returns", values)
	elif kind == "field_events":
		flows.action("event_participations", {"field_event": doc.name})
	elif kind == "demo_farms" and doc.get("review_status") != "Rejected":
		flows.action("demo_plots", {"farm": doc.name})
		flows.action("demo_observations", {"related_report": doc.name})
	elif kind == "demo_plots":
		flows.action("demo_cycles", {"plot": doc.name})
	elif kind == "demo_cycles" and doc.get("status") in ("Approved", "In Progress", "Closed"):
		import frappe

		farm = frappe.db.get_value("Field Sales Demo Plot", doc.plot, "farm")
		active = next((row for row in doc.stages if not row.completed_on), None)
		stage = active or (doc.stages[-1] if doc.stages else None)
		flows.action("demo_observations", {"related_report": farm, "demo_cycle": doc.name,
			"milestone": stage.stage_name if stage else None})
	elif kind == "stock":
		values = {"warehouse": doc.warehouse, "item": doc.item_code, "uom": doc.get("stock_uom")}
		flows.action("stock_counts", values)
		flows.action("stock_handovers", values)
	elif kind == "stock_handovers":
		flows.action("stock_counts", _present(doc, HANDOVER_FIELDS))
	elif kind == "attendance" and doc.get("attendance_date"):
		day = str(doc.get("attendance_date"))
		flows.action("attendance_requests", {"from_date": day, "to_date": day})

	if kind == "visits" and customer:
		flows.action("complaints", outlet_values, source_label)
	result = {"actions": flows.actions}
	if kind == "outlets" and outlet:
		if can_set_preferred_outlet(outlet, customer.name):
			result["default_outlet_customer"] = customer.name
		if can_update_outlet_gps(outlet, customer.name):
			result["outlet_gps_customer"] = customer.name
	return result


class _RecordFlows:
	def __init__(self, details):
		self.details = details
		self.actions = []

	def customer_and_outlet(self, kind, doc, customer_context):
		if kind == "customers":
			return doc, None
		if kind in ("contacts", "outlets"):
			rows = self.details.customers(doc, customer_context)
			customer = rows[0] if len(rows) == 1 else None
			return customer, doc if kind == "outlets" and customer else None
		customer_name = doc.get("customer") or doc.get("linked_customer")
		customer = self.details.document("customers", customer_name)
		address = doc.get("outlet") or doc.get("shipping_address_name") or doc.get("linked_address")
		outlet = self.details.document("outlets", address, customer.name) if customer else None
		return customer, outlet

	def customer_actions(self, kind, customer, outlet, source_label):
		values = {"customer": customer.name}
		order = {**values, **({"shipping_address_name": outlet.name} if outlet else {})}
		self.action("orders", order)
		if kind == "customers":
			for related in ("outlets", "contacts", "collections"):
				self.action(related, values)
		capture = {**values, **({"outlet": outlet.name} if outlet else {})}
		for related in ("visits", "complaints"):
			self.action(related, capture, source_label)

	def action(self, kind, values, source_label=None):
		if kind in CAPTURE_ACTIONS or can_create(RECORDS[kind], self.details.scope):
			self.actions.append({
				"kind": kind, "values": {key: value for key, value in values.items() if value is not None},
				**({"source_label": source_label} if source_label else {}),
			})


def _present(doc, fields):
	return {key: value for key in fields if (value := doc.get(key)) is not None and value != ""}
