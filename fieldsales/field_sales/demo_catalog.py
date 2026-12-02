import frappe
from frappe import _


CROP = "Crop"
VARIETY = "Crop Variety"


@frappe.whitelist(methods=["GET"])
def catalog_available():
	return {"available": all(
		frappe.db.exists("DocType", doctype) and frappe.has_permission(doctype, "read")
		for doctype in (CROP, VARIETY)
	)}


def apply_fieldops_catalog(recipe, previous):
	crop = recipe.fieldops_crop
	variety = recipe.fieldops_variety
	if not (crop or variety):
		recipe.fieldops_crop_doctype = recipe.fieldops_variety_doctype = None
		if not (recipe.crop and recipe.variety):
			frappe.throw(_("Enter a crop and variety or select both FieldOps records."))
		return
	if not (crop and variety):
		frappe.throw(_("Select both the FieldOps crop and its variety."))
	recipe.fieldops_crop_doctype = CROP
	recipe.fieldops_variety_doctype = VARIETY
	if previous and (previous.fieldops_crop, previous.fieldops_variety) == (crop, variety):
		recipe.crop, recipe.variety = previous.crop, previous.variety
		return
	if not catalog_available()["available"]:
		frappe.throw(_("The FieldOps crop and variety catalog must be installed and readable."))
	crop_doc = frappe.get_doc(CROP, crop)
	variety_doc = frappe.get_doc(VARIETY, variety)
	crop_doc.check_permission("read")
	variety_doc.check_permission("read")
	if variety_doc.crop != crop_doc.name:
		frappe.throw(_("The selected FieldOps variety belongs to a different crop."))
	recipe.crop, recipe.variety = crop_doc.crop_name, variety_doc.variety_name
