# -*- coding: utf-8 -*-
"""Mirror the Kingdee material group tree (``FMaterialGroup``) in product.category.

The account keeps its materials in a three level group tree - ``B``, ``B.53`` then
``B.53.001(线材)`` - and a group carries the number of the level it sits at. The
Odoo catalogue is the same tree: a category is named ``<group number>(<name>)`` and
hangs under the category of its parent group.

The tree used to be seeded once by hand, which is why a group the account added
later ended up beside the top level categories: nothing created the missing
ancestor, so the new category was written without a parent. This file keeps the
mirror in sync: it creates a group with all of its ancestors, puts an existing
category back under the parent its number implies, and renames it when the account
renames the group. A category the account does not know is never touched.
"""

import logging
import re

from odoo import _, api, fields, models

from .kingdee_client import MATERIAL_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)

# Read once per run: the group of every material the account returns.
GROUP_QUERY_FIELDS = "FMaterialGroup.FNumber,FMaterialGroup.FName"


class ProductCategory(models.Model):
    _inherit = "product.category"

    kingdee_group_number = fields.Char(
        string="Kingdee Group",
        index=True,
        copy=False,
        help="Number of the Kingdee material group (FMaterialGroup) this category "
             "mirrors, e.g. B.53.001. Empty on a category the account does not know, "
             "such as the bucket every group of a company hangs under.",
    )

    # ------------------------------------------------------------------
    # The tree of the current company
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_group_root(self):
        """Top level category the material groups of the company hang under.

        The account has no category for its group tree (the tree is one catalogue),
        so the mirrored groups are kept under a bucket named after the company, the
        way the existing catalogues are called (``Material(物料)``,
        ``南锦物料(NJ)``). The bucket is found, never renamed: a catalogue somebody
        renamed stays where it is.
        """
        company = self.env.company
        roots = self.search([("parent_id", "=", False), ("company_id", "=", company.id)])
        buckets = roots.filtered(
            lambda root: "material" in (root.name or "").lower()
            or "物料" in (root.name or ""))
        candidates = buckets or roots
        if candidates:
            # The largest catalogue wins, so a second empty top level category
            # created by hand does not capture the mirror.
            return candidates.sorted(lambda root: (-len(root.child_id), root.id))[:1]
        return self.create({"name": _("Material"), "company_id": company.id})

    @api.model
    def _kingdee_group_name(self, number, name=None):
        """Label of a group: ``<number>(<name>)``, or the number alone when unnamed.

        An intermediate node of the account (``B.53``) has no name of its own, and
        the account names the leaf only. Both forms exist in the seeded catalogue.
        """
        label = (name or "").strip()
        return "%s(%s)" % (number, label) if label else number

    @api.model
    def _kingdee_group_search(self, number):
        """Category of the current company mirroring ``number``, when it exists.

        The number is the identity. A category seeded before the number was stored
        is adopted through the name that seeding gave it (``<number>(<name>)``), and
        the caller writes the number back into the field.
        """
        company = self.env.company
        category = self.env["product.category"]
        found = category.search([
            ("kingdee_group_number", "=", number),
            ("company_id", "=", company.id),
        ], limit=1)
        if found:
            return found
        return category.search([
            ("kingdee_group_number", "=", False),
            "|", ("name", "=", number), ("name", "=like", "%s(%%" % number),
            ("company_id", "=", company.id),
        ], limit=1)

    @api.model
    def _kingdee_group_node(self, number, parent, name=None, counters=None, dry_run=False):
        """Category of one group, created under ``parent`` when it is missing."""
        category = self._kingdee_group_search(number)
        if not category:
            if counters is not None:
                counters["created"] += 1
            if dry_run:
                return self.browse()
            return self.create({
                "name": self._kingdee_group_name(number, name),
                "parent_id": parent.id,
                "company_id": parent.company_id.id,
                "kingdee_group_number": number,
            })
        values = {}
        if category.parent_id != parent:
            values["parent_id"] = parent.id
        if parent.company_id and category.company_id != parent.company_id:
            values["company_id"] = parent.company_id.id
        if not category.kingdee_group_number:
            values["kingdee_group_number"] = number
        if name:
            expected = self._kingdee_group_name(number, name)
            if category.name != expected:
                values["name"] = expected
        if counters is not None:
            counters["updated" if values else "skipped"] += 1
        if values and not dry_run:
            category.write(values)
        return category

    @api.model
    def _kingdee_group_path(self, number):
        """Codes of the nodes a group number sits under, top group first.

        ``B.53.001`` gives ``B``, ``B.53`` and ``B.53.001``: the account numbers its
        groups that way, so the parent of a node is its own number minus the last
        segment.
        """
        segments = (number or "").strip().split(".")
        return [".".join(segments[:index]) for index in range(1, len(segments) + 1)]

    @api.model
    def _kingdee_group_nodes(self, groups):
        """Every node of the tree, keyed by number, named as the materials name it.

        The nodes come from the number of a group a material carries: an intermediate
        node exists because a leaf number says so. The name of the intermediate levels
        is not in this mapping - the caller overlays what the group tree returns.
        """
        nodes = {}
        for number in groups:
            for code in self._kingdee_group_path(number):
                nodes.setdefault(code, None)
        nodes.update(groups)
        return nodes

    @api.model
    def _kingdee_group_category(self, number, name=None, counters=None, dry_run=False):
        """Category of a group, with every ancestor created on the way.

        A material imported before its group existed used to stay in the default
        category; the tree is now built from the number itself, so
        ``B.53.001(线材)`` always hangs under ``B.53`` under ``B``.
        """
        number = (number or "").strip()
        if not number:
            return self.browse()
        node = self._kingdee_group_root()
        for code in self._kingdee_group_path(number):
            node = self._kingdee_group_node(
                code, node, name if code == number else None,
                counters=counters, dry_run=dry_run,
            )
        return node

    # ------------------------------------------------------------------
    # Synchronization entry (called by the sync console)
    # ------------------------------------------------------------------
    @api.model
    def _kingdee_group_notification(self, summary, dry_run=False):
        """Report a run with the notification the other synchronizations use.

        A category is not a synchronized record (it carries no number, no state), so
        the skeleton that builds the message is called on the mixin itself instead
        of on this model.
        """
        model = self.env["ir.model"]._get("product.category")
        return self.env["sn.wsd.kingdee.sync.mixin"]._kingdee_import_notification(
            summary, dry_run=dry_run,
            entity=model.name if model else self._description,
        )

    @api.model
    def _kingdee_read_group_tree(self):
        """Number -> name of every node of the account's group tree.

        An empty mapping means the account did not answer: the groups the materials
        carry are still mirrored, they just stay named by their number.
        """
        try:
            with self.env.cr.savepoint():
                rows = self.env[CLIENT_MODEL].query_material_groups()
        except Exception as err:  # noqa: BLE001 - naming is a bonus, not a blocker
            _logger.warning("Kingdee material group tree could not be read: %s", err)
            return {}
        return {row["number"]: row["name"] for row in rows if row.get("name")}

    @api.model
    def _kingdee_read_groups(self, filter_string=""):
        """Groups the materials of the account carry, and the names of the tree.

        The account exposes no form for the groups themselves (``BD_MATERIALGROUP``
        is not a business object): the return value holds the group of every material
        returned - which decides the nodes to mirror - and the name of every node the
        group tree lists, intermediate levels included.

        :return: ``(used, names)``, two mappings keyed by group number.
        """
        client = self.env[CLIENT_MODEL]
        used = {}
        for row in client.iter_bill_query(
                MATERIAL_FORM_ID, GROUP_QUERY_FIELDS,
                filter_string=(filter_string or "").strip()):
            number = (row.get("FMaterialGroup.FNumber") or "").strip()
            if number and number not in used:
                used[number] = (row.get("FMaterialGroup.FName") or "").strip()
        return used, self._kingdee_read_group_tree()

    @api.model
    def _kingdee_import_material_groups(self, filter_string="", limit=0, dry_run=False):
        """Synchronize the material group tree of the current company.

        Kingdee owns the groups: a group of the account is created with its
        ancestors, a category carrying a group number is put back under the parent
        that number implies, and a group renamed in the account renames its
        category. A preview reports what the run would do, without writing.
        """
        used, tree = self._kingdee_read_groups(filter_string=filter_string)
        if limit:
            used = dict(list(used.items())[:limit])
        nodes = self._kingdee_group_nodes(used)
        # The tree names every node, the intermediate ones included; a group only a
        # material carries keeps the name the material gives it.
        for code in nodes:
            if tree.get(code):
                nodes[code] = tree[code]
        counters = {"created": 0, "updated": 0, "skipped": 0}
        summary = {"read": 0, "created": 0, "updated": 0, "skipped": 0, "failed": 0,
                   "errors": []}
        parents = {}
        root = self._kingdee_group_root()
        for number in sorted(nodes, key=lambda code: (code.count("."), code)):
            parent_number = number.rsplit(".", 1)[0] if "." in number else None
            parent = parents.get(parent_number, root)
            before = dict(counters)
            summary["read"] += 1
            try:
                with self.env.cr.savepoint():
                    parents[number] = self._kingdee_group_node(
                        number, parent, nodes.get(number),
                        counters=counters, dry_run=dry_run,
                    )
            except Exception as err:  # noqa: BLE001 - one group must not stop the run
                # A node the database refused changed nothing: its children are
                # filed under the nearest existing parent instead.
                counters.update(before)
                parents[number] = parent
                summary["failed"] += 1
                _logger.warning("Kingdee group %s could not be mirrored: %s", number, err)
                if len(summary["errors"]) < 5:
                    summary["errors"].append(_("%(number)s: %(message)s") % {
                        "number": number, "message": err,
                    })
        summary.update({
            "created": counters["created"],
            "updated": counters["updated"],
            "skipped": counters["skipped"],
        })
        return self._kingdee_group_notification(summary, dry_run=dry_run)
