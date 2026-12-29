import { patch } from "@web/core/utils/patch";
import { BomOverviewTable } from "@mrp/components/bom_overview_table/mrp_bom_overview_table";

patch(BomOverviewTable.prototype, {
    //---- Getters ----

    get showCostInfo() {
        return this.props.showOptions.costInfo;
    },
});

// OWL 3: the props are declared with useProps and showOptions is a loose
// t.object(), so the extra costInfo / costPrecision keys need no props patch.
