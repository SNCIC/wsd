"""Raster of the physical issue seal shared by the dot-matrix sheets.

The seal is an image of the module rather than a company field: it is the
stamp of the physical issue printed on the warehouse sheets, the same for
every document, and the renderers hand it to the sheet like the logo.
"""
import functools
import os

from odoo.modules.module import get_module_path

STAMP_WIDTH_MM = 40
STAMP_HEIGHT_MM = 30
STAMP_RESOURCE = 'static/src/img/physical_issue_stamp.png'


@functools.lru_cache(maxsize=None)
def stamp():
    """Raster of the physical issue seal, read once per process."""
    module_path = get_module_path('sn_wsd_prn') or ''
    path = os.path.join(module_path, *STAMP_RESOURCE.split('/'))
    if not os.path.exists(path):
        return None
    with open(path, 'rb') as stamp_file:
        return stamp_file.read()
