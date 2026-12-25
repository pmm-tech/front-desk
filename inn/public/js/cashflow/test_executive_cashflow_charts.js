/* Copyright (c) 2026, PMM and contributors.
 * Standalone Node tests for the pure chart model in executive_cashflow_charts.js.
 * Run: node inn/public/js/cashflow/test_executive_cashflow_charts.js
 */
const assert = require("assert");
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const source = fs.readFileSync(
	path.join(__dirname, "executive_cashflow_charts.js"),
	"utf8"
);
const sandbox = {};
sandbox.window = sandbox;
sandbox.self = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox, {
	filename: "executive_cashflow_charts.js",
});
const charts = sandbox.inn.cashflow.charts;

function makePayload(overrides) {
	const recon = Object.assign(
		{
			has_opening_anchor: true,
			opening_balance: 2500000000,
			total_cash_available: 2620000000,
			expected_sisa_saldo: 1620000000,
			is_deficit: false,
		},
		(overrides && overrides.reconciliation) || {}
	);
	return {
		reconciliation: recon,
		outflows: {
			buckets: (overrides && overrides.buckets) || [
				{
					bucket_name: "Salary & Payroll",
					total_amount: 500000000,
					color_hex: "#4F46E5",
				},
				{
					bucket_name: "Utilities & Building",
					total_amount: 500000000,
					color_hex: "#0EA5E9",
				},
			],
		},
	};
}

// Normal state: total funds are known, so the donut keeps TOTAL DANA and Sisa.
{
	const model = charts.buildDonutModel(makePayload());
	assert.strictEqual(model.missingOpening, false);
	assert.strictEqual(model.isDeficit, false);
	assert.strictEqual(model.label, "TOTAL DANA");
	assert.strictEqual(model.title, "Pembagian TOTAL Dana");
	assert.strictEqual(model.chipText, "100%");
	assert.strictEqual(model.total, 2620000000);
	assert.strictEqual(model.legend.length, 3);
	assert.strictEqual(model.legend[2].isSisa, true);
	assert.strictEqual(model.legend[2].pct.toFixed(1), "61.8");
}

// Missing opening anchor: no total funds denominator, so show an outflow-only
// breakdown labelled TOTAL PENGELUARAN and a "—" chip (no 100% TOTAL DANA).
{
	const payload = makePayload({
		reconciliation: {
			has_opening_anchor: false,
			opening_balance: null,
			total_cash_available: null,
			expected_sisa_saldo: null,
		},
	});
	const model = charts.buildDonutModel(payload);
	assert.strictEqual(model.missingOpening, true);
	assert.strictEqual(model.label, "TOTAL PENGELUARAN");
	assert.strictEqual(model.title, "Pembagian Total Pengeluaran");
	assert.strictEqual(model.chipText, "—");
	assert.strictEqual(model.total, 1000000000);
	assert.strictEqual(model.slices.length, 2);
	assert.strictEqual(model.legend.length, 2);
	assert.ok(model.legend.every((item) => item.isSisa === false));
	assert.strictEqual(model.slices.reduce((sum, s) => sum + s.pct, 0), 100);
	assert.ok(model.subtitle.includes("Saldo awal belum tersedia"));
}

// Deficit with a valid opening anchor: keeps TOTAL PENGELUARAN denominator,
// 100% chip and the red negative Sisa legend row.
{
	const payload = makePayload({
		reconciliation: {
			opening_balance: 100000000,
			total_cash_available: 300000000,
			expected_sisa_saldo: -700000000,
		},
	});
	const model = charts.buildDonutModel(payload);
	assert.strictEqual(model.missingOpening, false);
	assert.strictEqual(model.isDeficit, true);
	assert.strictEqual(model.label, "TOTAL PENGELUARAN");
	assert.strictEqual(model.chipText, "100%");
	assert.strictEqual(model.total, 1000000000);
	assert.strictEqual(model.legend[2].isDeficit, true);
	assert.strictEqual(model.legend[2].pct, null);
}

console.log("executive_cashflow_charts tests OK");
