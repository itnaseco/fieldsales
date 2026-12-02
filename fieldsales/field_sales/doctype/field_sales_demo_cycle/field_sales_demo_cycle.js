frappe.ui.form.on("Field Sales Demo Cycle", {
	setup(frm) {
		frm.set_query("plot", () => ({
			filters: {
				area_m2: [">", 0],
				...(frm.doc.company ? { company: frm.doc.company } : {}),
				...(frm.doc.territory ? { territory: frm.doc.territory } : {}),
			},
		}));
		frm.set_query("recipe", () => ({
			filters: {
				approved: 1,
				...(frm.doc.company ? { company: frm.doc.company } : {}),
				...(frm.doc.planting_date ? { effective_from: ["<=", frm.doc.planting_date] } : {}),
			},
		}));
	},
});
