from odoo import _, api, fields, models
from odoo.exceptions import UserError

# In display order: the website quote form and home widget list them as-is
# and preselect the first.
FREIGHT_MODES = [
    ('air', 'Air Freight'),
    ('ocean_fcl', 'Ocean Freight – FCL'),
    ('ocean_lcl', 'Ocean Freight – LCL'),
    ('rail', 'Rail Freight'),
    ('road', 'Road Freight'),
]

CONTAINER_TYPES = [
    ('20gp', "20' Standard"),
    ('40gp', "40' Standard"),
    ('40hc', "40' High Cube"),
    ('20rf', "20' Reefer"),
    ('40rf', "40' Reefer"),
    ('20fr', "20' Flat Rack"),
    ('40fr', "40' Flat Rack"),
]

# The lengths container cartage is priced by; every type above starts with one.
CONTAINER_SIZES = [('20', "20'"), ('40', "40'")]


def container_size(container_type):
    """'40hc' → '40'."""
    return container_type[:2] if container_type else False

# The cargo fields a quote hands to the shipment it becomes; named once so the
# two models cannot drift on which details survive conversion.
_CARGO_FIELDS = (
    'mode', 'origin_port_id', 'destination_port_id', 'origin_address',
    'destination_address', 'incoterm_id', 'commodity', 'packages',
    'weight_kg', 'volume_cbm', 'container_type', 'container_qty',
    'is_hazardous', 'needs_customs', 'needs_insurance',
    'road_service_id', 'max_item_weight_kg', 'site_access', 'is_international',
)


