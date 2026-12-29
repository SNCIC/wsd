import { Component, onMounted, onWillStart, onWillUnmount, proxy } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "@mes_core/pda_workbench/pda_audio";
import { useRef } from "@web/owl2/utils";

const COUNTDOWN_TICK_MS = 30000;

export class MesPdaPasteApp extends Component {
    static template = "mes_smt.PdaPasteApp";
    static props = {
        pdaContext: { type: Object, optional: true },
        scannerMode: { type: Boolean, optional: true },
        soundEnabled: { type: Boolean, optional: true },
        onNavigate: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.actionMutex = new Mutex();
        this.lotInputRef = useRef("lotInputRef");
        this.fetchedAtMs = 0;
        this.countdownTimer = null;

        this.state = proxy({
            mos: [],
            workcenters: [],
            pasteLots: [],
            selectedMoId: Number(this.props.pdaContext?.default_mo_id) || 0,
            selectedWorkcenterId: Number(this.props.pdaContext?.default_workcenter_id) || 0,
            lotBarcode: "",
            busy: false,
            bannerStatus: "idle",
            bannerTitle: _t("Solder Paste Management Ready"),
            bannerDetail: _t("Scan or select a solder paste lot, then choose an action."),
            // bumped by the countdown timer so remaining times re-render live
            countdownTick: 0,
        });

        onWillStart(async () => {
            await this.refreshData();
        });

        onMounted(() => {
            this.focusLotInput();
            this.countdownTimer = setInterval(() => {
                this.state.countdownTick++;
            }, COUNTDOWN_TICK_MS);
        });

        onWillUnmount(() => {
            if (this.countdownTimer) {
                clearInterval(this.countdownTimer);
                this.countdownTimer = null;
            }
        });
    }

    async refreshData() {
        const data = await this.orm.call("mes.paste.log", "pda_get_paste_context", [], {});
        this.state.mos = data.mos || [];
        this.state.workcenters = data.workcenters || [];
        this.state.pasteLots = data.paste_lots || [];
        this.fetchedAtMs = Date.now();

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
    }

