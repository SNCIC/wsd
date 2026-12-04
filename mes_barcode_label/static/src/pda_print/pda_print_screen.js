/** @odoo-module **/

import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

import { PdaBluetoothPrinter } from "./bluetooth_printer";

// PDA 快速打标屏（Bluetooth Material Barcode Print）：
// - 顶部常驻蓝牙打印机状态条（AndroidPrint 桥 / Web Bluetooth / localStorage
//   记忆打印机名 / 未配对时测试·预览兜底）
// - 模式 A 工单完工流转打：扫/选生效工单 → 自动带出产品、规格、批次/SN、默认数量
// - 模式 B 无码搜料 / 批次补打：扫条码或模糊搜产品 / 批次 → 选中改数补打
// - 核心改打语义：「标签数量」（标签上打印的物料数量，如整卷 1000 改 350）与
//   「打印份数」（标签张数，默认 1，带 +/- 按钮）是两个分离的大号数字输入
// - 最近打印（最近 5 条）：每行「直接重打」（同数量）与「改数重打」（回填表单并
//   聚焦数量输入）
// - 模板自动匹配（产品专属 > 场景默认 > CPCL/TSPL 引擎），齿轮可切换模板/引擎
export class PdaPrintScreen extends Component {
    static props = { ...standardActionServiceProps };
    static template = "mes_barcode_label.PdaPrintScreen";

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");

        this.moInputRef = useRef("moInput");
        this.matInputRef = useRef("matInput");
        this.qtyInputRef = useRef("qtyInput");

        const params = this.props.action?.params || {};
        const initialMode = params.mode === "material" ? "material" : "mo";

        this.state = useState({
            mode: initialMode,
            scene: params.scene || (initialMode === "mo" ? "traveler" : "lot"),
            origin: params.origin || "",
            // Mode A: MO picker
            moQuery: params.barcode || "",
            mos: [],
            selectedMoId: null,
            moId: params.mo_id || false,
            // Mode B: material / lot search
            matQuery: params.barcode || "",
            products: [],
            lots: [],
            selectedLineKey: "",
            // Shared print form
            selection: {
                product_id: params.product_id || false,
                product_code: params.product_code || "",
                product_name: params.product_name || "",
                material_specification: params.material_specification || "",
                lot_id: params.lot_id || false,
                lot_name: "",
                unit_id: false,
                package_id: false,
                mo_name: "",
            },
            barcode: params.barcode || "",
            qty: params.qty || 1,
            copies: 1,
            uom: "",
            // Template auto-match + gear switcher
            templateInfo: false,
            templateCandidates: [],
            templateChoiceId: 0, // 0 = auto-match
            engineChoice: "auto", // 'auto' | 'cpcl' | 'tspl'
            gearOpen: false,
            // Bluetooth printer status bar
            printer: {
                name: "",
                status: "idle",
                transport: "none",
                canPair: false,
                lastError: "",
            },
            // Recent print history
            history: [],
            // Preview fallback
            preview: { open: false, command: "", engine: "", barcode: "" },
            // Feedback
            message: "",
            messageType: "info",
            loading: false,
            printing: false,
        });
        // When the action params carry a qty (document button pre-fill), the
        // first auto-selected item must not clobber it.
        this._prefillQty = !!params.qty;

        // Bluetooth printer transport: Android bridge > Web Bluetooth > preview
        this.printer = new PdaBluetoothPrinter();
        this.printer._rememberName(this.printer.loadRememberedName());
        this._syncPrinterState();
        this.printer.onStatusChange(() => this._syncPrinterState());

