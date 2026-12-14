from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class SnLabelDocPrint(models.AbstractModel):
    """Document-based PDA lot label print service.

    Resolves a document reference (stock.picking first, then
    sn.wsd.mes.order), aggregates positive-quantity lot lines across its
    move lines, marks lots already recorded in sn.label.print.log, and
    auto-selects the preferred stock.lot label template.
    """

    _name = 'sn.label.doc.print'
    _description = 'Document Label Print Service'

    @classmethod
    def _is_pda_template_name(cls, name):
        text = (name or '').lower()
        return 'pda' in text or 'k300' in text

    @api.model
    def _resolve_lot_template(self):
        """Select the best active stock.lot template for PDA printing.

        Prefers templates whose name contains 'PDA' or 'K300'
        (case-insensitive), preferring company-specific templates over
        shared ones; falls back to the first active stock.lot template.
        Reprint-channel templates (name says 'reprint', see
        sn.label.lot.print) are excluded: document labels are the
        first-print channel and must not silently switch to the
        current-quantity reprint layout.
        """
        templates = self.env['sn.label.template'].search([
            ('active', '=', True),
            ('model_name', '=', 'stock.lot'),
        ], order='id asc').filtered(
            lambda t: not self.env['sn.label.lot.print']
            ._is_reprint_template_name(t.name))
        if not templates:
            return templates
        company = self.env.company
        ordered = templates.sorted(
            key=lambda t: (0 if t.company_id == company else 1, t.id),
        )
        for template in ordered:
            if self._is_pda_template_name(template.name):
                return template
        # 兼容模板仅在中文名带 PDA/K300 而当前上下文为英文的场景
        for template in ordered.with_context(lang='zh_CN'):
            if self._is_pda_template_name(template.name):
                return ordered.filtered(lambda t: t.id == template.id)[:1]
        return ordered[:1]

    @api.model
    def default_lot_template_id(self):
        """Return the auto-selected stock.lot template id for PDA screens."""
        template = self._resolve_lot_template()
        return template.id if template else False

    @api.model
    def _find_document(self, doc_ref):
        """Locate the document by exact name: stock.picking first, then
        sn.wsd.mes.order (using its picking_ids)."""
        ref = (doc_ref or '').strip()
        if not ref:
            raise UserError(_('Please enter or scan a document number.'))

        picking_model = self.env['stock.picking']
        picking_model.check_access('read')
        picking = picking_model.search([('name', '=', ref)], limit=1)
        if picking:
            picking.check_access('read')
            return (
                {
                    'id': picking.id,
                    'model': 'stock.picking',
                    'name': picking.name,
                },
                picking,
            )

        mes_model = self.env.get('sn.wsd.mes.order')
        if mes_model is not None and mes_model.has_access('read'):
            mes_order = mes_model.search([('name', '=', ref)], limit=1)
            if mes_order:
                mes_order.check_access('read')
                pickings = mes_order.picking_ids
                if pickings:
                    pickings.check_access('read')
                return (
                    {
                        'id': mes_order.id,
                        'model': 'sn.wsd.mes.order',
                        'name': mes_order.name,
                    },
                    pickings,
                )

        raise UserError(_('Document %s was not found.', ref))

    @api.model
    def _excluded_receipt_dest_location_ids(self):
        """Hook: location IDs to exclude from the pending finished-receipt
        list (e.g. workshop line-side locations injected by sn_wsd_stock)."""
        return set()

    @api.model
    def _prepare_pickings_for_print(self, pickings):
        """Hook called before reading lot lines of ``pickings``.

        Downstream modules (sn_wsd_stock) override this to auto-generate
        batch material SNs on pending finished-goods completion receipts
        that have not yet had lots assigned.
        Returns True if any move lines were created.
        """
        return False

    @api.model
    def document_label_list(self, days=0, include_printed=False):
        """Pending store-after-manufacturing receipts waiting for validation.

        2026-12-02 现场口径：
        - 仅展示入成品库且待仓库验证的完工入库单（state 为
          confirmed/assigned/waiting，自动排除已过账的线边直验单与已验
          证成品入库单，并排除线边目标库位作双保险）；
        - 默认隐藏已全部打印完成的单（PC 或 PDA 任一通道写入
          sn.label.print.log 均计为已打）；传入 ``include_printed=True``
          时一并返回已打完的待验证单，便于现场二次重打；
        - 尚未生成物料SN的待验证单（lot_count == 0）属于未打状态，默认
          展示，点开时由 ``_prepare_pickings_for_print`` 自动建码挂行。
        """
        picking_model = self.env['stock.picking']
        picking_model.check_access('read')
        # The completion receipts are the native store-after-manufacturing
        # pickings since the dedicated MES receipt operation was retired.
        receipt_types = self.env['stock.warehouse'].search([]).mapped(
            'sam_type_id')
        if not receipt_types:
            return []
        domain = [
            ('picking_type_id', 'in', receipt_types.ids),
            ('state', 'in', ('confirmed', 'assigned', 'waiting')),
        ]
        excluded_dest_ids = self._excluded_receipt_dest_location_ids()
        if excluded_dest_ids:
            domain.append(('location_dest_id', 'not in', list(excluded_dest_ids)))
        if days and days > 0:
            since = fields.Datetime.now() - timedelta(days=days)
            domain.append(('scheduled_date', '>=', since))
        pickings = picking_model.search(
            domain, order='scheduled_date desc, id desc', limit=100)
        if not pickings:
            return []
        pickings.check_access('read')
        lots_by_picking = {}
        for ml in pickings.move_line_ids.filtered(
                lambda ml: ml.quantity > 0 and ml.lot_id):
            ml.lot_id.check_access('read')
            lots_by_picking.setdefault(ml.picking_id.id, set()).add(ml.lot_id.id)
        all_lot_ids = {
            lot for lots in lots_by_picking.values() for lot in lots}
        printed_lot_ids = set()
        if all_lot_ids:
            # 打印日志仅设计员可读，常规 PDA 用户经 sudo 只取存在性（不区分 PC/PDA 通道）
            logs = self.env['sn.label.print.log'].sudo().search([
                ('res_model', '=', 'stock.lot'),
                ('res_id', 'in', list(all_lot_ids)),
            ])
            printed_lot_ids = set(logs.mapped('res_id'))
        products_by_picking = {}
        tracked_picking_ids = set()
        for move in pickings.move_ids.filtered(
                lambda m: m.state != 'cancel'):
            products_by_picking.setdefault(move.picking_id.id, []).append(
                move.product_id)
            if move.product_id.tracking != 'none':
                tracked_picking_ids.add(move.picking_id.id)
        rows = []
        for picking in pickings:
            picking_lots = lots_by_picking.get(picking.id, set())
            lot_count = len(picking_lots)
            # 散装/不追踪批次的产品不会生成物料 SN，不进入单据标签打印待办列表
            if lot_count == 0 and picking.id not in tracked_picking_ids:
                continue
            printed_count = len(picking_lots & printed_lot_ids)
            printed_complete = lot_count > 0 and printed_count >= lot_count
            if not include_printed and printed_complete:
                continue
            products = list(dict.fromkeys(
                products_by_picking.get(picking.id, [])))
            products and products[0].check_access('read')
            rows.append({
                'picking_id': picking.id,
                'doc_name': picking.name,
                'mes_order_name': picking.x_mes_order_id.name or '',
                'state': picking.state,
                # 单据行产品与规格（去重拼接；现场先看料再选单）
                'product_names': ' / '.join(
                    p.display_name for p in products),
                'product_specs': ' / '.join(
                    p.material_specification or '' for p in products),
                'lot_count': lot_count,
                'printed_count': printed_count,
                'printed_complete': printed_complete,
            })
        return rows

    @api.model
    def document_label_lines(self, doc_ref):
        """Return aggregated lot label lines for ``doc_ref``.

        :param str doc_ref: Exact name of a ``stock.picking`` or
            ``sn.wsd.mes.order``.
        :return: ``{'doc': {'id', 'model', 'name'}, 'template_id': int|False,
            'lines': [{'lot_id', 'lot_name', 'product_name', 'qty', 'printed'}]}``
        """
        doc, pickings = self._find_document(doc_ref)
        if pickings and self._prepare_pickings_for_print(pickings):
            pickings.invalidate_recordset(['move_line_ids'])
        move_lines = pickings.move_line_ids.filtered(
            lambda ml: ml.quantity > 0 and ml.lot_id,
        )
        if move_lines:
            move_lines.check_access('read')
            move_lines.mapped('lot_id').check_access('read')

        aggregated = {}
        for ml in move_lines:
            key = (ml.product_id.id, ml.lot_id.id)
            if key not in aggregated:
                aggregated[key] = {
                    'lot_id': ml.lot_id.id,
                    'lot_name': ml.lot_id.name,
                    'product_name': ml.product_id.display_name,
                    'uom': ml.product_uom_id or ml.product_id.uom_id,
                    'qty': 0.0,
                }
            aggregated[key]['qty'] += ml.quantity

        lot_ids = list({entry['lot_id'] for entry in aggregated.values()})
        printed_lot_ids = set()
        if lot_ids:
            # 审计日志仅设计员有 ACL，常规 PDA 用户通过 sudo 只查询已校验权限的批次是否存在打印记录
            logs = self.env['sn.label.print.log'].sudo().search([
                ('res_model', '=', 'stock.lot'),
                ('res_id', 'in', lot_ids),
            ])
            printed_lot_ids = set(logs.mapped('res_id'))

        lines = [
            {
                'lot_id': entry['lot_id'],
                'lot_name': entry['lot_name'],
                'product_name': entry['product_name'],
                'qty': (
                    entry['uom'].round(entry['qty'])
                    if entry['uom']
                    else entry['qty']
                ),
                'printed': entry['lot_id'] in printed_lot_ids,
            }
            for entry in aggregated.values()
        ]

        template = self._resolve_lot_template()
        return {
            'doc': doc,
            'template_id': template.id if template else False,
            'lines': lines,
        }
