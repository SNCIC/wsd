import { Component, markup, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MesScanWorkbench extends Component {
    static template = "mes_core.ScanWorkbench";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.scanMutex = new Mutex();
        this.scanInputRef = useRef("scanInputRef");

        this.state = useState({
            workcenters: [],
            nodes: [],
            defectCodes: [],
            selectedWorkcenterId: 0,
            selectedNodeId: 0,
            selectedResult: "pass",
            selectedDefectId: 0,
            qtyGoodInput: "",
            qtyNgInput: "",
            qtyScrapInput: "",
            snInput: "",
            busy: false,
            bannerStatus: "idle", // idle | pass | fail | error
            bannerTitle: _t("Ready to Scan"),
            bannerDetail: _t("Select station and scan a board or panel barcode."),
            recentLogs: [],
            // ESOP side panel
            esopData: null,
            esopVisible: true,
            esopExpanded: false,
            esopLoading: false,
            esopStepIndex: 0,
        });

        onWillStart(async () => {
            await this.loadMasterData();
            await this.refreshEsop();
        });

        onMounted(() => {
            this.focusScanInput();
        });
    }

    async loadMasterData() {
        const [workcenters, nodes, defectCodes] = await Promise.all([
            this.orm.searchRead(
                "mrp.workcenter",
                [["wc_type", "in", ["station", "line"]]],
                ["id", "name", "station_code", "current_mo_id"],
                { order: "sequence, id" },
            ),
            this.orm.searchRead(
                "mes.route.node",
                [["track_mode", "in", ["sn_pass", "lot_pass"]]],
                ["id", "name", "code", "route_id", "node_type", "track_mode", "workcenter_ids"],
                { order: "sequence, id" },
            ),
            this.orm.searchRead(
                "mes.defect.code",
                [["active", "=", true]],
                ["id", "code", "name"],
                { order: "code, id" },
            ),
        ]);
        this.state.workcenters = workcenters;
        this.state.nodes = nodes;
        this.state.defectCodes = defectCodes;
        if (workcenters.length && !this.state.selectedWorkcenterId) {
            this.state.selectedWorkcenterId = workcenters[0].id;
        }
        this.syncNodeForWorkcenter();
    }

    // ------------------------------------------------------------------
    // ESOP side panel (auto-refresh, zero click)
    // ------------------------------------------------------------------
    async refreshEsop() {
        if (!this.state.selectedWorkcenterId) {
            return;
        }
        this.state.esopLoading = true;
        try {
            const wcId = this.state.selectedWorkcenterId;
            const [wcRow] = await this.orm.searchRead(
                "mrp.workcenter",
                [["id", "=", wcId]],
                ["id", "name", "station_code", "current_mo_id"],
            );
            if (wcRow) {
                const idx = this.state.workcenters.findIndex((w) => w.id === wcId);
                if (idx >= 0) {
                    this.state.workcenters[idx].current_mo_id = wcRow.current_mo_id;
                }
            }
            const moId = wcRow && wcRow.current_mo_id ? wcRow.current_mo_id[0] : false;
            const data = await this.orm.call("mes.esop", "get_workbench_esop", [], {
                mo_id: moId,
                node_id: this.state.selectedNodeId || false,
            });
            this.state.esopData = data;
            this.state.esopStepIndex = 0;
        } catch {
            this.state.esopData = null;
        } finally {
            this.state.esopLoading = false;
        }
    }

    toggleEsopPanel() {
        this.state.esopVisible = !this.state.esopVisible;
        if (this.state.esopVisible && !this.state.esopData) {
            this.refreshEsop();
        }
    }

    toggleEsopExpanded() {
        this.state.esopExpanded = !this.state.esopExpanded;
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

    get filteredNodes() {
        // every node stays selectable (workcenter_ids is a preference, not a
        // restriction); nodes preferring the current station come first
        const wcId = this.state.selectedWorkcenterId;
        if (!wcId) {
            return this.state.nodes;
        }
        const preferred = (n) => Array.isArray(n.workcenter_ids) && n.workcenter_ids.includes(wcId);
        return [
            ...this.state.nodes.filter(preferred),
            ...this.state.nodes.filter((n) => !preferred(n)),
        ];
    }

    syncNodeForWorkcenter() {
        // switching station defaults the node to that station's first
        // preferred node; the operator may still pick any other
        const wcId = this.state.selectedWorkcenterId;
        const preferred = this.state.nodes.filter(
            (n) => Array.isArray(n.workcenter_ids) && n.workcenter_ids.includes(wcId),
        );
        let changed = false;
        if (preferred.length) {
            if (!preferred.some((n) => n.id === this.state.selectedNodeId)) {
                this.state.selectedNodeId = preferred[0].id;
                changed = true;
            }
        } else if (!this.state.nodes.some((n) => n.id === this.state.selectedNodeId)) {
            this.state.selectedNodeId = this.state.nodes.length ? this.state.nodes[0].id : 0;
            changed = true;
        }
        if (changed) {
            this.state.qtyGoodInput = "";
            this.state.qtyNgInput = "";
            this.state.qtyScrapInput = "";
        }
    }

    focusScanInput() {
        if (this.state.esopExpanded) {
            return;
        }
        const el = this.scanInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    onSelectWorkcenter(ev) {
        this.state.selectedWorkcenterId = Number(ev.target.value) || 0;
        this.syncNodeForWorkcenter();
        this.refreshEsop();
        this.focusScanInput();
    }

    onSelectNode(ev) {
        this.state.selectedNodeId = Number(ev.target.value) || 0;
        this.state.qtyGoodInput = "";
        this.state.qtyNgInput = "";
        this.state.qtyScrapInput = "";
        this.refreshEsop();
        this.focusScanInput();
    }

    isLotPassNode() {
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        return Boolean(node && node.track_mode === "lot_pass");
    }

    onSelectDefect(ev) {
        this.state.selectedDefectId = Number(ev.target.value) || 0;
        this.focusScanInput();
    }

    setResultMode(mode) {
        this.state.selectedResult = mode;
        this.focusScanInput();
    }

    onScanKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.submitScan();
        }
    }

    submitScan() {
        const sn = this.state.snInput.trim();
        if (!sn || !this.state.selectedNodeId || !this.state.selectedWorkcenterId) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Missing Input");
            this.state.bannerDetail = _t("Select a work center, process node, and scan a valid SN.");
            this.focusScanInput();
            return;
        }
        return this.scanMutex.exec(() => this.executeScan(sn));
    }

    async executeScan(sn) {
        this.state.busy = true;
        try {
            const params = {
                sn,
                node_id: this.state.selectedNodeId,
                workcenter_id: this.state.selectedWorkcenterId,
                result: this.state.selectedResult,
                defect_code_id: this.state.selectedResult === "fail" ? this.state.selectedDefectId || false : false,
            };
            if (this.isLotPassNode()) {
                const hasGood = String(this.state.qtyGoodInput).trim() !== "";
                const hasNg = String(this.state.qtyNgInput).trim() !== "";
                const hasScrap = String(this.state.qtyScrapInput).trim() !== "";
                if (hasGood || hasNg || hasScrap) {
                    params.qty_good = hasGood ? Number(this.state.qtyGoodInput) : 0;
                    params.qty_ng = hasNg ? Number(this.state.qtyNgInput) : 0;
                    params.qty_scrap = hasScrap ? Number(this.state.qtyScrapInput) : 0;
                }
            }
            const res = await this.orm.call("mes.unit", "action_scan_pass", [], params);
            const isPass = this.state.selectedResult === "pass";
            this.state.bannerStatus = isPass ? "pass" : "fail";
            this.state.bannerTitle = isPass ? _t("PASS - %s", sn) : _t("NG RECORDED - %s", sn);
            const nextText = (res.next_nodes || []).join(", ") || _t("Completed");
            const splitParts = [];
            if (res.ng_split_sn) {
                splitParts.push(_t("NG Split: %s", res.ng_split_sn));
            }
            if (res.scrap_split_sn) {
                splitParts.push(_t("Scrap Split: %s", res.scrap_split_sn));
            }
            const splitSuffix = splitParts.length ? ` (${splitParts.join(", ")})` : "";
            this.state.bannerDetail =
                res.status === "duplicate"
                    ? _t("Duplicate scan ignored within 2s debounce window.")
                    : _t("Unit state: %(state)s | Next: %(next)s", {
                          state: res.state,
                          next: nextText,
                      }) + splitSuffix;
            this.state.recentLogs.unshift({
                id: `${Date.now()}-${sn}`,
                time: new Date().toLocaleTimeString(),
                sn,
                result: this.state.selectedResult.toUpperCase(),
                status: res.state || res.status,
                detail: nextText + splitSuffix,
            });
            if (this.state.recentLogs.length > 20) {
                this.state.recentLogs.pop();
            }
            // MO may have been bound/switched on the station: refresh ESOP (zero click)
            this.refreshEsop();
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Station validation rejected the scan.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("BLOCKED - %s", sn);
            this.state.bannerDetail = msg;
        } finally {
            this.state.snInput = "";
            this.state.qtyGoodInput = "";
            this.state.qtyNgInput = "";
            this.state.qtyScrapInput = "";
            this.state.busy = false;
            this.focusScanInput();
        }
    }

    exitFullscreen() {
        this.action.doAction("mes_core.mes_unit_action");
    }
}

registry.category("actions").add("mes_core_scan_workbench", MesScanWorkbench);
