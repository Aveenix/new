from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from .freight_quote import CONTAINER_SIZES, CONTAINER_TYPES

# The charges a rate card prices. Booking fees come from the depots and
# ports, FAF and congestion from their dated rates.
RATED_CHARGE_TYPES = ('cartage', 'surcharge', 'single_leg', 'extra')

CONTAINER_LOADS = [('empty', 'Empty'), ('full', 'Full')]


class FreightRateCard(models.Model):
    """A customer's prices for container cartage, its surcharges and extras.
    Each line prices one charge for the jobs it fits (size, empty or full,
    depot or port, customer site, weight); a job takes the line that fits it
    most closely."""

    _name = 'freight.rate.card'
    _description = 'Freight Rate Card'
    _order = 'name, id'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related='company_id.currency_id')
    is_default = fields.Boolean(
        string='Default Rate Card', copy=False,
        help='Prices the jobs of customers who have no rate card of their own.',
    )
    line_ids = fields.One2many('freight.rate.card.line', 'card_id', string='Rates', copy=True)
    partner_ids = fields.One2many('res.partner', 'freight_rate_card_id', string='Customers')

    _default_uniq = models.UniqueIndex(
        '(company_id) WHERE is_default AND active',
        'The company already has a default rate card.',
    )

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        if 'name' not in (default or {}):
            for card, vals in zip(self, vals_list):
                vals['name'] = _('%s (copy)', card.name)
        return vals_list

    @api.model
    def _for_partner(self, partner, company):
        """The customer's own rate card for this company, else the default."""
        card = partner.commercial_partner_id.freight_rate_card_id
        if card and card.company_id == company:
            return card
        return self.search([('is_default', '=', True), ('company_id', '=', company.id)], limit=1)

    def _find_line(self, rating, charge_type=None, product=None):
        """The line pricing a charge (a product, or any of a charge type) for
        a job described by `rating` (see freight.shipment._rating): of the
        lines that fit it, the one with the most conditions, then the
        highest weight band, then the first."""
        self.ensure_one()
        lines = self.line_ids.filtered(lambda line: (
            (not product or line.product_id == product)
            and (not charge_type or line.product_id.freight_charge_type == charge_type)
            and line._fits(rating)
        ))
        if not lines:
            return lines
        return max(lines, key=lambda line: (line._specificity(), line.min_weight_kg, -line.sequence, -line.id))


class FreightRateCardLine(models.Model):
    _name = 'freight.rate.card.line'
    _description = 'Freight Rate'
    _order = 'card_id, sequence, id'

    card_id = fields.Many2one('freight.rate.card', string='Rate Card', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    currency_id = fields.Many2one(related='card_id.currency_id')
    product_id = fields.Many2one(
        'product.product', string='Charge', required=True,
        domain=[('freight_charge_type', 'in', RATED_CHARGE_TYPES)],
    )
    # The conditions; each one left empty fits every job.
    container_size = fields.Selection(CONTAINER_SIZES, string='Size')
    container_type = fields.Selection(
        CONTAINER_TYPES, string='Container Type',
        help='Only this type, e.g. flat racks. Empty: every type.',
    )
    container_load = fields.Selection(
        CONTAINER_LOADS, string='Empty / Full',
        help='Empty: empty deliveries and returns. Full: full exports and imports.',
    )
    port_ids = fields.Many2many(
        'freight.port', string='Depots / Ports', domain=[('port_type', 'in', ('depot', 'sea'))],
        help='The depot or port end of the job.',
    )
    site_ids = fields.Many2many('res.partner', string='Customer Sites')
    min_weight_kg = fields.Float(string='From (kg)', help='Gross weight of the container.')
    max_weight_kg = fields.Float(string='To (kg)', help='0: no limit.')
    basis = fields.Selection(
        [('container', 'Per Container'), ('tonne', 'Per Tonne')], string='Basis',
        required=True, default='container',
        help='Per Tonne: the price times the gross weight in tonnes.',
    )
    price = fields.Monetary(string='Price', required=True)

    @api.constrains('min_weight_kg', 'max_weight_kg')
    def _check_weights(self):
        for line in self:
            if line.min_weight_kg < 0 or line.max_weight_kg < 0:
                raise ValidationError(_('Weights on a rate cannot be negative.'))
            if line.max_weight_kg and line.max_weight_kg < line.min_weight_kg:
                raise ValidationError(_('A rate\'s weight band ends after it starts: "To" is 0 (no limit) '
                                        'or at least "From".'))

    def _fits(self, rating):
        self.ensure_one()
        weight = rating['weight_kg']
        return (
            (not self.container_size or self.container_size == rating['size'])
            and (not self.container_type or self.container_type == rating['container_type'])
            and (not self.container_load or self.container_load == rating['load'])
            and (not self.port_ids or rating['port'] in self.port_ids)
            and (not self.site_ids or rating['site'] in self.site_ids)
            and self.min_weight_kg <= weight
            and (not self.max_weight_kg or weight <= self.max_weight_kg)
        )

    def _specificity(self):
        self.ensure_one()
        return sum(1 for condition in (
            self.container_size, self.container_type, self.container_load, self.port_ids, self.site_ids,
        ) if condition)

    def _quantity(self, rating):
        """1 container, or its weight in tonnes."""
        self.ensure_one()
        return rating['weight_kg'] / 1000 if self.basis == 'tonne' else 1.0