    focusLotInput() {
        const el = this.lotInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    onSelectWorkcenter(ev) {
        this.state.selectedWorkcenterId = Number(ev.target.value) || 0;
        const wc = this.state.workcenters.find((w) => w.id === this.state.selectedWorkcenterId);
        if (wc && wc.current_mo_id) {
            this.state.selectedMoId = wc.current_mo_id;
        }
        this.focusLotInput();
    }

    onSelectMo(ev) {
        this.state.selectedMoId = Number(ev.target.value) || 0;
        this.focusLotInput();
    }

    onSelectPasteLot(lotName) {
        this.state.lotBarcode = lotName;
        this.focusLotInput();
    }

    onLotKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.scanNextAction();
        }
    }

    // ------------------------------------------------------------------
    // Countdown helpers (values are refreshed from server, then ticked
    // locally every COUNTDOWN_TICK_MS so the display stays live)
    // ------------------------------------------------------------------

    elapsedMinutesSinceFetch() {
        // touch the reactive tick so OWL re-renders remaining times when it bumps
        this.state.countdownTick;
        return this.fetchedAtMs ? (Date.now() - this.fetchedAtMs) / 60000.0 : 0.0;
    }

    adjustedMinutes(mins) {
        return Math.max(0.0, Number(mins || 0) - this.elapsedMinutesSinceFetch());
    }

    isLotExpired(lot) {
        if (lot.paste_state === "thawing") {
            const elapsed = Number(lot.thaw_elapsed_min || 0) + this.elapsedMinutesSinceFetch();
            return lot.max_thaw_hours > 0 && elapsed > lot.max_thaw_hours * 60.0;
        }
        if (lot.paste_state === "in_use") {
            return this.adjustedMinutes(lot.open_remaining_min) <= 0;
        }
        return false;
    }

    formatMinutes(mins) {
        const total = Math.max(0, Math.round(Number(mins || 0)));
        const h = Math.floor(total / 60);
        const m = total % 60;
        return h > 0 ? `${h}h ${m}m` : `${m}m`;
    }

    getStateLabel(st) {
        const map = {
            refrigerated: _t("Refrigerated"),
            thawing: _t("Thawing"),
            mixing: _t("Mixing"),
            in_use: _t("In Use"),
            exhausted: _t("Exhausted"),
            scrapped: _t("Scrapped"),
        };
        return map[st] || st;
    }

    getStateBadgeClass(lot) {
        if (this.isLotExpired(lot)) {
            return "bg-danger";
        }
        if (lot.paste_state === "in_use") {
            return "bg-success";
        }
        if (lot.paste_state === "thawing") {
            return "bg-warning text-dark";
        }
        return "bg-secondary";
    }

    getStateBadgeText(lot) {
        const label = this.getStateLabel(lot.paste_state);
        return this.isLotExpired(lot) ? _t("%s (EXPIRED)", label) : label;
    }

    getThawCountText(lot) {
        return _t("Thaw: %(count)s/%(max)s", { count: lot.thaw_count, max: lot.max_thaw_count });
    }

    getCountdownText(lot) {
        if (lot.paste_state === "thawing") {
            const remaining = this.adjustedMinutes(lot.thaw_remaining_min);
            if (remaining > 0) {
                return _t("Thaw Left: %s", this.formatMinutes(remaining));
            }
            const elapsed = Number(lot.thaw_elapsed_min || 0) + this.elapsedMinutesSinceFetch();
            return _t("Thaw Ready (%s)", this.formatMinutes(elapsed));
        }
        if (lot.paste_state === "mixing") {
            if (!lot.mix_done) {
                const remaining = this.adjustedMinutes(lot.mix_remaining_min);
                if (remaining > 0) {
                    return _t("Mix Left: %s", this.formatMinutes(remaining));
                }
            }
            return _t("Mix Ready");
        }
        if (lot.paste_state === "in_use") {
            return _t("Open Left: %s", this.formatMinutes(this.adjustedMinutes(lot.open_remaining_min)));
        }
        return "";
    }

    getCountdownClass(lot) {
        if (lot.paste_state === "thawing") {
            return this.adjustedMinutes(lot.thaw_remaining_min) > 0
                ? "text-warning fw-bold"
                : "text-success fw-bold";
        }
        if (lot.paste_state === "mixing") {
            return !lot.mix_done && this.adjustedMinutes(lot.mix_remaining_min) > 0
                ? "text-info fw-bold"
                : "text-success fw-bold";
        }
        if (lot.paste_state === "in_use") {
            return this.isLotExpired(lot) ? "text-danger fw-bold" : "text-success fw-bold";
        }
        return "";
    }

    // ------------------------------------------------------------------
    // Action execution (all poka-yoke enforced server-side)
    // ------------------------------------------------------------------

    scanNextAction() {
        const token = (this.state.lotBarcode || "").trim();
        if (!token) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("MISSING PASTE LOT");
            this.state.bannerDetail = _t("Please scan or enter a solder paste lot barcode first.");
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusLotInput();
            return Promise.resolve();
        }
        const lot = (this.state.pasteLots || []).find(
            (l) => (l.name || "").toLowerCase() === token.toLowerCase()
        );
        if (!lot) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("UNKNOWN PASTE LOT - %s", token);
            this.state.bannerDetail = _t("Lot is not in the active solder paste list (it may be exhausted or scrapped).");
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusLotInput();
            return Promise.resolve();
        }
        // Context-aware next step (the backend state machine re-validates
        // every transition and blocks it with a clear message on failure):
        // refrigerated -> thaw, thawing -> mix, mixing -> finish/open.
        const nextActionMap = {
            refrigerated: "thaw_start",
            thawing: "mix_start",
            mixing: lot.mix_done ? "open_use" : "mix_end",
            scrapped: "scrap",
        };
        const action = nextActionMap[lot.paste_state];
        if (!action) {
            // in_use / exhausted: no automatic next step, show live status.
            this.state.bannerStatus = this.isLotExpired(lot) ? "error" : "pass";
            this.state.bannerTitle = this.isLotExpired(lot)
                ? _t("EXPIRED - %s", lot.name)
                : _t("SUCCESS - %s", lot.name);
            this.state.bannerDetail = lot.paste_state === "in_use"
                ? _t("Open time left: %s", this.formatMinutes(this.adjustedMinutes(lot.open_remaining_min)))
                : this.getStateLabel(lot.paste_state);
            return Promise.resolve();
        }
        return this.executeAction(action);
    }

    executeAction(action, lotRefOverride = null) {
        const lotRef = (lotRefOverride || this.state.lotBarcode || "").trim();
        if (!lotRef) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("MISSING PASTE LOT");
            this.state.bannerDetail = _t("Please scan or enter a solder paste lot barcode first.");
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
            this.focusLotInput();
            return Promise.resolve();
        }
        return this.actionMutex.exec(() => this.runAction(action, lotRef));
    }

    async runAction(action, lotRef) {
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.paste.log", "pda_execute_paste_action", [], {
                lot_ref: lotRef,
                action,
                mo_ref: this.state.selectedMoId || false,
                workcenter_ref: this.state.selectedWorkcenterId || false,
            });
            this.state.bannerStatus = "pass";
            this.state.bannerTitle = _t("SUCCESS - %s", res.name);
            this.state.bannerDetail = _t("State updated to: %s", this.getStateLabel(res.paste_state));
            if (this.props.soundEnabled) {
                playPdaBeep("pass");
            }
            this.state.lotBarcode = "";
            await this.refreshData();
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Paste operation failed.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("OPERATION BLOCKED");
            this.state.bannerDetail = msg;
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
        } finally {
            this.state.busy = false;
            this.focusLotInput();
        }
    }
}

registry.category("mes_pda_apps").add("solder_paste", {
    sequence: 25,
    title: _t("Solder Paste"),
    subtitle: _t("Thaw, mix, open/load, fridge & scrap"),
    icon: "science",
    accent: "warning",
    Component: MesPdaPasteApp,
});
