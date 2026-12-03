from odoo import api, fields, models
from odoo.fields import Domain


class SnLabelLotPrint(models.AbstractModel):
    """PDA no-code reprint service (2026-12-01 现场场景).

    A reel's material SN label lives on the outer packaging and is thrown
    away once the reel is opened; when the leftover reel needs its label
    again there is no code left to scan. This service locates in-stock
    lots from what the operator *does* have -- a product code, a location
    barcode, or a fragment of the SN -- aggregates the current on-hand
    quantity per lot, and serves the PDA print-log tab so operators can
    reprint directly from recent print history with live stock numbers.
    """

    _name = 'sn.label.lot.print'
    _description = 'Lot Reprint Service'

    @classmethod
    def _is_reprint_template_name(cls, name):
        text = (name or '').lower()
        return 'reprint' in text or '补打' in text

    @api.model
    def _resolve_reprint_template(self):
        """Select the stock.lot template for reprint labels.

        Prefers templates whose name says 'reprint' (the seeded Material
        Reprint Label binds the *current* on-hand quantity and current
        location); falls back to the document screen resolution (PDA/K300
        preference, then the first active template).
        """
        templates = self.env['sn.label.template'].search([
            ('active', '=', True),
            ('model_name', '=', 'stock.lot'),
        ], order='id asc')
        if not templates:
            return templates
        company = self.env.company
        ordered = templates.sorted(
            key=lambda t: (0 if t.company_id == company else 1, t.id),
        )
        for template in ordered:
            if self._is_reprint_template_name(template.name):
                return template
        # 兼容模板名被现场改成中文的场景
        for template in ordered.with_context(lang='zh_CN'):
            if self._is_reprint_template_name(template.name):
                return ordered.filtered(lambda t: t.id == template.id)[:1]
        return self.env['sn.label.doc.print']._resolve_lot_template()

    @api.model
    def _in_stock_quant_domain(self):
        """Positive on-hand quants, mirroring core product_qty semantics."""
        return Domain([
            ('lot_id', '!=', False),
            ('quantity', '>', 0),
        ]) & (
            Domain([('location_id.usage', '=', 'internal')])
            | (
                Domain([('location_id.usage', '=', 'transit')])
                & Domain([('location_id.company_id', 'in',
                           self.env.companies.ids)])
            )
        )

    @api.model
    def lot_label_lines(self, query='', limit=30):
        """In-stock lots matching ``query`` for the PDA reprint screen.

        :param str query: free text matched against the material SN
            (lot name), product code, product name and location full name;
            empty lists recently stocked lots (newest quant first).
        :param int limit: maximum number of lots returned.
        :return: ``{'template_id': int|False, 'lines': [...]}`` where each
            line carries ``lot_id, lot_name, product_code, product_name,
            qty, locations, print_count``.
        """
        quant_model = self.env['stock.quant']
        quant_model.check_access('read')
        lot_model = self.env['stock.lot']
        lot_model.check_access('read')

        domain = self._in_stock_quant_domain()
        ref = (query or '').strip()
        if ref:
            domain &= (
                Domain([('lot_id.name', 'ilike', ref)])
                | Domain([('product_id.default_code', 'ilike', ref)])
                | Domain([('product_id.name', 'ilike', ref)])
                | Domain([('location_id.complete_name', 'ilike', ref)])
            )
        # 按最新库存行 id:max desc 排，确保刚入库/刚挪到线边的盘浮在最前
        groups = quant_model._read_group(
            domain, ['lot_id'], ['quantity:sum', 'id:max'],
            having=[('quantity:sum', '>', 0)],
            order='id:max desc',
            limit=limit,
        )
        qty_by_lot = {lot.id: qty for lot, qty, _max_id in groups if lot}
        template = self._resolve_reprint_template()
        if not qty_by_lot:
            return {'template_id': template.id or False, 'lines': []}

        lots = lot_model.browse(list(qty_by_lot)).exists()
        lots.check_access('read')
        lots.mapped('product_id').check_access('read')
        locations_by_lot = self._locations_by_lot(lots)
        print_count_by_lot = self._print_count_by_lot(lots)
        lines = [{
            'lot_id': lot.id,
            'lot_name': lot.name,
            'product_code': lot.product_id.default_code or '',
            'product_name': lot.product_id.display_name,
            'qty': lot.product_uom_id.round(qty_by_lot.get(lot.id, 0.0)),
            'locations': locations_by_lot.get(lot.id, ''),
            'print_count': print_count_by_lot.get(lot.id, 0),
        } for lot in lots]
        return {'template_id': template.id or False, 'lines': lines}

    @api.model
    def recent_print_logs(self, query='', print_type='', limit=30):
        """Recent ``stock.lot`` print logs for the PDA Print Logs tab.

        ``sn.label.print.log`` is readable only by Label Designers, so this
        service reads the current company's lot logs via ``sudo()`` after
        verifying the operator can read ``stock.lot`` and ``stock.quant``,
        then enriches each row with live on-hand quantity and locations so
        the operator can reprint with current stock numbers in one tap.
        """
        quant_model = self.env['stock.quant']
        quant_model.check_access('read')
        lot_model = self.env['stock.lot']
        lot_model.check_access('read')

        domain = Domain([
            ('res_model', '=', 'stock.lot'),
            ('company_id', 'in', self.env.companies.ids),
        ])
        if print_type in ('initial', 'reprint'):
            domain &= Domain([('print_type', '=', print_type)])
        ref = (query or '').strip()
        if ref:
            matching_lot_ids = lot_model.search(
                Domain([('name', 'ilike', ref)])
                | Domain([('product_id.default_code', 'ilike', ref)])
                | Domain([('product_id.name', 'ilike', ref)]),
                limit=200,
            ).ids
            q_domain = (
                Domain([('res_display_name', 'ilike', ref)])
                | Domain([('user_id.name', 'ilike', ref)])
                | Domain([('template_id.name', 'ilike', ref)])
            )
            if matching_lot_ids:
                q_domain |= Domain([('res_id', 'in', matching_lot_ids)])
            domain &= q_domain

        logs = self.env['sn.label.print.log'].sudo().search(
            domain, order='id desc', limit=limit)
        template = self._resolve_reprint_template()
        if not logs:
            return {'template_id': template.id or False, 'logs': []}

        lot_ids = list(dict.fromkeys(logs.mapped('res_id')))
        lots = lot_model.browse(lot_ids).exists()
        # 仅保留当前用户有权读取的批次（多公司/记录规则隔离）
        readable_lots = lots.filtered(lambda l: l.has_access('read'))
        lot_by_id = {lot.id: lot for lot in readable_lots}
        locations_by_lot = (
            self._locations_by_lot(readable_lots) if readable_lots else {})
        qty_by_lot = self._on_hand_by_lot(readable_lots) if readable_lots else {}

        rows = []
        for log in logs:
            lot = lot_by_id.get(log.res_id)
            if not lot:
                continue
            current_qty = lot.product_uom_id.round(qty_by_lot.get(lot.id, 0.0))
            rows.append({
                'log_id': log.id,
                'time': fields.Datetime.to_string(
                    fields.Datetime.context_timestamp(self, log.create_date)
                ) if log.create_date else '',
                'template_id': log.template_id.id,
                'template_name': log.template_id.display_name,
                'lot_id': lot.id,
                'lot_name': log.res_display_name or lot.name,
                'product_code': lot.product_id.default_code or '',
                'product_name': lot.product_id.display_name,
                'print_type': log.print_type or 'initial',
                'channel': log.channel or 'pc',
                'copies': log.copies,
                'user_name': log.user_id.name or '',
                'current_qty': current_qty,
                'locations': locations_by_lot.get(lot.id, ''),
            })
        return {'template_id': template.id or False, 'logs': rows}

    def _on_hand_by_lot(self, lots):
        """Current on-hand quantity per lot (internal + company transit)."""
        groups = self.env['stock.quant']._read_group(
            self._in_stock_quant_domain() & Domain([('lot_id', 'in', lots.ids)]),
            ['lot_id'], ['quantity:sum'],
        )
        return {lot.id: qty for lot, qty in groups if lot}

    def _locations_by_lot(self, lots):
        """Distinct in-stock location names per lot, for card display."""
        quants = self.env['stock.quant'].search(
            self._in_stock_quant_domain() & Domain([('lot_id', 'in', lots.ids)]),
        )
        names_by_lot = {}
        for quant in quants:
            names = names_by_lot.setdefault(quant.lot_id.id, [])
            if quant.location_id.display_name not in names:
                names.append(quant.location_id.display_name)
        return {lot_id: ' · '.join(names)
                for lot_id, names in names_by_lot.items()}

    def _print_count_by_lot(self, lots):
        """Print audit count per lot; the log is designer-read-only so the
        count is taken with sudo, existence only, like the doc screen."""
        logs = self.env['sn.label.print.log'].sudo().search([
            ('res_model', '=', 'stock.lot'),
            ('res_id', 'in', lots.ids),
        ])
        result = {}
        for log in logs:
            result[log.res_id] = result.get(log.res_id, 0) + log.copies
        return result
