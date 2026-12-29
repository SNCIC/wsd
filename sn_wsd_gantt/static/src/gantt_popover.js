import { Component, signal, t, useProps } from "@odoo/owl";
import { Record } from "@web/model/record";
import { ViewButton } from "@web/views/view_button/view_button";
import { useViewButtons } from "@web/views/view_button/view_button_hook";
import { useViewCompiler } from "@web/views/view_compiler";
import { GanttCompiler } from "./gantt_compiler";

export class GanttPopover extends Component {
    static template = "sn_wsd_gantt.GanttPopover";
    static components = { ViewButton, Record };
    props = useProps({
        title: t.string().optional(),
        displayGenericButtons: t.boolean(),
        bodyTemplate: t.any().optional(),
        footerTemplate: t.any().optional(),
        KanbanRecord: t.any().optional(),
        kanbanViewParams: t.object().optional(),
        resModel: t.string(),
        resId: t.number(),
        context: t.object(),
        close: t.function(),
        reloadOnClose: t.function(),
        buttons: t.array(),
        actionContext: t.object().optional(),
    });

    rootRef = signal.ref();

    setup() {
        this.templates = {};
        const toCompile = {};
        const { bodyTemplate, footerTemplate } = this.props;
        if (bodyTemplate) {
            toCompile.body = bodyTemplate;
        }
        if (footerTemplate) {
            toCompile.footer = footerTemplate;
        }
        Object.assign(
            this.templates,
            useViewCompiler(GanttCompiler, toCompile, { recordExpr: "__record__" })
        );

        useViewButtons(this.rootRef, {
            reload: () => {
                this.props.reloadOnClose();
                this.props.close();
            },
        });

        this.displayPopoverHeader = Boolean(this.templates.body);
        if (!this.templates.body) {
            const { kanbanViewParams, resId, resModel } = this.props;
            const { activeFields, archInfo, fields } = kanbanViewParams;
            this.recordProps = {
                resModel,
                resId,
                activeFields,
                fields,
                hooks: {
                    onRecordSaved: this.props.reloadOnClose,
                },
                context: this.props.actionContext,
            };
            this.kanbanRecordProps = { archInfo };
        }
    }

    get renderingContext() {
        return Object.assign({}, this.props.context, {
            __comp__: this,
            __record__: { resModel: this.props.resModel, resId: this.props.resId },
        });
    }

    async onClick(button) {
        await button.onClick();
        this.props.close();
    }
}

