from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ProjectProject(models.Model):
    """Issue defaults carried by an R&D project.

    The goods an R&D project consumes are always issued for the same
    department and taken by the same employee, so the two are configured once
    on the project instead of being typed on every other delivery.
    """

    _inherit = 'project.project'

    sn_issue_department_id = fields.Many2one(
        'hr.department',
        string='Issuing Department',
        check_company=True,
        help='Department the goods of an other delivery are issued for by '
             'default.',
    )
    sn_issue_employee_id = fields.Many2one(
        'hr.employee',
        string='Issuing Employee',
        check_company=True,
        help='Employee taking the goods of an other delivery out of the stock '
             'by default, filtered on the issuing department.',
    )

    @api.constrains('sn_issue_department_id', 'sn_issue_employee_id')
    def _check_sn_issue_defaults(self):
        for project in self:
            employee = project.sn_issue_employee_id
            department = project.sn_issue_department_id
            if (employee and department
                    and employee.department_id != department):
                raise ValidationError(_(
                    'The issuing employee %(employee)s does not belong to the '
                    'department %(department)s of the project %(project)s.',
                    employee=employee.display_name,
                    department=department.display_name,
                    project=project.display_name,
                ))
