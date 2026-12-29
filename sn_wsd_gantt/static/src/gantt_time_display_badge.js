import { Component, t, useProps } from "@odoo/owl";

export class GanttTimeDisplayBadge extends Component {
    props = useProps({
        reactive: t.object({
            position: t
                .object({
                    top: t.number().optional(),
                    right: t.number().optional(),
                    left: t.number().optional(),
                })
                .optional(),
            class: t.string().optional(),
            text: t.string().optional(),
        }),
    });
    static template = "sn_wsd_gantt.GanttTimeDisplayBadge";

    get positionStyle() {
        const { position } = this.props.reactive;
        const style = [`top:${position.top}px`];
        if ("left" in position) {
            style.push(`left:${position.left}px`);
        } else {
            style.push(`right:${position.right}px`);
        }
        return style.join(";");
    }
}

