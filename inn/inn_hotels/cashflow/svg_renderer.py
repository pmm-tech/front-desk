# Copyright (c) 2026, PMM and contributors
# For license information, please see license.txt
"""Deterministic Python inline-SVG + view-model builders for the PDF export.

The browser page renders its charts in ``inn/public/js/cashflow/executive_cashflow_charts.js``.
PDF generation runs inside ``wkhtmltopdf``, where canvas-based JS charts do not
work and external assets are forbidden. This module mirrors the browser chart
models in pure Python and emits self-contained inline SVG plus formatted text
for ``templates/cashflow/executive_cashflow_pdf.html``.

No database access and no frappe imports live here, so the output is
deterministic and easy to unit-test.
"""

import html
import math

FALLBACK_PALETTE = (
	"#4F46E5",
	"#0EA5E9",
	"#F59E0B",
	"#EF4444",
	"#8B5CF6",
	"#14B8A6",
	"#F97316",
	"#EC4899",
)
SISA_COLOR = "#0F766E"
SISA_NEGATIVE_COLOR = "#DC2626"
INFLOW_COLOR = "#2563EB"
FONT_STACK = "Arial, Helvetica, sans-serif"

MONTHS_SHORT = (
	"Jan",
	"Feb",
	"Mar",
	"Apr",
	"Mei",
	"Jun",
	"Jul",
	"Agu",
	"Sep",
	"Okt",
	"Nov",
	"Des",
)


# ---------------------------------------------------------------------------
# Number / text formatting helpers (parity with executive_cashflow_charts.js)
# ---------------------------------------------------------------------------
def to_number_or_none(value):
	if value is None or value == "" or isinstance(value, bool):
		return None
	try:
		number = float(value)
	except (TypeError, ValueError):
		return None
	return number if math.isfinite(number) else None


def coerce_float(value):
	number = to_number_or_none(value)
	return number if number is not None else 0.0


def format_idr(value):
	"""Format a number like ``Rp 14.386.000.000`` (or ``-Rp …`` / ``—``)."""
	number = to_number_or_none(value)
	if number is None:
		return "—"
	sign = "-" if number < 0 else ""
	rounded = int(math.floor(abs(number) + 0.5))
	return f"{sign}Rp {rounded:,}".replace(",", ".")


def _format_decimal_id(value, decimals=1):
	rounded = round(coerce_float(value), decimals)
	if abs(rounded - round(rounded)) < 1e-9:
		return str(int(round(rounded)))
	return f"{rounded:.{decimals}f}".replace(".", ",")


def format_compact_idr(value):
	"""Compact IDR used on chart axes, mirroring the JS formatter."""
	number = to_number_or_none(value)
	if number is None:
		return "—"
	if number == 0:
		return "0"
	sign = "-" if number < 0 else ""
	abs_number = abs(number)
	if abs_number >= 1e12:
		return f"{sign}{_format_decimal_id(abs_number / 1e12)} T"
	if abs_number >= 1e9:
		return f"{sign}{_format_decimal_id(abs_number / 1e9)} M"
	if abs_number >= 1e6:
		return f"{sign}{_format_decimal_id(abs_number / 1e6)} Jt"
	if abs_number >= 1e3:
		return f"{sign}{_format_decimal_id(abs_number / 1e3)} rb"
	return f"{sign}{_format_decimal_id(abs_number)}"


def format_pct(value):
	number = to_number_or_none(value)
	if number is None:
		return "—"
	return f"{_format_decimal_id(number, 1)}%"


def format_date_label(value):
	text = str(value or "")
	match = _match_date(text)
	if not match:
		return text or "—"
	year, month, day = match
	return f"{day} {MONTHS_SHORT[int(month) - 1]} {year}"


def format_period_text(period):
	if not period or not period.get("from_date") or not period.get("to_date"):
		return "—"
	return f"{format_date_label(period.get('from_date'))} – {format_date_label(period.get('to_date'))}"


