// Copyright (c) 2026, PMM and contributors
// For license information, please see license.txt

frappe.ui.form.on("Inn Cashflow Settings", {
	setup: function (frm) {
		const account_query = function () {
			const filters = {};
			if (frm.doc.default_company) {
				filters.company = frm.doc.default_company;
			}
			return {
				query: "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_accounts",
				filters: filters,
			};
		};
		frm.set_query("pb1_reference_account", account_query);
		frm.set_query("service_charge_reference_account", account_query);
		frm.set_query("mode_of_payment", "non_cash_modes", function () {
			return {
				query: "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_modes_of_payment",
			};
		});
	},
});
