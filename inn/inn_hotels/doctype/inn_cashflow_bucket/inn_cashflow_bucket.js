// Copyright (c) 2026, PMM and contributors
// For license information, please see license.txt

frappe.ui.form.on("Inn Cashflow Bucket", {
	setup: function (frm) {
		const account_filter = function () {
			const filters = {};
			if (frm.doc.company) {
				filters.company = frm.doc.company;
			}
			return { filters: filters };
		};
		frm.set_query("account", "accounts", account_filter);
		frm.set_query("account", "excluded_accounts", account_filter);
	},
});