def _match_date(text):
	parts = text[:10].split("-") if len(text) >= 10 else []
	if len(parts) != 3:
		return None
	try:
		year, month, day = (int(part) for part in parts)
	except ValueError:
		return None
	if 1 <= month <= 12 and 1 <= day <= 31:
		return f"{year:04d}", f"{month:02d}", f"{day:02d}"
	return None


def safe_color(hex_color, fallback):
	color = str(hex_color or "").strip()
	if _is_hex_color(color):
		return color
	return fallback or "#2B4C7E"


def _is_hex_color(value):
	if not value.startswith("#"):
		return False
	body = value[1:]
	if len(body) not in (3, 6, 8):
		return False
	try:
		int(body, 16)
	except ValueError:
		return False
	return True


def _attr(value):
	return html.escape(str(value if value is not None else ""), quote=True)


def _text(value):
	return html.escape(str(value if value is not None else ""), quote=False)


def nice_step(raw_step):
	if raw_step is None or not math.isfinite(raw_step) or raw_step <= 0:
		return 1
	exponent = math.floor(math.log10(raw_step))
	power = 10**exponent
	fraction = raw_step / power
	if fraction <= 1:
		nice = 1
	elif fraction <= 2:
		nice = 2
	elif fraction <= 2.5:
		nice = 2.5
	elif fraction <= 5:
		nice = 5
	else:
		nice = 10
	return nice * power


def wrap_label(text, max_chars, max_lines=3):
	clean = " ".join(str(text or "").split())
	if not clean:
		return [""]
	limit = max(4, int(max_chars or 10))
	lines = []
	current = ""
	for word in clean.split(" "):
		if len(word) > limit:
			if current:
				lines.append(current)
				current = ""
			rest = word
			while len(rest) > limit:
				lines.append(rest[:limit])
				rest = rest[limit:]
			current = rest
			continue
		candidate = f"{current} {word}" if current else word
		if len(candidate) <= limit:
			current = candidate
		else:
			if current:
				lines.append(current)
			current = word
	if current:
		lines.append(current)
	if len(lines) > max_lines:
		clipped = lines[:max_lines]
		clipped[-1] = clipped[-1] + "…"
		return clipped
	return lines or [""]


# ---------------------------------------------------------------------------
# Flow chart model + SVG
# ---------------------------------------------------------------------------
def flow_chart_bars(payload):
	inflows = payload.get("inflows") or {}
	outflows = payload.get("outflows") or {}
	recon = payload.get("reconciliation") or {}
	buckets = outflows.get("buckets") if isinstance(outflows.get("buckets"), list) else []
	sisa_value = to_number_or_none(recon.get("expected_sisa_saldo"))

	bars = [
		{
			"key": "inflow",
			"label": "Dana Masuk",
			"value": to_number_or_none(inflows.get("total_cash_in")),
			"color": INFLOW_COLOR,
			"action": "gross_revenue",
		}
	]
	for index, bucket in enumerate(buckets):
		value = to_number_or_none(bucket.get("total_amount"))
		bars.append(
			{
				"key": f"bucket-{index}",
				"label": bucket.get("bucket_name") or "Bucket",
				"value": value,
				"color": safe_color(
					bucket.get("color_hex"),
					FALLBACK_PALETTE[index % len(FALLBACK_PALETTE)],
				),
				"action": "bucket",
				"bucket": bucket.get("bucket_name") or "",
			}
		)
	bars.append(
		{
			"key": "sisa",
			"label": "Sisa Saldo",
			"value": sisa_value,
			"color": SISA_NEGATIVE_COLOR
			if sisa_value is not None and sisa_value < 0
			else SISA_COLOR,
			"action": "sisa",
		}
	)
	for bar in bars:
		bar["display_value"] = bar["value"] if bar["value"] is not None else 0.0
	return bars