        onWillStart(async () => {
            await this.loadTemplates();
            if (this.state.mode === "mo") {
                await this.loadMos();
            } else if (this.state.matQuery) {
                await this.searchMaterial();
            }
            await this.refreshHistory();
        });
        onMounted(() => {
            this.focusActiveInput();
        });
    }

    // ------------------------------------------------------------------
    // Translated labels (all UI copy comes from _t)
    // ------------------------------------------------------------------
    get title() {
        return _t("PDA Quick Print");
    }

    get modeMoLabel() {
        return _t("工单 / 完工流转打");
    }

    get modeMaterialLabel() {
        return _t("无码搜料 / 批次补打");
    }

    get moScanPlaceholder() {
        return _t("MO number / product code");
    }

    get materialScanPlaceholder() {
        return _t("Barcode / product code / lot");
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

    get barcodeLabel() {
        return _t("Barcode / SN");
    }

    get qtyLabel() {
        return _t("标签数量");
    }

    get qtyHintLabel() {
        return _t("Quantity printed on the label — edit for a partial reel / box");
    }

    get copiesLabel() {
        return _t("打印份数");
    }

    get copiesHintLabel() {
        return _t("Number of label copies");
    }

    get templateLabel() {
        return _t("Template");
    }

    get autoTemplateLabel() {
        return _t("Auto-match");
    }

    get engineLabel() {
        return _t("Engine");
    }

    get autoEngineLabel() {
        return _t("Auto (CPCL first)");
    }

    get historyLabel() {
        return _t("最近打印");
    }

    get reprintDirectLabel() {
        return _t("直接重打");
    }

    get reprintEditLabel() {
        return _t("改数重打");
    }

    get printLabel() {
        return _t("蓝牙打印");
    }

    get pairLabel() {
        return _t("配对打印机");
    }

    get testPrintLabel() {
        return _t("测试");
    }

    get forgetPrinterLabel() {
        return _t("忘记");
    }

    get previewTitleLabel() {
        return _t("打印指令预览");
    }

    get copyCommandLabel() {
        return _t("复制指令");
    }

    get closeLabel() {
        return _t("关闭");
    }

    get previewHintLabel() {
        return _t("No Bluetooth printer paired — command preview / copy fallback.");
    }

    get noMoResultsLabel() {
        return _t("No active manufacturing order matches this scan.");
    }

    get noMaterialResultsLabel() {
        return _t("No product or lot matches this scan.");
    }

    get scanHintLabel() {
        return _t("Scan a barcode or type to search products / lots.");
    }

    get noHistoryLabel() {
        return _t("No recent print for this user.");
    }

    get selectedProductLabel() {
        return _t("Product");
    }

    get selectedSpecLabel() {
        return _t("Spec");
    }

    get selectedLotLabel() {
        return _t("Lot / SN");
    }

    get selectedMoQtyLabel() {
        return _t("MO Qty");
    }

    get selectedOnHandLabel() {
        return _t("On Hand");
    }

    get hasSelection() {
        const selection = this.state.selection;
        return !!(
            selection.product_name ||
            selection.product_code ||
            selection.lot_name ||
            selection.mo_name ||
            selection.material_specification
        );
    }

    // ------------------------------------------------------------------
    // Small helpers
    // ------------------------------------------------------------------
    get busy() {
        return this.state.loading || this.state.printing;
    }

    setMessage(message, type = "info") {
        this.state.message = message;
        this.state.messageType = type;
    }

    errorMessage(error) {
        return error?.data?.message || error?.message || "";
    }

    focusActiveInput() {
        setTimeout(() => {
            if (this.state.mode === "mo") {
                this.moInputRef.el?.focus();
            } else {
                this.matInputRef.el?.focus();
            }
        }, 0);
    }

    focusQtyInput() {
        setTimeout(() => {
            this.qtyInputRef.el?.focus();
            this.qtyInputRef.el?.select?.();
        }, 0);
    }

    formatTime(value) {
        if (!value) {
            return "";
        }
        const date = new Date(String(value).replace(" ", "T"));
        if (Number.isNaN(date.getTime())) {
            return value;
        }
        const pad = (number) => String(number).padStart(2, "0");
        return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
    }

    formatQty(qty) {
        return String(Number(qty) || 0);
    }

    _currentQty() {
        const parsed = parseFloat(this.state.qty);
        return Number.isNaN(parsed) ? false : parsed;
    }

    printerStatusLabel() {
        const printer = this.state.printer;
        if (printer.status === "connecting") {
            return _t("Connecting…");
        }
        if (printer.status === "connected" && printer.transport === "android") {
            return _t("已连接（Android 桥）");
        }
        if (printer.status === "connected" && printer.transport === "webbluetooth") {
            return _t("已连接（Web Bluetooth）");
        }
        if (printer.status === "error") {
            return _t("连接失败");
        }
        if (!printer.canPair) {
            return _t("不支持蓝牙 · 预览模式");
        }
        if (printer.name) {
            return _t("未连接 · 记住: %s", printer.name);
        }
        return _t("未配对 · 预览模式");
    }

    _syncPrinterState() {
        this.state.printer = {
            name: this.printer.printerName,
            status: this.printer.status,
            transport: this.printer.transport,
            canPair: this.printer.canPair,
            lastError: this.printer.lastError,
        };
    }

    // ------------------------------------------------------------------
    // Mode A: MO picker (工单 / 完工流转打)
    // ------------------------------------------------------------------
    submitMoQuery(event) {
        event.preventDefault();
        this.state.moId = false; // manual scan always re-searches
        this.loadMos();
    }

    _applyMo(mo, preserveQty = false) {
        this.state.selectedMoId = mo.id;
        this.state.moId = mo.id;
        this.state.barcode = mo.lot_name || mo.name;
        if (!preserveQty) {
            this.state.qty = Number(mo.qty) || 1;
        }
        this.state.uom = mo.uom || "";
        this.state.selection = {
            product_id: mo.product_id,
            product_code: mo.product_code,
            product_name: mo.product_name,
            material_specification: mo.material_specification,
            lot_id: mo.lot_id,
            lot_name: mo.lot_name,
            unit_id: false,
            package_id: false,
            mo_name: mo.name,
        };
        // a fresh MO resets the explicit template choice: re-run auto-match
        this.state.templateChoiceId = 0;
        this.setMessage("", "info");
        this.loadTemplates();
    }

    selectMo(mo) {
        if (this.state.printing) {
            return;
        }
        this._prefillQty = false;
        this._applyMo(mo);
    }

    async loadMos() {
        this.state.loading = true;
        try {
            const mos = await this.orm.call(
                "mes.label.template",
                "action_pda_list_mos",
                [],
                {
                    term: this.state.moQuery || "",
                    mo_id: this.state.moId || false,
                },
            );
            this.state.mos = mos || [];
            // always sync the form with the highlighted (or first) MO so
            // switching modes never leaves a stale selection behind
            let target = this.state.mos.find((mo) => mo.id === this.state.selectedMoId);
            if (!target && this.state.mos.length) {
                target = this.state.mos[0];
            }
            if (target) {
                this._applyMo(target, this._prefillQty);
                this._prefillQty = false;
            } else {
                this.state.selectedMoId = null;
                this.setMessage(this.noMoResultsLabel, "warning");
            }
        } catch (error) {
            this.state.mos = [];
            this.setMessage(this.errorMessage(error) || _t("Loading failed."), "danger");
        } finally {
            this.state.loading = false;
        }
    }

    clearMoSearch() {
        this.state.moQuery = "";
        this.state.selectedMoId = null;
        this.state.mos = [];
        this.setMessage("", "info");
        this.loadMos();
    }

    // ------------------------------------------------------------------
    // Mode B: material / lot search (无码搜料 / 批次补打)
    // ------------------------------------------------------------------
    submitMaterialQuery(event) {
        event.preventDefault();
        this.searchMaterial();
    }

    lineKey(line) {
        return `${line.kind}-${line.kind === "lot" ? line.lot_id : line.product_id}`;
    }

    get selectedLine() {
        const key = this.state.selectedLineKey;
        const inLots = this.state.lots.find((line) => this.lineKey(line) === key);
        return inLots || this.state.products.find((line) => this.lineKey(line) === key) || null;
    }

    _applyLine(line, preserveQty = false) {
        this.state.selectedLineKey = this.lineKey(line);
        this.state.barcode =
            line.kind === "lot" ? line.lot_name : (line.product_code || line.product_name);
        if (!preserveQty) {
            // 无码补打默认按最新账面在手数改打（在手为 0 时退回 1）
            const onHand = Number(line.on_hand) || 0;
            this.state.qty = line.kind === "lot" && onHand > 0 ? onHand : 1;
        }
        this.state.uom = line.uom || "";
        this.state.selection = {
            product_id: line.product_id,
            product_code: line.product_code,
            product_name: line.product_name,
            material_specification: line.material_specification,
            lot_id: line.lot_id,
            lot_name: line.lot_name,
            unit_id: false,
            package_id: false,
            mo_name: "",
        };
        this.state.templateChoiceId = 0;
        this.setMessage("", "info");
        this.loadTemplates();
    }

    selectLine(line) {
        if (this.state.printing) {
            return;
        }
        this._prefillQty = false;
        this._applyLine(line);
    }

    async searchMaterial() {
        this.state.loading = true;
        try {
            const result = await this.orm.call(
                "mes.label.template",
                "action_pda_search_material",
                [],
                { term: this.state.matQuery || "" },
            );
            this.state.products = result?.products || [];
            this.state.lots = result?.lots || [];
            const lines = [...this.state.lots, ...this.state.products];
            if (!lines.some((line) => this.lineKey(line) === this.state.selectedLineKey)) {
                if (lines.length) {
                    this._applyLine(lines[0], this._prefillQty);
                    this._prefillQty = false;
                } else {
                    this.state.selectedLineKey = "";
                    this.setMessage(this.noMaterialResultsLabel, "warning");
                }
            }
        } catch (error) {
            this.state.products = [];
            this.state.lots = [];
            this.setMessage(this.errorMessage(error) || _t("Search failed."), "danger");
        } finally {
            this.state.loading = false;
        }
    }

    clearMaterialSearch() {
        this.state.matQuery = "";
        this.state.products = [];
        this.state.lots = [];
        this.state.selectedLineKey = "";
        this.setMessage("", "info");
        this.focusActiveInput();
    }

    // ------------------------------------------------------------------
    // Tabs
    // ------------------------------------------------------------------
    async switchMode(mode) {
        if (this.busy || this.state.mode === mode) {
            return;
        }
        this.state.mode = mode;
        this.state.scene = mode === "mo" ? "traveler" : "lot";
        this.state.templateChoiceId = 0;
        this.setMessage("", "info");
        await this.loadTemplates();
        if (mode === "mo") {
            await this.loadMos();
        } else if (this.state.matQuery) {
            await this.searchMaterial();
        }
        this.focusActiveInput();
    }

    // ------------------------------------------------------------------
    // Template auto-match + gear switcher
    // ------------------------------------------------------------------
    get effectiveTemplate() {
        const chosen = Number(this.state.templateChoiceId) || 0;
        if (chosen) {
            const found = this.state.templateCandidates.find(
                (template) => template.id === chosen
            );
            if (found) {
                return found;
            }
        }
        return this.state.templateInfo || null;
    }

    get templateBadgeText() {
        const template = this.effectiveTemplate;
        if (!template) {
            return _t("No template");
        }
        const engine = (template.engine || "").toUpperCase();
        if (template.is_product_specific) {
            return `${engine} · ${_t("Product")}`;
        }
        return `${engine} · ${_t("Default")}`;
    }

    async loadTemplates() {
        try {
            const result = await this.orm.call(
                "mes.label.template",
                "action_pda_list_templates",
                [],
                {
                    scene: this.state.scene,
                    product_id: this.state.selection.product_id || false,
                    engine: this.state.engineChoice === "auto" ? false : this.state.engineChoice,
                },
            );
            this.state.templateInfo = result?.matched || false;
            this.state.templateCandidates = result?.candidates || [];
        } catch (error) {
            this.state.templateInfo = false;
            this.state.templateCandidates = [];
            this.setMessage(this.errorMessage(error) || _t("Template lookup failed."), "danger");
        }
    }

    toggleGear() {
        this.state.gearOpen = !this.state.gearOpen;
    }

    async onEngineChange() {
        this.state.templateChoiceId = 0;
        await this.loadTemplates();
    }

    async onTemplateChange() {
        // an explicit template choice only drives printing + display
    }

    // ------------------------------------------------------------------
    // Copies stepper (+/-) and qty parsing
    // ------------------------------------------------------------------
    incrementCopies() {
        this.state.copies = Math.min(99, (parseInt(this.state.copies, 10) || 1) + 1);
    }

    decrementCopies() {
        const next = (parseInt(this.state.copies, 10) || 1) - 1;
        this.state.copies = Math.max(1, next);
    }

    onCopiesInput(event) {
        const parsed = parseInt(event.target.value, 10);
        this.state.copies = Number.isNaN(parsed) ? 1 : Math.max(1, parsed);
    }

    // ------------------------------------------------------------------
    // Bluetooth printer status bar actions
    // ------------------------------------------------------------------
    async pairPrinter() {
        const connected = await this.printer.connect();
        if (connected) {
            this.notification.add(
                _t("Printer connected: %s", this.printer.printerName),
                { type: "success" },
            );
        } else if (this.printer.lastError) {
            this.setMessage(this.printer.lastError, "danger");
        }
    }

    async forgetPrinter() {
        this.printer.forgetPrinter();
        this.setMessage(_t("Remembered printer cleared."), "info");
    }

    async testPrint() {
        const name = this.printer.printerName || _t("PDA");
        const command = `! 0 200 200 240 1\nTEXT 4 0 30 30 MES PDA TEST\nTEXT 4 0 30 70 ${name}\nPRINT\n`;
        if (this.printer.isConnected) {
            try {
                await this.printer.print(command, 1);
                this.setMessage(_t("Test label sent to the printer."), "success");
            } catch (error) {
                this.setMessage(error?.message || _t("Test print failed."), "danger");
            }
        } else {
            // no paired device: test/preview fallback
            this.state.preview = {
                open: true,
                command,
                engine: "cpcl",
                barcode: "TEST",
            };
            this.setMessage(this.previewHintLabel, "warning");
        }
    }

    // ------------------------------------------------------------------
    // Preview fallback (no Bluetooth device paired)
    // ------------------------------------------------------------------
    openPreview(result) {
        this.state.preview = {
            open: true,
            command: result?.raw_command || "",
            engine: result?.engine || "",
            barcode: result?.barcode_val || this.state.barcode,
        };
        this.setMessage(
            _t("No Bluetooth printer connected — command rendered in preview mode."),
            "warning",
        );
    }

    closePreview() {
        this.state.preview = { open: false, command: "", engine: "", barcode: "" };
    }

    noop() {}

    async copyPreviewCommand() {
        const command = this.state.preview.command || "";
        try {
            await navigator.clipboard.writeText(command);
            this.notification.add(_t("Printer command copied to clipboard."), {
                type: "success",
            });
        } catch {
            this.notification.add(_t("Copy failed — select the command text manually."), {
                type: "warning",
            });
        }
    }

    // ------------------------------------------------------------------
    // Printing
    // ------------------------------------------------------------------
    _buildPrintParams(overrides = {}) {
        const selection = this.state.selection;
        const templateChoice = Number(this.state.templateChoiceId) || 0;
        return {
            scene: this.state.scene,
            barcode_val: (this.state.barcode || "").trim(),
            values: {
                product_code: selection.product_code || "",
                product_name: selection.product_name || "",
                material_specification: selection.material_specification || "",
                mo_name: selection.mo_name || "",
                lot_name: selection.lot_name || "",
            },
            product_id: selection.product_id || false,
            lot_id: selection.lot_id || false,
            unit_id: selection.unit_id || false,
            package_id: selection.package_id || false,
            engine: this.state.engineChoice === "auto" ? false : this.state.engineChoice,
            template_id: templateChoice || false,
            qty: this._currentQty(),
            copies: parseInt(this.state.copies, 10) || 1,
            ...overrides,
        };
    }

    async print() {
        if (this.busy) {
            return;
        }
        if (!(this.state.barcode || "").trim()) {
            const msg = _t("Scan or select an item first: the barcode value is empty.");
            this.notification.add(msg, { type: "warning" });
            this.setMessage(msg, "warning");
            this.focusActiveInput();
            return;
        }
        await this._printWithParams(this._buildPrintParams());
    }

    async _printWithParams(params) {
        if (!(params.barcode_val || "").trim()) {
            this.notification.add(_t("The barcode value is empty."), { type: "warning" });
            return;
        }
        this.state.printing = true;
        try {
            this.setMessage(_t("Printing..."), "info");
            const result = await this.orm.call(
                "mes.label.template",
                "action_pda_print_label",
                [],
                params,
            );
            if (this.printer.isConnected) {
                await this.printer.print(result.raw_command, result.copies);
                const doneMsg = _t("Printed %s (%s copy(s)).", result.barcode_val, result.copies);
                this.notification.add(doneMsg, { type: "success" });
                this.setMessage(doneMsg, "success");
            } else {
                // test/preview fallback: no Bluetooth device paired
                this.openPreview(result);
            }
            await this.refreshHistory();
        } catch (error) {
            const message = this.errorMessage(error) || _t("Print failed.");
            this.notification.add(message, { type: "danger" });
            this.setMessage(message, "danger");
        } finally {
            this.state.printing = false;
            this.focusActiveInput();
        }
    }

    // ------------------------------------------------------------------
    // Recent print history (最近打印)
    // ------------------------------------------------------------------
    async refreshHistory() {
        try {
            const logs = await this.orm.call(
                "mes.label.template",
                "action_pda_recent_prints",
                [],
                { limit: 5 },
            );
            this.state.history = logs || [];
        } catch {
            this.state.history = [];
        }
    }

    async reprintDirect(log) {
        if (this.busy) {
            return;
        }
        // 直接重打: same qty & copies, exact same template/record, one tap
        await this._printWithParams({
            scene: log.scene,
            barcode_val: log.barcode_val,
            values: {},
            product_id: false,
            lot_id: log.lot_id || false,
            unit_id: log.unit_id || false,
            package_id: log.package_id || false,
            engine: false,
            template_id: log.template_id || false,
            qty: Number(log.qty) || 0,
            copies: log.copies || 1,
        });
    }

    reprintEdit(log) {
        // 改数重打: load the print back into the form and focus the qty input
        this.state.scene = log.scene || this.state.scene;
        this.state.barcode = log.barcode_val;
        this.state.qty = Number(log.qty) || 1;
        this.state.copies = log.copies || 1;
        this.state.templateChoiceId = log.template_id || 0;
        this.state.selection = {
            ...this.state.selection,
            lot_id: log.lot_id || false,
            unit_id: log.unit_id || false,
            package_id: log.package_id || false,
        };
        this.setMessage(_t("Loaded from history — adjust the label qty then print."), "info");
        this.loadTemplates();
        this.focusQtyInput();
    }
}

registry.category("actions").add("mes_barcode_label.pda_print_screen", PdaPrintScreen);
