from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Prefix the old plan numbers with their run number.

    A plan order used to carry two unrelated numbers: the run number shared by
    the calculation and a sequence number. The plan number now carries the run
    number, so the planner reads one number.
    """
    env = api.Environment(cr, SUPERUSER_ID, {})
    for run in env['sn.mrp.run'].search([]):
        plans = env['sn.mrp.plan'].search([('run_id', '=', run.id)], order='id')
        for index, plan in enumerate(plans, start=1):
            if plan.name.startswith(run.name + '-'):
                continue
            plan.write({'name': '%s-%02d' % (run.name, index)})
