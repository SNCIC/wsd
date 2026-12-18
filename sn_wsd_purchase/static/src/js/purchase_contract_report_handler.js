import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";

/** Purchase contract PDF reports that are printed one file per order. */
const CONTRACT_PDF_REPORTS = [
    "sn_wsd_purchase.report_purchase_contract",
    "sn_wsd_purchase.report_purchase_contract_default",
];
const DOWNLOAD_URL = "/sn_wsd_purchase/report/contract_pdf_download";

/**
 * Report handler of the purchase contract PDF reports.
 *
 * Printing several purchase orders at once would merge their contracts into a
 * single PDF. The batch is streamed by the controller of the module instead:
 * each order is rendered to its own PDF and the files are packed in a ZIP
 * archive. A single order keeps the standard download.
 *
 * @param {Object} action the report action
 * @param {Object} options
 * @param {Object} env the environment of the action manager
 * @returns {Promise<boolean>} true when the report was downloaded
 */
async function downloadPurchaseContractReports(action, options, env) {
    if (
        action.report_type !== "qweb-pdf" ||
        !CONTRACT_PDF_REPORTS.includes(action.report_name)
    ) {
        return false;
    }
    const activeIds = (action.context && action.context.active_ids) || [];
    if (activeIds.length <= 1) {
        return false;
    }
    const downloadContext = { ...user.context, ...(action.context || {}) };
    env.services.ui.block();
    try {
        await download({
            url: DOWNLOAD_URL,
            data: {
                data: JSON.stringify([
                    action.report_name,
                    action.report_type,
                    activeIds.join(","),
                ]),
                context: JSON.stringify(downloadContext),
            },
        });
    } finally {
        env.services.ui.unblock();
    }
    return true;
}

registry
    .category("ir.actions.report handlers")
    .add("sn_wsd_purchase_contract_pdf_report", downloadPurchaseContractReports);
