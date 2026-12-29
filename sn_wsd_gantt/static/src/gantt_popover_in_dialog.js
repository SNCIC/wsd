import { Component, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";

export class GanttPopoverInDialog extends Component {
    static components = { Dialog };
    props = useProps({
        close: t.function(),
        component: t.any(),
        componentProps: t.object(),
        dialogTitle: t.string(),
    });
    static template = "sn_wsd_gantt.GanttPopoverInDialog";
    get componentProps() {
        return { ...this.props.componentProps, close: this.props.close };
    }
}

