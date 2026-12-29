import { Component, onMounted, proxy } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "@mes_core/pda_workbench/pda_audio";
import { useRef } from "@web/owl2/utils";

export class MesPdaClearPassApp extends Component {
    static template = "mes_clear_log.PdaClearPassApp";
    static props = {
        pdaContext: { type: Object, optional: true },
        scannerMode: { type: Boolean, optional: true },
        soundEnabled: { type: Boolean, optional: true },
        onNavigate: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.clearMutex = new Mutex();
        this.scanInputRef = useRef("scanInputRef");

        this.state = proxy({
            snInput: "",
            busy: false,
            preview: null,
            bannerStatus: "idle",
            bannerTitle: _t("Ready to Preview"),
            bannerDetail: _t("Scan a SN to preview the execution traces that will be removed, then tap Confirm Clear."),
            recentLogs: [],
        });

        onMounted(() => {
            this.focusInput();
        });
    }

    get canConfirm() {
        const preview = this.state.preview;
        return Boolean(preview && preview.found && !preview.blocked_reason && preview.unit_id && !this.state.busy);
    }

    focusInput() {
        const el = this.scanInputRef.el;
        if (el) {
            el.focus();
            el.select();
        }
    }

    onScanKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.submitPreview();
        }
    }

    submitPreview() {
        const sn = this.state.snInput.trim();
        if (!sn) {
            return;
        }
        return this.clearMutex.exec(() => this.executePreview(sn));
    }

    async executePreview(sn) {
        this.state.busy = true;
        try {
            const res = await this.orm.call("mes.unit", "pda_preview_clear", [], { sn });
            this.state.preview = res;
            if (!res.found) {
                this.state.bannerStatus = "error";
                this.state.bannerTitle = _t("NOT FOUND - %s", sn);
                this.state.bannerDetail = res.blocked_reason || _t("No unit matches this barcode.");
                if (this.props.soundEnabled) {
                    playPdaBeep("error");
                }
            } else if (res.blocked_reason) {
                this.state.bannerStatus = "fail";
                this.state.bannerTitle = _t("BLOCKED - %s", res.sn);
                this.state.bannerDetail = res.blocked_reason;
                if (this.props.soundEnabled) {
                    playPdaBeep("error");
                }
            } else {
                this.state.bannerStatus = "pass";
                this.state.bannerTitle = _t("READY TO CLEAR - %s", res.sn);
                this.state.bannerDetail = _t(
                    "State: %(state)s | MO: %(mo)s | will delete %(pass)s pass log(s), %(test)s test record(s), %(repair)s repair order(s).",
                    {
                        state: res.state,
                        mo: res.mo_name,
                        pass: res.counts.pass_log,
                        test: res.counts.test_record,
                        repair: res.counts.repair,
                    },
                );
                if (this.props.soundEnabled) {
                    playPdaBeep("pass");
                }
            }
        } catch (err) {
            const msg = err?.data?.message || err?.message || _t("Preview failed.");
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("ERROR - %s", sn);
            this.state.bannerDetail = msg;
            if (this.props.soundEnabled) {
                playPdaBeep("error");
            }
        } finally {
            this.state.snInput = "";
            this.state.busy = false;
            this.focusInput();
        }
    }

    confirmClear() {
        if (!this.canConfirm) {
            return;
        }
        const preview = this.state.preview;
        return this.clearMutex.exec(async () => {
            this.state.busy = true;
            try {
                const res = await this.orm.call(
                    "mes.unit",
                    "action_clear_pass_records",
                    [[preview.unit_id]],
                );
                const cleared = res.cleared || [];
                const skipped = res.skipped || [];
                this.state.bannerStatus = "pass";
                this.state.bannerTitle = _t("CLEARED - %s", preview.sn);
                let detail = _t(
                    "Removed %(pass)s pass log(s), %(test)s test record(s), %(repair)s repair order(s). Unit reset to New.",
                    {
                        pass: preview.counts.pass_log,
                        test: preview.counts.test_record,
                        repair: preview.counts.repair,
                    },
                );
                if (skipped.length) {
                    detail += " " + _t("Skipped: %s.", skipped.map((row) => row.sn).join(", "));
                }
                this.state.bannerDetail = detail;
                if (this.props.soundEnabled) {
                    playPdaBeep("pass");
                }
                this.state.recentLogs.unshift({
                    id: `${Date.now()}-${preview.sn}`,
                    time: new Date().toLocaleTimeString(),
                    sn: preview.sn,
                    detail,
                });
                if (this.state.recentLogs.length > 15) {
                    this.state.recentLogs.pop();
                }
                this.state.preview = null;
            } catch (err) {
                const msg = err?.data?.message || err?.message || _t("Clear failed.");
                this.state.bannerStatus = "error";
                this.state.bannerTitle = _t("CLEAR FAILED - %s", preview.sn);
                this.state.bannerDetail = msg;
                if (this.props.soundEnabled) {
                    playPdaBeep("error");
                }
            } finally {
                this.state.busy = false;
                this.focusInput();
            }
        });
    }
}

registry.category("mes_pda_apps").add("clear_pass", {
    sequence: 80,
    title: _t("Clear Pass Records"),
    subtitle: _t("Wipe station execution traces for re-test"),
    icon: "ink_eraser",
    accent: "danger",
    Component: MesPdaClearPassApp,
});
