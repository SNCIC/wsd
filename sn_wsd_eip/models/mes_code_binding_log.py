from odoo import api, models


class MesCodeBindingLogEip(models.Model):
    """Capture hook: a new nameplate-to-machine binding event
    (mes.code.binding.log, action bind_nameplate) is one packing
    storage event -- the EIP 1090/2090 row is born here, inside the
    binding transaction."""
    _inherit = 'mes.code.binding.log'

    @api.model_create_multi
    def create(self, vals_list):
        logs = super().create(vals_list)
        self.env['sn.wsd.eip.pack.record'].sudo(
        )._eip_capture_from_binding_logs(logs)
        return logs
