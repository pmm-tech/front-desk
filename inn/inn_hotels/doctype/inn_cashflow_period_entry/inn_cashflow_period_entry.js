// Copyright (c) 2026, PMM and contributors
// For license information, please see license.txt

function set_opening_autofill(frm, value, is_autofilled) {
	frm._setting_opening_autofill = true;
	const done = function () {
		frm._setting_opening_autofill = false;
		frm._opening_autofilled = is_autofilled;
	};
	const res = frm.set_value("opening_bank_cash", value);
	if (res && typeof res.then === "function") {
		res.then(done, done);
	} else {
		done();
	}
}

function fetch_period_defaults(frm, overwrite_opening) {
	if (!frm.doc.company || !frm.doc.fiscal_year || !frm.doc.month) {
		if (overwrite_opening && frm._opening_autofilled) {
			set_opening_autofill(frm, null, false);
		}
		return;
	}
	const month_int = cint(frm.doc.month);
	if (month_int < 1 || month_int > 12) {
		return;
	}

	frappe.call({
		method: "inn.inn_hotels.doctype.inn_cashflow_period_entry.inn_cashflow_period_entry.get_period_defaults",
		args: {
			company: frm.doc.company,
			fiscal_year: frm.doc.fiscal_year,
			month: month_int,
			exclude_name: frm.is_new() ? null : frm.doc.name,
		},
		callback: function (r) {
			if (!r.message) {
				return;
			}
			const data = r.message;
			frm.set_value("period_start", data.period_start);
			frm.set_value("period_end", data.period_end);
			frm.set_value("accrued_pb1_reference", data.accrued_pb1_reference);
			frm.set_value("accrued_service_charge_reference", data.accrued_service_charge_reference);

			if (!overwrite_opening) {
				return;
			}

			const has_prior_closed =
				data.opening_bank_cash !== null && data.opening_bank_cash !== undefined;
			const can_autofill = !frm._opening_manually_edited;

			if (has_prior_closed && can_autofill) {
				set_opening_autofill(frm, data.opening_bank_cash, true);
				if (data.previous_period_entry) {
					frappe.show_alert({
						message: __("Opening Bank & Cash carried from closed period {0}.", [
							data.previous_period_entry,
						]),
						indicator: "blue",
					});
				}
			} else if (!has_prior_closed && frm._opening_autofilled) {
				// Clear previously auto-carried balance when switching to a period with no prior Closed entry
				set_opening_autofill(frm, null, false);
			}
		},
	});
}

frappe.ui.form.on("Inn Cashflow Period Entry", {
	setup: function (frm) {
		frm.set_query("fiscal_year", function () {
			return {
				query: "inn.inn_hotels.doctype.inn_cashflow_settings.inn_cashflow_settings.search_cashflow_fiscal_years",
			};
		});
		frm.set_query("bucket", "manual_lines", function () {
			const filters = { is_active: 1 };
			if (frm.doc.company) {
				filters.company = ["in", ["", frm.doc.company]];
			}
			return { filters: filters };
		});
	},

	onload: function (frm) {
		frm._opening_autofilled = false;
		frm._opening_manually_edited = false;
		frm._setting_opening_autofill = false;
		if (frm.is_new() && !frm.doc.company) {
			frappe.db
				.get_single_value("Inn Cashflow Settings", "default_company")
				.then(function (default_company) {
					const company = default_company || frappe.defaults.get_user_default("Company");
					if (company) {
						frm.set_value("company", company);
					}
				});
		}
	},

	refresh: function (frm) {
		if (!frm.is_new()) {
			frm.add_custom_button(__("Refresh Accrued References"), function () {
				fetch_period_defaults(frm, false);
			});
		}
	},

	opening_bank_cash: function (frm) {
		if (!frm._setting_opening_autofill) {
			frm._opening_autofilled = false;
			frm._opening_manually_edited = true;
		}
	},

	company: function (frm) {
		fetch_period_defaults(frm, frm.is_new());
	},

	fiscal_year: function (frm) {
		fetch_period_defaults(frm, frm.is_new());
	},

	month: function (frm) {
		fetch_period_defaults(frm, frm.is_new());
	},
});
