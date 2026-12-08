import { Component, markup, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export class MesScanWorkbench extends Component {
    static template = "mes_core.ScanWorkbench";
    static props = { ...standardActionServiceProps };

    static MO_FIELDS = [
        "id", "name", "product_id", "product_qty",
        "mes_unit_count", "mes_done_unit_count", "mes_route_id",
    ];
    static LAST_MO_KEY = "mes_core.scan_workbench.last_mo_id";

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.scanMutex = new Mutex();
        this.scanInputRef = useRef("scanInputRef");
        this.moScanInputRef = useRef("moScanInputRef");

        this.state = useState({
            mos: [],
            workcenters: [],
            nodes: [],
            defectCodes: [],
            selectedMoId: 0,
            selectedWorkcenterId: 0,
            selectedNodeId: 0,
            selectedResult: "pass",
            selectedDefectId: 0,
            moScanInput: "",
            qtyGoodInput: "",
            qtyNgInput: "",
            qtyScrapInput: "",
            snInput: "",
            busy: false,
            bannerStatus: "idle", // idle | pass | fail | error
            bannerTitle: _t("Ready to Scan"),
            bannerDetail: _t("Select manufacturing order and station, then scan a board or panel barcode."),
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
        const [workcenters, nodes, defectCodes, mos] = await Promise.all([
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
            this.orm.searchRead(
                "mrp.production",
                [["state", "not in", ["done", "cancel"]], ["mes_route_id", "!=", false]],
                this.constructor.MO_FIELDS,
                { order: "id desc", limit: 200 },
            ),
        ]);
        this.state.workcenters = workcenters;
        this.state.nodes = nodes;
        this.state.defectCodes = defectCodes;
        this.state.mos = mos;
        if (workcenters.length && !this.state.selectedWorkcenterId) {
            this.state.selectedWorkcenterId = workcenters[0].id;
        }
        this.syncNodeForWorkcenter();
        // restore the last selected MO (still open and routable)
        const cachedMoId = Number(localStorage.getItem(this.constructor.LAST_MO_KEY) || 0);
        if (cachedMoId && mos.some((mo) => mo.id === cachedMoId)) {
            this.applyMoSelection(cachedMoId);
        }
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

    get selectedMo() {
        return this.state.mos.find((mo) => mo.id === this.state.selectedMoId) || null;
    }

    get selectableNodes() {
        // MO selected -> only that order's route nodes; otherwise every node
        const mo = this.selectedMo;
        const routeId = mo && mo.mes_route_id ? mo.mes_route_id[0] : 0;
        if (!routeId) {
            return this.state.nodes;
        }
        return this.state.nodes.filter((n) => n.route_id && n.route_id[0] === routeId);
    }

    get filteredNodes() {
        // every node stays selectable (workcenter_ids is a preference, not a
        // restriction); nodes preferring the current station come first
        const nodes = this.selectableNodes;
        const wcId = this.state.selectedWorkcenterId;
        if (!wcId) {
            return nodes;
        }
        const preferred = (n) => Array.isArray(n.workcenter_ids) && n.workcenter_ids.includes(wcId);
        return [
            ...nodes.filter(preferred),
            ...nodes.filter((n) => !preferred(n)),
        ];
    }

    get orderedWorkcenters() {
        // the selected node's workcenters come first (preference, not a restriction)
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        const preferred = (node && node.workcenter_ids) || [];
        if (!preferred.length) {
            return this.state.workcenters;
        }
        return [
            ...this.state.workcenters.filter((wc) => preferred.includes(wc.id)),
            ...this.state.workcenters.filter((wc) => !preferred.includes(wc.id)),
        ];
    }

    applyMoSelection(moId) {
        this.state.selectedMoId = moId || 0;
        if (moId) {
            localStorage.setItem(this.constructor.LAST_MO_KEY, String(moId));
        } else {
            localStorage.removeItem(this.constructor.LAST_MO_KEY);
        }
        this.syncNodeForMo(true);
        this.syncWorkcenterForNode();
        this.refreshEsop();
    }

    syncNodeForMo(force = false) {
        // selecting an MO re-scopes the node list to its route and defaults
        // to the route's start node
        const nodes = this.selectableNodes;
        if (!nodes.length) {
            this.state.selectedNodeId = 0;
            this.clearQtyInputs();
            return;
        }
        if (!force && nodes.some((n) => n.id === this.state.selectedNodeId)) {
            return;
        }
        const start = nodes.find((n) => n.node_type === "start") || nodes[0];
        this.state.selectedNodeId = start.id;
        this.clearQtyInputs();
    }

    syncWorkcenterForNode() {
        // the selected node's own stations win the default selection
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        const preferred = (node && node.workcenter_ids) || [];
        if (preferred.length && !preferred.includes(this.state.selectedWorkcenterId)) {
            const first = this.state.workcenters.find((wc) => preferred.includes(wc.id));
            if (first) {
                this.state.selectedWorkcenterId = first.id;
            }
        }
    }

    async refreshMoProgress() {
        const moId = this.state.selectedMoId;
        if (!moId) {
            return;
        }
        const [row] = await this.orm.searchRead(
            "mrp.production",
            [["id", "=", moId]],
            this.constructor.MO_FIELDS,
        );
        if (row) {
            const idx = this.state.mos.findIndex((mo) => mo.id === moId);
            if (idx >= 0) {
                this.state.mos[idx] = row;
            } else {
                this.state.mos.unshift(row);
            }
        }
    }

    clearQtyInputs() {
        this.state.qtyGoodInput = "";
        this.state.qtyNgInput = "";
        this.state.qtyScrapInput = "";
    }

    onSelectMo(ev) {
        this.applyMoSelection(Number(ev.target.value) || 0);
        this.focusScanInput();
    }

    onMoScanKeydown(ev) {
        if (ev.key !== "Enter") {
            return;
        }
        ev.preventDefault();
        const code = this.state.moScanInput.trim();
        if (!code) {
            return;
        }
        const lower = code.toLowerCase();
        const mo = this.state.mos.find((m) => m.name === code)
            || this.state.mos.find((m) => m.name.toLowerCase().includes(lower));
        if (mo) {
            this.applyMoSelection(mo.id);
            this.state.moScanInput = "";
        } else {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("MO Not Found");
            this.state.bannerDetail = _t("No open manufacturing order matches %s.", code);
        }
    }

    syncNodeForWorkcenter() {
        // switching station defaults the node to that station's first
        // preferred node; the operator may still pick any other
        const wcId = this.state.selectedWorkcenterId;
        const preferred = this.selectableNodes.filter(
            (n) => Array.isArray(n.workcenter_ids) && n.workcenter_ids.includes(wcId),
        );
        let changed = false;
        if (preferred.length) {
            if (!preferred.some((n) => n.id === this.state.selectedNodeId)) {
                this.state.selectedNodeId = preferred[0].id;
                changed = true;
            }
        } else if (!this.selectableNodes.some((n) => n.id === this.state.selectedNodeId)) {
            this.state.selectedNodeId = this.selectableNodes.length ? this.selectableNodes[0].id : 0;
            changed = true;
        }
        if (changed) {
            this.clearQtyInputs();
            this.syncWorkcenterForNode();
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
        this.clearQtyInputs();
        this.syncWorkcenterForNode();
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
            if (this.state.selectedMoId) {
                params.mo_id = this.state.selectedMoId;
            }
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
            if (res.claimed_from_mo) {
                splitParts.push(_t("Claimed from MO: %s", res.claimed_from_mo));
            }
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
            this.refreshMoProgress();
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
