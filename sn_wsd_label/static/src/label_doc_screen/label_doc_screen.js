/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { rpc } from "@web/core/network/rpc";
import { NotificationPlugin } from "@web/core/notifications/notification_plugin";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, onMounted, proxy, usePlugin } from "@odoo/owl";
import { useRef } from "@web/owl2/utils";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

// 连续唤起 PrintServer URL scheme 时的间隔（ms），避免 Android WebView 吞掉前一次跳转
const BATCH_PRINT_DELAY_MS = 300;

// PDA 单据标签打印屏：扫/输单据号（调拨单或制令单）→ 列出批次码 → 勾选连打或逐张打，
// 同时提供扫码重打入口。全部走 PrintServer APP 的 printserver:cpcl?content= 机制。
export class LabelDocScreen extends Component {
    static props = { ...standardActionServiceProps };
    static template = "sn_wsd_label.LabelDocScreen";

    setup() {
        this.orm = useService("orm");
        this.notification = usePlugin(NotificationPlugin);
        this.docInputRef = useRef("docInput");
        this.state = proxy({
            docRef: "",
            doc: null,
            templateId: null,
            lines: [],
            docList: [],
            listQuery: "",
            includePrinted: false,
            listLoading: false,
            message: "",
            messageType: "info",
            loading: false,
            printing: false,
        });
        onMounted(() => {
            this.loadDefaultTemplate();
            this.loadDocList();
            this.focusDocInput();
        });
    }

    // ------------------------------------------------------------------
    // Translated labels (all UI copy comes from _t)
    // ------------------------------------------------------------------
    get title() {
        return _t("Document Labels");
    }

    get docInputLabel() {
        return _t("Scan or type a document number");
    }

    get docInputPlaceholder() {
        return _t("Picking or MES order number");
    }

    get findLabel() {
        return _t("Find");
    }

    get clearLabel() {
        return _t("Clear");
    }

    get printLabel() {
        return _t("Print");
    }

    get copiesLabel() {
        return _t("Copies");
    }

    get qtyLabel() {
        return _t("Qty");
    }

    get printedBadgeLabel() {
        return _t("Printed");
    }

    get selectAllLabel() {
        return _t("Select All");
    }

    get listSectionLabel() {
        return _t("Pending Finished Receipts");
    }

    get showPrintedLabel() {
        return _t("Show Printed");
    }

    get listSearchPlaceholder() {
        return _t("Filter by document or MES order number");
    }

    get openLabel() {
        return _t("Open");
    }

    get noDocsLabel() {
        if (this.state.includePrinted) {
            return _t("No finished receipts waiting for validation.");
        }
        return _t("No unprinted finished receipts waiting for validation.");
    }

    docProgressText(row) {
        if (!row.lot_count) {
            return _t("Pending SN");
        }
        return _t("%s/%s lots printed", row.printed_count, row.lot_count);
    }

    get filteredDocList() {
        const query = (this.state.listQuery || "").trim().toLowerCase();
        if (!query) {
            return this.state.docList;
        }
        return this.state.docList.filter(
            (row) =>
                (row.doc_name || "").toLowerCase().includes(query) ||
                (row.mes_order_name || "").toLowerCase().includes(query),
        );
    }

    get printSelectedLabel() {
        const count = this.selectedCount;
        if (count > 0) {
            return _t("Print Selected (%s)", count);
        }
        return _t("Print Selected");
    }

    get busy() {
        return this.state.loading || this.state.printing;
    }

    get selectedLines() {
        return this.state.lines.filter((line) => line.selected);
    }

    get selectedCount() {
        return this.selectedLines.length;
    }

    get allSelected() {
        return (
            this.state.lines.length > 0 &&
            this.state.lines.every((line) => line.selected)
        );
    }

