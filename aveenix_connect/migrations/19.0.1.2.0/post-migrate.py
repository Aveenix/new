from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # Databases installed before the NZBN bulk data import: give the seeded
    # categories their starter industry codes (new installs get them from
    # connect_category_data.xml).
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['connect.category']._set_default_industry_codes()
