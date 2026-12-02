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

The category also carries the **inventory category** (存货类别, ``FCategoryID``) of
the materials filed under its group. It is a different dimension of the account -
``S.04.001`` holds 零部件 while ``S.14.010`` holds 自制半成品, both under ``S`` - so
it is not derived from the group number: the group sync copies what the materials
of the group carry, and a sub-category without a value inherits the nearest one
that has it.
"""

import logging
import re

from odoo import _, api, fields, models

from .kingdee_client import MATERIAL_FORM_ID
from .kingdee_sync_mixin import CLIENT_MODEL

_logger = logging.getLogger(__name__)

# Read once per run: the group and the inventory category of every material the
# account returns.
GROUP_QUERY_FIELDS = ("FMaterialGroup.FNumber,FMaterialGroup.FName,"
                      "FCategoryID.FNumber,FCategoryID.FName")

# Inventory categories (存货类别, ``BD_MATERIALCATEGORY``) of a Kingdee account.
# The nine codes are the system presets every account ships with, so they are the
# options of the field; a code the account renamed still maps to its row.
KINGDEE_INVENTORY_CATEGORY_SELECTION = [
    ("CHLB01_SYS", "Raw Material"),
    ("CHLB02_SYS", "Packaging"),
    ("CHLB03_SYS", "Semi-finished"),
    ("CHLB04_SYS", "Component"),
    ("CHLB05_SYS", "Finished Product"),
    ("CHLB06_SYS", "Service"),
    ("CHLB07_SYS", "Asset"),
    ("CHLB08_SYS", "Revolving Material"),
    ("CHLB09_SYS", "Auxiliary Material"),
]

# A category is named ``<group number>(<name>)``, e.g. ``P.03.002(板表铭牌)`` or
# ``B(标准件)``. The number is what the account knows; the name is only the label
# the seeding gave the category.
KINGDEE_GROUP_CODE_RE = re.compile(r"^([A-Z][A-Z0-9]*(?:\.[0-9A-Z]+)*)\(")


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
    kingdee_category_number = fields.Selection(
        KINGDEE_INVENTORY_CATEGORY_SELECTION,
        string="Kingdee Inventory Category",
        copy=False,
        help="Inventory category (FCategoryID, 存货类别) sent with the materials filed "
             "under this category, e.g. CHLB04_SYS (零部件). A sub-category without a "
             "value inherits the nearest one that has it, so the value can be set once "
             "on a group and overridden where the account differs. The material group "
             "sync copies what the materials of the group carry.",
    )

    # ------------------------------------------------------------------
    # Resolution used by the material payload
    # ------------------------------------------------------------------
    def _kingdee_group_code(self):
        """Group number this category carries, from its field or from its name.

        A category seeded before the number was stored is named
        ``<number>(<name>)``, which is the only place the number lives: reading it
        back means such a catalogue needs no migration to be pushed. The bucket a
        company hangs its groups under (``Material(物料)``) is not a group of the
        account and is refused.
        """
        self.ensure_one()
        number = (self.kingdee_group_number or "").strip()
        if number:
            return number
        match = KINGDEE_GROUP_CODE_RE.match(self.name or "")
        if not match:
            return ""
        code = match.group(1)
        # A top level group is a letter (B, C, S); anything longer without a dot is
        # a word such as ``Material``, the bucket, not a number of the account.
        return "" if "." not in code and len(code) > 3 else code

    def _kingdee_effective_group_number(self):
        """Group a category belongs to: its own number, else its parent's.

        A sub-category created by hand under a mirrored group belongs to that group,
        so the search walks up until it meets a number. An empty string means the
        category sits outside the mirrored tree and no group is sent.
        """
        for category in self:
            while category:
                code = category._kingdee_group_code()
                if code:
                    return code
                category = category.parent_id
        return ""

    def _kingdee_effective_category_number(self):
        """Inventory category of a category: its own value, else its parent's."""
        for category in self:
            while category:
                if category.kingdee_category_number:
                    return category.kingdee_category_number
                category = category.parent_id
        return ""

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
    def _kingdee_group_node(self, number, parent, name=None, category_number=None,
                            counters=None, dry_run=False):
        """Category of one group, created under ``parent`` when it is missing.

        ``category_number`` is the inventory category (存货类别) the materials of the
        group carry. It is written only when the category has none of its own, so a
        value the implementation team set by hand is never overwritten by the run.
        """
        category = self._kingdee_group_search(number)
        if not category:
            if counters is not None:
                counters["created"] += 1
            if dry_run:
                return self.browse()
            values = {
                "name": self._kingdee_group_name(number, name),
                "parent_id": parent.id,
                "company_id": parent.company_id.id,
                "kingdee_group_number": number,
            }
            if category_number:
                values["kingdee_category_number"] = category_number
            return self.create(values)
        values = {}
        if category.parent_id != parent:
            values["parent_id"] = parent.id
        if parent.company_id and category.company_id != parent.company_id:
            values["company_id"] = parent.company_id.id
        if not category.kingdee_group_number:
            values["kingdee_group_number"] = number
        if category_number and not category.kingdee_category_number:
            values["kingdee_category_number"] = category_number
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
        returned - which decides the nodes to mirror - the name of every node the
        group tree lists, intermediate levels included, and the inventory category
        (存货类别) each group's materials carry.

        :return: ``(used, names, inventory)``, keyed by group number; ``inventory``
            maps a group to ``{code: number of materials carrying it}``.
        """
        client = self.env[CLIENT_MODEL]
        used = {}
        inventory = {}
        for row in client.iter_bill_query(
                MATERIAL_FORM_ID, GROUP_QUERY_FIELDS,
                filter_string=(filter_string or "").strip()):
            number = (row.get("FMaterialGroup.FNumber") or "").strip()
            if not number:
                continue
            if number not in used:
                used[number] = (row.get("FMaterialGroup.FName") or "").strip()
            code = (row.get("FCategoryID.FNumber") or "").strip()
            if code:
                counts = inventory.setdefault(number, {})
                counts[code] = counts.get(code, 0) + 1
        return used, self._kingdee_read_group_tree(), inventory

    @api.model
    def _kingdee_inventory_category(self, counts):
        """Inventory category a group's materials agree on (empty when they do not).

        A group files materials of one inventory category in this account
        (``S.04.001`` all 零部件, ``S.14.010`` all 自制半成品), so the value most of
        them carry is the one written on the category. A group the account mixes
        leaves the field empty instead of picking one of the values.
        """
        codes = dict(KINGDEE_INVENTORY_CATEGORY_SELECTION)
        known = {code: count for code, count in (counts or {}).items() if code in codes}
        if not known:
            return ""
        code, count = max(known.items(), key=lambda item: (item[1], item[0]))
        return code if count * 2 > sum(known.values()) else ""

    @api.model
    def _kingdee_import_material_groups(self, filter_string="", limit=0, dry_run=False):
        """Synchronize the material group tree of the current company.

        Kingdee owns the groups: a group of the account is created with its
        ancestors, a category carrying a group number is put back under the parent
        that number implies, and a group renamed in the account renames its
        category. The inventory category (存货类别) of the group's materials is
        copied on the category when it carries none. A preview reports what the run
        would do, without writing.
        """
        used, tree, inventory = self._kingdee_read_groups(filter_string=filter_string)
        if limit:
            used = dict(list(used.items())[:limit])
        nodes = self._kingdee_group_nodes(used)
        # The tree lists every node of the account, the groups no material uses
        # included. They are mirrored too, so a category of the catalogue carries its
        # number instead of relying on the name it was seeded with.
        for code in tree:
            nodes.setdefault(code, None)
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
                        category_number=self._kingdee_inventory_category(
                            inventory.get(number)),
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
