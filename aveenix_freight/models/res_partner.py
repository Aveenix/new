from odoo import fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    # As a customer: the prices of its container jobs.
    freight_rate_card_id = fields.Many2one(
        'freight.rate.card', string='Freight Rate Card',
        help="Prices this customer's container jobs. Empty: the default rate card.",
    )
    # As a customer site containers are delivered to or collected from: the
    # defaults of every container job there (the driver sees them on the job).
    freight_hs_instructions = fields.Text(string='H&S Instructions')
    freight_gate_code = fields.Char(string='Gate Code #')
    # As a driver: dispatched to container jobs, which they see in My Account
    # once given portal access.
    freight_driver = fields.Boolean(
        string='Freight Driver', index=True,
        help='Drives container jobs: the dispatch board has a column for them, and with portal '
             'access they see their jobs and driver instructions in My Account.',
    )
