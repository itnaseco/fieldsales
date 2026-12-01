import frappe

from fieldsales.field_sales.activity_access import AGRONOMY, CYCLE, PLOT
from fieldsales.field_sales.access import OFFICER
from fieldsales.field_sales.mobile_schema import REPORT
from fieldsales.field_sales.report_access import _officer_scope


def execute():
	for doctype in (CYCLE, PLOT):
		frappe.db.set_value("DocPerm", {
			"parent": doctype, "role": OFFICER, "permlevel": 0,
		}, "create", 0, update_modified=False)
	for role in ("System Manager", AGRONOMY):
		frappe.db.set_value("DocPerm", {
			"parent": REPORT, "role": role, "permlevel": 0,
		}, {"create": 1, "write": 1}, update_modified=False)
	for doctype in (REPORT, CYCLE, PLOT):
		frappe.clear_cache(doctype=doctype)

	for row in frappe.get_all(CYCLE, filters={"assigned_officer": ["is", "not set"]},
		fields=["name", "owner", "company", "territory"]):
		scope = _officer_scope(row.owner, set(frappe.get_roles(row.owner)))
		if scope and (scope.company, scope.territory) == (row.company, row.territory):
			frappe.db.set_value(CYCLE, row.name, "assigned_officer", row.owner, update_modified=False)
