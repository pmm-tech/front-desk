// Copyright (c) 2026, PMM and contributors
// For license information, please see license.txt

frappe.ui.form.on("Inn Cashflow Bucket", {
	setup: function (frm) {
		const account_query = function () {
			const filters = {};
			if (frm.doc.company) {
				filters.company = frm.doc.company;
			}
			return {
				query: "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_accounts",
				filters: filters,
			};
		};
		frm.set_query("account", "accounts", account_query);
		frm.set_query("account", "excluded_accounts", account_query);
	},
});
