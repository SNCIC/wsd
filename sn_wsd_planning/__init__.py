from . import models
from . import wizard


def _post_init_refresh(env):
    env['sn.replenishment.demand']._refresh_demands()
