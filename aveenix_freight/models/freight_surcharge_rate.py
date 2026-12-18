from odoo import api, fields, models

SURCHARGES = [
    ('faf', 'FAF (Fuel Adjustment Factor)'),
    ('congestion', 'Congestion'),
]


class FreightSurchargeRate(models.Model):
    """The FAF or congestion percentage from a date on. The monthly container
    invoice charges it on its truck movements (the charges marked "FAF &
    Congestion Apply"), at the rate in force on the invoice date."""

    _name = 'freight.surcharge.rate'
    _description = 'FAF / Congestion Rate'
    _order = 'surcharge, date_from desc, id desc'
    _rec_name = 'surcharge'

    surcharge = fields.Selection(SURCHARGES, string='Surcharge', required=True, default='faf')
    date_from = fields.Date(string='From', required=True, default=fields.Date.context_today)
    rate = fields.Float(string='Rate (%)', required=True, digits=(16, 2))
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, default=lambda self: self.env.company,
    )

    _date_uniq = models.Constraint(
        'UNIQUE(surcharge, date_from, company_id)',
        'There is already a rate of this surcharge from that date.',
    )

    @api.model
    def _in_force(self, surcharge, date, company):
        """The rate in force on a date: the latest one from that date or
        before. Empty when none is set yet."""
        return self.search([
            ('surcharge', '=', surcharge),
            ('company_id', '=', company.id),
            ('date_from', '<=', date),
        ], order='date_from desc', limit=1)
