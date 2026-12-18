from odoo import api, fields, models

PORT_TYPES = [
    ('sea', 'Seaport'),
    ('air', 'Airport'),
    ('inland', 'Rail / Inland Port'),
    # Where empty containers are collected and returned (de-hired); the
    # ends of a container cycle besides the port and the customer's site.
    ('depot', 'Container Depot'),
]


class FreightPort(models.Model):
    """A seaport, airport, rail terminal or container depot cargo moves through."""

    _name = 'freight.port'
    _description = 'Freight Port / Airport'
    _order = 'country_id, name'

    name = fields.Char(string='Name', required=True)
    code = fields.Char(
        string='Code', required=True, index=True,
        help='UN/LOCODE for seaports and depots (e.g. INNSA), IATA code for '
             'airports (e.g. BOM).',
    )
    port_type = fields.Selection(PORT_TYPES, string='Type', required=True, default='sea')
    country_id = fields.Many2one('res.country', string='Country', required=True)
    city = fields.Char(string='City')
    active = fields.Boolean(default=True)
    fee_ids = fields.One2many('freight.port.fee', 'port_id', string='Booking Fees')

    _code_type_uniq = models.Constraint(
        'UNIQUE(code, port_type)',
        'A port with this code and type already exists.',
    )

    @api.depends('name', 'code')
    def _compute_display_name(self):
        for port in self:
            port.display_name = '%s (%s)' % (port.name, port.code) if port.code else port.name


class FreightPortFee(models.Model):
    """A fee a depot or port charges for each container it hands over or
    takes in (its booking slot, e.g. VBS), passed on to the customer on the
    container jobs there. An admin fee: no FAF or congestion on it."""

    _name = 'freight.port.fee'
    _description = 'Depot / Port Booking Fee'
    _order = 'port_id, sequence, id'

    port_id = fields.Many2one(
        'freight.port', string='Depot / Port', required=True, ondelete='cascade', index=True,
        domain=[('port_type', 'in', ('depot', 'sea'))],
    )
    sequence = fields.Integer(default=10)
    name = fields.Char(
        string='Description', required=True, help='As the job and the invoice show it, e.g. "VBS Fee – Peak".',
    )
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related='company_id.currency_id')
    amount = fields.Monetary(string='Amount', required=True, help='Before GST.')
    auto_apply = fields.Boolean(
        string='Add to Every Job', default=True,
        help='Charged on every container job to or from this depot or port. Off: added to a job by '
             'hand when it applies, e.g. the peak fee of a depot with peak and off-peak slots.',
    )
