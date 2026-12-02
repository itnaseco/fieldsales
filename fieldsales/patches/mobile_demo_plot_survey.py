import frappe

from fieldsales.field_sales.activity_access import PLOT
from fieldsales.field_sales.access import OFFICER


def execute():
	frappe.db.set_value("DocPerm", {
		"parent": PLOT, "role": OFFICER, "permlevel": 0,
	}, "create", 1, update_modified=False)
	frappe.clear_cache(doctype=PLOT)
