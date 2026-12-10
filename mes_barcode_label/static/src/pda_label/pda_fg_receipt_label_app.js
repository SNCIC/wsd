import { Component, onWillStart, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { KeepLast, Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "@mes_core/pda_workbench/pda_audio";
import { dispatchBluetoothLabel } from "./pda_bluetooth_bridge";

export class MesPdaFgReceiptLabelApp extends Component {
    static template = "mes_barcode_label.PdaFgReceiptLabelApp";
    static props = {
        pdaContext: { type: Object, optional: true },
        scannerMode: { type: Boolean, optional: true },
        soundEnabled: { type: Boolean, optional: true },
        onNavigate: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.keepLast = new KeepLast();
        this.printMutex = new Mutex();

        this.state = useState({
            workshop: {
                user_name: "",
                scope_mode: "all",
                selected_picking_type_id: 0,
                selected_picking_type_name: "",
                picking_types: [],
            },
            selectedPickingTypeId: 0,
            search: "",
            includePrinted: false,
            loading: false,
            printingLineId: 0,
            lines: [],
            copiesMap: {},
            bannerStatus: "idle",
            bannerTitle: _t("Ready to Print"),
            bannerDetail: _t("Select a finished goods receipt record and tap Print Label. Inventory is not modified."),
        });

        onWillStart(async () => {
            await this.loadLines();
        });
    }

    getCopies(lineId) {
        return this.state.copiesMap[lineId] || 1;
    }

    adjustCopies(lineId, delta) {
        const next = Math.min(999, Math.max(1, this.getCopies(lineId) + delta));
        this.state.copiesMap[lineId] = next;
    }

    async loadLines() {
        this.state.loading = true;
        try {
            const res = await this.keepLast.add(
                this.orm.call("mes.label.template", "action_pda_get_fg_receipt_lines", [], {
                    picking_type_id: this.state.selectedPickingTypeId || false,
                    search: this.state.search || "",
                    include_printed: this.state.includePrinted,
                    limit: 50,
                }),
            );
            this.state.workshop = res.workshop || this.state.workshop;
            this.state.selectedPickingTypeId = this.state.workshop.selected_picking_type_id || 0;
            this.state.lines = res.lines || [];
        } catch (err) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Load Failed");
            this.state.bannerDetail = err?.data?.message || err?.message || _t("Unable to load receipt lines.");
        } finally {
            this.state.loading = false;
        }
    }

    onWorkshopChange(ev) {
        this.state.selectedPickingTypeId = Number(ev.target.value) || 0;
        this.loadLines();
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
    }

    onSearchKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.loadLines();
        }
    }

    clearSearch() {
        this.state.search = "";
        this.loadLines();
    }

    toggleIncludePrinted() {
        this.state.includePrinted = !this.state.includePrinted;
        this.loadLines();
    }

    printLine(line) {
        return this.printMutex.exec(async () => {
            const copies = this.getCopies(line.move_line_id);
            this.state.printingLineId = line.move_line_id;
            try {
                const res = await this.orm.call(
                    "mes.label.template",
                    "action_pda_print_fg_receipt_label",
                    [],
                    {
                        move_line_id: line.move_line_id,
                        copies,
                    },
                );
                const btRes = await dispatchBluetoothLabel(res);
                const hasSearch = Boolean((this.state.search || "").trim());
                if (!this.state.includePrinted && !hasSearch) {
                    this.state.lines = this.state.lines.filter(
                        (item) => item.move_line_id !== line.move_line_id,
                    );
                } else {
                    line.print_count = res.print_count;
                }
                this.state.bannerStatus = "pass";
                this.state.bannerTitle = _t(
                    "Printed: %s (%s copies)",
                    res.barcode_val || line.doc_name,
                    copies,
                );
                if (btRes.dispatched) {
                    this.state.bannerDetail = _t(
                        "Sent to PrintServer APP for Bluetooth printing. Log #%s, printed %s time(s).",
                        res.log_id,
                        res.print_count,
                    );
                } else if (btRes.error) {
                    this.state.bannerDetail = _t(
                        "Label logged (#%s) but the Bluetooth channel returned an error: %s",
                        res.log_id,
                        btRes.error,
                    );
                } else if (btRes.bridged) {
                    this.state.bannerDetail = _t(
                        "Sent to Bluetooth printer (%s). Log #%s, printed %s time(s).",
                        btRes.bridgeName,
                        res.log_id,
                        res.print_count,
                    );
                } else {
                    this.state.bannerDetail = _t(
                        "Label command (%s) generated and logged (#%s). No local Bluetooth channel detected in browser.",
                        (res.engine || "cpcl").toUpperCase(),
                        res.log_id,
                    );
                }
                if (this.props.soundEnabled) {
                    playPdaBeep("pass");
                }
            } catch (err) {
                this.state.bannerStatus = "error";
                this.state.bannerTitle = _t("Print Failed");
                this.state.bannerDetail = err?.data?.message || err?.message || _t("Label print failed.");
                if (this.props.soundEnabled) {
                    playPdaBeep("error");
                }
            } finally {
                this.state.printingLineId = 0;
            }
        });
    }
}

registry.category("mes_pda_apps").add("fg_receipt_label", {
    sequence: 60,
    title: _t("Finished Goods Label Print"),
    subtitle: _t("Workshop finished goods receipt Bluetooth label printing"),
    icon: "",
    accent: "primary",
    Component: MesPdaFgReceiptLabelApp,
});
