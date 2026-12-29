import { patch } from "@web/core/utils/patch";
import { BomOverviewTable } from "@mrp/components/bom_overview_table/mrp_bom_overview_table";

patch(BomOverviewTable.prototype, {
    //---- Getters ----

    get showSpecification() {
        return this.props.showOptions.specification;
    },
});

// OWL 3: the props are declared with useProps and showOptions is a loose
// t.object(), so the extra specification key needs no props patch.
