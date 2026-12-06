import frappe

from fieldsales.field_sales.delivery_routes import HISTORICAL_ROUTE, LEGACY_ROUTE_LABELS
from fieldsales.field_sales.mobile_schema import REPORT


def execute():
	report = frappe.qb.DocType(REPORT)
	(
		frappe.qb.update(report)
		.set(report.legacy_fulfillment_route, report.fulfillment_route)
		.set(report.fulfillment_route, HISTORICAL_ROUTE)
		.where((report.report_type == "Delivery Proof") & report.fulfillment_route.isin(LEGACY_ROUTE_LABELS))
	).run()
