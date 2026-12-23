from odoo import Command, api, fields, models


class SnListColumnLayout(models.Model):
    """A named, shareable column layout of a list view (column order,
    active optional columns and column widths), with the same sharing
    semantics as ``ir.filters``: an empty ``user_ids`` makes the layout
    selectable by everyone, while a filled one keeps it private to those
    users. Each user picks the layout to apply per view, independently
    (see ``sn.list.column.layout.selection``).
    """

    _name = 'sn.list.column.layout'
    _description = 'List View Column Layout'

    name = fields.Char(required=True)
    model_name = fields.Char(required=True, index=True)
    view_id = fields.Many2one('ir.ui.view', ondelete='cascade')
    relational_field = fields.Char(
        help='Set when the layout applies to an embedded x2many sub list, '
        'in which case model_name is the sub list model.')
    user_ids = fields.Many2many(
        'res.users', string='Shared With',
        help='Users the layout is shared with. Leave empty to make it '
        'selectable by all users.')
    is_auto = fields.Boolean(
        help='Marked on the unnamed layout automatically created to keep '
        'the adjustments of a user who did not pick a layout yet.')
    column_order = fields.Json(help='Ordered list of column ids.')
    optional_active = fields.Json(help='List of active optional column names.')
    column_widths = fields.Json(help='Mapping of column name to width in px.')
    table_width = fields.Char(help='CSS width of the table element.')

    def _layout_domain(self, model_name, view_id, relational_field):
        return [
            ('model_name', '=', model_name),
            ('view_id', '=', view_id or False),
            ('relational_field', '=', relational_field or False),
        ]

    # ------------------------------------------------------------------
    # Layout API (called from the list renderer through the orm service)
    # ------------------------------------------------------------------

    @api.model
    def get_layouts(self, model_name, view_id=False, relational_field=False):
        """Return the layouts the current user may pick for that view,
        with the id of the one currently selected.
        """
        layouts = self.search(
            self._layout_domain(model_name, view_id, relational_field)
            + ['|', ('user_ids', '=', False), ('user_ids', 'in', self.env.user.ids)],
            order='is_auto, name, id',
        )
        selection = self.env['sn.list.column.layout.selection'].search([
            ('user_id', '=', self.env.user.id),
        ] + self._layout_domain(model_name, view_id, relational_field), limit=1)
        selected_id = False
        if selection:
            # Defensive: the selected layout may have become private or
            # been deleted through another path.
            if any(layout.id == selection.layout_id.id for layout in layouts):
                selected_id = selection.layout_id.id
            else:
                selection.unlink()
        return {
            'layouts': [
                {
                    'id': layout.id,
                    'name': layout.name,
                    'shared': not layout.user_ids,
                    'mine': self.env.user in layout.user_ids,
                    'manageable': layout.create_uid == self.env.user
                    or self.env.user.has_group('base.group_erp_manager'),
                    'isAuto': layout.is_auto,
                    'order': layout.column_order
                    if layout.column_order is not None
                    else False,
                    'optional': layout.optional_active
                    if layout.optional_active is not None
                    else False,
                    'widths': layout.column_widths
                    if layout.column_widths is not None
                    else False,
                    'tableWidth': layout.table_width or False,
                }
                for layout in layouts
            ],
            'selectedId': selected_id,
        }

    @api.model
    def create_layout(self, model_name, name, values, view_id=False,
                      relational_field=False, shared=False):
        """Create a layout for the current user with the given content.

        ``values`` accepts the keys ``order`` (list of column ids),
        ``optional`` (list of active optional column names), ``widths``
        (mapping column name -> px), ``tableWidth`` (css width) and
        ``isAuto``.
        """
        vals = self._layout_values(values)
        vals.update({
            'name': name,
            'model_name': model_name,
            'view_id': view_id or False,
            'relational_field': relational_field or False,
        })
        if not shared:
            vals['user_ids'] = [Command.link(self.env.user.id)]
        return self.create(vals).id

    def save_layout(self, values):
        """Update the given layouts with the provided content keys only.

        Keys set to null in ``values`` are ignored, so a partial save
        never resets the parts it does not touch.
        """
        vals = self._layout_values(values)
        vals = {key: value for key, value in vals.items() if value is not None}
        return super().write(vals)

    def _layout_values(self, values):
        if not isinstance(values, dict):
            return {}
        mapping = {
            'order': 'column_order',
            'optional': 'optional_active',
            'widths': 'column_widths',
            'tableWidth': 'table_width',
            'isAuto': 'is_auto',
        }
        return {mapping[key]: values[key] for key in values if key in mapping}

    @api.model
    def select_layout(self, layout_id, model_name, view_id=False,
                      relational_field=False):
        """Set (or clear with a falsy layout_id) the layout the current
        user applies on that view.
        """
        Selection = self.env['sn.list.column.layout.selection']
        domain = [
            ('user_id', '=', self.env.user.id),
        ] + self._layout_domain(model_name, view_id, relational_field)
        selection = Selection.search(domain)
        if not layout_id:
            selection.unlink()
            return False
        layout = self.search([('id', '=', layout_id)], limit=1)
        if not layout:
            selection.unlink()
            return False
        if selection:
            selection.layout_id = layout
        else:
            Selection.create({
                'user_id': self.env.user.id,
                'model_name': model_name,
                'view_id': view_id or False,
                'relational_field': relational_field or False,
                'layout_id': layout.id,
            })
        return layout.id

    @api.model
    def delete_layout(self, layout_id):
        """Delete a layout visible to the current user."""
        layout = self.search([('id', '=', layout_id)], limit=1)
        if layout:
            layout.unlink()
        return True

    @api.model
    def share_layout(self, layout_id, shared):
        """Toggle a layout of the current user between private and
        shared with everyone.
        """
        layout = self.browse(layout_id).exists()
        if not layout:
            return False
        if shared:
            layout.user_ids = [Command.clear()]
        else:
            layout.user_ids = [Command.link(self.env.user.id)]
            # Drop the selections of users who cannot see it anymore.
            self.env['sn.list.column.layout.selection'].search([
                ('layout_id', '=', layout.id),
                ('user_id', 'not in', layout.user_ids.ids),
            ]).unlink()
        return True


class SnListColumnLayoutSelection(models.Model):
    """Layout currently applied by a user on a list view."""

    _name = 'sn.list.column.layout.selection'
    _description = 'List View Column Layout Selection'

    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    model_name = fields.Char(required=True, index=True)
    view_id = fields.Many2one('ir.ui.view', ondelete='cascade')
    relational_field = fields.Char()
    layout_id = fields.Many2one(
        'sn.list.column.layout', required=True, ondelete='cascade')

    @api.model
    def create(self, vals_list):
        # One selection per user and view: replace any previous one.
        for vals in vals_list:
            domain = [
                ('user_id', '=', vals.get('user_id')),
                ('model_name', '=', vals.get('model_name')),
                ('view_id', '=', vals.get('view_id') or False),
                ('relational_field', '=', vals.get('relational_field') or False),
            ]
            self.search(domain).unlink()
        return super().create(vals_list)
