from collections import defaultdict

import frappe
from frappe.model import get_permitted_fields

from fieldsales.field_sales.mobile_location import ADDRESS_LOCATION, outlet_gps_point
from fieldsales.field_sales.mobile_scope import customer_filters


def outlet_distance_targets(kind, names, scope, policy):
	if kind not in ("customers", "outlets") or not names:
		return {}
	points = {name: {"distance_target": None} for name in names}
	if not frappe.has_permission("Address", "read"):
		return points
	fields = get_permitted_fields("Address")
	if ADDRESS_LOCATION not in fields or kind == "customers" and "is_shipping_address" not in fields:
		return points
	links = frappe.get_all("Dynamic Link", filters={
		"parenttype": "Address", "parentfield": "links", "link_doctype": "Customer",
		("link_name" if kind == "customers" else "parent"): ["in", names],
	}, fields=["parent", "link_name"])
	if kind == "outlets":
		links = _visible_customer_links(links, scope, policy)
	if not links:
		return points
	addresses = frappe.get_list("Address", filters={
		"name": ["in", sorted({link.parent for link in links})],
		"disabled": 0,
		**({"is_shipping_address": 1} if kind == "customers" else {}),
	}, fields=["name", ADDRESS_LOCATION], limit=0)
	location_by_address = {row.name: outlet_gps_point(row.get(ADDRESS_LOCATION)) for row in addresses}
	if kind == "outlets":
		for name, pin in location_by_address.items():
			points[name]["distance_target"] = pin
	else:
		defaults = defaultdict(set)
		for link in links:
			if link.parent in location_by_address:
				defaults[link.link_name].add(link.parent)
		for customer, outlets in defaults.items():
			if len(outlets) == 1:
				points[customer]["distance_target"] = location_by_address[next(iter(outlets))]
	return points


def _visible_customer_links(links, scope, policy):
	if not links or not frappe.has_permission("Customer", "read"):
		return []
	customers = set(frappe.get_list("Customer", filters={
		**customer_filters(scope, policy),
		"name": ["in", sorted({link.link_name for link in links})],
	}, pluck="name", limit=0))
	return [link for link in links if link.link_name in customers]
