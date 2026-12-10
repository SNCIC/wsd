import { Component, onWillStart, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { KeepLast, Mutex } from "@web/core/utils/concurrency";
import { useService } from "@web/core/utils/hooks";
import { playPdaBeep } from "@mes_core/pda_workbench/pda_audio";
import { dispatchBluetoothLabel } from "./pda_bluetooth_bridge";

export class MesPdaRawMaterialReprintApp extends Component {
    static template = "mes_barcode_label.PdaRawMaterialReprintApp";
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
            mode: "recent_issues", // "recent_issues" | "by_material"
            workshop: {
                user_name: "",
                scope_mode: "all",
                selected_picking_type_id: 0,
                selected_picking_type_name: "",
                picking_types: [],
            },
            selectedPickingTypeId: 0,
            search: "",
            selectedProductId: 0,
            loading: false,
            printing: false,
            issueLines: [],
            products: [],
            lots: [],
            selectedItem: null,
            labelQtyInput: "",
            copies: 1,
            bannerStatus: "idle",
            bannerTitle: _t("Ready to Reprint"),
            bannerDetail: _t("Select a raw material issue or lot, adjust label quantity if needed, and tap Reprint Label. Stock is never modified."),
        });

        onWillStart(async () => {
            await this.loadData();
        });
    }

    async loadData() {
        this.state.loading = true;
        try {
            if (this.state.mode === "recent_issues") {
                const res = await this.keepLast.add(
                    this.orm.call("mes.label.template", "action_pda_get_raw_material_issues", [], {
                        picking_type_id: this.state.selectedPickingTypeId || false,
                        search: this.state.search || "",
                        limit: 50,
                    }),
                );
                this.state.workshop = res.workshop || this.state.workshop;
                this.state.selectedPickingTypeId = this.state.workshop.selected_picking_type_id || 0;
                this.state.issueLines = res.lines || [];
            } else {
                const res = await this.keepLast.add(
                    this.orm.call("mes.label.template", "action_pda_search_raw_material_lots", [], {
                        picking_type_id: this.state.selectedPickingTypeId || false,
                        search: this.state.search || "",
                        product_id: this.state.selectedProductId || false,
                        limit: 50,
                    }),
                );
                this.state.workshop = res.workshop || this.state.workshop;
                this.state.selectedPickingTypeId = this.state.workshop.selected_picking_type_id || 0;
                this.state.products = res.products || [];
                this.state.lots = res.lots || [];
            }
        } catch (err) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Load Failed");
            this.state.bannerDetail = err?.data?.message || err?.message || _t("Unable to load raw material data.");
        } finally {
            this.state.loading = false;
        }
    }

    switchMode(mode) {
        if (this.state.mode === mode) {
            return;
        }
        this.state.mode = mode;
        this.state.selectedProductId = 0;
        this.loadData();
    }

    onWorkshopChange(ev) {
        this.state.selectedPickingTypeId = Number(ev.target.value) || 0;
        this.loadData();
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
    }

    onSearchKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.loadData();
        }
    }

    clearSearch() {
        this.state.search = "";
        this.state.selectedProductId = 0;
        this.loadData();
    }

    selectProductFilter(productId) {
        this.state.selectedProductId = productId || 0;
        this.loadData();
    }

    selectIssueLine(line) {
        this.state.selectedItem = {
            key: `issue_${line.move_line_id}`,
            move_line_id: line.move_line_id,
            product_id: line.product_id,
            product_name: line.product_name,
            product_code: line.product_code,
            lot_id: line.lot_id,
            lot_name: line.lot_name,
            barcode_val: line.barcode_val,
            doc_name: line.doc_name,
            issued_qty_display: line.issued_qty_display,
            workshop_qty_display: line.workshop_qty_display,
            uom_name: line.uom_name,
        };
        this.state.labelQtyInput = line.issued_qty_display || "1";
        this.state.copies = 1;
    }

    selectLot(lot) {
        this.state.selectedItem = {
            key: `lot_${lot.lot_id}`,
            move_line_id: lot.move_line_id || 0,
            product_id: lot.product_id,
            product_name: lot.product_name,
            product_code: lot.product_code,
            lot_id: lot.lot_id,
            lot_name: lot.lot_name,
            barcode_val: lot.lot_name || lot.product_barcode || lot.product_code,
            doc_name: lot.last_issue_doc || "",
            issued_qty_display: lot.issued_qty_display || "-",
            workshop_qty_display: lot.workshop_qty_display || "0",
            uom_name: lot.uom_name,
        };
        this.state.labelQtyInput = lot.default_print_qty_display || "1";
        this.state.copies = 1;
    }

    clearSelection() {
        this.state.selectedItem = null;
        this.state.labelQtyInput = "";
        this.state.copies = 1;
    }

    onLabelQtyInput(ev) {
        this.state.labelQtyInput = ev.target.value;
    }

    adjustCopies(delta) {
        this.state.copies = Math.min(999, Math.max(1, (this.state.copies || 1) + delta));
    }

    getTierText(tierLabel) {
        if (tierLabel === "workshop_stock") {
            return _t("Workshop Stock");
        }
        if (tierLabel === "recent_issue") {
            return _t("Recent Issue");
        }
        return _t("History");
    }

    getTierClass(tierLabel) {
        if (tierLabel === "workshop_stock") {
            return "o_mes_pda_label_tag o_mes_pda_label_tag_stock";
        }
        if (tierLabel === "recent_issue") {
            return "o_mes_pda_label_tag o_mes_pda_label_tag_issue";
        }
        return "o_mes_pda_label_tag o_mes_pda_label_tag_history";
    }

    reprintSelected() {
        const item = this.state.selectedItem;
        if (!item) {
            return;
        }
        const qty = Number(this.state.labelQtyInput);
        if (!Number.isFinite(qty) || qty <= 0) {
            this.state.bannerStatus = "error";
            this.state.bannerTitle = _t("Invalid Quantity");
            this.state.bannerDetail = _t("Please enter a label quantity greater than zero.");
            return;
        }
        return this.printMutex.exec(async () => {
            this.state.printing = true;
            try {
                const res = await this.orm.call(
                    "mes.label.template",
                    "action_pda_reprint_raw_material_label",
                    [],
                    {
                        product_id: item.product_id,
                        lot_id: item.lot_id || false,
                        barcode_val: item.barcode_val || "",
                        print_qty: qty,
                        copies: this.state.copies || 1,
                        move_line_id: item.move_line_id || false,
                    },
                );
                const btRes = await dispatchBluetoothLabel(res);
                this.state.bannerStatus = "pass";
                this.state.bannerTitle = _t(
                    "Reprinted: %s (Qty %s, %s copies)",
                    res.barcode_val || item.lot_name || item.product_code,
                    res.print_qty_display || qty,
                    res.copies || 1,
                );
                if (btRes.dispatched) {
                    this.state.bannerDetail = _t(
                        "Sent to PrintServer APP for Bluetooth printing. Log #%s. Original issue and stock unchanged.",
                        res.log_id,
                    );
                } else if (btRes.error) {
                    this.state.bannerDetail = _t(
                        "Label logged (#%s) but the Bluetooth channel returned an error: %s",
                        res.log_id,
                        btRes.error,
                    );
                } else if (btRes.bridged) {
                    this.state.bannerDetail = _t(
                        "Sent to Bluetooth printer (%s). Log #%s. Original issue and stock unchanged.",
                        btRes.bridgeName,
                        res.log_id,
                    );
                } else {
                    this.state.bannerDetail = _t(
                        "Label command (%s) generated and logged (#%s). Original issue and stock unchanged.",
                        (res.engine || "cpcl").toUpperCase(),
                        res.log_id,
                    );
                }
                if (this.props.soundEnabled) {
                    playPdaBeep("pass");
                }
            } catch (err) {
                this.state.bannerStatus = "error";
                this.state.bannerTitle = _t("Reprint Failed");
                this.state.bannerDetail = err?.data?.message || err?.message || _t("Raw material label reprint failed.");
                if (this.props.soundEnabled) {
                    playPdaBeep("error");
                }
            } finally {
                this.state.printing = false;
            }
        });
    }
}

registry.category("mes_pda_apps").add("raw_material_reprint", {
    sequence: 70,
    title: _t("Raw Material Label Reprint"),
    subtitle: _t("Reprint raw material labels with custom quantity"),
    icon: "",
    accent: "warning",
    Component: MesPdaRawMaterialReprintApp,
});
