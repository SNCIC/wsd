import json

from werkzeug.exceptions import BadRequest, Forbidden, NotFound

from odoo import fields, http
from odoo.http import request
from odoo.http.stream import content_disposition
from odoo.tools import osutil

from ..models.bom_export import (
    build_bom_detail_xlsx,
    build_bom_overview_xlsx,
    search_bom_detail_rows,
)


def _parse_domain(raw_domain):
    """Decode the search domain sent by the list view."""
    if not raw_domain:
        return []
    try:
        domain = json.loads(raw_domain)
    except (TypeError, ValueError):
        raise BadRequest("Invalid domain")
    return domain if isinstance(domain, list) else []


def _parse_int(value, name, required=False):
    if value in (None, ''):
        if required:
            raise BadRequest("Missing %s" % name)
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise BadRequest("Invalid %s" % name)


def _parse_quantity(value):
    if value in (None, ''):
        return 1.0
    try:
        quantity = float(value)
    except (TypeError, ValueError):
        raise BadRequest("Invalid quantity")
    if quantity <= 0:
        raise BadRequest("Invalid quantity")
    return quantity


def _xlsx_response(data, filename):
    return request.make_response(
        data,
        headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument'
                             '.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(filename)),
        ],
    )


def _timestamped_filename(env, title):
    stamp = fields.Datetime.now().strftime('%Y%m%d_%H%M%S')
    return osutil.clean_filename("%s %s.xlsx" % (title, stamp))


class BomExport(http.Controller):
    """Download the BOM details list and the BOM overview as Excel files."""

    @http.route('/sn_wsd_bom/export/bom_detail_xlsx', type='http', auth='user')
    def export_bom_detail_xlsx(self, domain=None, **kwargs):
        env = request.env
        if not env.user.has_group('mrp.group_mrp_user'):
            raise Forbidden()
        rows, columns = search_bom_detail_rows(env, _parse_domain(domain))
        xlsx_data = build_bom_detail_xlsx(env, rows, columns)
        return _xlsx_response(
            xlsx_data,
            _timestamped_filename(env, env._('BOM Details')),
        )

    @http.route('/sn_wsd_bom/export/bom_overview_xlsx', type='http',
                auth='user')
    def export_bom_overview_xlsx(self, bom_id=None, quantity=None,
                                 variant=None, warehouse_id=None, mode=None,
                                 **kwargs):
        env = request.env
        if not env.user.has_group('mrp.group_mrp_user'):
            raise Forbidden()
        bom_id = _parse_int(bom_id, 'bom_id', required=True)
        bom = env['mrp.bom'].browse(bom_id).exists()
        if not bom:
            raise NotFound()
        variant_id = _parse_int(variant, 'variant')
        warehouse = None
        warehouse_name = ''
        report_model = env['report.mrp.report_bom_structure']
        if warehouse_id not in (None, ''):
            warehouse_id = _parse_int(warehouse_id, 'warehouse_id')
            warehouse = env['stock.warehouse'].browse(warehouse_id).exists()
            if not warehouse:
                raise BadRequest("Invalid warehouse")
            warehouse_name = warehouse.name
            report_model = report_model.with_context(warehouse_id=warehouse.id)
        else:
            warehouses = report_model.get_warehouses()
            if warehouses:
                warehouse_name = warehouses[0]['name']
        mode = mode if mode in ('overview', 'forecast') else 'overview'
        search_qty = _parse_quantity(quantity)
        report_data = report_model.get_html(
            bom_id, search_qty, variant_id or False)
        xlsx_data = build_bom_overview_xlsx(
            env, report_data, quantity=search_qty, mode=mode,
            warehouse_name=warehouse_name,
        )
        return _xlsx_response(
            xlsx_data,
            _timestamped_filename(env, env._('BoM Overview')),
        )
