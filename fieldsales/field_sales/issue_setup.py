"""App-owned extensions for the native ERPNext Issue."""
import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.permissions import add_permission, update_permission_property

from fieldsales.field_sales.access import OFFICER, QUALITY_REVIEWER

CATEGORIES = (
	"Weevil Infestation", "Poor Germination", "Damaged Packaging", "Incorrect Label",
	"Service or Delivery", "Varietal Impurity", "Suspected Counterfeit", "Short Delivery",
	"Delayed Delivery", "Incorrect Product", "Payment Discrepancy", "Pricing Dispute", "Other",
)


def issue_fields():
	fields = []

	def add(key, label, kind="Data", options=None, **extra):
		fields.append({
			"fieldname": "custom_fs_" + key, "label": label, "fieldtype": kind,
			"insert_after": fields[-1]["fieldname"] if fields else "description",
			"options": options, "no_copy": 1, **extra,
		})

	add("complaint", "Field Sales Complaint", "Check", default="0", in_standard_filter=1)
	add("details", "Field Sales Details", "Section Break", depends_on="eval:doc.custom_fs_complaint")
	add("category", "Complaint category", "Select", "\n" + "\n".join(CATEGORIES), in_standard_filter=1)
	add("territory", "Field territory", "Link", "Territory")
	add("officer", "Reporting user", "Link", "User", read_only=1)
	add("employee", "Product Placement Officer", "Link", "Employee", read_only=1)
	add("reported_at", "Reported at (UTC)", "Datetime", read_only=1)
	add("outlet", "Customer outlet", "Link", "Address")
	add("intake", "Original intake", "Link", "Field Sales Customer Intake", read_only=1)
	add("column", "", "Column Break")
	add("reporter_name", "Reporter name")
	add("reporter_phone", "Reporter phone")
	add("dealer_reference", "Dealer or receipt reference")
	add("batch_reference", "Reported batch or lot")
	add("location", "Complaint location", "Geolocation", read_only=1)
	add("accuracy_m", "GPS accuracy (m)", "Float", read_only=1)
	add("products_section", "Affected products and investigation", "Section Break",
		depends_on="eval:doc.custom_fs_complaint")
	add("products", "Affected products", "Table", "Field Sales Affected Product")
	add("findings", "Investigation findings", "Text Editor")
	add("remedy", "Recommended remedy", "Select",
		"\nTechnical Advice\nReplacement\nRefund\nRejected\nOther")
	add("external_id", "Field capture ID", unique=1, read_only=1, hidden=1)
	add("legacy_review", "Original field review", "Long Text", read_only=1,
		depends_on="eval:doc.custom_fs_complaint && doc.custom_fs_legacy_review")
	add("end", "", "Section Break", hidden=1)
	return fields


def setup():
	create_custom_fields({"Issue": issue_fields()}, update=True)
	# Keep all existing native and site-specific grants. The hooks restrict these two roles.
	for role in (OFFICER, QUALITY_REVIEWER):
		if not frappe.db.exists("Role", role):
			continue
		if not frappe.db.exists("Custom DocPerm", {"parent": "Issue", "role": role, "permlevel": 0}):
			add_permission("Issue", role)
			if role == QUALITY_REVIEWER:
				update_permission_property("Issue", role, 0, "write", 1)
	frappe.clear_cache(doctype="Issue")
