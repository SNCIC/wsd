import { Component, markup, proxy, t, useProps } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useLayoutEffect } from "@web/owl2/utils";

/**
 * Resident ESOP side panel for the MES Scan Station Workbench.
 *
 * The workbench core (mes_core) exposes a generic side-panel slot through the
 * "mes_scan_workbench_panels" registry category. This component registers
 * itself there: when mes_esop is installed the operator gets the SOP panel
 * exactly as before; without mes_esop the workbench simply renders no panel
 * and never calls mes.esop.
 */
export class ScanWorkbenchEsopPanel extends Component {
    static template = "mes_esop.ScanWorkbenchEsopPanel";
    props = useProps({ workbench: t.object() });

    setup() {
        this.orm = useService("orm");

        this.state = proxy({
            esopData: null,
            esopLoading: false,
            esopExpanded: false,
            esopStepIndex: 0,
        });

        // Refresh on mount and every time the workbench bumps its refresh
        // tick (MO / station / node selection change, or a successful scan).
        useLayoutEffect(
            () => {
                this.refreshEsop();
            },
            () => [this.props.workbench.state.panelRefreshTick],
        );
    }

    get workbench() {
        return this.props.workbench;
    }

    // ------------------------------------------------------------------
    // ESOP payload (auto-refresh, zero click)
    // ------------------------------------------------------------------
    async refreshEsop() {
        const workbench = this.props.workbench;
        if (!workbench.state.selectedWorkcenterId) {
            return;
        }
        this.state.esopLoading = true;
        try {
            const wcId = workbench.state.selectedWorkcenterId;
            const [wcRow] = await this.orm.searchRead(
                "mrp.workcenter",
                [["id", "=", wcId]],
                ["id", "name", "station_code", "current_mo_id"],
            );
            const moId = wcRow && wcRow.current_mo_id ? wcRow.current_mo_id[0] : false;
            const data = await this.orm.call("mes.esop", "get_workbench_esop", [], {
                mo_id: moId,
                node_id: workbench.state.selectedNodeId || false,
            });
            this.state.esopData = data;
            this.state.esopStepIndex = 0;
        } catch {
            this.state.esopData = null;
        } finally {
            this.state.esopLoading = false;
        }
    }

    toggleEsopExpanded() {
        this.state.esopExpanded = !this.state.esopExpanded;
        // let the workbench know a panel grabbed the fullscreen overlay so it
        // keeps the focus on the panel instead of the scan input
        this.props.workbench.state.panelExpanded = this.state.esopExpanded;
    }

    get esopSteps() {
        return (this.state.esopData && this.state.esopData.steps) || [];
    }

    get currentEsopStep() {
        const steps = this.esopSteps;
        if (!steps.length) {
            return null;
        }
        const idx = Math.min(this.state.esopStepIndex, steps.length - 1);
        return steps[idx];
    }

    get esopView() {
        const esop = this.state.esopData;
        if (!esop || esop.source === "none") {
            return "empty";
        }
        if (esop.doc_type === "steps") {
            return esop.has_steps ? "steps" : "empty";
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
        const src = this.state.esopData && this.state.esopData.source;
        return map[src] || src || "";
    }

    get esopHtml() {
        return markup((this.state.esopData && this.state.esopData.instruction_html) || "");
    }

    nextEsopStep() {
        const steps = this.esopSteps;
        if (steps.length) {
            this.state.esopStepIndex = (this.state.esopStepIndex + 1) % steps.length;
        }
    }

    prevEsopStep() {
        const steps = this.esopSteps;
        if (steps.length) {
            this.state.esopStepIndex =
                (this.state.esopStepIndex - 1 + steps.length) % steps.length;
        }
    }

    goToEsopStep(idx) {
        if (idx >= 0 && idx < this.esopSteps.length) {
            this.state.esopStepIndex = idx;
        }
    }
}

registry.category("mes_scan_workbench_panels").add("mes_esop", {
    sequence: 10,
    icon: "book",
    toggleLabel: "查看 SOP",
    Component: ScanWorkbenchEsopPanel,
});
