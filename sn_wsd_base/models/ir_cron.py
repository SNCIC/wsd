# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import models


class IrCron(models.Model):
    """Run scheduled actions in the language of the user they run as.

    The cron runner builds its environment with an empty context, so every
    text a job writes (chatter messages, sync results, error notes) came out
    in English whatever the language of that user. A job now runs with the
    language of its user, the way the same action does from a button.
    """

    _inherit = 'ir.cron'

    def _callback(self, cron_name, server_action_id):
        if not self.env.context.get('lang'):
            lang = self._sn_job_lang()
            if lang:
                self = self.with_context(lang=lang)
        return super()._callback(cron_name, server_action_id)

    def _sn_job_lang(self):
        """Language of the job: its user's, the administrator's for OdooBot.

        OdooBot (the superuser most jobs run as) keeps the English it is
        created with, so its jobs take the language of the administrator, the
        language the company works in.
        """
        user = self.env.user
        if user._is_superuser():
            admin = self.env.ref('base.user_admin', raise_if_not_found=False)
            if admin and admin.sudo().lang:
                return admin.sudo().lang
        return user.lang
