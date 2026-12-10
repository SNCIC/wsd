# Part of Odoo. See LICENSE file for full copyright and licensing details.

from odoo import api, fields, models


class MesUnit(models.Model):
    _inherit = 'mes.unit'

    @api.model
    def _pass_log_team_vals(self, workcenter):
        """Stamp the on-duty team of the work center on the pass log.

        Overrides the empty hook of mes_core: values are merged into the
        pass log create() of ``action_pass``.
        """
        return {'team_id': workcenter.current_team_id.id} if workcenter.current_team_id else {}


class MesPassLog(models.Model):
    _inherit = 'mes.pass.log'

    team_id = fields.Many2one(
        'mes.team',
        string='Production Team',
        index='btree_not_null',
    )
