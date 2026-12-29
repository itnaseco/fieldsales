import frappe
from frappe import _

from fieldsales.field_sales.activity_access import CYCLE, PLOT, require_owner
from fieldsales.field_sales.mobile_schema import REPORT


def survey_farm_filters(scope):
	return dict(scope, report_type="Demo Farm", review_status=["!=", "Rejected"])


def farm_options(scope, term, *, start=0, limit=30):
	term = term.strip()[:80]
	search = {"subject": ["like", f"%{term}%"]} if term else None
	return [{"value": row.name, "label": row.subject} for row in frappe.get_all(
		REPORT, filters=survey_farm_filters(scope), or_filters=search, fields=["name", "subject"],
		order_by="subject asc, name asc", limit=limit, start=start,
	)]


def require_survey_farm(scope, name):
	if not frappe.db.exists(REPORT, {"name": name, **survey_farm_filters(scope)}):
		frappe.throw(_("Choose a demo farm in your Field Sales scope."), frappe.PermissionError)


def survey_details(plot):
	scope = frappe._dict(company=plot.company, territory=plot.territory)
	legacy = frappe.db.get_value(
		REPORT, {"name": plot.farm, **survey_farm_filters(scope)},
		["subject", "contact_name", "location"], as_dict=True,
	) if plot.farm else None
	return {
		"plot": plot.name, "plot_name": plot.plot_name, "farm": plot.farm,
		"farm_name": legacy.subject if legacy else plot.plot_name,
		"host": plot.contact_name or (legacy.contact_name if legacy else None),
		"location": plot.location or (legacy.location if legacy else None),
		"current_boundary": plot.boundary, "area_acres": plot.area_acres,
		"revision": plot.boundary_revision or 0, "modified": str(plot.modified),
		"can_map": plot.owner == frappe.session.user and (not plot.farm or bool(legacy)),
	}


STAGE_LABELS = {
	"unmapped": "Unmapped", "ready": "Ready for planting", "draft": "Planning",
	"active": "Active", "completed": "Completed",
}


def plot_stages(plots, scope):
	"""Return plot-level state only. Cycle identities and details retain officer permissions."""
	stages = {plot.name: "ready" if (plot.area_m2 or 0) > 0 else "unmapped" for plot in plots}
	mapped = [name for name, stage in stages.items() if stage == "ready"]
	if not mapped:
		return stages
	priority = {"ready": 0, "completed": 1, "draft": 2, "active": 3}
	by_status = {"Approved": "active", "In Progress": "active", "Draft": "draft", "Closed": "completed"}
	for row in frappe.get_all(
		CYCLE, filters={**scope, "plot": ["in", mapped], "status": ["in", list(by_status)]},
		fields=["plot", "status"], distinct=True, order_by="plot asc",
	):
		stage = by_status[row.status]
		if priority[stage] > priority[stages[row.plot]]:
			stages[row.plot] = stage
	return stages


def plot_cycle_setup_stage(plot):
	scope = {"company": plot.company, "territory": plot.territory}
	return plot_stages([plot], scope)[plot.name]


def update_survey_boundary(name, scope, expected_modified, boundary):
	from fieldsales.field_sales.demo_planning import save_measured_boundary

	plot = frappe.get_doc(PLOT, name, for_update=True)
	require_owner(plot, scope)
	if plot.farm:
		require_survey_farm(scope, plot.farm)
	save_measured_boundary(plot, expected_modified, boundary)
	return survey_details(plot)
