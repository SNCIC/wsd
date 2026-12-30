# -*- coding: utf-8 -*-
"""Shared helpers for MES test fixtures."""


def activate_routes(routes):
    """Activate ``routes`` in test fixtures.

    The Kingdee gate (``sn_wsd_kingdee``, when installed on the database)
    refuses to activate a standard route the account has not audited; test
    fixtures have no account, so mark them audited first. Writing the state
    is inert: ``_kingdee_route_watched`` does not watch it, so nothing gets
    flagged dirty and nothing is pushed.
    """
    if 'kingdee_sync_state' in routes._fields:
        routes.write({'kingdee_sync_state': 'audited'})
    routes.action_activate()
