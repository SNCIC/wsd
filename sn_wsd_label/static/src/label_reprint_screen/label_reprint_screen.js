/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { rpc } from "@web/core/network/rpc";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, onMounted, proxy, usePlugin } from "@odoo/owl";
import { useRef } from "@web/owl2/utils";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

// PDA 无码查盘补打 & 打印日志屏（2026-12-01）：
// - Tab 1（无码查盘）：物料SN标签贴外包装、拆包即弃，无码可扫时按料号 / 库位 / SN
//   片段查在库批次（只列在手数 > 0 的盘），选中即走 printserver:cpcl 通道补打。
// - Tab 2（打印日志）：看近期批次打印记录（首打/补打、通道、最新在手数），
//   支持行内按最新账面数量一键 K300 补打（在手为 0 时拦截提醒）。
export class LabelReprintScreen extends Component {
    static props = { ...standardActionServiceProps };
    static template = "sn_wsd_label.LabelReprintScreen";

    setup() {
        this.orm = useService("orm");
        this.notification = usePlugin(NotificationPlugin);
        this.queryInputRef = useRef("queryInput");
        this.logQueryInputRef = useRef("logQueryInput");
        this.state = proxy({
            activeTab: "lookup",
            // Tab 1: no-code lot lookup
            query: "",
            lines: [],
            selectedLotId: null,
            templateId: null,
            copies: 1,
            // Tab 2: print logs
            logQuery: "",
            logFilter: "",
            logs: [],
            // Shared feedback / busy flags
            message: "",
            messageType: "info",
            loading: false,
            printing: false,
        });
        onMounted(() => {
            this.findLots();
        });
    }

    // ------------------------------------------------------------------
    // Translated labels (all UI copy comes from _t)
    // ------------------------------------------------------------------
    get title() {
        return _t("Find & Reprint");
    }

    get tabLookupLabel() {
        return _t("Find Lots");
    }

    get tabLogsLabel() {
        return _t("Print Logs");
    }

    get queryInputLabel() {
        return _t("Scan or type a product code, SN or location");
    }

    get queryInputPlaceholder() {
        return _t("Product code / SN / location");
    }

    get logQueryLabel() {
        return _t("Search print logs");
    }

    get logQueryPlaceholder() {
        return _t("SN / product code / operator");
    }

    get findLabel() {
        return _t("Find");
    }

    get clearLabel() {
        return _t("Clear");
    }

    get refreshLabel() {
        return _t("Refresh");
    }

    get printLabel() {
        return _t("Print");
    }

    get reprintLatestLabel() {
        return _t("Reprint Latest");
    }

    get copiesLabel() {
        return _t("Copies");
    }

    get qtyLabel() {
        return _t("On Hand");
    }

    get locationsLabel() {
        return _t("In");
    }

    get filterAllLabel() {
        return _t("All");
    }

    get filterInitialLabel() {
        return _t("Initial Print");
    }

    get filterReprintLabel() {
        return _t("Reprint");
    }

    get emptyResultLabel() {
        return _t("No in-stock lot matches this query.");
    }

    get emptyLogsLabel() {
        return _t("No print logs match this filter.");
    }

    get zeroStockLabel() {
        return _t("Out of stock (0)");
    }

    resultCountText() {
        return _t("%s lot(s) in stock", this.state.lines.length);
    }

    logCountText() {
        return _t("%s print log(s)", this.state.logs.length);
    }

    printCountText(line) {
        return _t("Printed %s time(s)", line.print_count);
    }

    printTypeLabel(printType) {
        return printType === "reprint" ? _t("Reprint") : _t("Initial Print");
    }

    channelLabel(channel) {
        return channel === "pda" ? _t("PDA (CPCL)") : _t("PC (ZPL)");
    }

    get busy() {
        return this.state.loading || this.state.printing;
    }

