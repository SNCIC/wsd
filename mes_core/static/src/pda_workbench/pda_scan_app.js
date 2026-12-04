import { Component, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "./pda_audio";

export class MesPdaScanApp extends Component {
    static template = "mes_core.PdaScanApp";
    static props = {
        pdaContext: { type: Object, optional: true },
        scannerMode: { type: Boolean, optional: true },
        soundEnabled: { type: Boolean, optional: true },
        onNavigate: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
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
            bannerStatus: "idle",
            bannerTitle: _t("Ready to Scan"),
            bannerDetail: _t("Select station and scan a board or panel barcode."),
            recentLogs: [],
        });

        onWillStart(async () => {
            await this.loadMasterData();
        });

        onMounted(() => {
            this.focusInput();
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
                ["id", "name", "code", "route_id", "node_type", "track_mode"],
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
        if (nodes.length && !this.state.selectedNodeId) {
            this.state.selectedNodeId = nodes[0].id;
        }
    }

    focusInput() {
        const el = this.scanInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    onSelectWorkcenter(ev) {
        this.state.selectedWorkcenterId = Number(ev.target.value) || 0;
        this.focusInput();
    }

    onSelectNode(ev) {
        this.state.selectedNodeId = Number(ev.target.value) || 0;
        this.state.qtyGoodInput = "";
        this.state.qtyNgInput = "";
        this.state.qtyScrapInput = "";
        this.focusInput();
    }

    isLotPassNode() {
        const node = this.state.nodes.find((n) => n.id === this.state.selectedNodeId);
        return Boolean(node && node.track_mode === "lot_pass");
    }

    onSelectDefect(ev) {
        this.state.selectedDefectId = Number(ev.target.value) || 0;
        this.focusInput();
    }

    setResultMode(mode) {
        this.state.selectedResult = mode;
        this.focusInput();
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
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusInput();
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
            if (this.props.soundEnabled) {
                playPdaBeep("pass");
            }
            this.state.recentLogs.unshift({
                id: `${Date.now()}-${sn}`,
                time: new Date().toLocaleTimeString(),
                sn,
                result: this.state.selectedResult.toUpperCase(),
                status: res.state || res.status,
                detail: nextText + splitSuffix,
            });
            if (this.state.recentLogs.length > 15) {
                this.state.recentLogs.pop();
            }
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Station validation rejected the scan.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("BLOCKED - %s", sn);
            this.state.bannerDetail = msg;
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
        } finally {
            this.state.snInput = "";
            this.state.qtyGoodInput = "";
            this.state.qtyNgInput = "";
            this.state.qtyScrapInput = "";
            this.state.busy = false;
            this.focusInput();
        }
    }
}

registry.category("mes_pda_apps").add("scan_pass", {
    sequence: 10,
    title: _t("Scan Pass"),
    subtitle: _t("SN / Panel pass & NG recording"),
    icon: "fa-barcode",
    accent: "primary",
    Component: MesPdaScanApp,
});
