import { Component, onMounted, onWillStart, proxy } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "@mes_core/pda_workbench/pda_audio";
import { useRef } from "@web/owl2/utils";

export class MesPdaSmtFeedApp extends Component {
    static template = "mes_smt.PdaSmtFeedApp";
    static props = {
        pdaContext: { type: Object, optional: true },
        scannerMode: { type: Boolean, optional: true },
        soundEnabled: { type: Boolean, optional: true },
        onNavigate: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.actionMutex = new Mutex();
        this.slotInputRef = useRef("slotInputRef");
        this.lotInputRef = useRef("lotInputRef");

        this.state = proxy({
            feedMode: "reel",
            mos: [],
            workcenters: [],
            programs: [],
            activeFeeds: [],
            selectedMoId: Number(this.props.pdaContext?.default_mo_id) || 0,
            selectedWorkcenterId: Number(this.props.pdaContext?.default_workcenter_id) || 0,
            selectedProgramId: 0,
            slotNo: "",
            feederCode: "",
            lotBarcode: "",
            busy: false,
            bannerStatus: "idle",
            bannerTitle: _t("Ready for Material Load"),
            bannerDetail: _t("Lock station & program, then scan slot and reel barcode continuously."),
        });

        onWillStart(async () => {
            await this.refreshData();
        });

        onMounted(() => {
            this.focusPrimaryInput();
        });
    }

    async refreshData() {
        const data = await this.orm.call("mes.station.feed", "pda_get_feed_context", [], {
            workcenter_id: this.state.selectedWorkcenterId || false,
            program_id: false,
        });
        this.state.mos = data.mos || [];
        this.state.workcenters = data.workcenters || [];
        this.state.programs = data.programs || [];
        this.state.activeFeeds = data.active_feeds || [];

        if (!this.state.selectedWorkcenterId && this.state.workcenters.length) {
            const wcWithMo = this.state.workcenters.find((w) => w.current_mo_id);
            this.state.selectedWorkcenterId = (wcWithMo || this.state.workcenters[0]).id;
        }
        if (!this.state.selectedMoId) {
            const selWc = this.state.workcenters.find((w) => w.id === this.state.selectedWorkcenterId);
            if (selWc && selWc.current_mo_id) {
                this.state.selectedMoId = selWc.current_mo_id;
            } else if (this.state.mos.length) {
                this.state.selectedMoId = this.state.mos[0].id;
            }
        }
        this.syncSelectedProgram();
    }

    get selectedWorkcenter() {
        return this.state.workcenters.find((w) => w.id === this.state.selectedWorkcenterId) || null;
    }

    get filteredPrograms() {
        const wc = this.selectedWorkcenter;
        const wcId = wc?.id || 0;
        const parentId = wc?.parent_id || 0;
        return (this.state.programs || []).filter(
            (p) => !p.workcenter_id || p.workcenter_id === wcId || p.workcenter_id === parentId
        );
    }

    syncSelectedProgram() {
        const filtered = this.filteredPrograms;
        if (!filtered.some((p) => p.id === this.state.selectedProgramId)) {
            this.state.selectedProgramId = filtered.length ? filtered[0].id : 0;
        }
    }

    get isFeederRequired() {
        const mode = this.selectedWorkcenter?.smt_feeder_check_mode || "none";
        return mode === "basic" || mode === "strict";
    }

