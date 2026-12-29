"""Company and territory access for Field Activity documents."""

import frappe
from frappe import _

from fieldsales.field_sales.access import OFFICER, REVIEWER, get_assignment
from fieldsales.field_sales.report_access import _officer_scope

EVENT = "Field Sales Event"
EVIDENCE = "Field Sales Event Evidence"
PLOT = "Field Sales Demo Plot"
RECIPE = "Field Sales Demo Recipe"
CYCLE = "Field Sales Demo Cycle"
AGRONOMY = "Field Sales Agronomy Reviewer"
SCOPED = {EVENT, EVIDENCE, PLOT, RECIPE, CYCLE}


def activity_permission(doc, user=None, ptype=None):
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return True
	scope = _scope(user, roles)
	if not scope or doc.company != scope.company:
		return False
	if doc.doctype != RECIPE and doc.territory != scope.territory:
		return False
	if doc.doctype == EVIDENCE:
		return ptype in (None, "read", "select") and (
			doc.category != "Attendance Sheet" or doc.owner == user or _review_scope_matches(user, roles, scope)
		)
	if ptype in (None, "read", "select"):
		return doc.doctype != CYCLE or doc.assigned_officer == user or bool(roles & {REVIEWER, AGRONOMY})
	if doc.doctype == EVENT:
		return (ptype == "create" and OFFICER in roles and doc.owner == user) or (
			ptype in ("write", "create") and REVIEWER in roles
		)
	if doc.doctype == PLOT and ptype == "create" and OFFICER in roles and doc.owner == user:
		if doc.flags.fieldsales_plot_survey or not doc.farm:
			return True
	if doc.doctype == RECIPE:
		return ptype in ("write", "create") and AGRONOMY in roles
	return ptype in ("write", "create") and AGRONOMY in roles


def activity_query(doctype, user=None):
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return ""
	scope = _scope(user, roles)
	if not scope:
		return "1 = 0"
	table = f"`tab{doctype}`"
	escape = frappe.db.escape
	query = f"{table}.company = {escape(scope.company)}"
	if doctype != RECIPE:
		query += f" AND {table}.territory = {escape(scope.territory)}"
	if doctype == CYCLE and not roles & {REVIEWER, AGRONOMY}:
		query += f" AND {table}.assigned_officer = {escape(user)}"
	if doctype == EVIDENCE and not _review_scope_matches(user, roles, scope):
		query += f" AND ({table}.category != 'Attendance Sheet' OR {table}.owner = {escape(user)})"
	return query


def event_query(user=None):
	return activity_query(EVENT, user)


def evidence_query(user=None):
	return activity_query(EVIDENCE, user)


def plot_query(user=None):
	return activity_query(PLOT, user)


def cycle_query(user=None):
	return activity_query(CYCLE, user)


def recipe_query(user=None):
	return activity_query(RECIPE, user)


def require_owner(doc, scope):
	if (doc.company, doc.territory, doc.owner) != (scope.company, scope.territory, frappe.session.user):
		frappe.throw(_("Only the assigned record owner can perform this action."), frappe.PermissionError)
	doc.check_permission("read")


def can_configure_demo(doc, user=None):
	user = user or frappe.session.user
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return True
	scope = get_assignment(user) if AGRONOMY in roles else None
	return bool(scope and (doc.company, doc.territory) == (scope.company, scope.territory))


def require_demo_configuration(doc):
	if not can_configure_demo(doc):
		frappe.throw(_("Configure this demo record in Desk with Agronomy access."), frappe.PermissionError)


def validate_cycle_assignment(doc):
	if not doc.assigned_officer:
		frappe.throw(_("Assign a Product Placement Officer to the demo cycle."))
	scope = _officer_scope(doc.assigned_officer, set(frappe.get_roles(doc.assigned_officer)))
	if not scope or (doc.company, doc.territory) != (scope.company, scope.territory):
		frappe.throw(_("Choose an active Field Sales Officer assigned to this company and territory."))


def require_cycle_officer(doc, scope):
	if (doc.company, doc.territory, doc.assigned_officer) != (scope.company, scope.territory, frappe.session.user):
		frappe.throw(_("Only the assigned Product Placement Officer can perform this action."), frappe.PermissionError)
	doc.check_permission("read")


def validate_parent(doc, target, name, *, demo_farm=False, check_read=True):
	parent = frappe.get_doc(target, name)
	if (parent.company, parent.territory) != (doc.company, doc.territory) or (
		demo_farm and (parent.report_type != "Demo Farm" or parent.review_status == "Rejected")
	):
		frappe.throw(_("Choose a parent record from the same company and territory."), frappe.PermissionError)
	if check_read:
		parent.check_permission("read")
	return parent


def _review_scope_matches(user, roles, scope):
	return REVIEWER in roles and get_assignment(user) == scope


def _scope(user, roles):
	return _officer_scope(user, roles) or (get_assignment(user) if roles & {REVIEWER, AGRONOMY} else None)
