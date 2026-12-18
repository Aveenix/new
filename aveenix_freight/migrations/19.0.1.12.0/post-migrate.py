from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """The quote email now says what accepting a container cartage quote
    does. Its record is noupdate, so reload it from data/mail_template_data.xml."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env.ref('aveenix_freight.mail_template_freight_quote').reset_template()
