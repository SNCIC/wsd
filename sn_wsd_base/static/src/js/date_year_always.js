/** @odoo-module **/

import { patch } from "@web/core/utils/patch";

const { DateTime } = luxon;

// Official web code removes the year from dates in the current year
// (see web/core/l10n/dates.js toLocaleDateString/toLocaleDateTimeString).
// Always keep the year when a date part (month + day) is rendered.
patch(DateTime.prototype, {
    toLocaleString(formatOpts, opts) {
        if (
            formatOpts &&
            typeof formatOpts === "object" &&
            formatOpts.month &&
            formatOpts.day &&
            !formatOpts.year
        ) {
            formatOpts = { ...formatOpts, year: "numeric" };
        }
        return super.toLocaleString(formatOpts, opts);
    },
});
