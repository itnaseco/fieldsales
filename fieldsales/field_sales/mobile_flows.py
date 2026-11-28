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

	if kind in ("customers", "outlets", "contacts") and customer:
		flows.customer_actions(kind, customer, outlet, source_label)
	if kind == "customers":
		flows.customer_records(doc.name)
	elif kind == "outlets" and outlet:
		flows.related("orders", {"customer": customer.name, "customer_address": outlet.name})
		flows.related("visits", outlet_values)
		flows.related("complaints", outlet_values)
	elif kind == "orders" and customer:
		values = {**customer_values, "sales_order": doc.name}
		flows.action("bank_evidence", values)
		flows.action("collections", values)
		flows.action("deliveries", {**outlet_values, "sales_order": doc.name})
		for related in ("bank_evidence", "collections", "deliveries"):
			flows.related(related, {"sales_order": doc.name})
	elif kind == "deliveries" and customer and doc.get("delivery_note"):
		values = {**outlet_values, **_present(doc, ("delivery_note", "item", "batch", "uom"))}
		flows.action("returns", values)
		flows.related("returns", {"delivery_note": doc.get("delivery_note")})
	elif kind == "demo_farms":
		if doc.get("review_status") != "Rejected":
			flows.action("demo_observations", {"related_report": doc.name})
		flows.related("demo_observations", {"related_report": doc.name})
	elif kind == "stock":
		values = {"warehouse": doc.warehouse, "item": doc.item_code, "uom": doc.get("stock_uom")}
		flows.action("stock_counts", values)
		flows.action("stock_handovers", values)
		for related in ("stock_counts", "stock_handovers"):
			flows.related(related, {"warehouse": doc.warehouse, "item": doc.item_code})
	elif kind == "stock_handovers":
		flows.action("stock_counts", _present(doc, HANDOVER_FIELDS))
	elif kind == "attendance" and doc.get("attendance_date"):
		day = str(doc.get("attendance_date"))
		flows.action("attendance_requests", {"from_date": day, "to_date": day})

	if kind in ("customer_intakes", "visits"):
		flows.capture_actions(kind, doc, outlet_values, source_label)
	if kind in ("stock_handovers", "stock_counts") and doc.get("warehouse") and doc.get("item"):
		flows.related("stock", {"warehouse": doc.warehouse, "item_code": doc.item})
	if kind == "demo_observations":
		flows.link("demo_farms", doc.get("related_report"))
	if kind != "orders":
		flows.link("orders", doc.get("sales_order"))
	if kind != "customer_intakes":
		flows.link("customer_intakes", doc.get("customer_intake"))
	if kind not in ("customers", "contacts", "outlets") and customer:
		flows.link("customers", customer.name)
	if kind != "outlets" and outlet:
		flows.link("outlets", outlet.name, customer.name)

	return {"actions": flows.actions, "related": list(flows.links.values())}


class _RecordFlows:
	def __init__(self, details):
		self.details = details
		self.actions = []
		self.links = {}

	def customer_and_outlet(self, kind, doc, customer_context):
		if kind == "customers":
			return doc, None
		if kind in ("contacts", "outlets"):
			rows = self.details.customers(doc, customer_context)
			self._add_links(self.details.references("customers", rows))
			customer = rows[0] if len(rows) == 1 else None
			return customer, doc if kind == "outlets" and customer else None
		customer_name = doc.get("customer") or doc.get("linked_customer")
		customer = self.details.document("customers", customer_name)
		address = doc.get("outlet") or doc.get("customer_address") or doc.get("linked_address")
		outlet = self.details.document("outlets", address, customer.name) if customer else None
		return customer, outlet

	def customer_actions(self, kind, customer, outlet, source_label):
		values = {"customer": customer.name}
		order = {**values, **({"customer_address": outlet.name} if outlet else {})}
		self.action("orders", order)
		if kind == "customers":
			for related in ("outlets", "contacts", "collections"):
				self.action(related, values)
		capture = {**values, **({"outlet": outlet.name} if outlet else {})}
		for related in ("visits", "complaints"):
			self.action(related, capture, source_label)

	def customer_records(self, customer):
		for related in ("outlets", "contacts"):
			rows = self.details.linked_master_rows(related, customer)
			self._add_links(self.details.references(related, rows, customer))
		for related in ("orders", "visits", "complaints"):
			self.related(related, {"customer": customer})

	def capture_actions(self, kind, doc, values, source_label):
		if not values:
			intake = doc.name if kind == "customer_intakes" else doc.get("customer_intake")
			source = self.details.document("customer_intakes", intake)
			if source and source.get("review_status") != "Rejected":
				values = {"customer_intake": source.name}
				source_label = source.get("customer_name") or source.name
		if values:
			if kind == "customer_intakes":
				self.action("visits", values, source_label)
			self.action("complaints", values, source_label)

	def action(self, kind, values, source_label=None):
		if kind in CAPTURE_ACTIONS or can_create(RECORDS[kind], self.details.scope):
			self.actions.append({
				"kind": kind, "values": {key: value for key, value in values.items() if value is not None},
				**({"source_label": source_label} if source_label else {}),
			})

	def related(self, kind, filters):
		self._add_links(self.details.references(kind, self.details.find_rows(kind, filters)))

	def link(self, kind, name, customer=None):
		doc = self.details.document(kind, name, customer)
		if doc:
			self._add_links(self.details.references(kind, [doc], customer))

	def _add_links(self, references):
		for ref in references:
			self.links[(ref["kind"], ref["name"])] = ref


def _present(doc, fields):
	return {key: value for key in fields if (value := doc.get(key)) is not None and value != ""}
