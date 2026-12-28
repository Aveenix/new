from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# How container jobs use a product as a charge.
FREIGHT_CHARGE_TYPES = [
    ('cartage', 'Container Cartage'),
    ('surcharge', 'Surcharge'),
    ('booking_fee', 'Depot / Port Booking Fee'),
    ('extra', 'Extra Charge'),
    ('faf', 'FAF (Fuel Adjustment Factor)'),
    ('congestion', 'Congestion Charge'),
]

# The charges a job is priced on from a rate card, by the job: the move
# itself, and the surcharges and booking fees that follow from it.
AUTO_CHARGE_TYPES = ('surcharge', 'booking_fee')

CONTAINER_LOADS = [('empty', 'Empty (MTY)'), ('full', 'Full (FCL)')]

# Both legs of a cycle done by us, or only one (another carrier does the other).
MOVE_TYPES = [('two_way', '2 Way Move'), ('one_way', '1 Way Move')]

FREIGHT_BASES = [
    ('container', 'Per Container'),
    ('tonne', 'Per Tonne'),
    ('km', 'Per km'),
    ('day', 'Per Day'),
    ('hour', 'Per Hour'),
]


class ProductTemplate(models.Model):
    """A freight charge is one row of the rate card template: what it is,
    whether FAF and congestion apply, and which jobs it applies to. Rate
    cards only give its prices (20FT and 40FT)."""

    _inherit = 'product.template'

    freight_charge_type = fields.Selection(
        FREIGHT_CHARGE_TYPES, string='Freight Charge',
        help='How container jobs charge it.\n'
             'Container Cartage: the move itself. A job takes the cartage row of the master rate card that fits '
             'it most closely (depot / port, zone, weight, 2 or 1 way, empty or full).\n'
             'Surcharge: overweight, zone, dangerous goods, single leg...: added to the jobs it fits.\n'
             'Depot / Port Booking Fee: the VBS fees of a depot or port.\n'
             'Extra Charge: added to a job by hand (futile trip, waiting time, storage...).\n'
             'FAF / Congestion: the percentages on the monthly invoice.',
    )
    freight_faf = fields.Boolean(
        string='FAF', help='The FAF percentage is charged on it on the monthly invoice: a truck movement.',
    )
    freight_congestion = fields.Boolean(
        string='Congestion', help='The congestion percentage is charged on it on the monthly invoice.',
    )
    freight_basis = fields.Selection(
        FREIGHT_BASES, string='Basis', default='container',
        help='Per Tonne: the price times the gross weight in tonnes. Per km, day or hour: the '
             'quantity is entered on the job.',
    )
    freight_auto = fields.Boolean(
        string='Add Automatically', default=True,
        help='Surcharges and booking fees: added to every job it applies to. Off: added by hand when '
             'it applies, e.g. the peak VBS fee of a port with peak and off-peak slots.',
    )
    # Which jobs it applies to; each condition left empty fits every job.
    freight_load = fields.Selection(CONTAINER_LOADS, string='Empty / Full')
    freight_move_type = fields.Selection(
        MOVE_TYPES, string='Move',
        help='2 Way Move: both legs of the container cycle are ours. 1 Way Move: a single leg (another '
             'carrier does the other).',
    )
    freight_port_ids = fields.Many2many(
        'freight.port', 'product_template_freight_port_rel', 'product_tmpl_id', 'port_id',
        string='Depots / Ports', domain=[('port_type', 'in', ('depot', 'sea'))],
        help='The depot or port end of the job, e.g. a route to another port, or the depot whose '
             'booking fee this is.',
    )
    freight_zone_ids = fields.Many2many(
        'freight.zone', 'product_template_freight_zone_rel', 'product_tmpl_id', 'zone_id',
        string='Zones', help="The zone of the job's customer site, from its postcode.",
    )
    freight_min_weight_kg = fields.Float(
        string='Over (kg)', help='Gross weight of the container above this. 0: no lower limit.',
    )
    freight_max_weight_kg = fields.Float(string='Up to (kg)', help='0: no upper limit.')
    freight_dangerous_goods = fields.Boolean(
        string='Dangerous Goods Only', help='Applies to dangerous goods (DG) containers only.',
    )

    @api.constrains('freight_min_weight_kg', 'freight_max_weight_kg')
    def _check_freight_weights(self):
        for product in self:
            low, high = product.freight_min_weight_kg, product.freight_max_weight_kg
            if low < 0 or high < 0:
                raise ValidationError(_('Weights on a charge cannot be negative.'))
            if high and high <= low:
                raise ValidationError(_('A charge\'s weight band ends after it starts: "Up to" is 0 (no '
                                        'limit) or above "Over".'))


class ProductProduct(models.Model):
    _inherit = 'product.product'

    def _freight_fits(self, rating):
        """Whether this charge applies to a job described by `rating` (see
        freight.shipment._rating)."""
        self.ensure_one()
        weight = rating['weight_kg']
        return (
            (not self.freight_load or self.freight_load == rating['load'])
            and (not self.freight_move_type or self.freight_move_type == rating['move_type'])
            and (not self.freight_port_ids or rating['port'] in self.freight_port_ids)
            and (not self.freight_zone_ids or rating['zone'] in self.freight_zone_ids)
            and (not self.freight_min_weight_kg or weight > self.freight_min_weight_kg)
            and (not self.freight_max_weight_kg or weight <= self.freight_max_weight_kg)
            and (not self.freight_dangerous_goods or rating['dangerous_goods'])
        )

    def _freight_specificity(self):
        """How closely a cartage row fits the jobs it applies to: a route
        (depot / port) beats a zone, which beats a weight band, then the
        move (2 or 1 way), then empty or full."""
        self.ensure_one()
        return (
            bool(self.freight_port_ids),
            bool(self.freight_zone_ids),
            bool(self.freight_min_weight_kg or self.freight_max_weight_kg),
            bool(self.freight_move_type),
            bool(self.freight_load),
        )

    def _freight_quantity(self, rating):
        """1, or the container's weight in tonnes for a charge per tonne."""
        self.ensure_one()
        return rating['weight_kg'] / 1000 if self.freight_basis == 'tonne' else 1.0

    def _freight_description(self, size):
        """'20FT FCL Container Move <25T 2 Way Move': as the rate card lists it."""
        self.ensure_one()
        return '%sFT %s' % (size, self.name) if size else self.name
