import { patch } from "@web/core/utils/patch";
import { useBus } from "@web/core/utils/hooks";
import { BomOverviewComponent } from "@mrp/components/bom_overview/mrp_bom_overview";

patch(BomOverviewComponent.prototype, {
    setup() {
        super.setup();
        this.state.showOptions.specification = false;
        useBus(this.env.overviewBus, "sn-export-xlsx", () => this.onClickExportXlsx());
    },

    async getBomData() {
        const bomData = await super.getBomData();
        this.state.showOptions.specification = bomData["has_specifications"];
        return bomData;
    },

    getExportUrl() {
        const params = new URLSearchParams();
        params.set("bom_id", this.activeId);
        params.set("quantity", this.state.bomQuantity || 1);
        params.set("mode", this.state.showOptions.mode || "overview");
        if (this.state.currentWarehouse) {
            params.set("warehouse_id", this.state.currentWarehouse.id);
        }
        if (this.showVariants && this.state.currentVariantId) {
            params.set("variant", this.state.currentVariantId);
        }
        return `/sn_wsd_bom/export/bom_overview_xlsx?${params.toString()}`;
    },

    async onClickExportXlsx() {
        return this.actionService.doAction({
            type: "ir.actions.act_url",
            url: this.getExportUrl(),
            target: "self",
        });
    },
});
