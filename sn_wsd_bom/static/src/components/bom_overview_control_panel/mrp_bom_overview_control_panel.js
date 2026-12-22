import { patch } from "@web/core/utils/patch";
import { BomOverviewControlPanel } from "@mrp/components/bom_overview_control_panel/mrp_bom_overview_control_panel";

patch(BomOverviewControlPanel, {
    props: {
        ...BomOverviewControlPanel.props,
        exportXlsx: { type: Function, optional: true },
    },
});