def build_flow_chart_svg(payload, width=720, height=266):
	"""Return a deterministic, self-contained inline SVG string for the flow bars."""
	width = int(width)
	height = int(height)
	margin = {"top": 54, "right": 18, "bottom": 78, "left": 56}
	plot_width = max(120, width - margin["left"] - margin["right"])
	plot_height = height - margin["top"] - margin["bottom"]
	bars = flow_chart_bars(payload)
	recon = payload.get("reconciliation") or {}
	reference_value = to_number_or_none(recon.get("total_cash_available"))

	numeric_values = [bar["value"] for bar in bars if bar["value"] is not None]
	if reference_value is not None:
		numeric_values.append(reference_value)
	max_raw = max(numeric_values) if numeric_values else 0.0
	min_raw = min(numeric_values) if numeric_values else 0.0
	step = nice_step(max(max_raw - min(0.0, min_raw), 1.0) / 5) if numeric_values else 1e6
	axis_max = math.ceil(max_raw / step) * step if max_raw > 0 else step
	axis_min = -math.ceil(abs(min_raw) / step) * step if min_raw < 0 else 0
	span = (axis_max - axis_min) or step

	def y_for(value):
		return margin["top"] + plot_height * ((axis_max - value) / span)

	zero_y = y_for(0)
	slot = plot_width / len(bars)
	bar_width = min(54.0, max(18.0, slot * 0.46))
	data_label_size = 9.0

	parts = [
		f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="Alur Dana: Masuk, Keluar, Sisa" font-family="{FONT_STACK}">'
	]

	tick_count = max(2, int(round(span / step)))
	if tick_count > 7:
		tick_count = 7
		step = span / tick_count
	for index in range(tick_count + 1):
		value = axis_min + index * step
		y = y_for(value)
		is_zero = abs(value) < step / 1000
		line_color = "#94A3B8" if is_zero else "#E2E8F0"
		line_width = "1.2" if is_zero else "0.8"
		parts.append(
			f'<line x1="{margin["left"]}" y1="{y:.1f}" x2="{width - margin["right"]}" y2="{y:.1f}" stroke="{line_color}" stroke-width="{line_width}" />'
		)
		parts.append(
			f'<text x="{margin["left"] - 8}" y="{y + 3:.1f}" text-anchor="end" font-size="7.5" fill="#64748B">{_text("0" if is_zero else format_compact_idr(value))}</text>'
		)

	if reference_value is not None:
		ref_y = y_for(reference_value)
		parts.append(
			f'<line x1="{margin["left"]}" y1="{ref_y:.1f}" x2="{width - margin["right"]}" y2="{ref_y:.1f}" stroke="#0B1F33" stroke-width="1.1" stroke-dasharray="5 4" opacity="0.75" />'
		)
		ref_text = f"Tersedia: {format_idr(reference_value)}"
		pill_width = min(plot_width - 8, max(100.0, len(ref_text) * 4.8 + 16))
		pill_x = width - margin["right"] - pill_width
		pill_y = ref_y - 23
		if pill_y < 6:
			pill_y = ref_y + 8
		parts.append(
			f'<rect x="{pill_x:.1f}" y="{pill_y:.1f}" width="{pill_width:.1f}" height="16" rx="8" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="0.8" />'
		)
		parts.append(
			f'<text x="{pill_x + pill_width / 2:.1f}" y="{pill_y + 11:.1f}" text-anchor="middle" font-size="7.5" font-weight="700" fill="#334155">{_text(ref_text)}</text>'
		)

	for index, bar in enumerate(bars):
		center_x = margin["left"] + slot * (index + 0.5)
		x = center_x - bar_width / 2
		value = bar["display_value"]
		top = y_for(value) if value >= 0 else zero_y
		bottom = zero_y if value >= 0 else y_for(value)
		rect_height = 3.0 if bar["value"] is None else max(abs(bottom - top), 2.0)
		rect_y = zero_y - 1.5 if bar["value"] is None else (top if value >= 0 else zero_y)
		data_label = format_idr(bar["value"])
		label_width_estimate = len(data_label) * data_label_size * 0.58
		can_fit_one_line = label_width_estimate <= max(52.0, slot - 6)
		if can_fit_one_line or data_label == "—":
			label_lines = [data_label]
		else:
			negative = data_label.startswith("-")
			prefix = "-Rp" if negative else "Rp"
			number_part = data_label.replace("-Rp", "").replace("Rp", "").strip()
			label_lines = [prefix, number_part]
		parts.append("<g>")
		parts.append(
			f'<rect x="{x:.1f}" y="{rect_y:.1f}" width="{bar_width:.1f}" height="{rect_height:.1f}" rx="{min(6.0, bar_width / 3):.1f}" fill="{_attr(bar["color"])}" />'
		)
		if len(label_lines) == 1:
			label_y = max(14.0, top - 7) if value >= 0 else min(height - 65.0, bottom + 13)
			parts.append(
				f'<text x="{center_x:.1f}" y="{label_y:.1f}" text-anchor="middle" font-size="{data_label_size}" font-weight="700" fill="#0B1F33">{_text(label_lines[0])}</text>'
			)
		else:
			base_y = max(22.0, top - 15) if value >= 0 else min(height - 65.0, bottom + 10)
			for line_index, line in enumerate(label_lines):
				parts.append(
					f'<text x="{center_x:.1f}" y="{base_y + line_index * 10:.1f}" text-anchor="middle" font-size="{data_label_size}" font-weight="700" fill="#0B1F33">{_text(line)}</text>'
				)
		x_label_max_chars = max(7, int((slot - 6) / 5.7))
		x_lines = wrap_label(bar["label"], x_label_max_chars, 3)
		x_start_y = margin["top"] + plot_height + 18
		for line_index, line in enumerate(x_lines):
			parts.append(
				f'<text x="{center_x:.1f}" y="{x_start_y + line_index * 11:.1f}" text-anchor="middle" font-size="7.5" fill="#475569">{_text(line)}</text>'
			)
		parts.append("</g>")

	parts.append("</svg>")
	return "".join(parts)


