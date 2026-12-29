import { patch } from "@web/core/utils/patch";
import { BomOverviewSpecialLine } from "@mrp/components/bom_overview_special_line/mrp_bom_overview_special_line";

patch(BomOverviewSpecialLine.prototype, {
    //---- Getters ----

    get showSpecification() {
        return this.props.showOptions.specification;
    },
});

// OWL 3: the props are declared with useProps and showOptions is a loose
// t.object(), so the extra specification key needs no props patch.