    get selectedLine() {
        return (
            this.state.lines.find(
                (line) => line.lot_id === this.state.selectedLotId,
            ) || null
        );
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------
    setMessage(message, type = "info") {
        this.state.message = message;
        this.state.messageType = type;
    }

    focusActiveInput() {
        setTimeout(() => {
            if (this.state.activeTab === "logs") {
                this.logQueryInputRef.el?.focus();
            } else {
                this.queryInputRef.el?.focus();
            }
        }, 0);
    }

    errorMessage(error) {
        return error?.data?.message || error?.message || "";
    }

    sendToPrintServer(commands) {
        const payload = btoa(
            unescape(encodeURIComponent(JSON.stringify(commands))),
        );
        window.location.href = "printserver:cpcl?content=" + payload;
    }

    // ------------------------------------------------------------------
    // Tab switching
    // ------------------------------------------------------------------
    async switchTab(tab) {
        if (this.busy || this.state.activeTab === tab) {
            return;
        }
        this.state.activeTab = tab;
        this.setMessage("", "info");
        if (tab === "logs") {
            await this.loadLogs();
        } else {
            await this.findLots();
        }
    }

    // ------------------------------------------------------------------
    // Tab 1: No-code lot lookup
    // ------------------------------------------------------------------
    submitQuery(event) {
        event.preventDefault();
        this.findLots();
    }

    async findLots() {
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "sn.label.lot.print",
                "lot_label_lines",
                [this.state.query || ""],
            );
            this.state.lines = result.lines || [];
            this.state.templateId = result.template_id || null;
            const stillThere = this.state.lines.some(
                (line) => line.lot_id === this.state.selectedLotId,
            );
            if (!stillThere) {
                this.state.selectedLotId = this.state.lines.length
                    ? this.state.lines[0].lot_id
                    : null;
            }
            if (!this.state.lines.length) {
                this.setMessage(this.emptyResultLabel, "warning");
            } else if (!this.state.templateId) {
                this.setMessage(
                    _t("No active label template found for lots."),
                    "warning",
                );
            } else {
                this.setMessage("", "info");
            }
        } catch (error) {
            this.state.lines = [];
            this.state.selectedLotId = null;
            this.setMessage(
                this.errorMessage(error) || _t("Print failed."),
                "danger",
            );
        } finally {
            this.state.loading = false;
            this.focusActiveInput();
        }
    }

    selectLine(line) {
        if (this.busy) {
            return;
        }
        this.state.selectedLotId = line.lot_id;
    }

    clearSearch() {
        this.state.query = "";
        this.state.lines = [];
        this.state.selectedLotId = null;
        this.setMessage("", "info");
        this.focusActiveInput();
    }

    onCopiesChange(event) {
        const parsed = Math.max(1, parseInt(event.target.value, 10) || 1);
        this.state.copies = parsed;
        event.target.value = String(parsed);
    }

    // ------------------------------------------------------------------
    // Tab 2: Print logs lookup & one-tap reprint
    // ------------------------------------------------------------------
    submitLogQuery(event) {
        event.preventDefault();
        this.loadLogs();
    }

    async setLogFilter(filterValue) {
        if (this.busy) {
            return;
        }
        this.state.logFilter = filterValue;
        await this.loadLogs();
    }

    async loadLogs() {
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "sn.label.lot.print",
                "recent_print_logs",
                [this.state.logQuery || "", this.state.logFilter || ""],
            );
            this.state.logs = result.logs || [];
            if (result.template_id) {
                this.state.templateId = result.template_id;
            }
            if (!this.state.logs.length) {
                this.setMessage(this.emptyLogsLabel, "warning");
            } else {
                this.setMessage("", "info");
            }
        } catch (error) {
            this.state.logs = [];
            this.setMessage(
                this.errorMessage(error) || _t("Print failed."),
                "danger",
            );
        } finally {
            this.state.loading = false;
        }
    }

    // ------------------------------------------------------------------
    // Reprint through the PrintServer CPCL channel
    // ------------------------------------------------------------------
    async print() {
        if (this.busy) {
            return;
        }
        const line = this.selectedLine;
        if (!line) {
            const msg = _t("Select a lot to print.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        await this._printLot(line.lot_id, line.lot_name, this.state.copies, "lookup");
    }

    async reprintFromLog(log) {
        if (this.busy) {
            return;
        }
        if (log.current_qty <= 0) {
            const msg = _t(
                "Lot %s has zero on-hand quantity and cannot be reprinted.",
                log.lot_name,
            );
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        await this._printLot(log.lot_id, log.lot_name, 1, "logs");
    }

    async _printLot(lotId, lotName, copies, refreshTarget) {
        if (!this.state.templateId) {
            const msg = _t("No active label template found for lots.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        this.state.printing = true;
        try {
            this.setMessage(_t("Printing..."), "info");
            const result = await rpc("/sn_wsd_label/print_commands", {
                template_id: this.state.templateId,
                ids: [lotId],
                copies,
            });
            this.sendToPrintServer(result.commands);
            const doneMsg = _t("Printed %s.", lotName);
            this.notification.add(doneMsg, { type: "success" });
            this.setMessage(doneMsg, "success");
            if (refreshTarget === "logs") {
                await this.loadLogs();
            } else {
                await this.findLots();
            }
            // findLots/loadLogs 会清掉提示条，这里保留本次打印成功反馈
            this.setMessage(doneMsg, "success");
        } catch (error) {
            const msg = this.errorMessage(error) || _t("Print failed.");
            this.notification.add(msg, { type: "danger" });
            this.setMessage(msg, "danger");
        } finally {
            this.state.printing = false;
        }
    }
}

registry.category("actions").add("sn_wsd_label.label_reprint_screen", LabelReprintScreen);