# ---------------------------------------------------------------------------
# Donut model + SVG
# ---------------------------------------------------------------------------
def build_donut_model(payload):
	recon = payload.get("reconciliation") or {}
	outflows = payload.get("outflows") or {}
	buckets = outflows.get("buckets") if isinstance(outflows.get("buckets"), list) else []
	sisa_value = to_number_or_none(recon.get("expected_sisa_saldo"))
	available = to_number_or_none(recon.get("total_cash_available"))
	# Without a valid opening anchor the total-funds denominator is unknown.
	# Present an outflow-only breakdown labelled Total Pengeluaran rather than
	# showing the outflow subtotal as 100% of "TOTAL DANA".
	missing_opening = (
		recon.get("has_opening_anchor") is False
		or available is None
		or sisa_value is None
	)

	slices = []
	for index, bucket in enumerate(buckets):
		amount = to_number_or_none(bucket.get("total_amount")) or 0.0
		if amount > 0:
			slices.append(
				{
					"label": bucket.get("bucket_name") or "Bucket",
					"bucket": bucket.get("bucket_name") or "",
					"amount": amount,
					"color": safe_color(
						bucket.get("color_hex"),
						FALLBACK_PALETTE[index % len(FALLBACK_PALETTE)],
					),
					"is_sisa": False,
				}
			)
	if not missing_opening and sisa_value is not None and sisa_value > 0:
		slices.append(
			{
				"label": "Sisa Saldo",
				"bucket": "",
				"amount": sisa_value,
				"color": SISA_COLOR,
				"is_sisa": True,
			}
		)

	denominator = sum(slice["amount"] for slice in slices)
	if (
		not missing_opening
		and denominator <= 0
		and available is not None
		and available > 0
	):
		denominator = available
	for slice in slices:
		slice["pct"] = (slice["amount"] / denominator * 100.0) if denominator > 0 else 0.0

	legend = []
	for index, bucket in enumerate(buckets):
		amount = to_number_or_none(bucket.get("total_amount")) or 0.0
		legend.append(
			{
				"label": bucket.get("bucket_name") or "Bucket",
				"bucket": bucket.get("bucket_name") or "",
				"amount": amount,
				"color": safe_color(
					bucket.get("color_hex"),
					FALLBACK_PALETTE[index % len(FALLBACK_PALETTE)],
				),
				"pct": (amount / denominator * 100.0) if denominator > 0 else 0.0,
				"is_sisa": False,
			}
		)
	if not missing_opening and sisa_value is not None and sisa_value >= 0:
		legend.append(
			{
				"label": "Sisa Saldo",
				"bucket": "",
				"amount": sisa_value,
				"color": SISA_COLOR,
				"pct": (sisa_value / denominator * 100.0) if denominator > 0 else 0.0,
				"is_sisa": True,
			}
		)
	if not missing_opening and sisa_value is not None and sisa_value < 0:
		legend.append(
			{
				"label": "Sisa Saldo",
				"bucket": "",
				"amount": sisa_value,
				"color": SISA_NEGATIVE_COLOR,
				"pct": None,
				"is_sisa": True,
				"is_deficit": True,
			}
		)

	is_deficit = (
		not missing_opening and sisa_value is not None and sisa_value < 0
	)
	show_outflows_only = missing_opening or is_deficit
	title = (
		"Pembagian Total Pengeluaran"
		if show_outflows_only
		else "Pembagian TOTAL Dana"
	)
	subtitle = (
		"Saldo awal belum tersedia — persentase terhadap total dana tidak dapat dihitung; grafik menampilkan komposisi total pengeluaran."
		if missing_opening
		else (
			"Pengeluaran melebihi dana tersedia; grafik menampilkan komposisi Total Pengeluaran."
			if is_deficit
			else "Persentase setiap bucket dan sisa saldo terhadap total dana."
		)
	)
	return {
		"slices": slices,
		"legend": legend,
		"denominator": denominator,
		"is_deficit": is_deficit,
		"missing_opening": missing_opening,
		"title": title,
		"subtitle": subtitle,
		"chip_text": "—" if missing_opening else "100%",
		"label": "TOTAL PENGELUARAN" if show_outflows_only else "TOTAL DANA",
		"total": denominator,
	}


