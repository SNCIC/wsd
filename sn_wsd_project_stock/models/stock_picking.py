from odoo import api, models


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    @api.onchange('project_id')
    def _onchange_project_id_sn_issue_defaults(self):
        """Fill the issue department and employee from the selected project.

        The R&D project fixes who takes the goods and for which department, so
        choosing it on an other delivery carries both fields instead of
        leaving the user type them again. Other documents keep their own
        values: the fields only belong to the other delivery form.
        """
        if self.sn_other_operation != 'other_out' or not self.project_id:
            return
        project = self.project_id
        self.sn_issue_department_id = project.sn_issue_department_id
        self.sn_issue_employee_id = project.sn_issue_employee_id
