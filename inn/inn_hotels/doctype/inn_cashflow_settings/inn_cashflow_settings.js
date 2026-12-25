// Copyright (c) 2026, PMM and contributors
// For license information, please see license.txt

frappe.ui.form.on("Inn Cashflow Settings", {
	setup: function (frm) {
		const account_filter = function () {
			const filters = {};
			if (frm.doc.default_company) {
				filters.company = frm.doc.default_company;
			}
			return { filters: filters };
		};
		frm.set_query("pb1_reference_account", account_filter);
		frm.set_query("service_charge_reference_account", account_filter);
	},
});