    get docSummaryText() {
        if (!this.state.doc) {
            return "";
        }
        return _t(
            "%s · %s/%s selected",
            this.state.doc.name,
            this.selectedCount,
            this.state.lines.length,
        );
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------
    setMessage(message, type = "info") {
        this.state.message = message;
        this.state.messageType = type;
    }

    focusDocInput() {
        setTimeout(() => this.docInputRef.el?.focus(), 0);
    }

    errorMessage(error) {
        return error?.data?.message || error?.message || "";
    }

    sleep(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    sendToPrintServer(commands) {
        const payload = btoa(
            unescape(encodeURIComponent(JSON.stringify(commands))),
        );
        window.location.href = "printserver:cpcl?content=" + payload;
    }

    async loadDefaultTemplate() {
        try {
            const templateId = await this.orm.call(
                "sn.label.doc.print",
                "default_lot_template_id",
                [],
            );
            if (!this.state.templateId && templateId) {
                this.state.templateId = templateId;
            }
        } catch {
            // 静默忽略；真正查询或打印时会给出明确提示
        }
    }

    async loadDocList() {
        this.state.listLoading = true;
        try {
            const rows = await this.orm.call(
                "sn.label.doc.print",
                "document_label_list",
                [],
                { include_printed: this.state.includePrinted },
            );
            this.state.docList = rows || [];
        } catch {
            // 列表加载失败不阻塞扫码路径；详情查询会另行提示
            this.state.docList = [];
        } finally {
            this.state.listLoading = false;
        }
    }

    toggleIncludePrinted(event) {
        this.state.includePrinted = Boolean(event.target.checked);
        this.loadDocList();
    }

    async selectDoc(row) {
        this.state.docRef = row.doc_name;
        await this.findDocument();
    }

    async ensureTemplateId() {
        if (this.state.templateId) {
            return this.state.templateId;
        }
        const templateId = await this.orm.call(
            "sn.label.doc.print",
            "default_lot_template_id",
            [],
        );
        if (templateId) {
            this.state.templateId = templateId;
        }
        return this.state.templateId || null;
    }

    async fetchAndPrintLot(templateId, lotId, copies) {
        const safeCopies = Math.max(1, parseInt(copies, 10) || 1);
        const result = await rpc("/sn_wsd_label/print_commands", {
            template_id: templateId,
            ids: [lotId],
            copies: safeCopies,
        });
        this.sendToPrintServer(result.commands);
    }

    // ------------------------------------------------------------------
    // Document search & refresh
    // ------------------------------------------------------------------
    submitDoc(event) {
        event.preventDefault();
        this.findDocument();
    }

    async findDocument() {
        const docRef = (this.state.docRef || "").trim();
        if (!docRef) {
            this.focusDocInput();
            return;
        }
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "sn.label.doc.print",
                "document_label_lines",
                [docRef],
            );
            this.state.doc = result.doc;
            this.state.templateId = result.template_id || null;
            this.state.lines = (result.lines || []).map((line, index) => ({
                ...line,
                key: `${line.lot_id}_${index}`,
                selected: true,
                copies: 1,
            }));
            const hadUnassigned = this.state.docList.some(
                (row) => row.doc_name === result.doc?.name && !row.lot_count,
            );
            if (!this.state.lines.length) {
                this.setMessage(
                    _t("No lot lines with positive quantity found in this document."),
                    "warning",
                );
            } else if (!this.state.templateId) {
                this.setMessage(
                    _t("No active label template found for lots."),
                    "warning",
                );
            } else {
                this.setMessage("", "info");
            }
            if (hadUnassigned && this.state.lines.length) {
                // 点开未生码单据时后端已自动建码挂行，同步刷新列表把「待生码」更新为批次进度
                this.loadDocList();
            }
        } catch (error) {
            this.state.doc = null;
            this.state.lines = [];
            this.setMessage(
                this.errorMessage(error) || _t("Failed to load document."),
                "danger",
            );
        } finally {
            this.state.loading = false;
        }
    }

