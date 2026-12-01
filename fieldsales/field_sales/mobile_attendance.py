from calendar import monthrange
import re

import frappe
from frappe import _
from frappe.utils import nowdate

from fieldsales.field_sales.mobile_scope import own_employee


def attendance_month(month, scope):
	if not re.fullmatch(r"(19[0-9]{2}|20[0-9]{2}|2100)-(0[1-9]|1[0-2])", month):
		frappe.throw(_("Choose a valid attendance month."))
	if not frappe.has_permission("Attendance", "read"):
		frappe.throw(_("Your account does not have permission to view Attendance."), frappe.PermissionError)
	employee = own_employee(scope)
	if not employee:
		frappe.throw(_("Link your account to one active Employee in this company to view attendance."))
	year, number = map(int, month.split("-"))
	last_day = monthrange(year, number)[1]
	rows = frappe.get_list(
		"Attendance",
		filters={
			"employee": employee.name, "company": scope.company, "docstatus": 1,
			"attendance_date": ["between", [f"{month}-01", f"{month}-{last_day}"]],
		},
		fields=["name", "attendance_date", "status", "shift"],
		order_by="attendance_date asc, shift asc, name asc", limit=0,
	)
	return {
		"month": month, "today": nowdate(),
		"rows": [{"name": row.name, "date": str(row.attendance_date),
			"status": row.status, "shift": row.shift} for row in rows],
	}
