import frappe
from frappe import _
from frappe.contacts.doctype.address.address import update_preferred_address

from fieldsales.field_sales.access import PILOT
from fieldsales.field_sales.customers import check_customer, check_outlet
from fieldsales.field_sales.mobile_location import ADDRESS_LOCATION, can_capture_outlet_gps, encode_outlet_gps


def apply_first_outlet_default(doc, customer, address_type):
	if address_type == "Billing":
		return
	_lock_customer(customer)
	doc.is_shipping_address = not _preferred_outlets(customer)


def can_set_preferred_outlet(doc, customer):
	return (
		not doc.is_shipping_address
		and _linked_only_to(doc, customer)
		and doc.has_permission("write")
		and _can_write_preference(doc)
	)


def set_preferred_outlet(customer, outlet, scope, policy, expected_modified=None):
	check_customer(None if policy == PILOT else scope.territory, customer)
	_lock_customer(customer)
	check_outlet(customer, outlet)
	doc = frappe.get_doc("Address", outlet, for_update=True)
	doc.check_permission("write")
	if not _can_write_preference(doc):
		frappe.throw(_("Your account cannot change the preferred shipping address."), frappe.PermissionError)
	current = _preferred_outlets(customer)
	if current == {outlet}:
		return
	if expected_modified and str(doc.modified) != expected_modified:
		frappe.throw(_("Outlet changed. Refresh before changing the default."))
	if not _linked_only_to(doc, customer):
		frappe.throw(_("This outlet is shared. Choose an address linked only to this customer."))
	for name in sorted(current - {outlet}):
		previous = frappe.get_doc("Address", name, for_update=True)
		if not _linked_only_to(previous, customer):
			frappe.throw(_("The current default is shared. Ask an administrator to update its links first."))
	for name in sorted(current - {outlet}):
		update_preferred_address(name, "is_shipping_address")
	doc.db_set("is_shipping_address", 1)


def can_update_outlet_gps(doc, customer):
	return (
		not doc.disabled
		and _linked_only_to(doc, customer)
		and doc.has_permission("write")
		and can_capture_outlet_gps(doc)
	)


def update_outlet_gps(customer, outlet, expected_modified, coordinates, scope, policy):
	check_customer(None if policy == PILOT else scope.territory, customer)
	check_outlet(customer, outlet)
	doc = frappe.get_doc("Address", outlet, for_update=True)
	if not can_update_outlet_gps(doc, customer):
		frappe.throw(_("Your account cannot change GPS on this outlet."), frappe.PermissionError)
	location = encode_outlet_gps(doc, coordinates)
	if doc.get(ADDRESS_LOCATION) == location:
		return
	if str(doc.modified) != expected_modified:
		frappe.throw(_("This outlet has changed. Reopen its details before saving the location."))
	doc.db_set(ADDRESS_LOCATION, location)


def _can_write_preference(doc):
	field = doc.meta.get_field("is_shipping_address")
	return not field.permlevel or doc.has_permlevel_access_to(field.fieldname, field, "write")


def _lock_customer(customer):
	frappe.db.get_value("Customer", customer, "name", for_update=True)


def _preferred_outlets(customer):
	address = frappe.qb.DocType("Address")
	link = frappe.qb.DocType("Dynamic Link")
	rows = (
		frappe.qb.from_(address).join(link).on(link.parent == address.name)
		.select(address.name)
		.where(
			(link.parenttype == "Address") & (link.parentfield == "links")
			& (link.link_doctype == "Customer") & (link.link_name == customer)
			& (address.disabled == 0) & (address.is_shipping_address == 1)
		)
		.for_update().run()
	)
	return {name for (name,) in rows}


def _linked_only_to(doc, customer):
	return {(link.link_doctype, link.link_name) for link in doc.links} == {("Customer", customer)}
