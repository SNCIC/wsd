import { Component, markup, onMounted, onWillStart, onWillUnmount, proxy, usePlugin } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { KeepLast } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { ActionManagerPlugin } from "@web/webclient/actions/action_plugin";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MesEsopBoard extends Component {
    static template = "mes_esop.EsopBoard";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = usePlugin(ActionManagerPlugin);
        this.keepLast = new KeepLast();
        this.refreshTimer = null;
        this.slideTimer = null;
        this.lastEsopKey = "";

        const params = this.props.action && this.props.action.params ? this.props.action.params : {};
        this.previewEsopId = params.esop_id || 0;
        this.refreshIntervalSec = 15;
        this.slideIntervalSec = 10;

        this.state = proxy({
            mode: this.previewEsopId ? "preview" : "station",
            loading: false,
            error: "",
            stations: [],
            stationId: 0,
            station: null,
            mo: null,
            node: null,
            esop: null,
            stepIndex: 0,
            docView: "steps",
            autoplay: true,
            generatedAt: "",
        });

        onWillStart(async () => {
            if (this.previewEsopId) {
                await this.loadPreview();
            } else {
                await this.refreshBoard();
            }
        });

        onMounted(() => {
            this.startRefreshTimer();
            this.startSlideTimer();
        });

        onWillUnmount(() => {
            this.stopRefreshTimer();
            this.stopSlideTimer();
        });
    }

    // ------------------------------------------------------------------
    // Data loading
    // ------------------------------------------------------------------
    async refreshBoard() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.keepLast.add(
                this.orm.call("mes.esop", "get_station_esop_board_data", [], {
                    workcenter_id: this.state.stationId || false,
                }),
            );
            this.state.stations = data.stations || [];
            this.state.station = data.station || null;
            this.state.mo = data.mo || null;
            this.state.node = data.node || null;
            this.state.esop = data.esop || null;
            this.state.generatedAt = data.generated_at || "";
            if (this.state.station) {
                this.state.stationId = this.state.station.id;
            }
            this.syncEsopSwitch();
        } catch (err) {
            this.state.error = err?.data?.message || err?.message || _t("Failed to load station ESOP board data.");
        } finally {
            this.state.loading = false;
        }
    }

    async loadPreview() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call("mes.esop", "get_esop_preview_data", [], {
                esop_id: this.previewEsopId,
            });
            this.state.esop = data;
            this.state.node = data.node || null;
            this.syncEsopSwitch();
        } catch (err) {
            this.state.error = err?.data?.message || err?.message || _t("Failed to load ESOP preview data.");
        } finally {
            this.state.loading = false;
        }
    }

    /** Reset step pagination when the board switched to another ESOP / MO. */
    syncEsopSwitch() {
        const esop = this.state.esop;
        const key = esop && esop.esop_id ? `${esop.esop_id}-${esop.version || ""}` : "none";
        if (key !== this.lastEsopKey) {
            this.lastEsopKey = key;
            this.state.stepIndex = 0;
            this.state.docView = "steps";
        }
    }

    /**
     * Toggle between the structured-steps view and the original SOP file
     * (only available when the ESOP carries both).
     */
    toggleDocView() {
        this.state.docView = this.state.docView === "file" ? "steps" : "file";
    }

    // ------------------------------------------------------------------
    // Timers: 15s auto refresh + 10s step carousel
    // ------------------------------------------------------------------
    startRefreshTimer() {
        this.stopRefreshTimer();
        if (this.state.mode === "station" && this.refreshIntervalSec > 0) {
            this.refreshTimer = window.setInterval(() => {
                this.refreshBoard();
            }, this.refreshIntervalSec * 1000);
        }
    }

    stopRefreshTimer() {
        if (this.refreshTimer !== null) {
            window.clearInterval(this.refreshTimer);
            this.refreshTimer = null;
        }
    }

    startSlideTimer() {
        this.stopSlideTimer();
        if (this.state.autoplay && this.slideIntervalSec > 0) {
            this.slideTimer = window.setInterval(() => {
                if (this.esopView === "steps" && this.esopSteps.length) {
                    this.nextStep();
                }
            }, this.slideIntervalSec * 1000);
        }
    }

    stopSlideTimer() {
        if (this.slideTimer !== null) {
            window.clearInterval(this.slideTimer);
            this.slideTimer = null;
        }
    }

    toggleAutoplay() {
        this.state.autoplay = !this.state.autoplay;
        this.startSlideTimer();
    }

    // ------------------------------------------------------------------
    // Step pagination
    // ------------------------------------------------------------------
    get esop() {
        return this.state.esop;
    }

    get esopSteps() {
        return (this.esop && this.esop.steps) || [];
    }

    /** True when the ESOP ships both structured steps and the original file. */
    get canSwitchDoc() {
        const esop = this.esop;
        return Boolean(
            esop && esop.doc_type === "steps" && esop.has_steps && esop.has_file,
        );
    }

    get currentStep() {
        const steps = this.esopSteps;
        if (!steps.length) {
            return null;
        }
        const idx = Math.min(this.state.stepIndex, steps.length - 1);
        return steps[idx];
    }

    nextStep() {
        const steps = this.esopSteps;
        if (steps.length) {
            this.state.stepIndex = (this.state.stepIndex + 1) % steps.length;
        }
    }

    prevStep() {
        const steps = this.esopSteps;
        if (steps.length) {
            this.state.stepIndex = (this.state.stepIndex - 1 + steps.length) % steps.length;
        }
    }

    goToStep(idx) {
        if (idx >= 0 && idx < this.esopSteps.length) {
            this.state.stepIndex = idx;
        }
    }

    // ------------------------------------------------------------------
    // View helpers
    // ------------------------------------------------------------------
    get esopView() {
        const esop = this.esop;
        if (!esop || esop.source === "none") {
            return "empty";
        }
        if (esop.doc_type === "steps") {
            // A steps ESOP may also carry the original controlled document:
            // the operator can flip to it with the "原件" toggle.
            if (this.state.docView === "file" && esop.has_file) {
                return esop.is_pdf ? "pdf" : "image";
            }
            if (esop.has_steps) {
                return "steps";
            }
            return esop.has_file ? (esop.is_pdf ? "pdf" : "image") : "empty";
        }
        if (esop.doc_type === "file") {
            return esop.is_pdf ? "pdf" : "image";
        }
        if (esop.doc_type === "html") {
            return "html";
        }
        if (esop.doc_type === "url") {
            return "url";
        }
        return "empty";
    }

    get esopSourceLabel() {
        const map = {
            product_variant_esop: _t("Variant ESOP"),
            product_template_esop: _t("Product ESOP"),
            operation_general: _t("General Rule"),
            preview: _t("Preview"),
        };
        const src = this.esop && this.esop.source;
        return map[src] || src || "";
    }

    get esopHtml() {
        return markup((this.esop && this.esop.instruction_html) || "");
    }

    get progressKey() {
        const esopId = (this.esop && this.esop.esop_id) || 0;
        return `${esopId}-${this.state.stepIndex}`;
    }

    stdSecondsLabel(step) {
        const sec = step && step.std_seconds ? Number(step.std_seconds) : 0;
        if (!sec) {
            return "";
        }
        if (sec < 60) {
            return `${sec}s`;
        }
        return `${Math.floor(sec / 60)}m${String(sec % 60).padStart(2, "0")}s`;
    }

    // ------------------------------------------------------------------
    // Top bar actions
    // ------------------------------------------------------------------
    onSelectStation(ev) {
        this.state.stationId = Number(ev.target.value) || 0;
        this.refreshBoard();
    }

    toggleBrowserFullscreen() {
        if (document.fullscreenElement) {
            document.exitFullscreen();
        } else if (document.documentElement.requestFullscreen) {
            document.documentElement.requestFullscreen();
        }
    }

    exitBoard() {
        if (this.previewEsopId) {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: "mes.esop",
                res_id: this.previewEsopId,
                view_mode: "form",
            });
        } else {
            this.action.doAction("mes_esop.mes_esop_action");
        }
    }
}

registry.category("actions").add("mes_esop_board", MesEsopBoard);