def _donut_point(cx, cy, radius, angle_deg):
	angle = math.radians(angle_deg - 90)
	return cx + radius * math.cos(angle), cy + radius * math.sin(angle)


def build_donut_chart_svg(payload, size=170):
	"""Return a deterministic inline SVG donut (stroke arcs) for PDF output."""
	size = int(size)
	model = build_donut_model(payload)
	cx = cy = size / 2
	radius = size * 0.34
	stroke_width = size * 0.145
	circumference = 2 * math.pi * radius

	parts = [
		f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}" role="img" aria-label="{_attr(model["title"])}" font-family="{FONT_STACK}">',
		f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{radius:.1f}" fill="none" stroke="#E2E8F0" stroke-width="{stroke_width:.1f}" />',
	]

	if not model["slices"]:
		parts.append(
			f'<text x="{cx:.1f}" y="{cy - 3:.1f}" text-anchor="middle" font-size="6.5" font-weight="700" fill="#64748B">{_text(model["label"])}</text>'
		)
		parts.append(
			f'<text x="{cx:.1f}" y="{cy + 10:.1f}" text-anchor="middle" font-size="9" font-weight="700" fill="#0B1F33">—</text>'
		)
	else:
		offset_deg = 0.0
		gap_deg = (1.8 / circumference * 360.0) if len(model["slices"]) > 1 else 0.0
		for slice_data in model["slices"]:
			length_deg = slice_data["pct"] / 100.0 * 360.0
			start_deg = offset_deg + gap_deg / 2
			end_deg = offset_deg + length_deg - gap_deg / 2
			if end_deg - start_deg < 0.25:
				end_deg = start_deg + 0.25
			start_angle = start_deg % 360
			end_angle = end_deg % 360
			x1, y1 = _donut_point(cx, cy, radius, start_angle)
			x2, y2 = _donut_point(cx, cy, radius, end_angle)
			large_arc = 1 if (end_deg - start_deg) > 180 else 0
			parts.append(
				f'<path d="M {x1:.2f} {y1:.2f} A {radius:.1f} {radius:.1f} 0 {large_arc} 1 {x2:.2f} {y2:.2f}" fill="none" stroke="{_attr(slice_data["color"])}" stroke-width="{stroke_width:.1f}" stroke-linecap="butt" />'
			)
			if slice_data["pct"] >= 6 or len(model["slices"]) <= 3:
				mid_angle = (offset_deg + length_deg / 2) % 360
				lx, ly = _donut_point(cx, cy, radius, mid_angle)
				pct_label = f"{int(math.floor(slice_data['pct'] + 0.5))}%"
				parts.append(
					f'<text x="{lx:.1f}" y="{ly + 2.5:.1f}" text-anchor="middle" font-size="7" font-weight="700" fill="#FFFFFF">{_text(pct_label)}</text>'
				)
			offset_deg += length_deg

		total_text = format_idr(model["total"])
		value_font_size = 7.2 if len(total_text) > 16 else 8.4
		parts.append(
			f'<text x="{cx:.1f}" y="{cy - 7:.1f}" text-anchor="middle" font-size="6.2" font-weight="700" fill="#64748B">{_text(model["label"])}</text>'
		)
		parts.append(
			f'<text x="{cx:.1f}" y="{cy + 6:.1f}" text-anchor="middle" font-size="{value_font_size}" font-weight="700" fill="#0B1F33">{_text(total_text)}</text>'
		)
		if model["is_deficit"]:
			parts.append(
				f'<text x="{cx:.1f}" y="{cy + 17:.1f}" text-anchor="middle" font-size="5.8" fill="#B91C1C">Defisit terhadap dana</text>'
			)

	parts.append("</svg>")
	return "".join(parts)


