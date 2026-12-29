import { patch } from "@web/core/utils/patch";
import { BomOverviewControlPanel } from "@mrp/components/bom_overview_control_panel/mrp_bom_overview_control_panel";

// OWL 3: props are declared with useProps and only the declared keys are
// readable, so the export is requested through the overview bus instead of an
// extra callback prop.
patch(BomOverviewControlPanel.prototype, {
    onClickExportXlsx() {
        this.env.overviewBus.trigger("sn-export-xlsx");
    },
});
