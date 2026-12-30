"""Transfer field complaints before Frappe retires the obsolete DocType metadata."""
import json

import frappe
from frappe import _

from fieldsales.field_sales.customer_issues import field_values, insert_issue
from fieldsales.field_sales.issue_setup import setup

LEGACY = "Field Sales Complaint"
RECEIPT = "Field Sales Sync Receipt"


def execute():
	setup()
	if frappe.db.exists("DocType", LEGACY):
		migrate_rows(frappe.get_all(LEGACY, fields=["*"], order_by="creation asc"))


def migrate_rows(rows):
	# Check all references before writing. Never guess which of two reports owns a case.
	seen = set()
	for row in rows:
		if not row.external_id or row.name != row.external_id:
			frappe.throw(_("Invalid legacy complaint identity for {0}.").format(row.name))
		if row.support_issue:
			issue = frappe.db.get_value("Issue", row.support_issue,
				["company", "customer", "custom_fs_external_id", "custom_fs_complaint"], as_dict=True)
			if (not issue or row.support_issue in seen or issue.company != row.company
				or (row.customer and issue.customer != row.customer)
				or (issue.custom_fs_complaint and issue.custom_fs_external_id != row.external_id)):
				frappe.throw(_("Resolve the conflicting support link for {0} before migration.").format(row.name))
			seen.add(row.support_issue)
		existing = frappe.db.get_value("Issue", {"custom_fs_external_id": row.external_id},
			["name", "company", "custom_fs_territory", "custom_fs_officer", "custom_fs_complaint"], as_dict=True)
		if existing and (not existing.custom_fs_complaint or existing.company != row.company
			or existing.custom_fs_territory != row.territory or existing.custom_fs_officer != row.owner
			or (row.support_issue and existing.name != row.support_issue)):
			frappe.throw(_("Resolve the duplicate complaint ID for {0}.").format(row.name))

	for row in rows:
		scope = frappe._dict(company=row.company, territory=row.territory)
		target = frappe.db.get_value("Issue", {"custom_fs_external_id": row.external_id}, "name")
		history = json.dumps({key: row.get(key) for key in (
			"name", "owner", "creation", "modified", "modified_by", "review_status", "review_notes",
			"description", "support_issue",
		)}, default=str, ensure_ascii=False)
		if not target and row.support_issue:
			target = row.support_issue
			# Retain the linked ticket's status, SLA, conversation, owner and resolution.
			frappe.db.set_value("Issue", target, {
				**field_values(scope, row.owner, row.external_id, row), "custom_fs_legacy_review": history,
			})
		elif not target:
			status = {"Resolved": "Resolved", "Rejected": "Closed"}.get(row.review_status, "Open")
			issue = insert_issue(scope, row.owner, row.external_id, row, history={
				"custom_fs_legacy_review": history, "status": status,
				"custom_fs_remedy": "Rejected" if row.review_status == "Rejected" else None,
			})
			target = issue.name
		for dt, type_field, name_field in (
			(RECEIPT, "target_type", "target_name"), ("File", "attached_to_doctype", "attached_to_name"),
			("Comment", "reference_doctype", "reference_name"), ("Communication", "reference_doctype", "reference_name"),
			("ToDo", "reference_type", "reference_name"),
		):
			filters = {type_field: LEGACY, name_field: row.name}
			frappe.db.set_value(dt, filters, {type_field: "Issue", name_field: target}, update_modified=False)
		if not frappe.db.exists("Issue", {"name": target, "custom_fs_external_id": row.external_id}):
			frappe.throw(_("Could not verify the migrated complaint {0}.").format(row.name))
