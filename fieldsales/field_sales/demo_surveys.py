import frappe
from frappe import _

from fieldsales.field_sales.activity_access import PLOT, require_owner
from fieldsales.field_sales.mobile_schema import REPORT


def _farm_filters(scope):
	return dict(scope, report_type="Demo Farm", review_status=["!=", "Rejected"])


def farm_options(scope, term):
	term = term.strip()[:80]
	search = {"subject": ["like", f"%{term}%"]} if term else None
	return [{"value": row.name, "label": row.subject} for row in frappe.get_all(
		REPORT, filters=_farm_filters(scope), or_filters=search, fields=["name", "subject"],
		order_by="subject asc, name asc", limit=30,
	)]


def require_survey_farm(scope, name):
	if not frappe.db.exists(REPORT, {"name": name, **_farm_filters(scope)}):
		frappe.throw(_("Choose a demo farm in your Field Sales scope."), frappe.PermissionError)


def survey_details(plot):
	scope = frappe._dict(company=plot.company, territory=plot.territory)
	farm_name = frappe.db.get_value(REPORT, {"name": plot.farm, **scope, "report_type": "Demo Farm"}, "subject")
	return {
		"plot": plot.name, "plot_name": plot.plot_name, "farm": plot.farm,
		"farm_name": farm_name or plot.farm, "current_boundary": plot.boundary,
		"area_acres": plot.area_acres, "revision": plot.boundary_revision or 0,
		"modified": str(plot.modified),
		"can_map": plot.owner == frappe.session.user and bool(
			frappe.db.exists(REPORT, {"name": plot.farm, **_farm_filters(scope)})),
	}


def update_survey_boundary(name, scope, expected_modified, boundary):
	from fieldsales.field_sales.demo_planning import save_measured_boundary

	plot = frappe.get_doc(PLOT, name, for_update=True)
	require_owner(plot, scope)
	require_survey_farm(scope, plot.farm)
	save_measured_boundary(plot, expected_modified, boundary)
	return survey_details(plot)
