/* Copyright (c) 2026, PMM and contributors.
 * Daily Inn Executive Cashflow one-pager (Phases 3-4, Tasks 6-10).
 *
 * Data contract: docs/cashflow_dashboard_api.md
 * API: inn.api.cashflow_dashboard.get_summary / get_drilldown / export_pdf
 */
(function () {
	"use strict";

	frappe.provide("inn.cashflow");

	const PRESETS = [
		{ id: "closed_ytd", label: "Closed YTD" },
		{ id: "last_closed_month", label: "Last Closed Month" },
		{ id: "this_month", label: "This Month (Live)" },
		{ id: "custom", label: "Custom Range" },
	];

	const MONTHS_SHORT = [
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
	];

	function esc(value) {
		return inn.cashflow.charts.escapeHtml(value);
	}

	function charts() {
		return inn.cashflow.charts;
	}

	function num(value) {
		const n = Number(value);
		return Number.isFinite(n) ? n : 0;
	}

	function numOrNull(value) {
		if (value === null || value === undefined || value === "") return null;
		const n = Number(value);
		return Number.isFinite(n) ? n : null;
	}

	function fmt(value) {
		return charts().formatIDR(value);
	}

	function fmtPct(value) {
		const n = numOrNull(value);
		if (n === null) return "—";
		return `${n.toLocaleString("id-ID", { maximumFractionDigits: 1 })}%`;
	}

	function formatDateLabel(value) {
		const text = String(value || "");
		const match = text.match(/^(\d{4})-(\d{2})-(\d{2})/);
		if (!match) return text || "—";
		const month = MONTHS_SHORT[Number(match[2]) - 1] || match[2];
		return `${match[3]} ${month} ${match[1]}`;
	}

	function formatPeriodText(period) {
		if (!period || !period.from_date || !period.to_date) return "—";
		return `${formatDateLabel(period.from_date)} – ${formatDateLabel(period.to_date)}`;
	}

	function pad2(n) {
		return String(n).padStart(2, "0");
	}

	function todayString() {
		try {
			const serverToday = frappe.datetime && frappe.datetime.now_date();
			if (serverToday) return String(serverToday).slice(0, 10);
		} catch (e) {
			// fall through to browser date
		}
		const now = new Date();
		return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
	}

	function monthRangeFor(dateString) {
		const match = String(dateString || "").match(/^(\d{4})-(\d{2})/);
		if (!match) {
			const today = todayString();
			const parts = today.split("-");
			return monthRangeFor(`${parts[0]}-${parts[1]}-01`);
		}
		const year = Number(match[1]);
		const month = Number(match[2]);
		const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
		return {
			from: `${match[1]}-${match[2]}-01`,
			to: `${match[1]}-${match[2]}-${pad2(lastDay)}`,
		};
	}

	function isMonthStart(dateString) {
		return /^\d{4}-\d{2}-01$/.test(String(dateString || ""));
	}

	function isMonthEnd(dateString) {
		const match = String(dateString || "").match(/^(\d{4})-(\d{2})-(\d{2})$/);
		if (!match) return false;
		const year = Number(match[1]);
		const month = Number(match[2]);
		const day = Number(match[3]);
		const lastDay = new Date(Date.UTC(year, month, 0)).getUTCDate();
		return day === lastDay;
	}

	function extractErrorMessage(error) {
		if (!error) return "Tidak dapat memuat data Executive Cashflow.";
		if (typeof error === "string") return error;
		let message = "";
		if (error._server_messages) {
			try {
				const parsed = JSON.parse(error._server_messages);
				const messages = [];
				for (const entry of parsed) {
					try {
						const obj = JSON.parse(entry);
						messages.push(obj.message || entry);
					} catch (inner) {
						messages.push(entry);
					}
				}
				message = messages.join(" ");
			} catch (e) {
				message = String(error._server_messages);
			}
		}
		if (!message) {
			message =
				error.message ||
				error.exception ||
				error.exc ||
				(typeof error === "object" ? JSON.stringify(error) : String(error));
		}
		if (message && message.includes("<")) {
			// Strip simple HTML tags from server messages for readable banners.
			message = message.replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim();
		}
		return message || "Tidak dapat memuat data Executive Cashflow.";
	}

	function classifyError(error, message) {
		const lower = String(message || "").toLowerCase();
		const excType = String((error && (error.exc_type || error.exc)) || "").toLowerCase();
		const httpStatus = error && (error.http_status_code || error.status);
		if (
			httpStatus === 403 ||
			excType.includes("permission") ||
			lower.includes("permission") ||
			lower.includes("not permitted") ||
			lower.includes("tidak memiliki")
		) {
			return "permission";
		}
		if (
			lower.includes("no company") ||
			lower.includes("default company") ||
			lower.includes("company is not configured") ||
			lower.includes("not configured") ||
			(lower.includes("company") && lower.includes("does not exist"))
		) {
			return "empty_config";
		}
		return "error";
	}

	const GL_REPORT_ROLES = [
		"Administrator",
		"Accounts User",
		"Accounts Manager",
		"Auditor",
	];

	function canOpenGeneralLedger() {
		// Match the roles allowed on the standard General Ledger report so
		// users such as Hotel Manager do not get a permission dead end.
		const roles =
			(window.frappe && Array.isArray(frappe.user_roles) && frappe.user_roles) ||
			[];
		return roles.some((role) => GL_REPORT_ROLES.includes(role));
	}

	function callApi(method, args) {
		return new Promise((resolve, reject) => {
			jQuery
				.ajax({
					url: `/api/method/${method}`,
					type: "POST",
					data: args || {},
					dataType: "json",
					headers: {
						"X-Frappe-CSRF-Token": frappe.csrf_token,
						Accept: "application/json",
					},
				})
				.done((data) => resolve(data ? data.message : undefined))
				.fail((xhr) => {
					const status = xhr ? xhr.status : 0;
					let payload = xhr && xhr.responseJSON;
					if (!payload && xhr && xhr.responseText) {
						try {
							payload = JSON.parse(xhr.responseText);
						} catch (e) {
							payload = null;
						}
					}
					if (payload && typeof payload === "object") {
						payload.http_status_code = payload.http_status_code || status;
						reject(payload);
						return;
					}
					reject({
						message: status
							? `HTTP ${status}`
							: __("Tidak dapat terhubung ke server. Periksa koneksi lalu coba lagi."),
						http_status_code: status,
					});
				});
		});
	}


	function sanitizeFilenamePart(value) {
		return (
			String(value || "")
				.replace(/[^A-Za-z0-9._-]+/g, "-")
				.replace(/^-+|-+$/g, "") || ""
		);
	}

	function downloadFilename(kind, period, payload) {
		const company = sanitizeFilenamePart((payload && payload.company) || "") || "Daily-Inn";
		const fromDate = sanitizeFilenamePart((period && period.from_date) || "") || "period";
		const toDate = sanitizeFilenamePart((period && period.to_date) || "") || "period";
		return `${company}_Executive-Cashflow_${fromDate}_${toDate}.${kind}`;
	}

	function filenameFromDisposition(headerValue) {
		if (!headerValue) return "";
		const utf8Match = /filename\*=UTF-8''([^;]+)/i.exec(headerValue);
		const plainMatch = /filename="?([^";]+)"?/i.exec(headerValue);
		let raw = utf8Match ? utf8Match[1] : plainMatch ? plainMatch[1] : "";
		if (!raw) return "";
		try {
			raw = decodeURIComponent(raw);
		} catch (e) {
			// keep raw value
		}
		const safe = String(raw).replace(/[\r\n"\\/]+/g, "-").trim();
		return safe || "";
	}

	function triggerBlobDownload(blob, filename) {
		const url = URL.createObjectURL(blob);
		const anchor = document.createElement("a");
		anchor.href = url;
		anchor.download = filename;
		anchor.style.display = "none";
		document.body.appendChild(anchor);
		anchor.click();
		anchor.remove();
		setTimeout(() => URL.revokeObjectURL(url), 1500);
	}

	function xmlEscapeText(value) {
		return String(value || "")
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;");
	}

	function collectExportCss() {
		const pieces = [];
		const seen = new Set();
		const pushRule = (text) => {
			if (!text || seen.has(text)) return;
			if (!text.includes(".ecf")) return;
			seen.add(text);
			pieces.push(text);
		};
		for (const sheet of Array.from(document.styleSheets || [])) {
			let rules;
			try {
				rules = sheet.cssRules;
			} catch (e) {
				continue;
			}
			if (!rules) continue;
			for (const rule of Array.from(rules)) {
				// Base desktop rules only: the export snapshot is fixed at 1280px
				// and must not inherit the current viewport's media-query layout.
				if (rule.type === 4 || (rule.cssText && rule.cssText.startsWith("@media"))) {
					continue;
				}
				pushRule(rule.cssText);
			}
		}
		return pieces.join("\n");
	}

	function buildExportSnapshotHtml(rootHtml, cssText) {
		const resetCss = `
html, body { margin: 0; padding: 0; background: #f3f1ec; }
.ecf-root { min-height: 0 !important; overflow: visible !important; width: 1280px !important; }
.ecf-root .ecf-shell { max-width: none !important; width: 1280px !important; padding: 28px 32px 34px !important; }
`;
		return `<!DOCTYPE html><html><head><meta charset="utf-8"><style>${resetCss}\n${cssText}</style></head><body>${rootHtml}</body></html>`;
	}

	function loadHiddenIframe(html, width) {
		return new Promise((resolve, reject) => {
			const iframe = document.createElement("iframe");
			iframe.setAttribute("aria-hidden", "true");
			iframe.setAttribute("tabindex", "-1");
			iframe.style.cssText = `position:fixed;left:-200000px;top:0;border:0;width:${width}px;height:1600px;visibility:hidden;pointer-events:none;`;
			let settled = false;
			const timer = setTimeout(() => {
				if (settled) return;
				settled = true;
				iframe.remove();
				reject(new Error(__("Snapshot render timed out.")));
			}, 15000);
			iframe.addEventListener("load", () => {
				if (settled) return;
				settled = true;
				clearTimeout(timer);
				resolve(iframe);
			});
			iframe.addEventListener("error", () => {
				if (settled) return;
				settled = true;
				clearTimeout(timer);
				iframe.remove();
				reject(new Error(__("Snapshot render failed.")));
			});
			iframe.srcdoc = html;
			document.body.appendChild(iframe);
		});
	}

	function loadImageFromSvg(svgMarkup) {
		return new Promise((resolve, reject) => {
			// A data: URL keeps the SVG origin-clean so canvas.toBlob() works;
			// blob: URLs with <foreignObject> taint the canvas in Chromium.
			const image = new Image();
			image.onload = () => resolve(image);
			image.onerror = () =>
				reject(new Error(__("PNG snapshot could not be rasterized.")));
			image.src =
				"data:image/svg+xml;charset=utf-8," + encodeURIComponent(svgMarkup);
		});
	}

	function canvasToBlob(canvas) {
		return new Promise((resolve, reject) => {
			canvas.toBlob((blob) => {
				if (blob) resolve(blob);
				else reject(new Error(__("PNG snapshot could not be encoded.")));
			}, "image/png");
		});
	}

	class ExecutiveCashflowPage {
		constructor(page) {
			this.page = page;
			this.page.wrapper.addClass("ecf-page-wrapper");
			this.page.set_title(__("Executive Cashflow"));
			this.page.set_secondary_action(__("Refresh"), () => this.refresh(), "refresh");
			this.state = {
				loading: false,
				error: null,
				errorKind: null,
				inlineError: null,
				payload: null,
				activePreset: "closed_ytd",
				presetLabel: "Closed YTD",
				customFrom: "",
				customTo: "",
				customError: null,
				requestSeq: 0,
				exportingPdf: false,
				exportingPng: false,
			};
			this.$main = this.page.main;
			this.$main.empty();
			this.$root = $('<div class="ecf-root"><div class="ecf-shell"></div></div>');
			this.$main.append(this.$root);
			this.$shell = this.$root.find(".ecf-shell");
			this.bindEvents();
			this.loadDefault();
		}

		bindEvents() {
			const rootEl = this.$root[0];

			rootEl.addEventListener("click", (event) => {
				const target = event.target;
				if (!target || !target.closest) return;

				const presetEl = target.closest(".ecf-preset");
				if (presetEl && rootEl.contains(presetEl)) {
					event.preventDefault();
					this.onPresetClick(presetEl.dataset.preset);
					return;
				}
				const refreshEl = target.closest(".ecf-refresh-btn");
				if (refreshEl && rootEl.contains(refreshEl)) {
					event.preventDefault();
					this.refresh();
					return;
				}
				const exportPdfEl = target.closest(".ecf-export-pdf-btn");
				if (exportPdfEl && rootEl.contains(exportPdfEl)) {
					event.preventDefault();
					this.exportPdf();
					return;
				}
				const exportPngEl = target.closest(".ecf-export-png-btn");
				if (exportPngEl && rootEl.contains(exportPngEl)) {
					event.preventDefault();
					this.exportPng();
					return;
				}
				const retryEl = target.closest(".ecf-retry-btn");
				if (retryEl && rootEl.contains(retryEl)) {
					event.preventDefault();
					this.retry();
					return;
				}
				const applyEl = target.closest("#ecf-apply-custom");
				if (applyEl && rootEl.contains(applyEl)) {
					event.preventDefault();
					this.applyCustom();
					return;
				}
				const setupLink = target.closest(".ecf-setup-panel a");
				if (setupLink) {
					const details = rootEl.querySelector(".ecf-setup-menu");
					if (details) details.removeAttribute("open");
					return;
				}
				const actionEl = target.closest("[data-action]");
				if (actionEl && rootEl.contains(actionEl)) {
					event.preventDefault();
					this.handleAction(actionEl.dataset.action, actionEl.dataset.bucket || "");
				}
			});

			rootEl.addEventListener("keydown", (event) => {
				if (event.key !== "Enter" && event.key !== " ") return;
				const target = event.target;
				if (!target || !target.closest) return;
				const actionEl = target.closest("[data-action]");
				if (!actionEl || !rootEl.contains(actionEl)) return;
				if (actionEl.tagName === "BUTTON" || actionEl.tagName === "A") return;
				event.preventDefault();
				actionEl.click();
			});

			rootEl.addEventListener("input", (event) => {
				const target = event.target;
				if (!target || !target.id) return;
				if (target.id === "ecf-custom-from") this.state.customFrom = target.value;
				if (target.id === "ecf-custom-to") this.state.customTo = target.value;
			});

			$(window).off("resize.ecf-cashflow");
			$(window).on(
				"resize.ecf-cashflow",
				frappe.utils.debounce(() => {
					if (!this.state.loading && this.state.payload && !this.state.error) {
						this.drawCharts();
					}
				}, 140)
			);
		}

		setupLinks() {
			return [
				{
					label: __("Inn Cashflow Settings"),
					desc: __("Company, hotel title, tolerance, non-cash modes"),
					href: "/app/inn-cashflow-settings",
				},
				{
					label: __("Inn Cashflow Bucket"),
					desc: __("GL account mapping and manual buckets"),
					href: "/app/inn-cashflow-bucket",
				},
				{
					label: __("Inn Cashflow Period Entry"),
					desc: __("Opening/closing bank anchors and manual lines"),
					href: "/app/inn-cashflow-period-entry",
				},
				{
					label: __("Front Desk Daily Revenue Recap"),
					desc: __("Revenue versus cash collected by channel"),
					href: "/app/query-report/Front%20Desk%20Daily%20Revenue%20Recap",
				},
			];
		}

		setupLinksHtml(buttonClass) {
			return this.setupLinks()
				.map(
					(link) =>
						`<a class="${buttonClass || "ecf-btn"}" href="${esc(link.href)}" target="_blank" rel="noopener">${esc(link.label)}</a>`
				)
				.join("");
		}

		// ------------------------------------------------------------------
		// Loading / fetching
		// ------------------------------------------------------------------
		async loadDefault() {
			if (this.state.loading) return;
			await this.fetchSummary(
				{},
				{ activePreset: "closed_ytd", presetLabel: "Closed YTD" }
			);
		}

		async fetchSummary(args, opts) {
			const requestSeq = ++this.state.requestSeq;
			const hadPayload = Boolean(this.state.payload);
			this.state.loading = true;
			this.state.error = null;
			this.state.errorKind = null;
			this.state.inlineError = null;
			this.state.customError = null;
			this.render();
			try {
				const payload = await callApi(
					"inn.api.cashflow_dashboard.get_summary",
					args || {}
				);
				if (requestSeq !== this.state.requestSeq) return;
				this.state.payload = payload;
				this.state.loading = false;
				this.state.error = null;
				this.state.errorKind = null;
				this.state.inlineError = null;
				this.state.customError = null;
				const payloadPreset = payload.period && payload.period.preset;
				this.state.activePreset = (opts && opts.activePreset) || "closed_ytd";
				this.state.presetLabel =
					(opts && opts.presetLabel) ||
					(payloadPreset === "closed_ytd" ? "Closed YTD" : "Closed YTD");
				if (payload.period) {
					this.state.customFrom = payload.period.from_date || "";
					this.state.customTo = payload.period.to_date || "";
				}
				this.render();
			} catch (error) {
				if (requestSeq !== this.state.requestSeq) return;
				const message = extractErrorMessage(error);
				this.state.loading = false;
				if (hadPayload && this.state.payload) {
					this.state.customError = message;
					this.state.inlineError = message;
					this.render();
					frappe.show_alert({ message: esc(message), indicator: "red" });
				} else {
					this.state.error = message;
					this.state.errorKind = classifyError(error, message);
					this.render();
				}
			}
		}

		async loadLastClosedMonth() {
			if (this.state.loading) return;
			const requestSeq = ++this.state.requestSeq;
			this.state.loading = true;
			this.state.error = null;
			this.state.inlineError = null;
			this.state.customError = null;
			this.render();
			try {
				const base = await callApi(
					"inn.api.cashflow_dashboard.get_summary",
					{}
				);
				if (requestSeq !== this.state.requestSeq) return;
				const basePreset = base.period && base.period.preset;
				if (basePreset === "closed_ytd" && base.period.to_date) {
					const range = monthRangeFor(base.period.to_date);
					const toDate = base.period.to_date;
					await this.fetchSummary(
						{ from_date: range.from, to_date: toDate },
						{
							activePreset: "last_closed_month",
							presetLabel: "Last Closed Month",
						}
					);
				} else {
					this.state.payload = base;
					this.state.loading = false;
					this.state.activePreset = "closed_ytd";
					this.state.presetLabel = "Closed YTD";
					if (base.period) {
						this.state.customFrom = base.period.from_date || "";
						this.state.customTo = base.period.to_date || "";
					}
					this.state.inlineError =
						"Belum ada periode Closed. Menampilkan rentang YTD provisional.";
					this.render();
					frappe.show_alert({
						message: __("Belum ada periode Closed untuk dipilih."),
						indicator: "orange",
					});
				}
			} catch (error) {
				if (requestSeq !== this.state.requestSeq) return;
				const message = extractErrorMessage(error);
				this.state.loading = false;
				if (this.state.payload) {
					this.state.inlineError = message;
					this.state.customError = message;
					this.render();
					frappe.show_alert({ message: esc(message), indicator: "red" });
				} else {
					this.state.error = message;
					this.state.errorKind = classifyError(error, message);
					this.render();
				}
			}
		}

		async loadThisMonth() {
			const range = monthRangeFor(todayString());
			this.state.customFrom = range.from;
			this.state.customTo = range.to;
			await this.fetchSummary(
				{ from_date: range.from, to_date: range.to },
				{ activePreset: "this_month", presetLabel: "This Month (Live)" }
			);
		}

		async applyCustom() {
			if (this.state.loading) return;
			const fromInput = this.$root.find("#ecf-custom-from");
			const toInput = this.$root.find("#ecf-custom-to");
			const fromDate = fromInput.length ? fromInput.val() : this.state.customFrom;
			const toDate = toInput.length ? toInput.val() : this.state.customTo;
			this.state.customFrom = fromDate || "";
			this.state.customTo = toDate || "";
			if (!fromDate || !toDate) {
				this.state.customError = "Pilih tanggal awal dan akhir terlebih dahulu.";
				this.render();
				return;
			}
			if (fromDate > toDate) {
				this.state.customError = "Tanggal awal tidak boleh setelah tanggal akhir.";
				this.render();
				return;
			}
			if (!isMonthStart(fromDate) || !isMonthEnd(toDate)) {
				this.state.customError =
					"Rentang kustom harus selaras bulan penuh: tanggal 1 sampai akhir bulan.";
				this.render();
				return;
			}
			this.state.customError = null;
			await this.fetchSummary(
				{ from_date: fromDate, to_date: toDate },
				{ activePreset: "custom", presetLabel: "Custom Range" }
			);
		}

		retry() {
			this.refresh();
		}

		refresh() {
			if (this.state.loading) return;
			this.state.customError = null;
			this.state.inlineError = null;
			switch (this.state.activePreset) {
				case "custom":
					this.applyCustom();
					break;
				case "last_closed_month":
					this.loadLastClosedMonth();
					break;
				case "this_month":
					this.loadThisMonth();
					break;
				case "closed_ytd":
				default:
					this.loadDefault();
					break;
			}
		}

		onPresetClick(preset) {
			if (this.state.loading) return;
			this.state.customError = null;
			this.state.inlineError = null;
			if (preset === "custom") {
				const period = (this.state.payload && this.state.payload.period) || {};
				if (!this.state.customFrom) {
					this.state.customFrom = period.from_date || "";
				}
				if (!this.state.customTo) {
					this.state.customTo = period.to_date || "";
				}
				this.state.activePreset = "custom";
				this.state.presetLabel = "Custom Range";
				this.render();
				return;
			}
			if (preset === "closed_ytd") {
				this.loadDefault();
			} else if (preset === "last_closed_month") {
				this.loadLastClosedMonth();
			} else if (preset === "this_month") {
				this.loadThisMonth();
			}
		}

		// ------------------------------------------------------------------
		// Rendering
		// ------------------------------------------------------------------
		render() {
			if (!this.$shell) return;
			const payload = this.state.payload;
			const inlineError = this.state.inlineError
				? this.renderInlineError(this.state.inlineError)
				: "";

			if (this.state.loading) {
				this.$shell.html(
					`${this.renderHero(payload)}${this.renderControls(payload)}${this.renderLoading()}`
				);
				return;
			}

			if (this.state.error) {
				this.$shell.html(
					`${this.renderHero(payload)}${this.renderControls(payload)}${inlineError}${this.renderError()}`
				);
				return;
			}

			if (!payload) {
				this.$shell.html(
					`${this.renderHero(null)}${this.renderControls(null)}${this.renderError()}`
				);
				return;
			}

			const buckets = Array.isArray(payload.outflows && payload.outflows.buckets)
				? payload.outflows.buckets
				: [];
			if (!buckets.length) {
				this.$shell.html(
					`${this.renderHero(payload)}${this.renderControls(payload)}${inlineError}${this.buildBanners(
						payload
					)}${this.renderEmptyConfig()}`
				);
				return;
			}

			const noDataBanner = this.buildNoDataBanner(payload);
			this.$shell.html(
				`${this.renderHero(payload)}${this.renderControls(payload)}${inlineError}${this.buildBanners(
					payload
				)}${noDataBanner}${this.buildKPIs(payload)}${this.buildFlowCard(
					payload
				)}<div class="ecf-grid-2">${this.buildDonutCard(
					payload
				)}${this.buildSummaryCard(payload)}</div>${this.buildFooter(payload)}`
			);
			this.drawCharts();
		}

		drawCharts() {
			const payload = this.state.payload;
			if (!payload) return;
			const flowHost = this.$root.find("#ecf-flow-chart")[0];
			const donutHost = this.$root.find("#ecf-donut-chart")[0];
			if (flowHost) charts().renderFlowChart(flowHost, payload);
			if (donutHost) charts().renderDonutChart(donutHost, payload);
		}

		notifyExport(message, indicator) {
			if (window.frappe && typeof frappe.show_alert === "function") {
				frappe.show_alert({ message: esc(message), indicator: indicator || "blue" });
			} else if (window.frappe && typeof frappe.msgprint === "function") {
				frappe.msgprint(esc(message));
			}
		}

		syncExportButtons() {
			if (!this.$root) return;
			const busy = this.state.exportingPdf || this.state.exportingPng;
			const canExport =
				Boolean(this.state.payload) &&
				!this.state.loading &&
				!this.state.error &&
				!busy;
			const pdfBtn = this.$root.find(".ecf-export-pdf-btn")[0];
			const pngBtn = this.$root.find(".ecf-export-png-btn")[0];
			const refreshBtn = this.$root.find(".ecf-refresh-btn")[0];
			if (pdfBtn) {
				pdfBtn.disabled = !canExport;
				pdfBtn.classList.toggle("is-loading", this.state.exportingPdf);
				const label = pdfBtn.querySelector(".ecf-export-label");
				if (label) {
					label.textContent = this.state.exportingPdf
						? __("Menyiapkan PDF…")
						: __("Export PDF");
				}
			}
			if (pngBtn) {
				pngBtn.disabled = !canExport;
				pngBtn.classList.toggle("is-loading", this.state.exportingPng);
				const label = pngBtn.querySelector(".ecf-export-label");
				if (label) {
					label.textContent = this.state.exportingPng
						? __("Menyiapkan PNG…")
						: __("Download PNG");
				}
			}
			if (refreshBtn) refreshBtn.disabled = busy;
		}

		async exportPdf() {
			if (this.state.exportingPdf || this.state.exportingPng) return;
			const payload = this.state.payload;
			if (!payload || this.state.loading || this.state.error) return;
			const period = payload.period || {};
			if (!period.from_date || !period.to_date) {
				this.notifyExport(__("Periode cashflow belum tersedia."), "red");
				return;
			}
			this.state.exportingPdf = true;
			this.syncExportButtons();
			try {
				const params = new URLSearchParams({
					from_date: period.from_date,
					to_date: period.to_date,
				});
				if (payload.company) params.set("company", payload.company);
				const response = await fetch(
					"/api/method/inn.api.cashflow_dashboard.export_pdf",
					{
						method: "POST",
						credentials: "same-origin",
						headers: {
							"X-Frappe-CSRF-Token": (window.frappe && frappe.csrf_token) || "",
							Accept: "application/pdf",
							"Content-Type":
								"application/x-www-form-urlencoded; charset=UTF-8",
						},
						body: params.toString(),
					}
				);
				if (!response.ok) {
					let errorPayload = null;
					try {
						errorPayload = await response.json();
					} catch (e) {
						errorPayload = null;
					}
					const fallback = errorPayload
						? errorPayload
						: { message: `HTTP ${response.status}` };
					throw new Error(extractErrorMessage(fallback));
				}
				const blob = await response.blob();
				if (!blob || !blob.size) {
					throw new Error(__("PDF kosong dari server."));
				}
				const filename =
					filenameFromDisposition(
						response.headers.get("Content-Disposition")
					) || downloadFilename("pdf", period, payload);
				triggerBlobDownload(blob, filename.endsWith(".pdf") ? filename : `${filename}.pdf`);
				this.notifyExport(__("PDF berhasil diunduh."), "green");
			} catch (error) {
				this.notifyExport(extractErrorMessage(error), "red");
			} finally {
				this.state.exportingPdf = false;
				this.syncExportButtons();
			}
		}

		async capturePngBlob() {
			const rootEl = this.$root && this.$root[0];
			if (!rootEl) {
				throw new Error(__("Dashboard belum siap untuk diekspor."));
			}
			const width = 1280;
			const clone = rootEl.cloneNode(true);
			clone
				.querySelectorAll(".ecf-hero-actions, .ecf-controls, .ecf-setup-menu")
				.forEach((el) => el.remove());
			clone.classList.add("ecf-export-snapshot");
			const cssText = collectExportCss();
			const snapshotHtml = buildExportSnapshotHtml(clone.outerHTML, cssText);
			const iframe = await loadHiddenIframe(snapshotHtml, width);
			try {
				const doc = iframe.contentDocument;
				const win = iframe.contentWindow;
				if (!doc || !win) {
					throw new Error(__("Snapshot tidak dapat dirender."));
				}
				if (doc.fonts && doc.fonts.ready) {
					try {
						await doc.fonts.ready;
					} catch (e) {
						// continue with available system fonts
					}
				}
				await new Promise((resolve) =>
					win.requestAnimationFrame(() =>
						win.requestAnimationFrame(resolve)
					)
				);
				const root = doc.querySelector(".ecf-root");
				if (!root) {
					throw new Error(__("Snapshot tidak memuat konten dashboard."));
				}
				const height = Math.max(
					1,
					Math.ceil(root.getBoundingClientRect().height || root.scrollHeight || 0)
				);
				if (height < 80) {
					throw new Error(__("Snapshot dashboard kosong."));
				}
				iframe.style.height = `${height}px`;
				const serializedRoot = new win.XMLSerializer().serializeToString(root);
				const styleEl = doc.querySelector("style");
				const styleText = xmlEscapeText(styleEl ? styleEl.textContent : cssText);
				const svgMarkup =
					`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">` +
					`<foreignObject x="0" y="0" width="${width}" height="${height}">` +
					`<div xmlns="http://www.w3.org/1999/xhtml" style="width:${width}px;height:${height}px;overflow:hidden;background:#f3f1ec;">` +
					`<style>${styleText}</style>${serializedRoot}</div>` +
					`</foreignObject></svg>`;
				const image = await loadImageFromSvg(svgMarkup);
				const scale = 2;
				const canvas = document.createElement("canvas");
				canvas.width = width * scale;
				canvas.height = height * scale;
				const ctx = canvas.getContext("2d");
				if (!ctx) {
					throw new Error(__("Canvas tidak tersedia untuk ekspor PNG."));
				}
				ctx.fillStyle = "#f3f1ec";
				ctx.fillRect(0, 0, canvas.width, canvas.height);
				ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
				const blob = await canvasToBlob(canvas);
				return { blob, width: canvas.width, height: canvas.height };
			} finally {
				iframe.remove();
			}
		}

		async exportPng() {
			if (this.state.exportingPdf || this.state.exportingPng) return;
			const payload = this.state.payload;
			if (!payload || this.state.loading || this.state.error) return;
			const period = payload.period || {};
			if (!period.from_date || !period.to_date) {
				this.notifyExport(__("Periode cashflow belum tersedia."), "red");
				return;
			}
			this.state.exportingPng = true;
			this.syncExportButtons();
			try {
				const result = await this.capturePngBlob();
				const filename = downloadFilename("png", period, payload);
				triggerBlobDownload(result.blob, filename);
				this.notifyExport(__("PNG 2× berhasil diunduh."), "green");
			} catch (error) {
				this.notifyExport(extractErrorMessage(error), "red");
			} finally {
				this.state.exportingPng = false;
				this.syncExportButtons();
			}
		}

		renderHero(payload) {
			const title = (payload && payload.hotel_title) || "Daily Inn";
			const subtitle =
				(payload && payload.hotel_subtitle) || "Executive Cashflow";
			const company = (payload && payload.company) || "";
			const currency = (payload && payload.currency) || "IDR";
			const period = payload && payload.period;
			const periodText = period
				? formatPeriodText(period)
				: this.state.loading
				? "Memuat periode…"
				: "—";
			const metaParts = [];
			if (company) metaParts.push(esc(company));
			if (currency) metaParts.push(esc(currency));
			if (period) {
				metaParts.push(
					`<span class="ecf-chip ${
						period.is_provisional ? "ecf-chip-amber" : "ecf-chip-green"
					}" style="padding:2px 7px;font-size:9.5px">${
						period.is_provisional ? "Provisional" : "Closed"
					}</span>`
				);
			}

			const setupPanel = this.setupLinks()
				.map(
					(link) =>
						`<a href="${esc(link.href)}" target="_blank" rel="noopener">${esc(
							link.label
						)}<small>${esc(link.desc)}</small></a>`
				)
				.join("");
			const exportDisabled =
				!payload ||
				this.state.loading ||
				Boolean(this.state.error) ||
				this.state.exportingPdf ||
				this.state.exportingPng;
			const exportBusy = this.state.exportingPdf || this.state.exportingPng;
			const disabledAttr = exportDisabled ? "disabled" : "";

			return `
			<header class="ecf-hero">
				<div class="ecf-hero-left">
					<div class="ecf-eyebrow">Daily Inn &middot; Executive Cashflow</div>
					<h1 class="ecf-title">${esc(title)}</h1>
					<p class="ecf-subtitle">
						<span>${esc(subtitle)}</span>
						${metaParts.length ? '<span class="ecf-dot-sep"></span>' : ""}
						${metaParts.join('<span class="ecf-dot-sep"></span>')}
						<span class="ecf-dot-sep"></span>
						<span>${esc(periodText)}</span>
					</p>
				</div>
				<div class="ecf-hero-actions">
					<details class="ecf-setup-menu">
						<summary class="ecf-btn" role="button" aria-label="Quick setup links">
							${__("Setup")}
							<svg viewBox="0 0 12 12" fill="none" aria-hidden="true"><path d="M2.5 4.5 6 8l3.5-3.5" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
						</summary>
						<div class="ecf-setup-panel">${setupPanel}</div>
					</details>
					<button type="button" class="ecf-btn ecf-export-pdf-btn ${
						this.state.exportingPdf ? "is-loading" : ""
					}" aria-label="Export PDF" ${disabledAttr}>
						<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 2.5h5l3 3V13a.5.5 0 0 1-.5.5h-7A.5.5 0 0 1 4 13V3a.5.5 0 0 1 .5-.5ZM9 2.5V6h3M6 9h4M6 11h3" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
						<span class="ecf-export-label">${
							this.state.exportingPdf ? __("Menyiapkan PDF…") : __("Export PDF")
						}</span>
					</button>
					<button type="button" class="ecf-btn ecf-export-png-btn ${
						this.state.exportingPng ? "is-loading" : ""
					}" aria-label="Download PNG" ${disabledAttr}>
						<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M2.5 3.5h11v9h-11zM2.5 10l3-2.5 2.5 2 2-1.5 3 2.5M10 5.75a.75.75 0 1 0 0-1.5.75.75 0 0 0 0 1.5Z" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
						<span class="ecf-export-label">${
							this.state.exportingPng ? __("Menyiapkan PNG…") : __("Download PNG")
						}</span>
					</button>
					<button type="button" class="ecf-btn ecf-btn-primary ecf-refresh-btn" ${
						exportBusy ? "disabled" : ""
					} aria-label="Refresh cashflow">
						<svg viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M13.2 8a5.2 5.2 0 1 1-1.5-3.65M13.2 2.8v3.1h-3.1" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
						${__("Refresh")}
					</button>
				</div>
			</header>`;
		}

		renderControls(payload) {
			const active = this.state.activePreset;
			const period = payload && payload.period;
			const fromValue =
				this.state.customFrom || (period && period.from_date) || "";
			const toValue = this.state.customTo || (period && period.to_date) || "";
			const disabled = this.state.loading ? "disabled" : "";
			const presetButtons = PRESETS.map((preset) => {
				const isActive = preset.id === active;
				return `<button type="button" class="ecf-preset ${
					isActive ? "is-active" : ""
				}" data-preset="${preset.id}" aria-pressed="${
					isActive ? "true" : "false"
				}" ${disabled}>${esc(preset.label)}</button>`;
			}).join("");

			const periodPill = payload
				? `<span class="ecf-period-pill"><span class="ecf-dot"></span>${esc(
						formatPeriodText(period)
					)}</span>`
				: "";

			return `
			<section class="ecf-controls" aria-label="Kontrol periode">
				<div class="ecf-preset-group" role="group" aria-label="Preset periode">
					${presetButtons}
				</div>
				<div class="ecf-custom-dates ${
					active === "custom" ? "is-visible" : ""
				}">
					<input id="ecf-custom-from" class="ecf-date-input" type="date" value="${esc(
						fromValue
					)}" aria-label="Tanggal awal" ${disabled} />
					<span aria-hidden="true">–</span>
					<input id="ecf-custom-to" class="ecf-date-input" type="date" value="${esc(
						toValue
					)}" aria-label="Tanggal akhir" ${disabled} />
					<button type="button" id="ecf-apply-custom" class="ecf-btn ecf-btn-primary" ${disabled}>${__(
						"Apply"
					)}</button>
				</div>
				<div class="ecf-controls-spacer"></div>
				${periodPill}
				${
					this.state.customError
						? `<div class="ecf-field-error" role="alert">${esc(
								this.state.customError
							)}</div>`
						: ""
				}
			</section>`;
		}

		renderInlineError(message) {
			return `
			<div class="ecf-banner ecf-banner-unmapped" role="alert">
				<span class="ecf-banner-icon">!</span>
				<div>
					<div class="ecf-banner-title">${__("Data belum diperbarui")}</div>
					<div class="ecf-banner-detail" style="color:#7f1d1d">${esc(
						message
					)}</div>
				</div>
			</div>`;
		}

		buildBanners(payload) {
			const parts = [];
			const period = payload.period || {};
			const recon = payload.reconciliation || {};
			const isProvisional = Boolean(period.is_provisional || recon.is_provisional);
			if (isProvisional) {
				const reasons =
					period.provisional_reasons ||
					recon.provisional_reasons ||
					[];
				const detail =
					period.banner_reason ||
					recon.banner_reason ||
					(Array.isArray(reasons) ? reasons.join(" ") : "");
				parts.push(`
				<div class="ecf-banner ecf-banner-provisional" role="status">
					<span class="ecf-banner-icon">!</span>
					<div>
						<div class="ecf-banner-title">Live / Provisional (Revenue live, Outflows partial)</div>
						${
							detail
								? `<div class="ecf-banner-detail">${esc(detail)}</div>`
								: ""
						}
					</div>
				</div>`);
			}

			const outflows = payload.outflows || {};
			const unmapped = Array.isArray(outflows.unmapped_gl_expenses)
				? outflows.unmapped_gl_expenses
				: [];
			if (unmapped.length) {
				const total = num(outflows.unmapped_gl_total);
				const accountNames = unmapped
					.slice(0, 4)
					.map(
						(item) =>
							`${esc(item.account_name || item.account || "GL")} (${esc(
								fmt(item.amount)
							)})`
					)
					.join(", ");
				const more = unmapped.length > 4 ? ` +${unmapped.length - 4} lainnya` : "";
				parts.push(`
				<div class="ecf-banner ecf-banner-unmapped" role="alert" aria-label="Unmapped GL Expenses">
					<span class="ecf-banner-icon">!</span>
					<div>
						<div class="ecf-banner-title">Unmapped GL Expenses &mdash; total ${esc(
							fmt(total)
						)}</div>
						<div class="ecf-banner-detail" style="color:#7f1d1d">
							GL belum dipetakan ke bucket: ${accountNames}${more}
							&nbsp;&middot;&nbsp;
							<a href="/app/inn-cashflow-bucket" target="_blank" rel="noopener">Atur di Inn Cashflow Bucket &rarr;</a>
						</div>
					</div>
				</div>`);
			}
			return parts.join("");
		}

		buildNoDataBanner(payload) {
			const inflows = payload.inflows || {};
			const outflows = payload.outflows || {};
			const recon = payload.reconciliation || {};
			const isZero =
				num(inflows.gross_revenue) === 0 &&
				num(inflows.total_cash_in) === 0 &&
				num(outflows.total_outflows) === 0 &&
				numOrNull(recon.opening_balance) === null;
			if (!isZero) return "";
			return `<div class="ecf-empty-banner">${__(
				"Belum ada transaksi atau saldo awal pada periode ini. Pilih periode lain atau lengkapi Inn Cashflow Period Entry / bucket."
			)}</div>`;
		}

		buildKPIs(payload) {
			const inflows = payload.inflows || {};
			const recon = payload.reconciliation || {};
			const gross = num(inflows.gross_revenue);
			const opening = numOrNull(recon.opening_balance);
			const available = numOrNull(recon.total_cash_available);
			const cashCollected = num(inflows.front_desk_cash_collected);
			const cityLedger = num(inflows.city_ledger_billed);
			const openUnpaid = num(inflows.open_folio_unpaid);
			const cityLedgerUnpaid = cityLedger + openUnpaid;
			const lateOta = num(inflows.late_ota_and_manual_inflows);

			return `
			<section class="ecf-kpi-strip" aria-label="KPI utama">
				<div class="ecf-kpi ecf-clickable" data-action="info_saldo_awal" role="button" tabindex="0" aria-label="Detail Saldo Awal">
					<div class="ecf-kpi-label">SALDO AWAL</div>
					<div class="ecf-kpi-value">${esc(fmt(opening))}</div>
					<div class="ecf-kpi-caption">Opening bank/cash anchor periode</div>
				</div>
				<div class="ecf-kpi ecf-kpi-gross ecf-clickable" data-action="gross_revenue" role="button" tabindex="0" aria-label="Detail Gross Revenue per channel">
					<div class="ecf-kpi-label">GROSS REVENUE</div>
					<div class="ecf-kpi-value ecf-kpi-value-sm">${esc(fmt(gross))}</div>
					<div class="ecf-bridge-strip">
						<button type="button" class="ecf-bridge-item" data-action="gross_revenue" aria-label="Detail Cash Collected per channel">
							<div class="ecf-bridge-item-label">CASH COLLECTED</div>
							<div class="ecf-bridge-item-value">${esc(fmt(cashCollected))}</div>
						</button>
						<button type="button" class="ecf-bridge-item" data-action="city_ledger_unpaid" aria-label="Detail City Ledger dan Unpaid per channel">
							<div class="ecf-bridge-item-label">CITY LEDGER / UNPAID</div>
							<div class="ecf-bridge-item-value">${esc(fmt(cityLedgerUnpaid))}</div>
						</button>
						<div class="ecf-bridge-item is-static">
							<div class="ecf-bridge-item-label">+ LATE OTA SETTLED</div>
							<div class="ecf-bridge-item-value">${esc(fmt(lateOta))}</div>
						</div>
					</div>
				</div>
				<div class="ecf-kpi ecf-kpi-available ecf-clickable" data-action="info_total_dana" role="button" tabindex="0" aria-label="Detail Total Dana Tersedia">
					<div class="ecf-kpi-label">TOTAL DANA TERSEDIA <small>Cash Basis</small></div>
					<div class="ecf-kpi-value">${esc(fmt(available))}</div>
					<div class="ecf-kpi-caption">Saldo awal + dana masuk tunai</div>
				</div>
			</section>`;
		}

		buildFlowCard(payload) {
			const recon = payload.reconciliation || {};
			const refValue = numOrNull(recon.total_cash_available);
			return `
			<section class="ecf-card ecf-flow-card" aria-labelledby="ecf-flow-title">
				<div class="ecf-card-head">
					<div>
						<h2 class="ecf-card-title" id="ecf-flow-title">Alur Dana: Masuk &minus; Keluar &minus; Sisa</h2>
						<p class="ecf-card-sub">Dana masuk, bucket pengeluaran, dan sisa saldo dalam satu pandangan${
							refValue !== null
								? ` &middot; Garis putus-putus = Total Dana Tersedia`
								: ""
						}</p>
					</div>
					<span class="ecf-chip">Cash Basis</span>
				</div>
				<div class="ecf-chart-wrap" id="ecf-flow-chart"></div>
			</section>`;
		}

		buildDonutCard(payload) {
			const model = charts().buildDonutModel(payload);
			const legendRows = model.legend
				.map((item) => {
					const action = item.isSisa ? "sisa" : "bucket";
					return `
					<li>
						<button type="button" data-action="${action}" data-bucket="${esc(
							item.bucket || ""
						)}" aria-label="${esc(
							`${item.label}: ${fmt(item.amount)} (${fmtPct(item.pct)})`
						)}">
							<span class="ecf-legend-dot" style="background:${esc(
								item.color
							)}"></span>
							<span class="ecf-legend-label">${esc(item.label)}</span>
							<span class="ecf-legend-pct">${esc(fmtPct(item.pct))}</span>
							<span class="ecf-legend-amount${
								item.isDeficit ? " is-negative" : ""
							}">${esc(fmt(item.amount))}</span>
						</button>
					</li>`;
				})
				.join("");
			return `
			<section class="ecf-card ecf-donut-card" aria-labelledby="ecf-donut-title">
				<div class="ecf-card-head">
					<div>
						<h2 class="ecf-card-title" id="ecf-donut-title">${esc(
							model.title || "Pembagian TOTAL Dana"
						)}</h2>
						<p class="ecf-card-sub">${esc(
							model.subtitle ||
								"Persentase setiap bucket dan sisa saldo terhadap total dana."
						)}</p>
					</div>
					<span class="ecf-chip">${esc(
						model.chipText || fmtPct(100)
					)}</span>
				</div>
				<div class="ecf-donut-body">
					<div class="ecf-donut-wrap" id="ecf-donut-chart"></div>
					<ul class="ecf-legend">${legendRows}</ul>
				</div>
			</section>`;
		}

		buildSummaryCard(payload) {
			const inflows = payload.inflows || {};
			const outflows = payload.outflows || {};
			const recon = payload.reconciliation || {};
			const buckets = Array.isArray(outflows.buckets) ? outflows.buckets : [];
			const gross = num(inflows.gross_revenue);
			const cashCollected = num(inflows.front_desk_cash_collected);
			const cityLedgerUnpaid =
				num(inflows.city_ledger_billed) + num(inflows.open_folio_unpaid);
			const lateOta = num(inflows.late_ota_and_manual_inflows);
			const status = recon.reconciliation_status || "provisional";
			const statusClass =
				status === "reconciled"
					? "ecf-status-reconciled"
					: status === "variance"
					? "ecf-status-variance"
					: "ecf-status-provisional";
			const statusLabel =
				status === "reconciled"
					? "Reconciled"
					: status === "variance"
					? "Variance"
					: "Provisional";

			const bucketRows = buckets
				.map((bucket, index) => {
					const color = charts().safeColor(
						bucket.color_hex,
						["#4F46E5", "#0EA5E9", "#F59E0B", "#EF4444", "#8B5CF6"][
							index % 5
						]
					);
					return `
					<button type="button" class="ecf-summary-row is-clickable" data-action="bucket" data-bucket="${esc(
						bucket.bucket_name || ""
					)}" aria-label="Detail bucket ${esc(bucket.bucket_name || "")}">
						<span class="ecf-summary-row-label"><span class="ecf-inline-dot" style="background:${esc(
							color
						)}"></span>${esc(bucket.bucket_name || "Bucket")}</span>
						<span class="ecf-summary-row-value">${esc(
							fmt(bucket.total_amount)
						)}</span>
					</button>`;
				})
				.join("");

			return `
			<section class="ecf-card ecf-summary-card" aria-labelledby="ecf-summary-title">
				<div class="ecf-summary-head">
					<div>
						<h2 class="ecf-card-title" id="ecf-summary-title">Ringkasan</h2>
						<p class="ecf-card-sub">Gross vs Collected dan rekonsiliasi bank anchor.</p>
					</div>
					<span class="ecf-status-badge ${statusClass}" data-recon-status="${esc(
						status
					)}">${esc(statusLabel)}</span>
				</div>

				<div class="ecf-summary-section">
					<p class="ecf-section-kicker">Gross vs Collected</p>
					<div class="ecf-bridge-rows">
						<button type="button" class="ecf-bridge-row is-primary" data-action="gross_revenue" aria-label="Detail Gross Revenue per channel">
							<span class="ecf-bridge-row-label">Gross Revenue <span class="ecf-row-arrow">&rarr;</span></span>
							<span class="ecf-bridge-row-value">${esc(fmt(gross))}</span>
						</button>
						<button type="button" class="ecf-bridge-row" data-action="gross_revenue" aria-label="Detail Cash Collected per channel">
							<span class="ecf-bridge-row-label">Cash Collected</span>
							<span class="ecf-bridge-row-value">${esc(fmt(cashCollected))}</span>
						</button>
						<button type="button" class="ecf-bridge-row" data-action="city_ledger_unpaid" aria-label="Detail City Ledger dan Unpaid per channel">
							<span class="ecf-bridge-row-label">City Ledger / Unpaid</span>
							<span class="ecf-bridge-row-value">${esc(fmt(cityLedgerUnpaid))}</span>
						</button>
						<div class="ecf-bridge-row is-static">
							<span class="ecf-bridge-row-label">+ Late OTA Settled</span>
							<span class="ecf-bridge-row-value">${esc(fmt(lateOta))}</span>
						</div>
					</div>
				</div>

				<div class="ecf-summary-section">
					<p class="ecf-section-kicker">Pengeluaran</p>
					<div class="ecf-summary-list">
						${bucketRows || '<div class="ecf-dialog-empty">Belum ada bucket pengeluaran.</div>'}
						<div class="ecf-summary-row ecf-total-row">
							<span class="ecf-summary-row-label">Total Pengeluaran</span>
							<span class="ecf-summary-row-value">${esc(
								fmt(outflows.total_outflows)
							)}</span>
						</div>
					</div>
				</div>

				<div class="ecf-summary-section">
					<p class="ecf-section-kicker">Bank Anchor Reconciliation</p>
					<div class="ecf-recon-grid">
						<div class="ecf-recon-row">
							<span class="ecf-recon-label">Expected Sisa Saldo</span>
							<span class="ecf-recon-value">${esc(
								fmt(recon.expected_sisa_saldo)
							)}</span>
						</div>
						<div class="ecf-recon-row">
							<span class="ecf-recon-label">Actual Bank Closing</span>
							<span class="ecf-recon-value">${esc(
								fmt(recon.actual_closing_balance)
							)}</span>
						</div>
					</div>
					<div class="ecf-selisih-row">
						<span class="ecf-selisih-label">Selisih / Unrecorded</span>
						<span class="ecf-selisih-right">
							<span class="ecf-selisih-value">${esc(
								fmt(recon.selisih_unrecorded)
							)}</span>
							<span class="ecf-status-badge ${statusClass}">${esc(
								statusLabel
							)}</span>
						</span>
					</div>
					<p class="ecf-summary-note">Toleransi rekonsiliasi: ${esc(
						fmt(recon.reconciliation_tolerance)
					)}${
						recon.has_closing_anchor === false
							? " · Closing anchor belum tersedia"
							: ""
					}${recon.has_opening_anchor === false ? " · Opening anchor belum tersedia" : ""}</p>
				</div>
			</section>`;
		}

		buildFooter(payload) {
			const recon = payload.reconciliation || {};
			const status = recon.reconciliation_status || "provisional";
			const statusClass =
				status === "reconciled"
					? "ecf-status-reconciled"
					: status === "variance"
					? "ecf-status-variance"
					: "ecf-status-provisional";
			const statusLabel =
				status === "reconciled"
					? "Reconciled"
					: status === "variance"
					? "Variance"
					: "Provisional";
			const actual = recon.actual_closing_balance;
			return `
			<footer class="ecf-footer-banner">
				<div class="ecf-footer-left">
					<div class="ecf-footer-kicker">Expected Sisa Saldo</div>
					<div class="ecf-footer-title">SISA SALDO</div>
					<div class="ecf-footer-sub">Saldo awal + dana masuk tunai &minus; total pengeluaran${
						actual !== null && actual !== undefined
							? ` &middot; Actual Bank Closing: ${esc(fmt(actual))}`
							: ""
					}</div>
				</div>
				<div class="ecf-footer-right">
					<div class="ecf-footer-value">${esc(
						fmt(recon.expected_sisa_saldo)
					)}</div>
					<span class="ecf-footer-status">${esc(statusLabel)}</span>
				</div>
			</footer>`;
		}

		renderLoading() {
			return `
			<div class="ecf-skeleton" aria-busy="true" aria-live="polite">
				<div class="ecf-skel-block" style="height:112px"></div>
				<div class="ecf-skel-block" style="height:310px"></div>
				<div style="display:grid;grid-template-columns:1fr 1fr;gap:14px">
					<div class="ecf-skel-block" style="height:250px"></div>
					<div class="ecf-skel-block" style="height:250px"></div>
				</div>
				<div class="ecf-loading-text" style="text-align:center">Memuat Executive Cashflow…</div>
			</div>`;
		}

		renderError() {
			const kind = this.state.errorKind;
			if (kind === "empty_config") {
				return this.renderEmptyConfig(this.state.error);
			}
			const permission = kind === "permission";
			return `
			<div class="ecf-state-card" role="alert">
				<div class="ecf-state-icon">${permission ? "&#128274;" : "!"}</div>
				<h2 class="ecf-state-title">${
					permission
						? "Akses ditolak"
						: "Gagal memuat Executive Cashflow"
				}</h2>
				<p class="ecf-state-text">${esc(
					this.state.error || "Terjadi kesalahan saat memuat data."
				)}${permission ? " Halaman ini hanya untuk Hotel Manager, Accounts Manager, dan System Manager." : ""}</p>
				<div class="ecf-state-actions">
					${
						permission
							? '<a class="ecf-btn" href="/app">Kembali ke Desk</a>'
							: '<button type="button" class="ecf-btn ecf-btn-primary ecf-retry-btn">Coba Lagi</button>'
					}
					${this.setupLinksHtml("ecf-btn")}
				</div>
			</div>`;
		}

		renderEmptyConfig(message) {
			return `
			<div class="ecf-state-card" role="status">
				<div class="ecf-state-icon">&#9881;</div>
				<h2 class="ecf-state-title">Konfigurasi cashflow belum lengkap</h2>
				<p class="ecf-state-text">${
					message
						? `${esc(message)} `
						: ""
				}Lengkapi Inn Cashflow Settings dan tambahkan minimal satu bucket pengeluaran (GL, Manual, atau Hybrid) agar Executive Cashflow dapat menampilkan alur dana lengkap.</p>
				<div class="ecf-state-actions">
					${this.setupLinksHtml("ecf-btn ecf-btn-primary")}
					<button type="button" class="ecf-btn ecf-retry-btn">Refresh</button>
				</div>
			</div>`;
		}

		// ------------------------------------------------------------------
		// Drilldowns and info dialogs
		// ------------------------------------------------------------------
		handleAction(action, bucket) {
			if (!action) return;
			switch (action) {
				case "gross_revenue":
					this.openChannelDrilldown("gross_revenue");
					break;
				case "city_ledger_unpaid":
					this.openChannelDrilldown("city_ledger_unpaid");
					break;
				case "bucket":
					this.openBucketDrilldown(bucket);
					break;
				case "sisa":
					this.openSisaInfo();
					break;
				case "info_saldo_awal":
					this.openSaldoAwalInfo();
					break;
				case "info_total_dana":
					this.openTotalDanaInfo();
					break;
				default:
					break;
			}
		}

		createDialog(title) {
			const dialog = new frappe.ui.Dialog({
				title: esc(title),
				size: "extra-large",
				fields: [{ fieldtype: "HTML", fieldname: "drilldown_body" }],
				primary_action_label: __("Tutup"),
				primary_action: () => {
					dialog.hide();
				},
			});
			dialog.show();
			const $body = dialog.fields_dict.drilldown_body.$wrapper;
			$body.html(
				`<div class="ecf-dialog"><div class="ecf-dialog-loading">Memuat rincian…</div></div>`
			);
			return { dialog, $body };
		}

		drilldownArgs(payload, section, bucket) {
			const args = {
				from_date: payload.period.from_date,
				to_date: payload.period.to_date,
				section: section,
				company: payload.company,
			};
			if (bucket) args.bucket = bucket;
			return args;
		}

		renderDialogError(error) {
			const message = extractErrorMessage(error);
			return `<div class="ecf-dialog">
				<div class="ecf-banner ecf-banner-unmapped" role="alert">
					<span class="ecf-banner-icon">!</span>
					<div>
						<div class="ecf-banner-title">Gagal memuat rincian</div>
						<div class="ecf-banner-detail" style="color:#7f1d1d">${esc(
							message
						)}</div>
					</div>
				</div>
			</div>`;
		}

		glReportUrl(company, fromDate, toDate, account) {
			const params = new URLSearchParams();
			if (company) params.set("company", company);
			params.set("from_date", fromDate);
			params.set("to_date", toDate);
			if (account) params.set("account", account);
			return `/app/query-report/General%20Ledger?${params.toString()}`;
		}

		revenueRecapUrl(company, fromDate, toDate) {
			const params = new URLSearchParams();
			if (company) params.set("company", company);
			params.set("from_date", fromDate);
			params.set("to_date", toDate);
			return `/app/query-report/Front%20Desk%20Daily%20Revenue%20Recap?${params.toString()}`;
		}

		async openBucketDrilldown(bucketName) {
			const payload = this.state.payload;
			if (!payload) return;
			const { dialog, $body } = this.createDialog(
				bucketName || __("Detail Bucket")
			);
			try {
				const args = this.drilldownArgs(payload, "outflow_bucket", bucketName);
				const data = await callApi(
					"inn.api.cashflow_dashboard.get_drilldown",
					args
				);
				$body.html(this.renderBucketDialog(data));
			} catch (error) {
				$body.html(this.renderDialogError(error));
			}
		}

		renderBucketDialog(data) {
			const bucket = data.bucket || {};
			const period = data.period || {};
			const company = data.company || "";
			const glAccounts = Array.isArray(bucket.gl_accounts)
				? bucket.gl_accounts
				: [];
			const manualLines = Array.isArray(bucket.manual_lines)
				? bucket.manual_lines
				: [];
			const glAmount = num(bucket.gl_amount);
			const manualAmount = num(bucket.manual_amount);
			const totalAmount = num(bucket.total_amount);
			const fromDate = period.from_date || "";
			const toDate = period.to_date || "";
			const canOpenGl = canOpenGeneralLedger();

			const glRows = glAccounts
				.map((item) => {
					const account = item.account || "";
					const accountLabel = esc(
						item.account_name || account || "GL Account"
					);
					const accountCell = canOpenGl
						? `<a href="${esc(
								this.glReportUrl(company, fromDate, toDate, account)
						  )}" target="_blank" rel="noopener">${accountLabel}</a>`
						: `<span class="ecf-dialog-account-name">${accountLabel}</span>`;
					return `<tr>
						<td><span class="ecf-badge ecf-badge-gl">GL</span>&nbsp; ${accountCell}<div class="ecf-dialog-notes">${esc(
							account
						)}</div></td>
						<td class="is-num">${esc(fmt(item.amount))}</td>
					</tr>`;
				})
				.join("");

			const manualRows = manualLines
				.map((line) => {
					const entryName = line.period_entry || "";
					const entryUrl = entryName
						? `/app/inn-cashflow-period-entry/${encodeURIComponent(entryName)}`
						: "";
					const entryLink = entryUrl
						? `<a href="${esc(entryUrl)}" target="_blank" rel="noopener">${esc(
								entryName
							)}</a>`
						: "—";
					return `<tr>
						<td><span class="ecf-badge ecf-badge-manual">Manual</span>&nbsp; ${entryLink}<div class="ecf-dialog-notes">${esc(
							line.period_start || ""
						)} – ${esc(line.period_end || "")}</div></td>
						<td>${esc(line.category_label || "—")}</td>
						<td class="ecf-dialog-notes">${esc(line.notes || "")}</td>
						<td class="is-num">${esc(fmt(line.amount))}</td>
					</tr>`;
				})
				.join("");

			return `
			<div class="ecf-dialog">
				<div class="ecf-dialog-meta">
					<span class="ecf-dialog-period">${esc(
						formatPeriodText(period)
					)} &middot; ${esc(company)}</span>
					${
						canOpenGl
							? `<a class="ecf-dialog-link" href="${esc(
									this.glReportUrl(company, fromDate, toDate, "")
							  )}" target="_blank" rel="noopener">Buka General Ledger ${esc(
									formatPeriodText(period)
							  )} &rarr;</a>`
							: `<span class="ecf-dialog-notes">General Ledger hanya tersedia untuk peran dengan akses laporan.</span>`
					}
				</div>
				<div class="ecf-dialog-stats">
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Total Bucket</div><div class="ecf-dialog-stat-value">${esc(
						fmt(totalAmount)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">GL</div><div class="ecf-dialog-stat-value">${esc(
						fmt(glAmount)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Manual</div><div class="ecf-dialog-stat-value">${esc(
						fmt(manualAmount)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">% Dana Tersedia</div><div class="ecf-dialog-stat-value">${esc(
						fmtPct(bucket.pct_of_available)
					)}</div></div>
				</div>
				<div class="ecf-dialog-section-title"><span class="ecf-badge ecf-badge-gl">GL</span> Akun GL</div>
				${
					glRows
						? `<div class="ecf-dialog-table-wrap"><table class="ecf-dialog-table">
							<thead><tr><th>Akun</th><th class="is-num">Jumlah</th></tr></thead>
							<tbody>${glRows}</tbody>
							<tfoot><tr><td>Total GL</td><td class="is-num">${esc(
								fmt(glAmount)
							)}</td></tr></tfoot>
						</table></div>`
						: `<div class="ecf-dialog-empty">Tidak ada akun GL dengan mutasi pada bucket ini.</div>`
				}
				<div class="ecf-dialog-section-title"><span class="ecf-badge ecf-badge-manual">Manual</span> Entri Manual</div>
				${
					manualRows
						? `<div class="ecf-dialog-table-wrap"><table class="ecf-dialog-table">
							<thead><tr><th>Period Entry</th><th>Kategori</th><th>Catatan</th><th class="is-num">Jumlah</th></tr></thead>
							<tbody>${manualRows}</tbody>
							<tfoot><tr><td colspan="3">Total Manual</td><td class="is-num">${esc(
								fmt(manualAmount)
							)}</td></tr></tfoot>
						</table></div>`
						: `<div class="ecf-dialog-empty">Tidak ada entri manual pada bucket ini.</div>`
				}
				<p class="ecf-dialog-total-note">Tie-out: GL ${esc(fmt(glAmount))} + Manual ${esc(
				fmt(manualAmount)
			)} = Total Bucket ${esc(
				fmt(totalAmount)
			)}. ${
				canOpenGl
					? "Klik nama akun untuk membuka General Ledger dengan filter akun dan tanggal periode ini; klik nama period entry untuk membuka dokumen manualnya."
					: "Nama akun ditampilkan tanpa link karena peran Anda tidak memiliki akses ke laporan General Ledger; klik nama period entry untuk membuka dokumen manualnya."
			}</p>
			</div>`;
		}

		async openChannelDrilldown(section) {
			const payload = this.state.payload;
			if (!payload) return;
			const title =
				section === "city_ledger_unpaid"
					? "City Ledger / Unpaid — Channel Breakdown"
					: "Gross Revenue — Channel Breakdown";
			const { dialog, $body } = this.createDialog(title);
			try {
				const args = this.drilldownArgs(payload, section);
				const data = await callApi(
					"inn.api.cashflow_dashboard.get_drilldown",
					args
				);
				$body.html(this.renderChannelDialog(data));
			} catch (error) {
				$body.html(this.renderDialogError(error));
			}
		}

		renderChannelDialog(data) {
			const period = data.period || {};
			const company = data.company || "";
			const channels = Array.isArray(data.channels) ? data.channels : [];
			const totals = data.totals || {};
			const fromDate = period.from_date || "";
			const toDate = period.to_date || "";
			const isCityLedger = data.section === "city_ledger_unpaid";
			const cityLedgerAndUnpaid = (row) =>
				num(row.city_ledger_billed) + num(row.open_folio_unpaid);
			const totalsCityLedgerAndUnpaid =
				num(totals.city_ledger_and_unpaid) ||
				num(totals.city_ledger_billed) + num(totals.open_folio_unpaid);
			const reportUrl = this.revenueRecapUrl(company, fromDate, toDate);

			const rows = channels
				.map((row) => {
					return `<tr>
						<td>${esc(row.channel || "Unassigned")}</td>
						<td class="is-num">${esc(fmt(row.gross_revenue))}</td>
						<td class="is-num">${esc(fmt(row.front_desk_cash_collected))}</td>
						<td class="is-num">${esc(fmt(row.city_ledger_billed))}</td>
						<td class="is-num">${esc(fmt(row.open_folio_unpaid))}</td>
						<td class="is-num">${esc(fmt(cityLedgerAndUnpaid(row)))}</td>
					</tr>`;
				})
				.join("");

			const mainLabel = isCityLedger ? "City Ledger / Unpaid" : "Gross Revenue";
			const mainValue = isCityLedger
				? totalsCityLedgerAndUnpaid
				: totals.gross_revenue;
			const cityLedgerChannels = channels.filter(
				(row) =>
					Math.abs(num(row.city_ledger_billed)) > 0.005 ||
					Math.abs(num(row.open_folio_unpaid)) > 0.005
			).length;
			const scopeNote = isCityLedger
				? `<p class="ecf-dialog-total-note">Menampilkan hanya channel dengan City Ledger / Unpaid &gt; 0. Subtotal Gross Revenue dan Cash Collected pada tabel adalah subtotal channel yang ditampilkan; angka total lintas channel tetap mengacu pada kartu KPI periode ini.</p>`
				: "";

			return `
			<div class="ecf-dialog">
				<div class="ecf-dialog-meta">
					<span class="ecf-dialog-period">${esc(
						formatPeriodText(period)
					)} &middot; ${esc(company)}</span>
					<a class="ecf-dialog-link" href="${esc(
						reportUrl
					)}" target="_blank" rel="noopener">Buka Front Desk Daily Revenue Recap &rarr;</a>
				</div>
				<div class="ecf-dialog-stats">
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">${esc(
						mainLabel
					)}</div><div class="ecf-dialog-stat-value">${esc(
				fmt(mainValue)
			)}</div></div>
					${
						isCityLedger
							? `<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">City Ledger Billed</div><div class="ecf-dialog-stat-value">${esc(
									fmt(totals.city_ledger_billed)
							  )}</div></div>
							<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Open Folio Unpaid</div><div class="ecf-dialog-stat-value">${esc(
									fmt(totals.open_folio_unpaid)
							  )}</div></div>
							<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Channel Terdampak</div><div class="ecf-dialog-stat-value">${esc(
									String(cityLedgerChannels)
							  )}</div></div>`
							: `<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Cash Collected</div><div class="ecf-dialog-stat-value">${esc(
									fmt(totals.front_desk_cash_collected)
							  )}</div></div>
							<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">City Ledger / Unpaid</div><div class="ecf-dialog-stat-value">${esc(
									fmt(
										num(totals.city_ledger_billed) +
											num(totals.open_folio_unpaid)
									)
							  )}</div></div>`
					}
				</div>
				${scopeNote}
				<div class="ecf-dialog-section-title">Channel Breakdown</div>
				${
					rows
						? `<div class="ecf-dialog-table-wrap"><table class="ecf-dialog-table">
							<thead><tr>
								<th>Channel</th>
								<th class="is-num">Gross Revenue</th>
								<th class="is-num">Cash Collected</th>
								<th class="is-num">City Ledger Billed</th>
								<th class="is-num">Open Folio Unpaid</th>
								<th class="is-num">City Ledger / Unpaid</th>
							</tr></thead>
							<tbody>${rows}</tbody>
							<tfoot><tr>
								<td>Total</td>
								<td class="is-num">${esc(fmt(totals.gross_revenue))}</td>
								<td class="is-num">${esc(
									fmt(totals.front_desk_cash_collected)
								)}</td>
								<td class="is-num">${esc(
									fmt(totals.city_ledger_billed)
								)}</td>
								<td class="is-num">${esc(
									fmt(totals.open_folio_unpaid)
								)}</td>
								<td class="is-num">${esc(
									fmt(totalsCityLedgerAndUnpaid)
								)}</td>
							</tr></tfoot>
						</table></div>`
						: `<div class="ecf-dialog-empty">Tidak ada channel pada periode ini.</div>`
				}
				<p class="ecf-dialog-total-note">${
					isCityLedger
						? `City Ledger / Unpaid = City Ledger Billed ${esc(
								fmt(totals.city_ledger_billed)
						  )} + Open Folio Unpaid ${esc(
								fmt(totals.open_folio_unpaid)
						  )} = ${esc(fmt(totalsCityLedgerAndUnpaid))}; tie-out dengan kartu KPI City Ledger / Unpaid periode ${esc(
								formatPeriodText(period)
						  )}.`
						: `Gross Revenue = jumlah gross seluruh channel = ${esc(
								fmt(totals.gross_revenue)
						  )}; tie-out dengan kartu KPI Gross Revenue periode ${esc(
								formatPeriodText(period)
						  )}.`
				} Buka Front Desk Daily Revenue Recap untuk melihat rincian harian per channel pada rentang tanggal yang sama.</p>
			</div>`;
		}

		openSaldoAwalInfo() {
			const payload = this.state.payload;
			if (!payload) return;
			const recon = payload.reconciliation || {};
			const period = payload.period || {};
			const { $body } = this.createDialog("Saldo Awal — Opening Bank Anchor");
			const reasons = period.provisional_reasons || recon.provisional_reasons || [];
			const html = `
			<div class="ecf-dialog">
				<div class="ecf-dialog-meta">
					<span class="ecf-dialog-period">${esc(
						formatPeriodText(period)
					)} &middot; ${esc(payload.company || "")}</span>
					<a class="ecf-dialog-link" href="/app/inn-cashflow-period-entry" target="_blank" rel="noopener">Buka Inn Cashflow Period Entry &rarr;</a>
				</div>
				<div class="ecf-dialog-stats">
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Saldo Awal</div><div class="ecf-dialog-stat-value">${esc(
						fmt(recon.opening_balance)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Opening Anchor</div><div class="ecf-dialog-stat-value">${
						recon.has_opening_anchor ? "Tersedia" : "Belum tersedia"
					}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Total Dana Tersedia</div><div class="ecf-dialog-stat-value">${esc(
						fmt(recon.total_cash_available)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Status</div><div class="ecf-dialog-stat-value">${
						recon.reconciliation_status === "reconciled"
							? "Reconciled"
							: recon.reconciliation_status === "variance"
							? "Variance"
							: "Provisional"
					}</div></div>
				</div>
				<p class="ecf-dialog-total-note">Saldo Awal berasal dari <strong>opening_bank_cash</strong> pada Inn Cashflow Period Entry bulan pertama periode ini. ${
					recon.has_opening_anchor
						? "Nilai ini menjadi bank anchor perhitungan Expected Sisa Saldo."
						: "Tanpa opening anchor yang valid, Saldo Awal dan Expected Sisa Saldo tidak dapat dihitung."
				}${
					reasons.length
						? ` Alasan provisional: ${esc(reasons.join(" "))}`
						: ""
				}</p>
			</div>`;
			$body.html(html);
		}

		openTotalDanaInfo() {
			const payload = this.state.payload;
			if (!payload) return;
			const inflows = payload.inflows || {};
			const recon = payload.reconciliation || {};
			const period = payload.period || {};
			const gross = num(inflows.gross_revenue);
			const cash = num(inflows.front_desk_cash_collected);
			const late = num(inflows.late_ota_and_manual_inflows);
			const opening = numOrNull(recon.opening_balance);
			const available = numOrNull(recon.total_cash_available);
			const { $body } = this.createDialog(
				"Total Dana Tersedia — Cash Basis Bridge"
			);
			const html = `
			<div class="ecf-dialog">
				<div class="ecf-dialog-meta">
					<span class="ecf-dialog-period">${esc(
						formatPeriodText(period)
					)} &middot; ${esc(payload.company || "")}</span>
					<a class="ecf-dialog-link" href="${esc(
						this.revenueRecapUrl(
							payload.company,
							period.from_date,
							period.to_date
						)
					)}" target="_blank" rel="noopener">Buka Front Desk Daily Revenue Recap &rarr;</a>
				</div>
				<div class="ecf-dialog-stats">
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Total Dana Tersedia</div><div class="ecf-dialog-stat-value">${esc(
						fmt(available)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Saldo Awal</div><div class="ecf-dialog-stat-value">${esc(
						fmt(opening)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Cash Collected</div><div class="ecf-dialog-stat-value">${esc(
						fmt(cash)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">+ Late OTA Settled</div><div class="ecf-dialog-stat-value">${esc(
						fmt(late)
					)}</div></div>
				</div>
				<div class="ecf-dialog-table-wrap"><table class="ecf-dialog-table">
					<thead><tr><th>Komponen Cash Basis</th><th class="is-num">Jumlah</th></tr></thead>
					<tbody>
						<tr><td>Saldo Awal (opening anchor)</td><td class="is-num">${esc(
							fmt(opening)
						)}</td></tr>
						<tr><td>Cash Collected (front desk cash)</td><td class="is-num">${esc(
							fmt(cash)
						)}</td></tr>
						<tr><td>+ Late OTA &amp; Manual Inflows</td><td class="is-num">${esc(
							fmt(late)
						)}</td></tr>
					</tbody>
					<tfoot><tr><td>Total Dana Tersedia (Cash Basis)</td><td class="is-num">${esc(
						fmt(available)
					)}</td></tr></tfoot>
				</table></div>
				<p class="ecf-dialog-total-note">Gross Revenue ${esc(
					fmt(gross)
				)} adalah revenue berbasis akrual; Total Dana Tersedia hanya menghitung saldo awal dan arus kas masuk tunai (Cash Collected + Late OTA/Manual Inflows). Selisih revenue versus kas tercermin pada City Ledger / Unpaid, voucher/non-cash, dan open folio unpaid.</p>
			</div>`;
			$body.html(html);
		}

		openSisaInfo() {
			const payload = this.state.payload;
			if (!payload) return;
			const recon = payload.reconciliation || {};
			const period = payload.period || {};
			const status = recon.reconciliation_status || "provisional";
			const statusClass =
				status === "reconciled"
					? "ecf-status-reconciled"
					: status === "variance"
					? "ecf-status-variance"
					: "ecf-status-provisional";
			const statusLabel =
				status === "reconciled"
					? "Reconciled"
					: status === "variance"
					? "Variance"
					: "Provisional";
			const reasons = period.provisional_reasons || recon.provisional_reasons || [];
			const { $body } = this.createDialog("Sisa Saldo — Bank Reconciliation");
			const html = `
			<div class="ecf-dialog">
				<div class="ecf-dialog-meta">
					<span class="ecf-dialog-period">${esc(
						formatPeriodText(period)
					)} &middot; ${esc(payload.company || "")}</span>
					<a class="ecf-dialog-link" href="/app/inn-cashflow-period-entry" target="_blank" rel="noopener">Buka Inn Cashflow Period Entry &rarr;</a>
				</div>
				<div class="ecf-dialog-stats">
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Expected Sisa Saldo</div><div class="ecf-dialog-stat-value">${esc(
						fmt(recon.expected_sisa_saldo)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Actual Bank Closing</div><div class="ecf-dialog-stat-value">${esc(
						fmt(recon.actual_closing_balance)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Selisih / Unrecorded</div><div class="ecf-dialog-stat-value">${esc(
						fmt(recon.selisih_unrecorded)
					)}</div></div>
					<div class="ecf-dialog-stat"><div class="ecf-dialog-stat-label">Status</div><div class="ecf-dialog-stat-value"><span class="ecf-status-badge ${statusClass}">${esc(
				statusLabel
			)}</span></div></div>
				</div>
				<p class="ecf-dialog-total-note">Expected Sisa Saldo = Total Dana Tersedia ${esc(
					fmt(recon.total_cash_available)
				)} &minus; Total Pengeluaran ${esc(
				fmt(recon.total_outflows)
			)}. Selisih / Unrecorded = Actual Bank Closing ${esc(
				fmt(recon.actual_closing_balance)
			)} &minus; Expected Sisa Saldo ${esc(
				fmt(recon.expected_sisa_saldo)
			)}. Toleransi rekonsiliasi: ${esc(
				fmt(recon.reconciliation_tolerance)
			)}.${
				reasons.length
					? ` Alasan provisional: ${esc(reasons.join(" "))}`
					: ""
			}</p>
			</div>`;
			$body.html(html);
		}
	}

	inn.cashflow.ExecutiveCashflowPage = ExecutiveCashflowPage;

	frappe.pages["executive-cashflow"] = frappe.pages["executive-cashflow"] || {};
	frappe.pages["executive-cashflow"].on_page_load = function (wrapper) {
		const page = frappe.ui.make_app_page({
			parent: wrapper,
			title: __("Executive Cashflow"),
			single_column: true,
		});
		wrapper.executive_cashflow_page = new ExecutiveCashflowPage(page);
	};
})();
