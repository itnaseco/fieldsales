frappe.ui.form.on("Field Sales Demo Recipe", {
	setup(frm) {
		frm.set_query("fieldops_variety", () => ({
			filters: { crop: frm.doc.fieldops_crop || "" },
		}));
	},

	async refresh(frm) {
		const { message } = await frappe.call({
			method: "fieldsales.field_sales.demo_catalog.catalog_available",
			type: "GET",
		});
		const visible = Boolean(message?.available || frm.doc.fieldops_crop);
		if (visible) {
			frm.doc.fieldops_crop_doctype = "Crop";
			frm.doc.fieldops_variety_doctype = "Crop Variety";
		}
		frm.toggle_display(["fieldops_crop", "fieldops_variety"], visible);
	},

	fieldops_crop(frm) {
		if (frm.doc.fieldops_variety) {
			frm.set_value("fieldops_variety", "");
		}
	},
});