class FreightQuote(models.Model):
    """A request for a freight price, usually from the website quote form."""

    _name = 'freight.quote'
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin', 'freight.road.cargo.mixin',
                'freight.charges.mixin']
    _description = 'Freight Quote Request'
    _order = 'create_date desc, id desc'
    _freight_amount_field = 'quoted_amount'

    name = fields.Char(
        string='Reference', required=True, copy=False, readonly=True,
        default=lambda self: _('New'),
    )
    state = fields.Selection(
        [
            ('new', 'New'),
            ('in_progress', 'In Progress'),
            ('quoted', 'Quoted'),
            ('won', 'Won'),
            ('lost', 'Lost'),
        ],
        string='Status', default='new', required=True, tracking=True, index=True,
    )
    source = fields.Selection(
        [('website', 'Website'), ('backend', 'Backend')],
        string='Source', default='backend', required=True, readonly=True,
    )
    user_id = fields.Many2one(
        'res.users', string='Freight Agent', tracking=True,
        default=lambda self: self.env.user if self.env.user._is_internal() else False,
    )

    # Customer
    partner_id = fields.Many2one('res.partner', string='Customer', tracking=True)
    contact_name = fields.Char(string='Contact Name', required=True)
    company_name = fields.Char(string='Company Name')
    email = fields.Char(string='Email', required=True)
    phone = fields.Char(string='Phone')
    country_id = fields.Many2one('res.country', string='Customer Country')

    # Route and cargo
    mode = fields.Selection(FREIGHT_MODES, string='Mode', required=True, default='ocean_fcl')
    origin_port_id = fields.Many2one('freight.port', string='Origin Port / Airport')
    destination_port_id = fields.Many2one('freight.port', string='Destination Port / Airport')
    origin_address = fields.Char(string='Origin (City / Address)', required=True)
    destination_address = fields.Char(string='Destination (City / Address)', required=True)
    incoterm_id = fields.Many2one('account.incoterms', string='Incoterm')
    ready_date = fields.Date(string='Cargo Ready Date')
    commodity = fields.Char(string='Commodity')
    packages = fields.Integer(string='Packages')
    weight_kg = fields.Float(string='Gross Weight (kg)')
    volume_cbm = fields.Float(string='Volume (CBM)', digits=(16, 3))
    container_type = fields.Selection(CONTAINER_TYPES, string='Container Type')
    container_qty = fields.Integer(string='Containers', default=1)
    is_hazardous = fields.Boolean(string='Dangerous Goods')
    needs_customs = fields.Boolean(string='Customs Clearance')
    needs_insurance = fields.Boolean(string='Cargo Insurance')
    notes = fields.Text(string='Customer Notes')

    # Offer
    quoted_amount = fields.Monetary(string='Quoted Price', tracking=True, help='Before GST.')
    valid_until = fields.Date(string='Valid Until')
    transit_days = fields.Integer(string='Est. Transit (days)')
    lost_reason = fields.Char(string='Lost Reason')
    shipment_ids = fields.One2many('freight.shipment', 'quote_id', string='Shipments')
    shipment_count = fields.Integer(compute='_compute_shipment_count')
    is_container_cartage = fields.Boolean(
        compute='_compute_is_container_cartage',
        help='Road freight of full containers: accepted, it is booked container by container as '
             'container cartage, not as one shipment.',
    )
    cycle_ids = fields.One2many('freight.container.cycle', 'quote_id', string='Booked Containers')
    cycle_count = fields.Integer(
        compute='_compute_cycle_count', string='Containers Booked',
        help='Containers booked on this quote, cancelled ones aside.',
    )

    @api.depends('shipment_ids')
    def _compute_shipment_count(self):
        for quote in self:
            quote.shipment_count = len(quote.shipment_ids)

    @api.depends('mode', 'road_service_id.cargo_type')
    def _compute_is_container_cartage(self):
        for quote in self:
            quote.is_container_cartage = quote.mode == 'road' and quote.road_cargo_type == 'container'

    @api.depends('cycle_ids.state')
    def _compute_cycle_count(self):
        for quote in self:
            quote.cycle_count = len(quote.cycle_ids.filtered(lambda c: c.state != 'cancelled'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('freight.quote') or _('New')
        return super().create(vals_list)

    def _compute_access_url(self):
        super()._compute_access_url()
        for quote in self:
            quote.access_url = '/my/freight/quotes/%s' % quote.id

    # ── Workflow ─────────────────────────────────────────────────────────

    def action_start(self):
        """Start: whoever starts a request that has no agent takes it, so the
        customer's answer reaches someone."""
        if self.env.user._is_internal():
            self.filtered(lambda q: not q.user_id).user_id = self.env.user
        self.write({'state': 'in_progress'})

    def action_mark_quoted(self):
        for quote in self:
            if not quote.quoted_amount:
                raise UserError(_('Set the quoted price on %s first.', quote.name))
        self.write({'state': 'quoted'})

    def action_mark_lost(self):
        self.write({'state': 'lost'})

    def action_reset(self):
        self.write({'state': 'new'})

    def action_quote_send(self):
        """Email the price to the customer from the usual composer.

        The message goes out in the notification layout, which adds a "View"
        button carrying this quote's access token, so a website visitor
        without an account can still open the quote and accept or decline it
        (controllers/portal.py). That button is addressed to the customer
        partner, hence matching or creating one first."""
        self.ensure_one()
        if self.state != 'quoted':
            raise UserError(_('Mark %s as quoted before sending it.', self.name))
        self._find_or_create_partner()
        template = self.env.ref('aveenix_freight.mail_template_freight_quote', raise_if_not_found=False)
        return {
            'name': _('Send Quote'),
            'type': 'ir.actions.act_window',
            'res_model': 'mail.compose.message',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'target': 'new',
            'context': {
                'default_model': 'freight.quote',
                'default_res_ids': self.ids,
                'default_template_id': template.id if template else False,
                'default_composition_mode': 'comment',
                'default_email_layout_xmlid': 'mail.mail_notification_layout_with_responsible_signature',
                'email_notification_allow_footer': True,
                'force_email': True,
            },
        }

    def _find_or_create_partner(self):
        """The customer for this request, matched on email before creating one.
        As sudo: registering the customer is part of the freight team's job,
        whether or not they may create contacts elsewhere."""
        self.ensure_one()
        if self.partner_id:
            return self.partner_id
        Partner = self.env['res.partner'].sudo()
        partner = Partner.search([('email', '=ilike', self.email)], limit=1)
        if not partner:
            parent = Partner
            if self.company_name:
                parent = Partner.create({
                    'name': self.company_name, 'is_company': True,
                    'country_id': self.country_id.id,
                })
            partner = Partner.create({
                'name': self.contact_name,
                'email': self.email,
                'phone': self.phone,
                'country_id': self.country_id.id,
                'parent_id': parent.id,
            })
        self.partner_id = partner
        return partner

    def action_create_shipment(self):
        """Book the accepted quote as a shipment and open it."""
        self.ensure_one()
        if self.state not in ('quoted', 'in_progress', 'won'):
            raise UserError(_('Only a quote in progress or quoted can be booked.'))
        if self.is_container_cartage:
            raise UserError(_('%s is container cartage: book each container with New Container.', self.name))
        partner = self._find_or_create_partner()
        vals = self._convert_to_write({field: self[field] for field in _CARGO_FIELDS})
        vals.update({
            'partner_id': partner.id,
            'quote_id': self.id,
            'user_id': self.user_id.id,
            'company_id': self.company_id.id,
            'currency_id': self.currency_id.id,
            'amount': self.quoted_amount,
            'cargo_description': self.notes,
        })
        shipment = self.env['freight.shipment'].create(vals)
        self.state = 'won'
        return shipment._get_form_action()

    def action_new_container(self):
        """New Container, on a container cartage quote: a container for its
        customer, filled in from the quote. Once saved it counts on the
        quote, which it wins (see freight.container.cycle._link_quotes)."""
        self.ensure_one()
        if not self.is_container_cartage:
            raise UserError(_('%s is not container cartage: book it as a shipment.', self.name))
        if self.state not in ('quoted', 'in_progress', 'won'):
            raise UserError(_('Only a quote in progress, quoted or won can book containers.'))
        customer = self._find_or_create_partner().commercial_partner_id
        return {
            'type': 'ir.actions.act_window',
            'name': _('New Container'),
            'res_model': 'freight.container.cycle',
            'view_mode': 'form',
            'views': [(False, 'form')],
            'context': {
                'default_quote_id': self.id,
                'default_partner_id': customer.id,
                'default_site_id': customer.address_get(['delivery'])['delivery'],
                'default_container_type': self.container_type,
                'default_user_id': self.user_id.id,
                'default_company_id': self.company_id.id,
            },
        }

    def action_view_containers(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Containers'),
            'res_model': 'freight.container.cycle',
            'view_mode': 'list,form',
            'domain': [('quote_id', '=', self.id)],
            'context': {'create': False},
        }

    # ── Customer answers from the portal ─────────────────────────────────

    def action_portal_accept(self):
        """The customer accepts the price, which books the shipment at once,
        as booking a ride does: it is invoiced and emailed, and the customer
        pays now or any time until delivery. Container cartage is booked
        container by container instead: no shipment is returned. The portal
        controller calls this as sudo after checking the quote is theirs and
        still open."""
        self.ensure_one()
        if self.state != 'quoted':
            raise UserError(_('Only a quote with a price can be accepted.'))
        self.message_post(body=_('Quote accepted by the customer from the portal.'))
        if self.is_container_cartage:
            self._accept_container_cartage()
            return self.env['freight.shipment']
        self.action_create_shipment()
        shipment = self.shipment_ids[:1]
        shipment.action_book()
        return shipment

    def _accept_container_cartage(self):
        """Won, with the customer registered; the agent sets the customer up
        to book containers, each one a cycle of jobs priced by their rate card
        and invoiced monthly."""
        customer = self._find_or_create_partner().commercial_partner_id
        self.state = 'won'
        if self.user_id:
            self.activity_schedule(
                'mail.mail_activity_data_todo', user_id=self.user_id.id,
                summary=_('Set up container cartage for %s', customer.name),
                note=_('Give the customer a rate card, their site and portal access. Then add the containers '
                       'with New Container, or the customer books them from My Account.'))

    def action_portal_decline(self, reason=None):
        self.ensure_one()
        if self.state not in ('new', 'in_progress', 'quoted'):
            raise UserError(_('This quote can no longer be declined.'))
        self.write({
            'state': 'lost',
            'lost_reason': reason or _('Declined by the customer'),
        })
        self.message_post(body=_('Quote declined by the customer from the portal.'))

    def action_view_shipments(self):
        self.ensure_one()
        if len(self.shipment_ids) == 1:
            return self.shipment_ids._get_form_action()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Shipments'),
            'res_model': 'freight.shipment',
            'view_mode': 'list,form',
            'domain': [('quote_id', '=', self.id)],
        }