    focusPrimaryInput() {
        const el = this.state.feedMode === "reel" ? this.slotInputRef.el : this.lotInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    focusLotInput() {
        const el = this.lotInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    setFeedMode(mode) {
        this.state.feedMode = mode;
        this.state.slotNo = "";
        this.state.lotBarcode = "";
        this.focusPrimaryInput();
    }

    async onSelectWorkcenter(ev) {
        this.state.selectedWorkcenterId = Number(ev.target.value) || 0;
        const wc = this.state.workcenters.find((w) => w.id === this.state.selectedWorkcenterId);
        if (wc && wc.current_mo_id) {
            this.state.selectedMoId = wc.current_mo_id;
        }
        await this.refreshData();
        this.syncSelectedProgram();
        this.focusPrimaryInput();
    }

    onSelectMo(ev) {
        this.state.selectedMoId = Number(ev.target.value) || 0;
        this.focusPrimaryInput();
    }

    onSelectProgram(ev) {
        this.state.selectedProgramId = Number(ev.target.value) || 0;
        this.focusPrimaryInput();
    }

    getSelectedProgram() {
        return this.state.programs.find((p) => p.id === this.state.selectedProgramId) || null;
    }

    getSlotStatusRows() {
        const prog = this.getSelectedProgram();
        if (!prog) {
            return [];
        }
        const activeBySlot = new Map();
        for (const feed of this.state.activeFeeds) {
            if (feed.feed_mode === "reel" && feed.slot_no) {
                activeBySlot.set(feed.slot_no, feed);
            }
        }
        return (prog.slots || []).map((s) => {
            const feed = activeBySlot.get(s.slot_no) || null;
            return {
                id: s.id,
                slot_no: s.slot_no,
                expected_product: s.product_name,
                expected_spec: s.product_spec || "",
                loaded_feed: feed,
            };
        });
    }

    pickSlot(slotNo) {
        this.state.slotNo = slotNo;
        this.focusLotInput();
    }

    onSlotKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.focusLotInput();
        }
    }

    onLotKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.submitLoad();
        }
    }

    submitLoad() {
        const lot = this.state.lotBarcode.trim();
        if (!this.state.selectedMoId || !this.state.selectedWorkcenterId || !lot) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Missing Input");
            this.state.bannerDetail = _t("Select MO, station, and scan a valid reel/lot barcode.");
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusPrimaryInput();
            return;
        }
        if (this.state.feedMode === "reel" && (!this.state.selectedProgramId || !this.state.slotNo.trim())) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Missing Slot or Program");
            this.state.bannerDetail = _t("Select an active SMT program and enter or scan a slot number.");
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusPrimaryInput();
            return;
        }
        return this.actionMutex.exec(() => this.executeLoad(lot));
    }

    async executeLoad(lot) {
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.station.feed", "pda_load_feed", [], {
                feed_mode: this.state.feedMode,
                mo_ref: this.state.selectedMoId,
                workcenter_ref: this.state.selectedWorkcenterId,
                lot_ref: lot,
                program_ref: this.state.feedMode === "reel" ? this.state.selectedProgramId : false,
                slot_no: this.state.feedMode === "reel" ? this.state.slotNo.trim() : false,
                feeder_code: this.state.feedMode === "reel" ? this.state.feederCode.trim() : false,
            });
            this.state.bannerStatus = "pass";
            this.state.bannerTitle = res.slot_no
                ? _t("LOADED - Slot %(slot)s / %(lot)s", { slot: res.slot_no, lot: res.lot_name })
                : _t("LOADED - %s", res.lot_name);
            this.state.bannerDetail = res.product_spec
                ? `${res.product_name}  [${res.product_spec}]`
                : res.product_name;
            if (this.props.soundEnabled) {
                playPdaBeep("pass");
            }
            this.state.slotNo = "";
            this.state.feederCode = "";
            this.state.lotBarcode = "";
            await this.refreshData();
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Material load poka-yoke rejected the scan.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("LOAD BLOCKED - %s", lot);
            this.state.bannerDetail = msg;
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.state.lotBarcode = "";
        } finally {
            this.state.busy = false;
            this.focusPrimaryInput();
        }
    }

    unloadFeed(feedId) {
        return this.actionMutex.exec(() => this.executeUnload(feedId));
    }

    async executeUnload(feedId) {
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.station.feed", "pda_unload_feed", [], {
                feed_id: feedId,
            });
            this.state.bannerStatus = "pass";
            this.state.bannerTitle = _t("UNLOADED - %s", res.lot_name);
            this.state.bannerDetail = res.slot_no
                ? _t("Slot %s traceability window closed.", res.slot_no)
                : _t("Batch traceability window closed.");
            if (this.props.soundEnabled) {
                playPdaBeep("pass");
            }
            await this.refreshData();
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Unload failed.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("UNLOAD ERROR");
            this.state.bannerDetail = msg;
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
        } finally {
            this.state.busy = false;
            this.focusPrimaryInput();
        }
    }
}

registry.category("mes_pda_apps").add("smt_feed", {
    sequence: 20,
    title: _t("SMT / DIP Load"),
    subtitle: _t("Feeder poka-yoke, MSD check & unload"),
    icon: "memory",
    accent: "success",
    Component: MesPdaSmtFeedApp,
});
