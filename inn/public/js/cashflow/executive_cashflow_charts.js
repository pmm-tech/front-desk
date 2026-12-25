/* Copyright (c) 2026, PMM and contributors.
 * Inline SVG chart builders for the Executive Cashflow page.
 * No third-party chart library: the page and the printable/exportable payload
 * can both be rendered from the same data shapes.
 */
(function () {
	"use strict";

	window.inn = window.inn || {};
	inn.cashflow = inn.cashflow || {};

	const FALLBACK_PALETTE = [
		"#4F46E5",
		"#0EA5E9",
		"#F59E0B",
		"#EF4444",
		"#8B5CF6",
		"#14B8A6",
		"#F97316",
		"#EC4899",
	];
	const SISA_COLOR = "#0F766E";
	const SISA_NEGATIVE_COLOR = "#DC2626";
	const INFLOW_COLOR = "#2563EB";

	function escapeHtml(value) {
		return String(value === null || value === undefined ? "" : value)
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	function isNumber(value) {
		return (
			value !== null &&
			value !== undefined &&
			value !== "" &&
			Number.isFinite(Number(value))
		);
	}

	function toNumberOrNull(value) {
		return isNumber(value) ? Number(value) : null;
	}

	function formatIDR(value) {
		const number = toNumberOrNull(value);
		if (number === null) return "—";
		const sign = number < 0 ? "-" : "";
		const rounded = Math.abs(Math.round(number));
		return `${sign}Rp ${rounded.toLocaleString("id-ID")}`;
	}

	function formatCompactIDR(value) {
		const number = toNumberOrNull(value);
		if (number === null) return "—";
		if (number === 0) return "0";
		const sign = number < 0 ? "-" : "";
		const abs = Math.abs(number);
		const fmt = (n) =>
			n.toLocaleString("id-ID", { maximumFractionDigits: 1 });
		if (abs >= 1e12) return `${sign}${fmt(abs / 1e12)} T`;
		if (abs >= 1e9) return `${sign}${fmt(abs / 1e9)} M`;
		if (abs >= 1e6) return `${sign}${fmt(abs / 1e6)} Jt`;
		if (abs >= 1e3) return `${sign}${fmt(abs / 1e3)} rb`;
		return `${sign}${fmt(abs)}`;
	}

	function safeColor(hex, fallback) {
		const color = String(hex || "").trim();
		if (/^#[0-9a-fA-F]{3,8}$/.test(color)) return color;
		if (/^[0-9a-fA-F]{6}$/.test(color)) return `#${color}`;
		return fallback || "#2B4C7E";
	}

	function niceStep(rawStep) {
		if (!Number.isFinite(rawStep) || rawStep <= 0) return 1;
		const exponent = Math.floor(Math.log10(rawStep));
		const power = Math.pow(10, exponent);
		const fraction = rawStep / power;
		let nice;
		if (fraction <= 1) nice = 1;
		else if (fraction <= 2) nice = 2;
		else if (fraction <= 2.5) nice = 2.5;
		else if (fraction <= 5) nice = 5;
		else nice = 10;
		return nice * power;
	}

	function wrapLabel(text, maxChars, maxLines) {
		const clean = String(text || "")
			.replace(/\s+/g, " ")
			.trim();
		if (!clean) return [""];
		const limit = Math.max(4, maxChars || 10);
		const lines = [];
		let current = "";
		const words = clean.split(" ");
		const pushLine = (line) => {
			if (line) lines.push(line);
		};
		for (const word of words) {
			if (word.length > limit) {
				pushLine(current);
				current = "";
				let rest = word;
				while (rest.length > limit) {
					lines.push(rest.slice(0, limit));
					rest = rest.slice(limit);
				}
				current = rest;
				continue;
			}
			const candidate = current ? `${current} ${word}` : word;
			if (candidate.length <= limit) {
				current = candidate;
			} else {
				pushLine(current);
				current = word;
			}
		}
		pushLine(current);
		const max = maxLines || 3;
		if (lines.length > max) {
			const clipped = lines.slice(0, max);
			clipped[max - 1] = clipped[max - 1] + "…";
			return clipped;
		}
		return lines.length ? lines : [""];
	}

	function flowChartBars(payload) {
		const inflows = payload.inflows || {};
		const outflows = payload.outflows || {};
		const recon = payload.reconciliation || {};
		const buckets = Array.isArray(outflows.buckets) ? outflows.buckets : [];
		const sisaValue = toNumberOrNull(recon.expected_sisa_saldo);

		const bars = [
			{
				key: "inflow",
				label: "Dana Masuk",
				value: toNumberOrNull(inflows.total_cash_in),
				displayValue:
					toNumberOrNull(inflows.total_cash_in) === null
						? 0
						: Number(inflows.total_cash_in),
				color: INFLOW_COLOR,
				action: "gross_revenue",
				aria: "Dana Masuk",
			},
		];

		buckets.forEach((bucket, index) => {
			const value = toNumberOrNull(bucket.total_amount);
			bars.push({
				key: `bucket-${index}`,
				label: bucket.bucket_name || "Bucket",
				value: value,
				displayValue: value === null ? 0 : value,
				color: safeColor(
					bucket.color_hex,
					FALLBACK_PALETTE[index % FALLBACK_PALETTE.length]
				),
				action: "bucket",
				bucket: bucket.bucket_name || "",
				aria: `Bucket ${bucket.bucket_name || ""}`,
			});
		});

		bars.push({
			key: "sisa",
			label: "Sisa Saldo",
			value: sisaValue,
			displayValue: sisaValue === null ? 0 : sisaValue,
			color:
				sisaValue !== null && sisaValue < 0
					? SISA_NEGATIVE_COLOR
					: SISA_COLOR,
			action: "sisa",
			aria: "Sisa Saldo",
		});

		return bars;
	}

	function renderFlowChart(container, payload) {
		const host = container && container.jquery ? container[0] : container;
		if (!host) return "";
		const width = Math.max(
			340,
			Math.floor(host.clientWidth || host.parentElement?.clientWidth || 960)
		);
		const compact = width < 720;
		const height = compact ? 380 : 366;
		const margin = {
			top: 66,
			right: compact ? 14 : 24,
			bottom: compact ? 104 : 92,
			left: compact ? 56 : 70,
		};
		const plotWidth = Math.max(120, width - margin.left - margin.right);
		const plotHeight = height - margin.top - margin.bottom;
		const bars = flowChartBars(payload);
		const recon = payload.reconciliation || {};
		const referenceValue = toNumberOrNull(recon.total_cash_available);

		const numericValues = bars
			.map((bar) => bar.value)
			.filter((value) => value !== null);
		if (referenceValue !== null) numericValues.push(referenceValue);
		const maxRaw = numericValues.length ? Math.max(...numericValues) : 0;
		const minRaw = numericValues.length ? Math.min(...numericValues) : 0;
		const hasAnyValue = numericValues.length > 0;
		const step = hasAnyValue
			? niceStep(Math.max(maxRaw - Math.min(0, minRaw), 1) / 5)
			: 1e6;
		const axisMax = maxRaw > 0 ? Math.ceil(maxRaw / step) * step : step;
		const axisMin = minRaw < 0 ? -Math.ceil(Math.abs(minRaw) / step) * step : 0;
		const span = axisMax - axisMin || step;

		const yFor = (value) =>
			margin.top + plotHeight * ((axisMax - value) / span);
		const zeroY = yFor(0);
		const slot = plotWidth / bars.length;
		const barWidth = Math.min(64, Math.max(18, slot * 0.46));
		const dataLabelSize = compact ? 9.5 : 10.5;

		const parts = [];
		parts.push(
			`<svg class="ecf-flow-svg" viewBox="0 0 ${width} ${height}" width="100%" height="${height}" role="img" aria-label="Alur Dana: Masuk, Keluar, Sisa" preserveAspectRatio="xMidYMid meet">`
		);

		// Grid lines and compact axis ticks.
		const tickCount = Math.max(2, Math.round(span / step));
		for (let i = 0; i <= tickCount; i++) {
			const value = axisMin + i * step;
			const y = yFor(value);
			const isZero = Math.abs(value) < step / 1000;
			parts.push(
				`<line x1="${margin.left}" y1="${y.toFixed(1)}" x2="${width - margin.right}" y2="${y.toFixed(1)}" stroke="${isZero ? "#94A3B8" : "#E2E8F0"}" stroke-width="${isZero ? 1.4 : 1}" />`
			);
			parts.push(
				`<text x="${margin.left - 10}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" class="ecf-axis-tick">${escapeHtml(isZero ? "0" : formatCompactIDR(value))}</text>`
			);
		}

		// Horizontal reference line for Total Dana Tersedia.
		if (referenceValue !== null) {
			const refY = yFor(referenceValue);
			parts.push(
				`<line x1="${margin.left}" y1="${refY.toFixed(1)}" x2="${width - margin.right}" y2="${refY.toFixed(1)}" stroke="#0B1F33" stroke-width="1.4" stroke-dasharray="6 5" opacity="0.75" />`
			);
			const refText = `Tersedia: ${formatIDR(referenceValue)}`;
			const pillWidth = Math.min(
				plotWidth - 8,
				Math.max(112, refText.length * 6.15 + 18)
			);
			const pillX = width - margin.right - pillWidth;
			let pillY = refY - 27;
			if (pillY < 8) pillY = refY + 9;
			parts.push(
				`<g class="ecf-reference-pill"><rect x="${pillX.toFixed(1)}" y="${pillY.toFixed(1)}" width="${pillWidth.toFixed(1)}" height="20" rx="10" fill="#FFFFFF" stroke="#CBD5E1" />` +
					`<text x="${(pillX + pillWidth / 2).toFixed(1)}" y="${(pillY + 13.5).toFixed(1)}" text-anchor="middle" class="ecf-reference-text">${escapeHtml(refText)}</text></g>`
			);
		}

		// Bars.
		bars.forEach((bar, index) => {
			const centerX = margin.left + slot * (index + 0.5);
			const x = centerX - barWidth / 2;
			const value = bar.displayValue;
			const top =
				value >= 0 ? yFor(value) : zeroY;
			const bottom = value >= 0 ? zeroY : yFor(value);
			const rawHeight = Math.abs(bottom - top);
			const rectHeight = bar.value === null ? 4 : Math.max(rawHeight, 2);
			const rectY =
				bar.value === null
					? zeroY - 2
					: value >= 0
					? top
					: zeroY;
			const dataLabel = formatIDR(bar.value);
			const labelWidthEstimate = dataLabel.length * dataLabelSize * 0.58;
			const canFitOneLine = labelWidthEstimate <= Math.max(52, slot - 6);
			let labelLines = [dataLabel];
			if (!canFitOneLine && dataLabel !== "—") {
				const negative = dataLabel.startsWith("-");
				const prefix = negative ? "-Rp" : "Rp";
				const numberPart = dataLabel.replace(/^-?Rp\s*/, "");
				labelLines = [prefix, numberPart];
			}

			const ariaLabel = `${bar.label}: ${dataLabel}`;
			parts.push(
				`<g class="ecf-bar-group ecf-clickable" data-action="${escapeHtml(bar.action)}" data-bucket="${escapeHtml(bar.bucket || "")}" role="button" tabindex="0" aria-label="${escapeHtml(ariaLabel)}">`
			);
			parts.push(`<title>${escapeHtml(ariaLabel)}</title>`);
			// Larger invisible hit area for easy clicking.
			parts.push(
				`<rect x="${(centerX - slot * 0.46).toFixed(1)}" y="${margin.top}" width="${(slot * 0.92).toFixed(1)}" height="${plotHeight}" fill="transparent" />`
			);
			parts.push(
				`<rect class="ecf-flow-bar ${bar.value === null ? "ecf-flow-bar-null" : ""}" x="${x.toFixed(1)}" y="${rectY.toFixed(1)}" width="${barWidth.toFixed(1)}" height="${rectHeight.toFixed(1)}" rx="${Math.min(7, barWidth / 3).toFixed(1)}" fill="${escapeHtml(bar.color)}" />`
			);

			// Full Rupiah data labels (wrapped into two lines only when needed).
			if (labelLines.length === 1) {
				const labelY =
					value >= 0
						? Math.max(18, top - 9)
						: Math.min(height - 82, bottom + 16);
				parts.push(
					`<text x="${centerX.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle" class="ecf-bar-value" style="font-size:${dataLabelSize}px">${escapeHtml(labelLines[0])}</text>`
				);
			} else {
				const baseY =
					value >= 0
						? Math.max(28, top - 19)
						: Math.min(height - 82, bottom + 12);
				labelLines.forEach((line, lineIndex) => {
					parts.push(
						`<text x="${centerX.toFixed(1)}" y="${(baseY + lineIndex * 12).toFixed(1)}" text-anchor="middle" class="ecf-bar-value" style="font-size:${dataLabelSize}px">${escapeHtml(line)}</text>`
					);
				});
			}

			// Category labels below the plot area.
			const xLabelMaxChars = Math.max(
				7,
				Math.floor((slot - 6) / (compact ? 5.5 : 6.1))
			);
			const xLines = wrapLabel(bar.label, xLabelMaxChars, 3);
			const xStartY = margin.top + plotHeight + 22;
			xLines.forEach((line, lineIndex) => {
				parts.push(
					`<text x="${centerX.toFixed(1)}" y="${(xStartY + lineIndex * 13).toFixed(1)}" text-anchor="middle" class="ecf-axis-label">${escapeHtml(line)}</text>`
				);
			});
			parts.push("</g>");
		});

		parts.push("</svg>");
		host.innerHTML = parts.join("");
		return host.innerHTML;
	}

	function buildDonutModel(payload) {
		const recon = payload.reconciliation || {};
		const buckets = Array.isArray(payload.outflows?.buckets)
			? payload.outflows.buckets
			: [];
		const sisaValue = toNumberOrNull(recon.expected_sisa_saldo);
		const available = toNumberOrNull(recon.total_cash_available);
		// Without a valid opening anchor the denominator (total funds) is not
		// meaningful. Fall back to an outflow-only breakdown labelled Total
		// Pengeluaran instead of presenting the outflow subtotal as 100% of
		// "TOTAL DANA" while the KPI cards show "—".
		const missingOpening =
			recon.has_opening_anchor === false ||
			available === null ||
			sisaValue === null;

		const slices = [];
		buckets.forEach((bucket, index) => {
			const amount = toNumberOrNull(bucket.total_amount) || 0;
			if (amount > 0) {
				slices.push({
					label: bucket.bucket_name || "Bucket",
					bucket: bucket.bucket_name || "",
					amount,
					color: safeColor(
						bucket.color_hex,
						FALLBACK_PALETTE[index % FALLBACK_PALETTE.length]
					),
					isSisa: false,
				});
			}
		});
		if (!missingOpening && sisaValue !== null && sisaValue > 0) {
			slices.push({
				label: "Sisa Saldo",
				bucket: "",
				amount: sisaValue,
				color: SISA_COLOR,
				isSisa: true,
			});
		}

		let denominator = slices.reduce((sum, slice) => sum + slice.amount, 0);
		if (
			!missingOpening &&
			denominator <= 0 &&
			available !== null &&
			available > 0
		) {
			denominator = available;
		}
		slices.forEach((slice) => {
			slice.pct = denominator > 0 ? (slice.amount / denominator) * 100 : 0;
		});

		const legend = buckets.map((bucket, index) => {
			const amount = toNumberOrNull(bucket.total_amount) || 0;
			return {
				label: bucket.bucket_name || "Bucket",
				bucket: bucket.bucket_name || "",
				amount,
				color: safeColor(
					bucket.color_hex,
					FALLBACK_PALETTE[index % FALLBACK_PALETTE.length]
				),
				pct: denominator > 0 ? (amount / denominator) * 100 : 0,
				isSisa: false,
			};
		});
		if (!missingOpening && sisaValue !== null && sisaValue >= 0) {
			legend.push({
				label: "Sisa Saldo",
				bucket: "",
				amount: sisaValue,
				color: SISA_COLOR,
				pct: denominator > 0 ? (sisaValue / denominator) * 100 : 0,
				isSisa: true,
			});
		}

		if (!missingOpening && sisaValue !== null && sisaValue < 0) {
			legend.push({
				label: "Sisa Saldo",
				bucket: "",
				amount: sisaValue,
				color: SISA_NEGATIVE_COLOR,
				pct: null,
				isSisa: true,
				isDeficit: true,
			});
		}

		const isDeficit = !missingOpening && sisaValue !== null && sisaValue < 0;
		const displayTotal = denominator;
		const showOutflowsOnly = missingOpening || isDeficit;

		return {
			slices,
			legend,
			denominator,
			isDeficit,
			missingOpening,
			title: showOutflowsOnly
				? "Pembagian Total Pengeluaran"
				: "Pembagian TOTAL Dana",
			subtitle: missingOpening
				? "Saldo awal belum tersedia — persentase terhadap total dana tidak dapat dihitung; grafik menampilkan komposisi total pengeluaran."
				: isDeficit
				? "Pengeluaran melebihi dana tersedia; grafik menampilkan komposisi Total Pengeluaran."
				: "Persentase setiap bucket dan sisa saldo terhadap total dana.",
			chipText: missingOpening ? "—" : "100%",
			label: showOutflowsOnly ? "TOTAL PENGELUARAN" : "TOTAL DANA",
			total: displayTotal,
		};
	}

	function renderDonutChart(container, payload) {
		const host = container && container.jquery ? container[0] : container;
		if (!host) return "";
		const model = buildDonutModel(payload);
		const size = 244;
		const cx = size / 2;
		const cy = size / 2;
		const radius = 84;
		const strokeWidth = 32;
		const circumference = 2 * Math.PI * radius;

		const parts = [];
		parts.push(
			`<svg class="ecf-donut-svg" viewBox="0 0 ${size} ${size}" width="100%" height="${size}" role="img" aria-label="${escapeHtml(model.title)}" preserveAspectRatio="xMidYMid meet">`
		);
		parts.push(
			`<circle cx="${cx}" cy="${cy}" r="${radius}" fill="none" stroke="#E2E8F0" stroke-width="${strokeWidth}" />`
		);

		if (!model.slices.length) {
			parts.push(
				`<text x="${cx}" y="${cy - 4}" text-anchor="middle" class="ecf-donut-center-label">${escapeHtml(model.label)}</text>`
			);
			parts.push(
				`<text x="${cx}" y="${cy + 17}" text-anchor="middle" class="ecf-donut-center-value">—</text>`
			);
		} else {
			let offset = 0;
			model.slices.forEach((slice) => {
				const length = (slice.pct / 100) * circumference;
				const gap = model.slices.length > 1 ? 1.8 : 0;
				const dash = Math.max(length - gap, 0.5);
				const dashOffset = -offset;
				const commonClass = slice.isSisa
					? "ecf-donut-slice ecf-clickable"
					: "ecf-donut-slice ecf-clickable";
				const action = slice.isSisa ? "sisa" : "bucket";
				const title = `${slice.label}: ${formatIDR(slice.amount)} (${slice.pct.toFixed(1)}%)`;
				parts.push(
					`<circle class="${commonClass}" data-action="${action}" data-bucket="${escapeHtml(slice.bucket)}" cx="${cx}" cy="${cy}" r="${radius}" fill="none" stroke="${escapeHtml(slice.color)}" stroke-width="${strokeWidth}" stroke-dasharray="${dash.toFixed(2)} ${circumference.toFixed(2)}" stroke-dashoffset="${dashOffset.toFixed(2)}" transform="rotate(-90 ${cx} ${cy})" role="button" tabindex="0" aria-label="${escapeHtml(title)}"><title>${escapeHtml(title)}</title></circle>`
				);
				if (slice.pct >= 6 || model.slices.length <= 3) {
					const midPct = (offset + length / 2) / circumference;
					const angle = midPct * 2 * Math.PI - Math.PI / 2;
					const labelX = cx + Math.cos(angle) * radius;
					const labelY = cy + Math.sin(angle) * radius + 3.5;
					const pctLabel = `${Math.round(slice.pct)}%`;
					parts.push(
						`<text x="${labelX.toFixed(1)}" y="${labelY.toFixed(1)}" text-anchor="middle" class="ecf-donut-slice-label">${pctLabel}</text>`
					);
				}
				offset += length;
			});
			const totalText = formatIDR(model.total);
			const valueFontSize = totalText.length > 15 ? 9.5 : 10.5;
			parts.push(
				`<text x="${cx}" y="${cy - 10}" text-anchor="middle" class="ecf-donut-center-label">${escapeHtml(model.label)}</text>`
			);
			parts.push(
				`<text x="${cx}" y="${cy + 10}" text-anchor="middle" class="ecf-donut-center-value" style="font-size:${valueFontSize}px">${escapeHtml(totalText)}</text>`
			);
			if (model.isDeficit) {
				parts.push(
					`<text x="${cx}" y="${cy + 26}" text-anchor="middle" class="ecf-donut-center-sub">Defisit terhadap dana</text>`
				);
			}
		}
		parts.push("</svg>");
		host.innerHTML = parts.join("");
		return host.innerHTML;
	}

	inn.cashflow.charts = {
		escapeHtml,
		formatIDR,
		formatCompactIDR,
		safeColor,
		renderFlowChart,
		renderDonutChart,
		buildDonutModel,
	};
})();