# ---------------------------------------------------------------------------
# Export view model
# ---------------------------------------------------------------------------
def _reconciliation_status(payload):
	recon = payload.get("reconciliation") or {}
	status = recon.get("reconciliation_status") or "provisional"
	if status == "reconciled":
		return status, "Reconciled", "ecf-status-reconciled"
	if status == "variance":
		return status, "Variance", "ecf-status-variance"
	return "provisional", "Provisional", "ecf-status-provisional"


def build_export_view(payload):
	"""Return a formatted view model consumed by the PDF Jinja template."""
	payload = payload or {}
	inflows = payload.get("inflows") or {}
	outflows = payload.get("outflows") or {}
	recon = payload.get("reconciliation") or {}
	period = payload.get("period") or {}
	status, status_label, status_class = _reconciliation_status(payload)

	buckets = outflows.get("buckets") if isinstance(outflows.get("buckets"), list) else []
	bucket_rows = []
	for index, bucket in enumerate(buckets):
		bucket_rows.append(
			{
				"name": bucket.get("bucket_name") or "Bucket",
				"color": safe_color(
					bucket.get("color_hex"),
					FALLBACK_PALETTE[index % len(FALLBACK_PALETTE)],
				),
				"amount_text": format_idr(bucket.get("total_amount")),
				"pct_text": format_pct(bucket.get("pct_of_available")),
			}
		)

	donut_model = build_donut_model(payload)
	donut_legend = []
	for item in donut_model["legend"]:
		donut_legend.append(
			{
				"label": item["label"],
				"color": item["color"],
				"pct_text": format_pct(item.get("pct")),
				"amount_text": format_idr(item.get("amount")),
				"is_deficit": bool(item.get("is_deficit")),
			}
		)

	unmapped_raw = outflows.get("unmapped_gl_expenses")
	unmapped = unmapped_raw if isinstance(unmapped_raw, list) else []
	unmapped_preview = [
		{
			"account": item.get("account") or "",
			"account_name": item.get("account_name") or item.get("account") or "GL",
			"amount_text": format_idr(item.get("amount")),
		}
		for item in unmapped[:6]
	]

	is_provisional = bool(period.get("is_provisional") or recon.get("is_provisional"))
	provisional_detail = (
		period.get("banner_reason")
		or recon.get("banner_reason")
		or " ".join(period.get("provisional_reasons") or recon.get("provisional_reasons") or [])
	)
	is_no_data = (
		coerce_float(inflows.get("gross_revenue")) == 0
		and coerce_float(inflows.get("total_cash_in")) == 0
		and coerce_float(outflows.get("total_outflows")) == 0
		and to_number_or_none(recon.get("opening_balance")) is None
	)

	return {
		"payload": payload,
		"hotel_title": (payload.get("hotel_title") or "Daily Inn").strip(),
		"hotel_subtitle": (payload.get("hotel_subtitle") or "Executive Cashflow").strip(),
		"company": payload.get("company") or "",
		"currency": payload.get("currency") or "IDR",
		"period_text": format_period_text(period),
		"is_provisional": is_provisional,
		"period_badge_label": "Provisional" if is_provisional else "Closed",
		"period_badge_class": "is-provisional" if is_provisional else "is-closed",
		"provisional_detail": provisional_detail,
		"show_unmapped": bool(unmapped),
		"unmapped_preview": unmapped_preview,
		"unmapped_more_count": max(0, len(unmapped) - len(unmapped_preview)),
		"unmapped_total_text": format_idr(outflows.get("unmapped_gl_total")),
		"show_no_data": is_no_data,
		"opening_text": format_idr(recon.get("opening_balance")),
		"gross_text": format_idr(inflows.get("gross_revenue")),
		"cash_collected_text": format_idr(inflows.get("front_desk_cash_collected")),
		"city_ledger_unpaid_text": format_idr(
			coerce_float(inflows.get("city_ledger_billed"))
			+ coerce_float(inflows.get("open_folio_unpaid"))
		),
		"late_ota_text": format_idr(inflows.get("late_ota_and_manual_inflows")),
		"available_text": format_idr(recon.get("total_cash_available")),
		"total_outflows_text": format_idr(outflows.get("total_outflows")),
		"bucket_rows": bucket_rows,
		"donut_svg": build_donut_chart_svg(payload),
		"donut_legend": donut_legend,
		"donut_is_deficit": donut_model["is_deficit"],
		"donut_title": donut_model["title"],
		"donut_subtitle": donut_model["subtitle"],
		"donut_chip_text": donut_model["chip_text"],
		"flow_svg": build_flow_chart_svg(payload),
		"expected_sisa_text": format_idr(recon.get("expected_sisa_saldo")),
		"actual_closing_text": format_idr(recon.get("actual_closing_balance")),
		"selisih_text": format_idr(recon.get("selisih_unrecorded")),
		"tolerance_text": format_idr(recon.get("reconciliation_tolerance")),
		"has_opening_anchor": bool(recon.get("has_opening_anchor")),
		"has_closing_anchor": bool(recon.get("has_closing_anchor")),
		"status": status,
		"status_label": status_label,
		"status_class": status_class,
		"footer_sub": (
			"Saldo awal + dana masuk tunai − total pengeluaran"
			+ (
				f" · Actual Bank Closing: {format_idr(recon.get('actual_closing_balance'))}"
				if recon.get("actual_closing_balance") is not None
				else ""
			)
		),
	}
