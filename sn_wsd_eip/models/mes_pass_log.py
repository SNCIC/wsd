from odoo import api, models


class MesPassLogEip(models.Model):
    """Capture hook: mes.pass.log is the single convergence point of
    every pass channel (device API, terminal, PDA, sn_wsd_api,
    rework) -- the EIP collection row is born here, inside the pass
    transaction."""
    _inherit = 'mes.pass.log'

    @api.model_create_multi
    def create(self, vals_list):
        logs = super().create(vals_list)
        self.env['sn.wsd.eip.pass.record'].sudo()._capture_from_pass_log(
            logs)
        return logs
