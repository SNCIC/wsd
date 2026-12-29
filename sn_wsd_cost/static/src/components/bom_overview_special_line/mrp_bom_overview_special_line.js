import { patch } from "@web/core/utils/patch";
import { BomOverviewSpecialLine } from "@mrp/components/bom_overview_special_line/mrp_bom_overview_special_line";

patch(BomOverviewSpecialLine.prototype, {
    //---- Getters ----

    get showCostInfo() {
        return this.props.showOptions.costInfo;
    },
});

// OWL 3: the props are declared with useProps and showOptions is a loose
// t.object(), so the extra costInfo / costPrecision keys need no props patch.