    async refreshPrintedStatus() {
        if (!this.state.doc?.name) {
            return;
        }
        try {
            const result = await this.orm.call(
                "sn.label.doc.print",
                "document_label_lines",
                [this.state.doc.name],
            );
            const prevByLot = new Map(
                this.state.lines.map((line) => [
                    `${line.product_name}__${line.lot_id}`,
                    line,
                ]),
            );
            this.state.templateId = result.template_id || this.state.templateId;
            this.state.lines = (result.lines || []).map((line, index) => {
                const prev = prevByLot.get(`${line.product_name}__${line.lot_id}`);
                return {
                    ...line,
                    key: `${line.lot_id}_${index}`,
                    selected: prev ? prev.selected : true,
                    copies: prev ? prev.copies : 1,
                };
            });
        } catch {
            // 刷新标记失败时不覆盖主打印结果提示
        }
        // 列表里的打印进度同步刷新
        this.loadDocList();
    }

    clearDocument() {
        this.state.docRef = "";
        this.state.doc = null;
        this.state.lines = [];
        this.setMessage("", "info");
        this.focusDocInput();
    }

    // ------------------------------------------------------------------
    // Selection & per-line edits
    // ------------------------------------------------------------------
    toggleSelectAll(event) {
        const checked = Boolean(event.target.checked);
        for (const line of this.state.lines) {
            line.selected = checked;
        }
    }

    toggleLine(line) {
        line.selected = !line.selected;
    }

    onLineCopiesChange(line, event) {
        const parsed = Math.max(1, parseInt(event.target.value, 10) || 1);
        line.copies = parsed;
        event.target.value = String(parsed);
    }

    // ------------------------------------------------------------------
    // Single-line & batch printing
    // ------------------------------------------------------------------
    async printSingleLine(line) {
        if (this.busy) {
            return;
        }
        const templateId = await this.ensureTemplateId();
        if (!templateId) {
            const msg = _t("No active label template found for lots.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        this.state.printing = true;
        try {
            this.setMessage(_t("Printing %s/%s", 1, 1), "info");
            await this.fetchAndPrintLot(templateId, line.lot_id, line.copies);
            const doneMsg = _t("Printed %s.", line.lot_name);
            this.notification.add(doneMsg, { type: "success" });
            this.setMessage(doneMsg, "success");
            await this.refreshPrintedStatus();
        } catch (error) {
            const msg = this.errorMessage(error) || _t("Print failed.");
            this.notification.add(msg, { type: "danger" });
            this.setMessage(msg, "danger");
        } finally {
            this.state.printing = false;
        }
    }

    async printSelected() {
        if (this.busy) {
            return;
        }
        const targets = this.selectedLines;
        if (!targets.length) {
            const msg = _t("Select at least one lot to print.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        const templateId = await this.ensureTemplateId();
        if (!templateId) {
            const msg = _t("No active label template found for lots.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            return;
        }
        this.state.printing = true;
        const total = targets.length;
        try {
            for (let index = 0; index < total; index++) {
                const line = targets[index];
                this.setMessage(_t("Printing %s/%s", index + 1, total), "info");
                await this.fetchAndPrintLot(templateId, line.lot_id, line.copies);
                if (index < total - 1) {
                    await this.sleep(BATCH_PRINT_DELAY_MS);
                }
            }
            const doneMsg = _t("Printed %s label(s).", total);
            this.notification.add(doneMsg, { type: "success" });
            this.setMessage(doneMsg, "success");
            await this.refreshPrintedStatus();
        } catch (error) {
            const msg = this.errorMessage(error) || _t("Print failed.");
            this.notification.add(msg, { type: "danger" });
            this.setMessage(msg, "danger");
            await this.refreshPrintedStatus();
        } finally {
            this.state.printing = false;
        }
    }
}

registry.category("actions").add("sn_wsd_label.label_doc_screen", LabelDocScreen);
