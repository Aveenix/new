from . import models


def post_init_hook(env):
    """Every company prints in the Aveenix layout."""
    env['res.company'].search([]).external_report_layout_id = env.ref(
        'aveenix_document_layout.external_layout_aveenix')
