from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import format_amount

from .product_template import AUTO_CHARGE_TYPES

# The charges a rate card prices; FAF and congestion come from their dated rates.
RATED_CHARGE_TYPES = ('cartage', 'surcharge', 'booking_fee', 'extra')

# A vendor's rates: changed in My Account, sent for approval, approved here.
VENDOR_RATE_STATES = [
    ('draft', 'Changes Not Sent'),
    ('submitted', 'To Approve'),
    ('approved', 'Approved'),
]


class FreightRateCard(models.Model):
    """Prices laid out as a price list: a row per charge with its 20FT and
    40FT price. Which jobs a charge applies to is the charge's own (Freight >
    Configuration > Charges), the same on every card.

    The default card is the master: its rows are the template every vendor
    prices, and it prices the jobs no vendor does (yet). A vendor's card
    holds its own prices for those rows. Either way the customer pays the
    price plus the card's markup."""

    _name = 'freight.rate.card'
    _description = 'Freight Rate Card'
    _inherit = ['mail.thread']
    _order = 'name, id'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, default=lambda self: self.env.company,
    )
    currency_id = fields.Many2one(related='company_id.currency_id')
    is_default = fields.Boolean(
        string='Master Rate Card', copy=False,
        help='The template of rows every vendor prices, and the prices of the jobs no vendor does (yet).',
    )
    vendor_id = fields.Many2one(
        'res.partner', string='Vendor', domain=[('freight_vendor', '=', True)], index='btree_not_null',
        tracking=True, copy=False,
        help="The vendor's own prices for the master card's rows. A row it leaves without a price costs "
             "the master card's.",
    )
    markup_percent = fields.Float(
        string='Markup %', digits=(16, 2), tracking=True,
        help='Added on its prices to make the customer price, e.g. 30: a $100 rate is $130 to the customer.',
    )
    state = fields.Selection(
        VENDOR_RATE_STATES, string='Status', default='approved', required=True, tracking=True, copy=False,
        help="A vendor's new prices price jobs once approved; until then its approved prices do.",
    )
    review_note = fields.Text(
        string='Note to the Vendor', copy=False,
        help='Why its new prices are sent back, shown to the vendor in My Account.',
    )
    line_ids = fields.One2many('freight.rate.card.line', 'card_id', string='Rates', copy=True)
    change_count = fields.Integer(string='Prices to Approve', compute='_compute_change_count')

    _default_uniq = models.UniqueIndex(
        '(company_id) WHERE is_default AND active',
        'The company already has a master rate card.',
    )
    _vendor_uniq = models.UniqueIndex(
        '(vendor_id, company_id) WHERE vendor_id IS NOT NULL AND active',
        'The vendor already has a rate card.',
    )

    @api.depends('line_ids.has_change')
    def _compute_change_count(self):
        for card in self:
            card.change_count = len(card.line_ids.filtered('has_change'))

    @api.onchange('vendor_id')
    def _onchange_vendor_id(self):
        # A vendor's new card: named after it, at the master card's markup.
        if self.vendor_id and not self.name:
            self.name = _('%s Rates', self.vendor_id.name)
        if self.vendor_id and not self.markup_percent:
            self.markup_percent = self._master(self.company_id).markup_percent

    @api.constrains('is_default', 'vendor_id')
    def _check_master_not_vendor(self):
        if self.filtered(lambda card: card.is_default and card.vendor_id):
            raise ValidationError(_('The master rate card is no vendor\'s.'))

    def copy_data(self, default=None):
        vals_list = super().copy_data(default=default)
        if 'name' not in (default or {}):
            for card, vals in zip(self, vals_list):
                vals['name'] = _('%s (copy)', card.name)
        return vals_list

    @api.model
    def _master(self, company):
        """The company's master rate card (empty if it has none)."""
        return self.search([('is_default', '=', True), ('company_id', '=', company.id)], limit=1)

    @api.model
    def _for_vendor(self, vendor, company):
        """The vendor's rate card for this company (empty if it has none)."""
        vendor = vendor.commercial_partner_id
        if not vendor:
            return self.browse()
        return self.search([('vendor_id', '=', vendor.id), ('company_id', '=', company.id)], limit=1)

    def _line_for(self, product):
        """The card's row of a charge (empty if the card does not price it)."""
        self.ensure_one()
        return self.line_ids.filtered(lambda line: line.product_id == product)[:1]

    def _cartage_line(self, rating):
        """The cartage row pricing a job: of the rows that fit it and have a
        price for its size, the one that fits most closely, then the first."""
        self.ensure_one()
        lines = self.line_ids.filtered(lambda line: (
            line.product_id.freight_charge_type == 'cartage'
            and line._price(rating['size'])
            and line.product_id._freight_fits(rating)
        ))
        if not lines:
            return lines
        return max(lines, key=lambda line: (line.product_id._freight_specificity(), -line.sequence, -line.id))

    def _auto_lines(self, rating):
        """The surcharges and booking fees added to a job by themselves: the
        rows that fit it and have a price for its size."""
        self.ensure_one()
        return self.line_ids.filtered(lambda line: (
            line.product_id.freight_charge_type in AUTO_CHARGE_TYPES
            and line.product_id.freight_auto
            and line._price(rating['size'])
            and line.product_id._freight_fits(rating)
        ))

    def _price_list(self):
        """[('20FT FCL Container Move <25T 2 Way Move', '$181.00'), ...]:
        each price of the card on a line of its own, as the customer reads
        it, 20FT then 40FT."""
        self.ensure_one()
        items = []
        for line in self.line_ids:
            prices = [('20', line.price_20), ('40', line.price_40)] if line._by_size() else [(False, line.price_20)]
            for size, price in prices:
                if price:
                    items.append((line._charge_description(size), self._price_text(price)))
        return items

    def _price_text(self, price):
        """'$181.00': a price as the price list writes it."""
        currency = self.currency_id
        amount = '{:,.{digits}f}'.format(price, digits=currency.decimal_places)
        return currency.symbol + amount if currency.position == 'before' else amount + currency.symbol

    def _retail_price_list(self, vendor_card):
        """The master card's price list as a customer pays it: each row at
        the vendor's price (the master's where the vendor has none, or for a
        customer with no vendor) plus the markup, as its jobs are priced."""
        self.ensure_one()
        markup = (vendor_card or self).markup_percent
        Line = self.env['freight.rate.card.line']
        items = []
        for line in self.line_ids:
            vendor_line = vendor_card._line_for(line.product_id) if vendor_card else Line
            sizes = ['20', '40'] if line._by_size() else [False]
            for size in sizes:
                master_price = line._price(size) if size else line.price_20
                vendor_price = (vendor_line._price(size) if size else vendor_line.price_20) if vendor_line else 0.0
                cost = vendor_price or master_price
                if cost:
                    retail = self.currency_id.round(cost * (1 + markup / 100))
                    items.append((line._charge_description(size), self._price_text(retail)))
        return items

    # ── A vendor's rates: proposed in My Account, approved here ──────────

    def _vendor_propose(self, prices):
        """The vendor's prices from My Account: {product: (price_20, price_40)}
        for rows of the master card. Prices other than its approved ones wait
        for approval; the vendor sends them with _vendor_submit."""
        self.ensure_one()
        Line = self.env['freight.rate.card.line']
        for product, (price_20, price_40) in prices.items():
            line = self._line_for(product)
            if not line:
                if not (price_20 or price_40):
                    continue
                line = Line.create({'card_id': self.id, 'product_id': product.id})
            changed = (self.currency_id.compare_amounts(price_20, line.price_20)
                       or self.currency_id.compare_amounts(price_40, line.price_40))
            line.write({
                'has_change': bool(changed),
                'new_price_20': price_20 if changed else 0.0,
                'new_price_40': price_40 if changed else 0.0,
            })
        self.state = 'draft' if self.line_ids.filtered('has_change') else 'approved'

    def _vendor_submit(self):
        """The vendor sends its new prices for approval."""
        self.ensure_one()
        if not self.line_ids.filtered('has_change'):
            raise UserError(_('There are no new prices to send.'))
        self.write({'state': 'submitted', 'review_note': False})
        self.message_post(body=_('New prices sent for approval.'), subtype_xmlid='mail.mt_note')

    def action_approve(self):
        """Approve: the vendor's new prices price its jobs from now on (jobs
        already priced keep their prices until Update Charges)."""
        for card in self:
            changes = card.line_ids.filtered('has_change')
            if not changes:
                raise UserError(_('%s has no new prices to approve.', card.name))
            log = Markup('').join(
                Markup('<li>%s: %s → %s, %s → %s</li>') % (
                    line.product_id.display_name,
                    format_amount(self.env, line.price_20, card.currency_id),
                    format_amount(self.env, line.new_price_20, card.currency_id),
                    format_amount(self.env, line.price_40, card.currency_id),
                    format_amount(self.env, line.new_price_40, card.currency_id),
                ) for line in changes)
            for line in changes:
                line.write({'price_20': line.new_price_20, 'price_40': line.new_price_40,
                            'has_change': False, 'new_price_20': 0.0, 'new_price_40': 0.0})
            card.write({'state': 'approved', 'review_note': False})
            card.message_post(body=Markup('%s<ul>%s</ul>') % (_('New prices approved (20FT, 40FT):'), log),
                              subtype_xmlid='mail.mt_note')

    def action_send_back(self):
        """Send Back: the new prices go back to the vendor, with the note
        saying why, to change and send again."""
        for card in self:
            if not (card.review_note or '').strip():
                raise UserError(_('Write the note to the vendor first: why its prices are sent back.'))
            card.state = 'draft'
            card.message_post(body=_('New prices sent back: %s', card.review_note), subtype_xmlid='mail.mt_note')

    def action_import_excel(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('aveenix_freight.action_freight_rate_card_import')
        action['context'] = {'default_card_id': self.id}
        return action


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
    charge_type = fields.Selection(related='product_id.freight_charge_type')
    faf = fields.Boolean(related='product_id.freight_faf')
    congestion = fields.Boolean(related='product_id.freight_congestion')
    basis = fields.Selection(related='product_id.freight_basis')
    price_20 = fields.Monetary(string='20FT Price', help="For 20' containers. 0: no price for them.")
    price_40 = fields.Monetary(string='40FT Price', help="For 40' containers. 0: no price for them.")
    # A vendor's new prices, waiting for approval (see freight.rate.card).
    has_change = fields.Boolean(string='New Prices', copy=False)
    new_price_20 = fields.Monetary(string='New 20FT Price', copy=False)
    new_price_40 = fields.Monetary(string='New 40FT Price', copy=False)

    @api.constrains('card_id', 'product_id')
    def _check_one_row_per_charge(self):
        for card in self.card_id:
            products = card.line_ids.product_id
            if len(products) < len(card.line_ids):
                duplicate = next(p for p in products if len(card.line_ids.filtered(lambda l: l.product_id == p)) > 1)
                raise ValidationError(_('%(card)s has %(charge)s twice: a charge has one row, with its 20FT and '
                                        '40FT price.', card=card.name, charge=duplicate.display_name))

    def _by_size(self):
        """Whether the row is read by container size ("20FT ..."): a move,
        or a charge with another price for each size."""
        self.ensure_one()
        return self.charge_type == 'cartage' or self.price_20 != self.price_40

    def _charge_description(self, size):
        """'20FT FCL Container Move <25T 2 Way Move', or the charge alone
        when its price is the same for every size ('Booking Admin Fee')."""
        self.ensure_one()
        return self.product_id._freight_description(size if self._by_size() else False)

    def _price(self, size):
        """The price for a container size ('20' or '40'); 0 when the row has
        none for it. A job of unknown size takes the price only when both
        sizes have the same (a fee, a surcharge)."""
        self.ensure_one()
        if size == '20':
            return self.price_20
        if size == '40':
            return self.price_40
        return self.price_20 if self.price_20 == self.price_40 else 0.0
