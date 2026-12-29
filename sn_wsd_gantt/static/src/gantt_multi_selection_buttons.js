import { t, useProps } from "@odoo/owl";
import {
    MultiSelectionButtons,
    multiSelectionButtonsProps,
} from "@web/views/view_components/multi_selection_buttons";

export class GanttMultiSelectionButtons extends MultiSelectionButtons {
    static template = "sn_wsd_gantt.GanttMultiSelectionButtons";
    props = useProps({
        ...multiSelectionButtonsProps,
        reactive: t.object({
            ...multiSelectionButtonsProps.reactive.toShape(),
            onPlan: t.function().optional(),
        }),
    });
}

