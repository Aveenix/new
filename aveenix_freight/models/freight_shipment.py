import base64
import secrets
import string
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

import pytz
from markupsafe import Markup

from odoo import Command, _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import format_amount, format_date

from .freight_container import _SITE_IS_DESTINATION, CONTAINER_LEGS, LEG_LOADS, site_address
from .freight_quote import CONTAINER_TYPES, FREIGHT_MODES, container_size
from .job_details import job_details_xlsx

SHIPMENT_STATES = [
    ('draft', 'Draft'),
    ('booked', 'Booked'),
    ('picked_up', 'Picked Up'),
    ('in_transit', 'In Transit'),
    ('arrived', 'Arrived at Destination'),
    ('customs', 'Customs Clearance'),
    ('out_for_delivery', 'Out for Delivery'),
    ('delivered', 'Delivered'),
    ('cancelled', 'Cancelled'),
]

PAYMENT_STATES = [
    ('none', 'Not Invoiced'),
    ('not_paid', 'Not Paid'),
    ('partial', 'Partially Paid'),
    ('paid', 'Paid'),
]

# Uppercase letters and digits minus the look-alikes (0/O, 1/I), because a
# customer reads this off an email and types it into the tracker.
_TRACKING_ALPHABET = ''.join(
    c for c in string.ascii_uppercase + string.digits if c not in '0O1I'
)


# What a container job's own charges are priced on (see _update_charges).
_PRICING_FIELDS = (
    'partner_id', 'vendor_id', 'container_type', 'weight_kg', 'is_hazardous', 'site_id', 'origin_port_id', 'destination_port_id',
)

# A container job still to be done by its driver: booked, or on the road.
DISPATCH_STATES = ('booked', 'in_transit', 'arrived')

# A container job's last free day (port storage, or the de-hire date of an
# empty return) turns "Due Soon" this many days ahead, "Due" on the day.
LAST_FREE_DAY_WARNING_DAYS = 3
_DEADLINE_STATES = ('draft', 'booked', 'in_transit', 'arrived')

# Pickup shifts (the v14 Picking Dashboard's): the day shift runs from 06:00
# to 18:00, the night shift from 18:00 to 06:00 the next morning, in the
# company's timezone. A pickup at the hour a shift ends belongs to that shift.
SHIFT_START_HOURS = {'day': 6, 'night': 18}
# A job moved into another shift of the other kind (or a lapsed one) is
# picked up this long after the shift starts.
SHIFT_MOVE_DELAY = timedelta(minutes=30)
# Shifts after the one on now that the shift board shows, empty ones too.
SHIFT_BOARD_AHEAD = 3
_WEEKDAYS = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')

# What a driver does from My Account, and the job states it is done from.
DRIVER_STEPS = {
    'accept': ('booked',),
    'reject': ('booked',),
    'picked_up': ('booked',),
    'delivered': ('in_transit', 'arrived'),
}


def shift_key(day, shift):
    """A shift's name, which sorts in time order: '2026-12-18 Fri Night Shift'."""
    return '%s %s %s Shift' % (day.isoformat(), _WEEKDAYS[day.weekday()], 'Day' if shift == 'day' else 'Night')


def _parse_shift_key(key):
    """(day, shift) of a shift's name; None if it is not one."""
    try:
        day = date.fromisoformat(key[:10])
    except ValueError:
        return None
    return next(((day, shift) for shift in SHIFT_START_HOURS if shift_key(day, shift) == key), None)


def _shift_start(day, shift):
    """When a shift starts, in local time."""
    return datetime.combine(day, time(SHIFT_START_HOURS[shift]))


def _shift_of(local):
    """(day, shift) of the shift a local time falls in."""
    if local <= _shift_start(local.date(), 'day'):
        return local.date() - timedelta(days=1), 'night'
    if local <= _shift_start(local.date(), 'night'):
        return local.date(), 'day'
    return local.date(), 'night'


def _next_shift(day, shift):
    return (day, 'night') if shift == 'day' else (day + timedelta(days=1), 'day')


def _new_tracking_number():
    """Random, not sequential: the public tracker must not let anyone walk
    from one customer's shipment to the next by changing a digit."""
    return 'AVF' + ''.join(secrets.choice(_TRACKING_ALPHABET) for _ in range(10))


class FreightShipment(models.Model):
    _name = 'freight.shipment'
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin', 'freight.road.cargo.mixin',
                'freight.charges.mixin']
    _description = 'Freight Shipment'
    _order = 'create_date desc, id desc'
    _freight_amount_field = 'amount'

    name = fields.Char(
        string='Reference', required=True, copy=False, readonly=True,
        default=lambda self: _('New'),
    )
    tracking_number = fields.Char(
        string='Tracking Number', required=True, copy=False, readonly=True,
        index=True, default=lambda self: _new_tracking_number(),
        help='Shared with the customer; entered on the website tracker.',
    )
    state = fields.Selection(
        SHIPMENT_STATES, string='Status', default='draft', required=True,
        tracking=True, index=True,
    )
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, tracking=True)
    quote_id = fields.Many2one('freight.quote', string='Quote', readonly=True, copy=False)
    user_id = fields.Many2one(
        'res.users', string='Freight Agent', tracking=True,
        default=lambda self: self.env.user,
    )

    # Route
    mode = fields.Selection(FREIGHT_MODES, string='Mode', required=True, default='ocean_fcl')
    origin_port_id = fields.Many2one('freight.port', string='Origin Port / Airport')
    destination_port_id = fields.Many2one('freight.port', string='Destination Port / Airport')
    origin_address = fields.Char(string='Origin (City / Address)')
    destination_address = fields.Char(string='Destination (City / Address)')
    incoterm_id = fields.Many2one('account.incoterms', string='Incoterm')

    # Carriage
    carrier = fields.Char(string='Carrier / Airline')
    vessel_flight = fields.Char(string='Vessel / Flight No.')
    bl_awb_number = fields.Char(string='B/L / AWB No.', copy=False)
    container_numbers = fields.Char(string='Container No(s).', copy=False)
    etd = fields.Date(string='ETD', tracking=True)
    eta = fields.Date(string='ETA', tracking=True)
    atd = fields.Date(string='Actual Departure')
    ata = fields.Date(string='Actual Arrival')

    # Cargo
    commodity = fields.Char(string='Commodity')
    cargo_description = fields.Text(string='Cargo Description')
    packages = fields.Integer(string='Packages')
    weight_kg = fields.Float(string='Gross Weight (kg)')
    volume_cbm = fields.Float(string='Volume (CBM)', digits=(16, 3))
    container_type = fields.Selection(CONTAINER_TYPES, string='Container Type')
    container_qty = fields.Integer(string='Containers', default=1)
    is_hazardous = fields.Boolean(string='Dangerous Goods')
    needs_customs = fields.Boolean(string='Customs Clearance')
    needs_insurance = fields.Boolean(string='Cargo Insurance')

    amount = fields.Monetary(
        string='Freight Charges', help='Before GST. On a container job, the total of its charges.',
        compute='_compute_amount', store=True, readonly=False,
    )

    event_ids = fields.One2many('freight.shipment.event', 'shipment_id', string='Tracking Events')
    invoice_ids = fields.One2many('account.move', 'freight_shipment_id', string='Invoices')
    # A container job is billed by lines of the customer's monthly invoice.
    job_invoice_line_ids = fields.One2many('account.move.line', 'freight_job_id', string='Invoice Lines')
    # The vendor's monthly bill paying it for the job.
    bill_line_ids = fields.One2many('account.move.line', 'freight_bill_job_id', string='Vendor Bill Lines')
    # Both computed as sudo: the freight team sees whether a shipment is
    # paid without needing access to Invoicing.
    invoice_count = fields.Integer(compute='_compute_invoice_count', compute_sudo=True)
    payment_state = fields.Selection(
        PAYMENT_STATES, string='Payment Status', compute='_compute_payment_state',
        store=True, index=True, tracking=True,
        help='From the confirmed invoices: paid once every one is paid (or in payment).',
    )

    # Container job: one leg of a container cycle (freight_container.py),
    # with what the driver needs at each end.
    cycle_id = fields.Many2one(
        'freight.container.cycle', string='Container Cycle', copy=False, readonly=True,
        ondelete='restrict', index='btree_not_null', tracking=True,
    )
    container_leg = fields.Selection(CONTAINER_LEGS, string='Job Type', copy=False, readonly=True)
    # The job type's name, for emails (their templates read fields only).
    container_leg_label = fields.Char(compute='_compute_container_leg_label')
    container_number = fields.Char(related='cycle_id.name', store=True, index=True)
    customer_ref = fields.Char(string='Customer Reference #')
    site_id = fields.Many2one('res.partner', string='Customer Site')
    # Pickup instructions
    last_free_day = fields.Date(
        string='Last Free Day', copy=False, compute='_compute_last_free_day', store=True, readonly=False,
        help='Last day before storage or detention charges. An empty return has its cycle\'s de-hire date.',
    )
    deadline_state = fields.Selection(
        [('due', 'Due'), ('warning', 'Due Soon')], string='Last Free Day Alert',
        compute='_compute_deadline_state', search='_search_deadline_state',
    )
    booking_rejection = fields.Text(
        string='Booking Rejected', copy=False, tracking=True,
        help='Why we rejected the customer\'s online booking: shown to them on the container in My Account.',
    )
    portal_requested_at = fields.Datetime(
        string='Requested Online', copy=False, readonly=True,
        help='Booked by the customer from My Account: confirm the booking.',
    )
    pickup_datetime = fields.Datetime(string='Pickup Date / Time', copy=False, tracking=True)
    pickup_shift = fields.Char(
        string='Shift', compute='_compute_pickup_shift', inverse='_inverse_pickup_shift',
        store=True, readonly=False, index=True, group_expand='_read_group_pickup_shift',
        help='Day shift 06:00-18:00, night shift 18:00-06:00, in the company\'s timezone. '
             'Moving a job to another shift moves its pickup: same time of day on a shift of the same '
             'kind, else 30 minutes after the shift starts. A booked job not picked up by the end of '
             'its shift moves to the next one.',
    )
    booking_number = fields.Char(string='Booking #', copy=False)
    entry_number = fields.Char(string='Entry #', copy=False)
    express_pin = fields.Char(string='Express PIN #', copy=False)
    random_number = fields.Char(string='Random #', copy=False)
    seal_number = fields.Char(string='Seal #', copy=False)
    release_number = fields.Char(string='Release #', copy=False)
    # Delivery instructions; the site's own as the default.
    site_hs_instructions = fields.Text(
        string='H&S Instructions', compute='_compute_site_instructions', store=True, readonly=False,
    )
    site_gate_code = fields.Char(
        string='Gate Code #', compute='_compute_site_instructions', store=True, readonly=False,
    )
    truck_direction = fields.Selection(
        [('forward', 'Drive Forward'), ('reverse', 'Reverse In')], string='Truck Direction',
    )
    door_direction = fields.Selection(
        [('rear', 'Doors Rear'), ('forward', 'Doors Forward')], string='Door Direction',
    )
    grid_location = fields.Char(string='Grid Location')
    delivery_instructions = fields.Text(string='Delivery Instructions')
    # Its charges, billed on the customer's monthly invoice.
    charge_line_ids = fields.One2many('freight.shipment.charge', 'shipment_id', string='Charges', copy=False)
    rate_card_id = fields.Many2one(
        'freight.rate.card', string='Rate Card', compute='_compute_rate_card_id',
        help="The vendor's rate card, else the master one. The master card's rows say which charges a job "
             "has; a row the vendor has no price for costs the master card's.",
    )
    markup_percent = fields.Float(
        string='Markup %', compute='_compute_rate_card_id', digits=(16, 2),
        help="The rate card's markup: added on the vendor's price to make the customer price.",
    )
    # Who does the job: the customer's vendor, or the vendor that took it.
    # Its rates price the job.
    vendor_id = fields.Many2one(
        'res.partner', string='Vendor', domain=[('freight_vendor', '=', True)], tracking=True, copy=False,
        compute='_compute_vendor_id', store=True, readonly=False, precompute=True, index='btree_not_null',
        help="Does the job, at its rates: the customer's vendor, else any vendor that takes it. Empty: "
             "priced on the master rate card.",
    )
    # Offered to every vendor in My Account > Jobs (a free customer's job, or
    # one its vendor handed back): the first to take it does it.
    vendor_offered = fields.Boolean(
        string='Offered to Vendors', copy=False, tracking=True,
        compute='_compute_vendor_offered', store=True, readonly=False,
        help='Shown to every vendor in My Account > Jobs: the first to take it does it, at its rates. Offered '
             'by itself when a job with no vendor is booked; ends once the job has a vendor or a driver.',
    )
    vendor_changed_charges = fields.Boolean(
        string='Vendor Changed Charges', copy=False, readonly=True, tracking=True,
        help='The vendor changed its prices or added extras from My Account: the customer pays them plus '
             'the markup. Check them on the monthly invoice.',
    )
    cost_total = fields.Monetary(
        string='Vendor Cost', compute='_compute_cost_total', store=True,
        help="What the job's charges cost at the vendor's prices.",
    )
    margin = fields.Monetary(
        string='Margin', compute='_compute_cost_total', store=True,
        help='The charges to the customer less their vendor cost (before FAF and congestion).',
    )
    has_missing_rate = fields.Boolean(compute='_compute_has_missing_rate')
    zone_id = fields.Many2one(
        related='site_id.freight_zone_id', string='Zone',
        help="The customer site's zone, from its postcode: its zone surcharge.",
    )
    # Dispatch: who moves the container, with what, and when it was done.
    driver_id = fields.Many2one(
        'res.partner', string='Driver', tracking=True, copy=False, index='btree_not_null',
        domain=[('freight_driver', '=', True)], group_expand='_read_group_driver_ids',
    )
    truck_id = fields.Many2one(
        'fleet.vehicle', string='Truck', tracking=True, copy=False,
        compute='_compute_vehicles', store=True, readonly=False,
        domain="[('freight_role', '=', 'truck'), ('company_id', 'in', (company_id, False))]",
        help="The driver's truck in Fleet, unless another is chosen.",
    )
    trailer_id = fields.Many2one(
        'fleet.vehicle', string='Trailer', tracking=True, copy=False,
        compute='_compute_vehicles', store=True, readonly=False,
        domain="[('freight_role', '=', 'trailer'), ('company_id', 'in', (company_id, False))]",
        help="The driver's trailer in Fleet, unless another is chosen.",
    )
    driver_assigned_at = fields.Datetime(
        string='Dispatched At', copy=False, compute='_compute_driver_assigned_at', store=True,
    )
    driver_accepted_at = fields.Datetime(
        string='Accepted At', copy=False, tracking=True,
        compute='_compute_driver_accepted_at', store=True, readonly=False,
        help='When the driver accepted the job in My Jobs (or picked it up). Dispatched to '
             'another driver, the job waits for theirs.',
    )
    # Offered to every driver in My Jobs (v14 broadcast orders): the first to
    # take it is dispatched to it.
    broadcast = fields.Boolean(
        string='Offered to Drivers', copy=False, tracking=True,
        compute='_compute_broadcast', store=True, readonly=False,
        help='Shown to every driver in My Jobs > Offered: the first to take it gets it. '
             'Ends once the job has a driver.',
    )
    driver_instructions = fields.Text(
        string='Driver Instructions', copy=False,
        help='From the vendor (or us) to the driver, shown on the job in My Jobs.',
    )
    rejection_ids = fields.One2many('freight.job.rejection', 'job_id', string='Rejections')
    # Cash on delivery (v14 Cash Wallet): the office asks the driver to collect
    # cash, the driver enters what they collected on delivery and holds it
    # until they hand it in, received as a customer payment.
    cash_to_collect = fields.Monetary(
        string='Cash to Collect', copy=False, tracking=True,
        help='Cash the driver collects from the customer on this job, shown to them in My Jobs.',
    )
    cash_collected = fields.Monetary(
        string='Cash Collected', copy=False, tracking=True,
        help='Entered by the driver on delivery; held by them until handed in to the office.',
    )
    cash_payment_id = fields.Many2one(
        'account.payment', string='Cash Receipt', copy=False, readonly=True, index='btree_not_null',
        help='The customer payment made when the driver handed the cash in.',
    )
    cash_state = fields.Selection(
        [('with_driver', 'With Driver'), ('received', 'Received')], string='Cash',
        compute='_compute_cash_state', store=True, index=True,
    )
    actual_pickup_datetime = fields.Datetime(
        string='Picked Up At', copy=False, help='Set when the job goes In Transit, unless entered.',
    )
    actual_delivery_datetime = fields.Datetime(
        string='Delivered At', copy=False, help='Set when the job is delivered, unless entered.',
    )
    # Proof of delivery: who took the container at the site, signed on the
    # driver's phone (My Jobs), printed on the job docket.
    pod_name = fields.Char(string='Received By', copy=False, tracking=True)
    pod_signature = fields.Binary(string='Signature', copy=False, attachment=True)
    pod_signed_at = fields.Datetime(string='Signed At', copy=False)

    _tracking_number_uniq = models.Constraint(
        'UNIQUE(tracking_number)', 'Tracking numbers must be unique.',
    )

    @api.depends('cycle_id', 'charge_line_ids.price_subtotal')
    def _compute_amount(self):
        # Other shipments keep the amount the agent or the quote gave them:
        # left unassigned here, it stays as it is.
        for job in self.filtered('cycle_id'):
            job.amount = sum(job.charge_line_ids.mapped('price_subtotal'))

    @api.depends('amount', 'is_international', 'currency_id', 'company_id', 'charge_line_ids.price_tax')
    def _compute_freight_amounts(self):
        # A container job's GST is its charges', each with its product's taxes.
        jobs = self.filtered('cycle_id')
        super(FreightShipment, self - jobs)._compute_freight_amounts()
        for job in jobs:
            job.amount_tax = sum(job.charge_line_ids.mapped('price_tax'))
            job.amount_total = job.amount + job.amount_tax

    @api.depends('vendor_id', 'company_id')
    def _compute_rate_card_id(self):
        for shipment in self:
            master, vendor_card, markup = shipment._pricing()
            shipment.rate_card_id = vendor_card or master
            shipment.markup_percent = markup

    @api.depends('partner_id')
    def _compute_vendor_id(self):
        # Only when the customer changes: a vendor the customer gets later
        # does not take over the jobs it already has.
        for shipment in self:
            shipment.vendor_id = shipment.partner_id.commercial_partner_id.freight_vendor_id

    @api.depends('cycle_id', 'amount', 'charge_line_ids.cost_subtotal')
    def _compute_cost_total(self):
        for shipment in self:
            cost = sum(shipment.charge_line_ids.mapped('cost_subtotal')) if shipment.cycle_id else 0.0
            shipment.cost_total = cost
            shipment.margin = shipment.amount - cost if shipment.cycle_id else 0.0

    @api.depends('charge_line_ids.auto_key', 'charge_line_ids.price_unit', 'site_id.freight_zone_id.not_serviced')
    def _compute_has_missing_rate(self):
        """No price for the move itself, or a site in a zone not serviced
        (a job there needs a quote)."""
        for shipment in self:
            shipment.has_missing_rate = bool(shipment.cycle_id) and (
                shipment.site_id.freight_zone_id.not_serviced
                or any(charge.auto_key == 'cartage' and not charge.price_unit for charge in shipment.charge_line_ids)
            )

    @api.depends('cycle_id.dehire_date', 'container_leg')
    def _compute_last_free_day(self):
        # Other jobs keep the day entered on them.
        for job in self.filtered(lambda s: s.container_leg == 'empty_return'):
            job.last_free_day = job.cycle_id.dehire_date

    @api.depends('last_free_day', 'state')
    @api.depends_context('tz')
    def _compute_deadline_state(self):
        today = fields.Date.context_today(self)
        soon = today + timedelta(days=LAST_FREE_DAY_WARNING_DAYS)
        for job in self:
            day = job.last_free_day if job.state in _DEADLINE_STATES else False
            job.deadline_state = day and ('due' if day <= today else 'warning' if day <= soon else False)

    def _search_deadline_state(self, operator, value):
        if operator != 'in':
            return NotImplemented
        today = fields.Date.context_today(self)
        soon = today + timedelta(days=LAST_FREE_DAY_WARNING_DAYS)
        alerts = Domain.FALSE
        if 'due' in value:
            alerts |= Domain('last_free_day', '<=', today)
        if 'warning' in value:
            alerts |= Domain('last_free_day', '>', today) & Domain('last_free_day', '<=', soon)
        return Domain('state', 'in', _DEADLINE_STATES) & alerts

    def _request_online(self):
        """Booked by the customer from My Account: marked as a request, then
        booked at once (and offered to the vendors) when the company accepts
        online bookings by itself, the customer is not marked Check Bookings
        and a rate prices the job; else the freight agent accepts or rejects
        it."""
        self.write({'portal_requested_at': fields.Datetime.now(), 'booking_rejection': False})
        for job in self:
            customer = job.partner_id.commercial_partner_id
            if (job.company_id.freight_auto_accept_bookings and not customer.freight_check_bookings
                    and not job.has_missing_rate):
                job.message_post(body=_('Booked online by %s and accepted automatically.', self.env.user.name))
                job.action_book()
                continue
            job.message_post(body=_('Booking requested online by %s: accept or reject it.', self.env.user.name))
            if job.user_id:
                note = _('Container %s, booked online by the customer.', job.container_number)
                if job.has_missing_rate:
                    note += ' ' + _('No rate prices it (or its site is in a zone not serviced): price it first.')
                job.activity_schedule(
                    'aveenix_freight.mail_activity_type_freight_booking', user_id=job.user_id.id, note=note)

    def _is_second_move(self):
        """The second job of a both-legs cycle, which the customer books when
        the container is ready."""
        self.ensure_one()
        return self.cycle_id.legs == 'both' and self == self.cycle_id.second_job_id

    def action_reject_booking(self):
        """Reject Booking: the customer's online booking, saying why."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Reject Booking'),
            'res_model': 'freight.booking.reject',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_job_id': self.id},
        }

    def _reject_booking(self, reason):
        """The customer's online booking is turned down, saying why (they see
        it on the container and are told): a new container's job cancels its
        cycle; a second move waits to be booked again."""
        reason = (reason or '').strip()
        if not reason:
            raise UserError(_('Say why the booking is rejected.'))
        for job in self:
            if job.state != 'draft' or not job.portal_requested_at:
                raise UserError(_('%s is not a booking waiting to be accepted.', job.name))
            job.write({'booking_rejection': reason, 'portal_requested_at': False})
            if job._is_second_move():
                job.cycle_id.site_state = 'packing' if job.cycle_id.cycle_type == 'export' else 'devanning'
            else:
                job.cycle_id.action_cancel()
            job.activity_feedback(['aveenix_freight.mail_activity_type_freight_booking'])
            job.message_post(
                body=_('Your booking of container %(container)s is rejected: %(reason)s',
                       container=job.container_number, reason=reason),
                partner_ids=job.partner_id.commercial_partner_id.ids,
                message_type='comment', subtype_xmlid='mail.mt_comment')

    def _customer_can_change(self):
        """The customer changes or cancels its job from My Account until it
        is picked up: a booking waiting to be accepted, or a booked job."""
        self.ensure_one()
        return self.cycle_id.state == 'open' and (
            self.state == 'booked' or (self.state == 'draft' and bool(self.portal_requested_at)))

    def _customer_update(self, vals):
        """The customer's new job details (pickup time, references, weight,
        instructions...); the agent and the job's vendor see what changed
        (a weight or DG change prices the job again)."""
        self.ensure_one()
        if not self._customer_can_change():
            raise UserError(_('%s can no longer be changed online.', self.name))
        changed = {name: value for name, value in vals.items() if (self[name] or False) != (value or False)}
        if not changed:
            return changed
        self.write(changed)
        labels = ', '.join(self._fields[name]._description_string(self.env) for name in changed)
        self.message_post(
            body=_('Changed by the customer online: %s.', labels),
            partner_ids=self.user_id.partner_id.ids if self.state == 'booked' else [],
            subtype_xmlid='mail.mt_note')
        if self.state == 'booked':
            self._email_change(self.vendor_id, self.driver_id, _('The customer changed: %s.', labels))
        return changed

    def _customer_cancel(self):
        """The customer cancels its job before it is picked up: a new
        container's job cancels the cycle; a second move goes back to be
        booked when the container is ready. The agent is told, and the
        vendor no longer has the job to do."""
        self.ensure_one()
        if not self._customer_can_change():
            raise UserError(_('%s can no longer be cancelled online.', self.name))
        cycle = self.cycle_id
        # Who had it to do, told before it goes.
        runner = (self.driver_id or self.vendor_id) if self.state == 'booked' else self.env['res.partner']
        vendor, driver = (self.vendor_id, self.driver_id) if self.state == 'booked' else (runner, runner)
        if self._is_second_move():
            self.write({'state': 'draft', 'portal_requested_at': False, 'driver_id': False,
                        'broadcast': False, 'vendor_offered': False})
            cycle.site_state = 'packing' if cycle.cycle_type == 'export' else 'devanning'
        else:
            cycle.action_cancel()
        self.activity_feedback(['aveenix_freight.mail_activity_type_freight_booking'])
        body = _('Cancelled by the customer online.')
        if runner:
            body += ' ' + _('%s had it to do: check they know.', runner.name)
        self.message_post(body=body, partner_ids=self.user_id.partner_id.ids, subtype_xmlid='mail.mt_note')
        self._email_change(vendor, driver, _('The customer cancelled this job.'))

    @api.depends('driver_id')
    def _compute_vehicles(self):
        """The truck and trailer the driver has in Fleet; none without a driver."""
        vehicles = self.env['fleet.vehicle'].search([
            ('driver_id', 'in', self.driver_id.ids), ('freight_role', '!=', False),
        ]) if self.driver_id else self.env['fleet.vehicle']
        for job in self:
            theirs = vehicles.filtered(lambda v: v.driver_id == job.driver_id and (
                not v.company_id or v.company_id == job.company_id))
            job.truck_id = theirs.filtered(lambda v: v.freight_role == 'truck')[:1]
            job.trailer_id = theirs.filtered(lambda v: v.freight_role == 'trailer')[:1]

    def _shift_tz(self):
        """Shifts are kept in the company's timezone (else the user's)."""
        return pytz.timezone((self.company_id[:1] or self.env.company)._get_company_tz())

    @api.depends('pickup_datetime', 'company_id.partner_id.tz')
    def _compute_pickup_shift(self):
        for job in self:
            if job.pickup_datetime:
                local = pytz.utc.localize(job.pickup_datetime).astimezone(job._shift_tz()).replace(tzinfo=None)
                job.pickup_shift = shift_key(*_shift_of(local))
            else:
                job.pickup_shift = False

    def _inverse_pickup_shift(self):
        """Move the pickup into the shift given, e.g. a card dragged on the shift board."""
        for job in self:
            if not job.pickup_shift:
                job.pickup_datetime = False
                continue
            target = _parse_shift_key(job.pickup_shift)
            if not target:
                raise ValidationError(_('"%s" is not a shift.', job.pickup_shift))
            tz = job._shift_tz()
            offset = SHIFT_MOVE_DELAY
            if job.pickup_datetime:
                local = pytz.utc.localize(job.pickup_datetime).astimezone(tz).replace(tzinfo=None)
                current = _shift_of(local)
                if current == target:
                    continue
                if current[1] == target[1]:
                    offset = local - _shift_start(*current)
            job.pickup_datetime = tz.localize(_shift_start(*target) + offset).astimezone(pytz.utc).replace(tzinfo=None)

    @api.model
    def _read_group_pickup_shift(self, shifts, domain):
        """On the dispatch boards, the shift on now and the next ones too, to
        drop jobs in."""
        if not self.env.context.get('freight_dispatch_board'):
            return shifts
        now = pytz.utc.localize(fields.Datetime.now()).astimezone(self._shift_tz()).replace(tzinfo=None)
        shift = _shift_of(now)
        upcoming = []
        for _i in range(SHIFT_BOARD_AHEAD + 1):
            upcoming.append(shift_key(*shift))
            shift = _next_shift(*shift)
        return sorted(set(shifts) | set(upcoming))

    @api.model
    def _cron_move_lapsed_jobs(self):
        """A container job booked and not picked up by the end of its shift
        moves to the shift on now, 30 minutes after it started (the v14
        dashboard's 06:00 and 18:00 move)."""
        now = fields.Datetime.now()
        jobs = self.search([('cycle_id', '!=', False), ('state', '=', 'booked'), ('pickup_datetime', '<=', now)])
        for company_jobs in jobs.grouped('company_id').values():
            tz = company_jobs[:1]._shift_tz()
            local_now = pytz.utc.localize(now).astimezone(tz).replace(tzinfo=None)
            start = tz.localize(_shift_start(*_shift_of(local_now))).astimezone(pytz.utc).replace(tzinfo=None)
            lapsed = company_jobs.filtered(lambda job: job.pickup_datetime <= start)
            if lapsed:
                lapsed.pickup_datetime = start + SHIFT_MOVE_DELAY

    @api.depends('cash_collected', 'cash_payment_id.state')
    def _compute_cash_state(self):
        for job in self:
            if job.cash_payment_id and job.cash_payment_id.state not in ('canceled', 'rejected'):
                job.cash_state = 'received'
            else:
                job.cash_state = 'with_driver' if job.cash_collected > 0 else False

    @api.depends('driver_id')
    def _compute_driver_assigned_at(self):
        now = fields.Datetime.now()
        for job in self:
            job.driver_assigned_at = now if job.driver_id else False

    @api.depends('driver_id')
    def _compute_driver_accepted_at(self):
        self.driver_accepted_at = False

    @api.depends('driver_id')
    def _compute_broadcast(self):
        # Jobs with no driver stay offered or not, as they are.
        self.filtered('driver_id').broadcast = False

    @api.depends('container_leg')
    def _compute_container_leg_label(self):
        labels = dict(self._fields['container_leg']._description_selection(self.env))
        for job in self:
            job.container_leg_label = labels.get(job.container_leg, '')

    @api.depends('vendor_id', 'driver_id')
    def _compute_vendor_offered(self):
        # Jobs with no vendor or driver stay offered or not, as they are.
        self.filtered(lambda job: job.vendor_id or job.driver_id).vendor_offered = False

    @api.model
    def _read_group_driver_ids(self, drivers, domain):
        """On the dispatch board, a column for each of our drivers, free ones
        too (vendors' drivers only with jobs: their vendor dispatches them)."""
        if not self.env.context.get('freight_dispatch_board'):
            return drivers
        return drivers | drivers.search([
            ('freight_driver', '=', True), ('commercial_partner_id.freight_vendor', '=', False)])

    @api.depends('invoice_ids', 'job_invoice_line_ids.move_id')
    def _compute_invoice_count(self):
        for shipment in self:
            shipment.invoice_count = len(shipment._invoices())

    @api.depends('invoice_ids.state', 'invoice_ids.payment_state',
                 'job_invoice_line_ids.move_id.state', 'job_invoice_line_ids.move_id.payment_state')
    def _compute_payment_state(self):
        for shipment in self:
            # Drafts are not billed yet, and a reversed invoice no longer is.
            invoices = shipment._invoices().filtered(
                lambda m: m.state == 'posted' and m.payment_state != 'reversed')
            states = set(invoices.mapped('payment_state'))
            if not invoices:
                shipment.payment_state = 'none'
            elif states <= {'paid', 'in_payment', 'invoicing_legacy'}:
                shipment.payment_state = 'paid'
            elif states & {'paid', 'in_payment', 'partial'}:
                shipment.payment_state = 'partial'
            else:
                shipment.payment_state = 'not_paid'

    def _compute_access_url(self):
        super()._compute_access_url()
        for shipment in self:
            shipment.access_url = '/my/freight/shipments/%s' % shipment.id

    @api.depends('site_id')
    def _compute_site_instructions(self):
        for shipment in self:
            shipment.site_hs_instructions = shipment.site_id.freight_hs_instructions
            shipment.site_gate_code = shipment.site_id.freight_gate_code

    @api.onchange('site_id')
    def _onchange_site_id_route(self):
        """Keep the customer's end of a container job's route on its site."""
        if self.container_leg:
            end = 'destination_address' if self.container_leg in _SITE_IS_DESTINATION else 'origin_address'
            self[end] = site_address(self.site_id)

    @api.constrains('cycle_id', 'container_leg', 'state')
    def _check_container_job(self):
        for shipment in self:
            if bool(shipment.cycle_id) != bool(shipment.container_leg):
                raise ValidationError(_('A container job has both its cycle and its job type.'))
        self.cycle_id._check_jobs()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', _('New')) == _('New'):
                vals['name'] = self.env['ir.sequence'].next_by_code('freight.shipment') or _('New')
        shipments = super().create(vals_list)
        shipments._update_charges()
        return shipments

    def write(self, vals):
        res = super().write(vals)
        if any(field in vals for field in _PRICING_FIELDS):
            self._update_charges()
        jobs = self.filtered('cycle_id')
        if 'state' in vals:
            # Every status change becomes a milestone on the customer's
            # tracker, so the timeline never lags behind the backend.
            self._log_status_event(vals['state'])
            self._stamp_dispatch_times(vals['state'])
            if vals['state'] == 'delivered':
                self.cycle_id._on_job_delivered()
                jobs._email_customer('aveenix_freight.mail_template_freight_job_delivered')
            elif vals['state'] == 'booked':
                self._offer_to_vendors()
                # Accepted: no longer a booking to accept or reject.
                self.activity_feedback(['aveenix_freight.mail_activity_type_freight_booking'])
                jobs._email_customer('aveenix_freight.mail_template_freight_job_booked')
                jobs.filtered('vendor_id')._email_vendor_new()
                jobs.filtered('driver_id')._email_driver()
                return res
        # A vendor given a booked job (not one it took), a driver dispatched.
        booked = jobs.filtered(lambda job: job.state in DISPATCH_STATES)
        if vals.get('vendor_id') and not self.env.context.get('freight_taken'):
            booked.filtered(lambda job: job.state == 'booked')._email_vendor_new()
        if vals.get('driver_id') and not self.env.context.get('freight_taken'):
            booked._email_driver()
        return res

    def _stamp_dispatch_times(self, state):
        """A container job records when it was picked up (In Transit) and
        delivered, unless those times were entered (e.g. a job cleared after
        the fact)."""
        field = {'in_transit': 'actual_pickup_datetime', 'delivered': 'actual_delivery_datetime'}.get(state)
        if field:
            self.filtered(lambda s: s.cycle_id and not s[field])[field] = fields.Datetime.now()

    def _log_status_event(self, state):
        location_for = {
            'booked': lambda s: s.origin_port_id,
            'picked_up': lambda s: s.origin_port_id,
            'in_transit': lambda s: s.origin_port_id,
            'arrived': lambda s: s.destination_port_id,
            'customs': lambda s: s.destination_port_id,
            'out_for_delivery': lambda s: s.destination_port_id,
        }
        label = dict(SHIPMENT_STATES)[state]
        events = []
        for shipment in self:
            if state == 'draft':
                continue
            port = location_for.get(state, lambda s: s.browse())(shipment)
            location = port.display_name if port else (
                shipment.destination_address if state == 'delivered' else ''
            )
            events.append({
                'shipment_id': shipment.id,
                'status': state,
                'location': location or '',
                'description': _('Shipment status: %s', label),
            })
        if events:
            self.env['freight.shipment.event'].create(events)

    # ── Workflow buttons ─────────────────────────────────────────────────

    def action_book(self):
        self.state = 'booked'
        self._invoice_on_booking()

    def action_pick_up(self):
        self.state = 'picked_up'

    def action_depart(self):
        self.write({'state': 'in_transit', 'atd': fields.Date.context_today(self)})

    def action_arrive(self):
        self.write({'state': 'arrived', 'ata': fields.Date.context_today(self)})

    def action_customs(self):
        self.state = 'customs'

    def action_out_for_delivery(self):
        self.state = 'out_for_delivery'

    def action_deliver(self):
        self.state = 'delivered'

    def action_cancel(self):
        self.state = 'cancelled'

    def action_reset_draft(self):
        self.state = 'draft'

    # ── Dispatch ─────────────────────────────────────────────────────────

    def action_mark_delivered(self):
        """Mark Delivered, from the dispatch list: container jobs booked or
        on the road, e.g. cleared at the end of the day. A delivery time
        entered first is kept."""
        not_open = self.filtered(lambda s: not s.cycle_id or s.state not in DISPATCH_STATES)
        if not_open:
            raise UserError(_(
                'Only booked or moving container jobs can be marked delivered: %s.',
                ', '.join(not_open.mapped('name'))))
        self.action_deliver()

    def action_confirm_bookings(self):
        """Confirm Booking, for draft container jobs selected together (v14
        Confirm Orders): second legs and online booking requests."""
        not_draft = self.filtered(lambda s: not s.cycle_id or s.state != 'draft')
        if not_draft:
            raise UserError(_(
                'Only draft container jobs can be confirmed together: %s.', ', '.join(not_draft.mapped('name'))))
        self.action_book()

    def action_job_details_xlsx(self):
        """Job Details (Excel), from container jobs selected in a list (v14
        Job Details Report): their charges, before or without an invoice."""
        jobs = self.filtered('cycle_id').sorted(
            lambda job: (job.actual_delivery_datetime or job.pickup_datetime or job.create_date, job.id))
        if not jobs:
            raise UserError(_('Select container jobs.'))
        report = self.env['freight.job.details'].create({
            'file': base64.b64encode(jobs._job_details_xlsx()),
            'filename': _('Job Details %s.xlsx', fields.Date.context_today(self)),
        })
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/freight.job.details/%s/file/%s?download=true' % (report.id, quote(report.filename)),
            'target': 'download',
        }

    def _job_details_xlsx(self):
        customers = self.partner_id.commercial_partner_id
        days = [job.actual_delivery_datetime or job.pickup_datetime for job in self]
        days = sorted(fields.Datetime.context_timestamp(self, day).date() for day in days if day)
        rows = [
            (job, charge.name, charge.quantity, charge.price_unit, charge.price_subtotal)
            for job in self for charge in job.charge_line_ids
        ]
        untaxed = sum(self.charge_line_ids.mapped('price_subtotal'))
        tax = sum(self.charge_line_ids.mapped('price_tax'))
        return job_details_xlsx(
            self.env,
            [_('Container Jobs (%s)', len(self)),
             customers.name if len(customers) == 1 else _('%s customers', len(customers)),
             ' – '.join(format_date(self.env, day) for day in dict.fromkeys([days[0], days[-1]])) if days else '',
             _('FAF and congestion are added on the monthly invoice.')],
            rows,
            [(_('Untaxed'), untaxed), (_('GST'), tax), (_('Total'), untaxed + tax)],
        )

    def action_offer_to_drivers(self):
        """Offer to All Drivers: booked container jobs with no driver, shown
        to every driver in My Jobs until one takes it."""
        not_open = self.filtered(lambda s: not s.cycle_id or s.state != 'booked' or s.driver_id)
        if not_open:
            raise UserError(_(
                'Only booked container jobs with no driver can be offered to drivers: %s.',
                ', '.join(not_open.mapped('name'))))
        self.broadcast = True

    def _driver_step(self, step, reason=None, cash=None):
        """Accept, Reject, Picked Up or Delivered (with the cash collected,
        when asked to), by the job's driver from My Account (run as sudo once
        the portal checked the job is theirs)."""
        self.ensure_one()
        if self.state not in DRIVER_STEPS.get(step, ()) or (step == 'accept' and self.driver_accepted_at):
            raise UserError(_('%(job)s is %(state)s now.', job=self.name, state=dict(SHIPMENT_STATES)[self.state]))
        if step == 'accept':
            self.driver_accepted_at = fields.Datetime.now()
        elif step == 'reject':
            self._driver_reject(reason)
        elif step == 'picked_up':
            # Picking it up is accepting it.
            if not self.driver_accepted_at:
                self.driver_accepted_at = fields.Datetime.now()
            self.action_depart()
        else:
            if self.cash_to_collect:
                self._driver_cash(cash)
            self.action_deliver()

    def _driver_cash(self, cash):
        """The cash the driver collected on delivery; another amount than
        asked is noted for the agent to check."""
        if cash is None or cash < 0:
            raise ValidationError(_('Enter the cash you collected (0 if none).'))
        self.cash_collected = cash
        if self.currency_id.compare_amounts(cash, self.cash_to_collect):
            note = _('Cash collected: %(collected)s of the %(asked)s asked.',
                     collected=format_amount(self.env, cash, self.currency_id),
                     asked=format_amount(self.env, self.cash_to_collect, self.currency_id))
            self.message_post(body=note, subtype_xmlid='mail.mt_note')
            if self.user_id:
                self.activity_schedule('mail.mail_activity_data_todo', user_id=self.user_id.id,
                                       summary=_('Check the cash collected'), note=note)

    def action_receive_cash(self):
        """Receive Cash, from the Cash Wallet: the cash drivers hand in."""
        return {
            'type': 'ir.actions.act_window',
            'name': _('Receive Cash'),
            'res_model': 'freight.cash.receipt',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_job_ids': self.ids},
        }

    def _driver_reject(self, reason):
        """The driver turns the job down: it goes back to the office without
        a driver, the rejection kept, and its agent is asked to dispatch it."""
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('Say why you cannot take this job.'))
        driver = self.driver_id
        self.env['freight.job.rejection'].create({
            'job_id': self.id, 'driver_id': driver.id, 'assigned_at': self.driver_assigned_at, 'reason': reason,
        })
        self.driver_id = False
        if self.vendor_id:
            # The vendor dispatched them: back to it, in My Account > Jobs.
            self.message_post(body=_('Rejected by %(driver)s: %(reason)s. Back to %(vendor)s to dispatch.',
                                     driver=driver.name, reason=reason, vendor=self.vendor_id.name),
                              subtype_xmlid='mail.mt_note')
            return
        self.message_post(body=_('Rejected by %(driver)s: %(reason)s', driver=driver.name, reason=reason),
                          subtype_xmlid='mail.mt_note')
        if self.user_id:
            self.activity_schedule(
                'mail.mail_activity_data_todo', user_id=self.user_id.id,
                summary=_('Dispatch again: rejected by %s', driver.name), note=reason)

    def _driver_take(self, driver):
        """A driver takes an offered job from My Account (as sudo): theirs,
        accepted, unless another driver was quicker."""
        self.ensure_one()
        if not (self.broadcast and self.state == 'booked' and not self.driver_id):
            raise UserError(_('%s is no longer offered.', self.name))
        self.with_context(freight_taken=True).write({'driver_id': driver.id, 'driver_accepted_at': fields.Datetime.now()})

    # ── Vendors (My Account > Jobs) ──────────────────────────────────────
    # A vendor's people run its jobs from My Account: they take the jobs
    # offered to every vendor, dispatch their own drivers, trucks and
    # trailers, set their prices and extras, or hand a job back. The portal
    # checks the job is theirs, then calls these as sudo.

    def _offer_to_vendors(self):
        """Booked container jobs with no vendor or driver go to every vendor,
        if there are any: the first to take one does it."""
        jobs = self.filtered(lambda job: job.cycle_id and job.state == 'booked' and not job.vendor_offered
                             and not job.vendor_id and not job.driver_id)
        if jobs and self.env['res.partner'].sudo().search_count([('freight_vendor', '=', True)], limit=1):
            jobs.vendor_offered = True
            jobs._email_vendors_offer()

    def action_offer_to_vendors(self):
        """Offer to Vendors: booked container jobs with no vendor or driver,
        shown to every vendor until one takes it."""
        not_open = self.filtered(lambda s: not s.cycle_id or s.state != 'booked' or s.vendor_id or s.driver_id)
        if not_open:
            raise UserError(_(
                'Only booked container jobs with no vendor or driver can be offered to vendors: %s.',
                ', '.join(not_open.mapped('name'))))
        self.vendor_offered = True
        self._email_vendors_offer()

    def _vendor_take(self, vendor):
        """A vendor takes an offered job: it does it, at its rates (the job
        is priced again), unless another vendor was quicker."""
        self.ensure_one()
        if not (self.vendor_offered and self.state == 'booked' and not self.vendor_id and not self.driver_id):
            raise UserError(_('%s is no longer offered.', self.name))
        self.with_context(freight_taken=True).vendor_id = vendor
        self.message_post(body=_('Taken by %s.', vendor.name), subtype_xmlid='mail.mt_note')

    def _vendor_reject(self, reason):
        """The vendor hands its job back, saying why: its prices, extras and
        driver go, and the job is offered to the other vendors (priced on
        the master rate card until one takes it); the agent is told."""
        self.ensure_one()
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError(_('Say why you cannot do this job.'))
        if self.state != 'booked':
            raise UserError(_('%(job)s is %(state)s now.', job=self.name, state=dict(SHIPMENT_STATES)[self.state]))
        vendor = self.vendor_id
        self.env['freight.job.rejection'].create({'job_id': self.id, 'vendor_id': vendor.id, 'reason': reason})
        charges = self.charge_line_ids.with_context(freight_pricing=True)
        charges.filtered('added_by_vendor').unlink()
        charges.exists().write({'cost_is_manual': False})
        vals = {'vendor_id': False, 'vendor_offered': True, 'vendor_changed_charges': False, 'broadcast': False}
        if self.driver_id._freight_driver_vendor() == vendor:
            vals['driver_id'] = False
        self.write(vals)
        self.message_post(
            body=_('Rejected by %(vendor)s: %(reason)s. Offered to the other vendors.',
                   vendor=vendor.name, reason=reason),
            partner_ids=self.user_id.partner_id.ids, subtype_xmlid='mail.mt_note')
        self._email_vendors_offer()

    def _vendor_dispatch(self, driver, truck=None, trailer=None, instructions=None, offer=False):
        """The vendor dispatches its job: one of its drivers, or offered to
        all of them (offer, with no driver); its truck and trailer, else the
        driver's; and its instructions to the driver."""
        self.ensure_one()
        vendor = self.vendor_id
        if self.state not in DISPATCH_STATES:
            raise UserError(_('%(job)s is %(state)s now.', job=self.name, state=dict(SHIPMENT_STATES)[self.state]))
        if driver and driver._freight_driver_vendor() != vendor:
            raise ValidationError(_('Choose one of your drivers.'))
        vehicles = (truck or self.env['fleet.vehicle']) | (trailer or self.env['fleet.vehicle'])
        if any(vehicle.freight_vendor_id != vendor for vehicle in vehicles):
            raise ValidationError(_('Choose your own trucks and trailers.'))
        vals = {'driver_instructions': instructions or False, 'broadcast': bool(offer and not driver)}
        if driver != self.driver_id:
            vals['driver_id'] = driver.id
        self.write(vals)
        # After the driver: theirs, unless chosen.
        if truck:
            self.truck_id = truck
        if trailer:
            self.trailer_id = trailer

    def _vendor_step(self, step, cash=None):
        """Picked Up or Delivered, by the vendor for its driver (one without
        My Account, or who did not press it)."""
        self.ensure_one()
        if step not in ('picked_up', 'delivered'):
            raise UserError(_('Unknown step.'))
        if not self.driver_id:
            raise ValidationError(_('Dispatch a driver first.'))
        self._driver_step(step, cash=cash)

    def _vendor_can_change_charges(self):
        """Until the job is billed (or cancelled)."""
        self.ensure_one()
        return self.state != 'cancelled' and not self._open_invoices() and not self._open_invoices('vendor')

    def _vendor_change_charges(self, costs=None, extra=None, remove=None):
        """The vendor's prices on its job, {charge: its price} (the customer
        pays it plus the markup); an extra (product, quantity, price or None
        for its rate); the extras it added and removes. Noted on the job,
        marked for us to check on the monthly invoice."""
        self.ensure_one()
        if not self._vendor_can_change_charges():
            raise UserError(_('%s is invoiced: its charges can no longer change.', self.name))
        currency = self.currency_id
        changes = []
        for charge, cost in (costs or {}).items():
            if charge.shipment_id != self or cost < 0:
                raise ValidationError(_('Prices are numbers, 0 or more.'))
            if currency.compare_amounts(cost, charge.cost_unit):
                changes.append(_('%(charge)s: %(old)s → %(new)s', charge=charge.name,
                                 old=format_amount(self.env, charge.cost_unit, currency),
                                 new=format_amount(self.env, cost, currency)))
                charge.cost_unit = cost
        for charge in remove or self.env['freight.shipment.charge']:
            if charge.shipment_id != self or not charge.added_by_vendor:
                raise ValidationError(_('You can only remove the extras you added.'))
            changes.append(_('%s removed', charge.name))
            charge.unlink()
        if extra:
            product, quantity, cost = extra
            if product.freight_charge_type != 'extra' or quantity <= 0 or (cost is not None and cost < 0):
                raise ValidationError(_('Choose an extra charge, a quantity above 0 and a price of 0 or more.'))
            charge = self.env['freight.shipment.charge'].create({
                'shipment_id': self.id, 'product_id': product.id, 'added_by_vendor': True,
            })
            charge.quantity = quantity
            if cost is not None:
                charge.cost_unit = cost
            changes.append(_('%(charge)s added: %(quantity)s × %(price)s', charge=charge.name,
                             quantity=quantity, price=format_amount(self.env, charge.cost_unit, currency)))
        if changes:
            self.vendor_changed_charges = True
            self.message_post(
                body=Markup('%s<ul>%s</ul>') % (
                    _('%s changed its charges:', self.vendor_id.name),
                    Markup().join(Markup('<li>%s</li>') % change for change in changes)),
                subtype_xmlid='mail.mt_note')
        return changes

    def _vendor_cost_estimate(self, vendor):
        """What the job would pay the vendor at its rates, as it would be
        priced once the vendor takes it: shown on an offered job."""
        self.ensure_one()
        Card = self.env['freight.rate.card'].sudo()
        master = Card._master(self.company_id)
        card = Card._for_vendor(vendor, self.company_id)
        pricing = (master, card, (card or master).markup_percent if (card or master) else 0.0)
        costs = [vals['cost_unit'] * vals['quantity'] for vals in self._auto_charges(pricing).values()]
        costs += [self._charge_values(charge.product_id, pricing=pricing)['cost_unit'] * charge.quantity
                  for charge in self.charge_line_ids if not charge.is_auto]
        return self.currency_id.round(sum(costs))

    # ── Emails to the customer, the vendors and the drivers ──────────────
    # From the job's templates, logged on the job as notes (followers are not
    # copied), in the light layout: each says where in My Account to look.

    def _email(self, template_xmlid, partners, **context):
        """Email partners from the job with one of its templates, rendered
        with the context given (the link to their page), its reports
        attached (the proof of delivery)."""
        partners = partners.filtered('email')
        if not partners or self.env.context.get('freight_no_email'):
            return
        template = self.env.ref(template_xmlid).sudo().with_context(**context)
        for job in self:
            values = template._generate_template(
                job.ids, ['subject', 'body_html', 'email_from', 'report_template_ids'])[job.id]
            job.message_post(
                body=values['body_html'], subject=values['subject'], email_from=values.get('email_from') or None,
                partner_ids=partners.ids,
                attachments=[(name, base64.b64decode(data)) for name, data in values.get('attachments', [])],
                message_type='comment', subtype_xmlid='mail.mt_note',
                email_layout_xmlid='mail.mail_notification_light')

    def _portal_link(self, path):
        self.ensure_one()
        return '%s%s' % (self.get_base_url(), path)

    def _email_customer(self, template_xmlid):
        """Booked, delivered (with the proof of delivery): to the customer."""
        for job in self:
            job._email(template_xmlid, job.partner_id.commercial_partner_id,
                       freight_link=job._portal_link('/my/freight/containers/%s' % job.cycle_id.id))

    def _email_vendor_new(self):
        """A new job for the vendor to dispatch."""
        for job in self:
            job._email('aveenix_freight.mail_template_freight_job_vendor_new', job.vendor_id,
                       freight_link=job._portal_link('/my/freight/vendor/jobs/%s' % job.id))

    def _email_vendors_offer(self):
        """A job offered to every vendor (but the ones that handed it back)."""
        vendors = self.env['res.partner'].sudo().search([('freight_vendor', '=', True)])
        for job in self.filtered('vendor_offered'):
            job._email('aveenix_freight.mail_template_freight_job_vendor_offer',
                       vendors - job.rejection_ids.vendor_id,
                       freight_link=job._portal_link('/my/freight/vendor/jobs/%s' % job.id))

    def _email_driver(self):
        """A job dispatched to the driver, with the instructions."""
        for job in self:
            job._email('aveenix_freight.mail_template_freight_job_dispatched', job.driver_id,
                       freight_link=job._portal_link('/my/freight/jobs/%s' % job.id))

    def _email_change(self, vendor, driver, change):
        """The customer changed or cancelled the job: its vendor and driver
        are told, each with the way to their page."""
        self.ensure_one()
        self._email('aveenix_freight.mail_template_freight_job_changed', vendor, freight_change=change,
                    freight_link=self._portal_link('/my/freight/vendor/jobs/%s' % self.id))
        self._email('aveenix_freight.mail_template_freight_job_changed', driver - vendor, freight_change=change,
                    freight_link=self._portal_link('/my/freight/jobs/%s' % self.id))

    # ── Proof of delivery ────────────────────────────────────────────────

    def _driver_pod(self, name, signature):
        """The driver's proof of delivery from My Jobs: who took the
        container and their signature (base64 PNG); the job is delivered
        with it, unless the driver still enters the cash collected."""
        self.ensure_one()
        name = (name or '').strip()[:64]
        if self.state not in DRIVER_STEPS['delivered']:
            raise UserError(_('%(job)s is %(state)s now.', job=self.name, state=dict(SHIPMENT_STATES)[self.state]))
        if not (name and signature):
            raise ValidationError(_('Ask who takes the container for their name and signature.'))
        self.write({'pod_name': name, 'pod_signature': signature, 'pod_signed_at': fields.Datetime.now()})
        self.message_post(body=_('Signed for by %s.', name), subtype_xmlid='mail.mt_note')
        if not self.cash_to_collect:
            self._driver_step('delivered')

    # ── Container job charges ────────────────────────────────────────────

    def _container_size(self):
        """'20' or '40', as the rate card prices it; False when not known."""
        self.ensure_one()
        return container_size(self.container_type)

    def _rating(self):
        """What a charge is matched on (product.product _freight_fits)."""
        self.ensure_one()
        return {
            'size': self._container_size(),
            'load': LEG_LOADS.get(self.container_leg),
            'move_type': 'one_way' if self.cycle_id.legs == 'single' else 'two_way',
            'port': self.origin_port_id or self.destination_port_id,
            'zone': self.site_id.freight_zone_id,
            'weight_kg': self.weight_kg,
            'dangerous_goods': self.is_hazardous,
        }

    def _pricing(self):
        """(master card, vendor card, markup %): the master card's rows say
        which charges the job has and price them when the vendor has no
        price (or the job no vendor); the customer pays the price plus the
        markup of the vendor's card, else the master's. Read as they stand
        now (rate_card_id shows them, but is not refreshed when a card is
        archived or made the master)."""
        self.ensure_one()
        Card = self.env['freight.rate.card'].sudo()
        master = Card._master(self.company_id)
        vendor_card = Card._for_vendor(self.vendor_id, self.company_id) if self.vendor_id else Card
        card = vendor_card or master
        return master, vendor_card, card.markup_percent if card else 0.0

    def _retail(self, cost, pricing=None):
        """The customer price of a vendor price: plus the markup."""
        self.ensure_one()
        markup = (pricing or self._pricing())[2]
        return self.currency_id.round(cost * (1 + markup / 100))

    def _charge_values(self, product, line=None, pricing=None):
        """Description, quantity, vendor price and customer price of a charge
        on this job. The vendor price is the vendor card's for the job's
        container size, else the master card's (`line`, the master row);
        the customer price adds the markup. A charge on neither card costs
        its product's cost and is sold at its sales price."""
        self.ensure_one()
        pricing = pricing or self._pricing()
        master, vendor_card, _markup = pricing
        size = self._container_size()
        Line = self.env['freight.rate.card.line']
        if line is None:
            line = master._line_for(product) if master else Line
        vendor_line = vendor_card._line_for(product) if vendor_card else Line
        cost = (vendor_line._price(size) if vendor_line else 0.0) or (line._price(size) if line else 0.0)
        if not cost:
            return {
                'name': product._freight_description(size if product.freight_charge_type == 'cartage' else False),
                'quantity': 1.0,
                'cost_unit': product.standard_price,
                'price_unit': product.lst_price,
            }
        return {
            'name': (line or vendor_line)._charge_description(size),
            'quantity': product._freight_quantity(self._rating()),
            'cost_unit': cost,
            'price_unit': self._retail(cost, pricing),
        }

    def _auto_charges(self, pricing=None):
        """The charges that follow from the job, by key: its cartage (the
        master card's cartage row that fits it most closely), and the
        surcharges and booking fees of the master card that apply to it by
        themselves (overweight, zone, dangerous goods, single leg, the VBS
        fees of its depot or port...)."""
        self.ensure_one()
        pricing = pricing or self._pricing()
        card = pricing[0]
        rating = self._rating()
        Line = self.env['freight.rate.card.line']
        cartage = card._cartage_line(rating) if card else Line
        product = cartage.product_id or self.env.ref('aveenix_freight.product_freight_cartage')
        charges = {'cartage': {'sequence': 1, 'product_id': product.id,
                               **self._charge_values(product, cartage, pricing)}}
        for line in card._auto_lines(rating) if card else Line:
            charges['charge:%s' % line.product_id.id] = {
                'sequence': 2 if line.charge_type == 'surcharge' else 3,
                'product_id': line.product_id.id,
                **self._charge_values(line.product_id, line, pricing),
            }
        return charges

    def _update_charges(self):
        """Price the charges of these container jobs: the ones that follow
        from the job (see _auto_charges) are added, priced or removed; the
        ones the agent added keep their description and quantity, and are
        priced again. A customer price set by hand stays as it is; a vendor
        price set by hand stays, the customer price following it."""
        Charge = self.env['freight.shipment.charge'].with_context(freight_pricing=True)
        for job in self.filtered(lambda s: s.cycle_id and s.state != 'cancelled'):
            pricing = job._pricing()
            wanted = job._auto_charges(pricing)
            for charge in job.charge_line_ids.with_context(freight_pricing=True):
                if charge.is_auto:
                    vals = wanted.pop(charge.auto_key, None)
                    if vals is None:
                        charge.unlink()
                        continue
                else:
                    vals = {key: value for key, value in job._charge_values(charge.product_id, pricing=pricing).items()
                            if key in ('cost_unit', 'price_unit')}
                if charge.price_is_manual:
                    continue
                if charge.cost_is_manual:
                    vals = dict(vals, cost_unit=charge.cost_unit, price_unit=job._retail(charge.cost_unit, pricing))
                charge.write(vals)
            Charge.create([
                {**vals, 'shipment_id': job.id, 'is_auto': True, 'auto_key': key}
                for key, vals in wanted.items()
            ])

    def action_update_charges(self):
        """Update Charges: price the job again, e.g. after its rates or markup changed."""
        self._update_charges()

    # ── Invoicing ────────────────────────────────────────────────────────

    def _invoice_on_booking(self):
        """Invoice the charges as soon as the shipment is booked, so the
        customer can pay any time from booking to delivery (prepaid or
        postpaid). As sudo: booking is the freight team's to do, and the
        invoice follows from it whether or not they work in Invoicing. If it
        cannot be made, the booking stands and the agent is told why."""
        # Container jobs are billed together on the customer's monthly invoice.
        for shipment in self.sudo().filtered(lambda s: s.amount > 0 and not s.cycle_id and not s._open_invoices()):
            try:
                with self.env.cr.savepoint():
                    invoice, sent = shipment._create_invoice()
            except UserError as error:
                problem = _('No invoice was created on booking: %s Fix it, then use Create Invoice.', error)
            else:
                if sent:
                    continue
                problem = _('Invoice %s is confirmed but not emailed: the customer has no email address.',
                            invoice._get_html_link())
            shipment.message_post(
                body=problem, partner_ids=shipment.user_id.partner_id.ids, subtype_xmlid='mail.mt_note')

    def _invoices(self):
        """The shipment's own invoices, or for a container job the monthly
        invoice billing its charges."""
        return self.invoice_ids | self.job_invoice_line_ids.move_id

    def _open_invoices(self, kind='customer'):
        """Invoices that still bill the customer (vendor bills that still pay
        the vendor, for kind 'vendor'): not cancelled or reversed."""
        moves = self._invoices() if kind == 'customer' else self.bill_line_ids.move_id
        return moves.filtered(lambda m: m.state != 'cancel' and m.payment_state != 'reversed')

    def _create_invoice(self):
        """Invoice the freight charges, once."""
        self.ensure_one()
        if self.amount <= 0:
            raise UserError(_('Set the freight charges on %s first.', self.name))
        if self._open_invoices():
            raise UserError(_('%s is already invoiced.', self.name))
        route = ' → '.join(filter(None, [
            self.origin_port_id.display_name or self.origin_address,
            self.destination_port_id.display_name or self.destination_address,
        ]))
        return self._invoice_charge(
            _('Freight charges %(ref)s (%(mode)s) %(route)s', ref=self.name, mode=self._mode_label(), route=route),
            self.amount,
        )

    def _invoice_charge(self, description, amount):
        """Bill one charge with the shipment's GST (as the quote showed it),
        confirm the invoice and email it: its "View Invoice" link opens it in
        the portal, to pay with the published payment providers (card,
        PayPal) through Odoo's own invoice payment flow. Used for the freight
        charges and for each extra charge. Returns the invoice and whether it
        was emailed (not when the customer has no email address)."""
        self.ensure_one()
        if self.cycle_id:
            raise UserError(_('%s is a container job: it is billed on the customer\'s monthly invoice.', self.name))
        fiscal_position = self._freight_fiscal_position()
        if self.is_international and not fiscal_position:
            raise UserError(_(
                '%s is international, so its GST is 0%%: choose the fiscal position for international '
                'freight in Invoicing > Configuration > Settings > Taxes first.', self.name))
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice',
            'partner_id': self.partner_id.id,
            'currency_id': self.currency_id.id,
            'company_id': self.company_id.id,
            'fiscal_position_id': fiscal_position.id,
            # The freight agent is the invoice's salesperson, so its emails
            # come from them, not from whoever triggered the booking.
            'invoice_user_id': (self.user_id or self.env.user).id,
            'invoice_origin': self.name,
            'freight_shipment_id': self.id,
            'invoice_line_ids': [Command.create({
                'product_id': self.env.ref('aveenix_freight.product_freight_charges').id,
                'name': description,
                'quantity': 1,
                'price_unit': amount,
                'tax_ids': [Command.set(self._freight_taxes().ids)],
            })],
        })
        invoice.action_post()
        if not invoice.partner_id.email:
            return invoice, False
        self.env['account.move.send']._generate_and_send_invoices(invoice, sending_methods={'email'})
        return invoice, True

    @api.model
    def _invoice_notification(self, invoice, sent, next_action=None):
        """The toast after a team member invoices from the shipment; then the
        form reloads (next_action closes the extra charge dialog instead,
        which reloads it too)."""
        if sent:
            message, kind = _('Invoice %(invoice)s sent to %(email)s.',
                              invoice=invoice.name, email=invoice.partner_id.email), 'success'
        else:
            message, kind = _('Invoice %(invoice)s is confirmed but not sent: %(customer)s has no email '
                              'address. Add one, then send it from the invoice.',
                              invoice=invoice.name, customer=invoice.partner_id.display_name), 'warning'
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'message': message,
                'type': kind,
                'sticky': kind == 'warning',
                # Shows the new invoice, the Invoices button and payment status.
                'next': next_action or {'type': 'ir.actions.client', 'tag': 'soft_reload'},
            },
        }

    def action_create_invoice(self):
        """Create Invoice, for a shipment that was not invoiced on booking."""
        self.ensure_one()
        return self._invoice_notification(*self._create_invoice())

    def action_add_extra_charge(self):
        """Add Extra Charge: customs, storage and the like, found after
        booking, billed on an invoice of their own."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Add Extra Charge'),
            'res_model': 'freight.extra.charge',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_shipment_id': self.id},
        }

    def action_view_invoices(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('aveenix_freight.action_freight_invoices')
        action['domain'] = [('id', 'in', self._invoices().ids)]
        return action

    def _get_form_action(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': self.name,
            'res_model': 'freight.shipment',
            'view_mode': 'form',
            'res_id': self.id,
        }

    def action_open_tracker(self):
        """Open the customer's view of this shipment on the website."""
        self.ensure_one()
        return {
            'type': 'ir.actions.act_url',
            'url': '/freight/track?number=%s' % self.tracking_number,
            'target': 'new',
        }

    def _public_events(self):
        self.ensure_one()
        return self.event_ids.filtered('is_public').sorted('date', reverse=True)


class FreightShipmentEvent(models.Model):
    """One milestone on a shipment's journey, as the customer sees it."""

    _name = 'freight.shipment.event'
    _description = 'Shipment Tracking Event'
    _order = 'date desc, id desc'

    shipment_id = fields.Many2one(
        'freight.shipment', string='Shipment', required=True, ondelete='cascade', index=True,
    )
    date = fields.Datetime(string='Date', required=True, default=fields.Datetime.now)
    status = fields.Selection(SHIPMENT_STATES, string='Status', required=True)
    location = fields.Char(string='Location')
    description = fields.Char(string='Description')
    is_public = fields.Boolean(
        string='Show on Tracker', default=True,
        help='Uncheck for internal notes that the customer must not see.',
    )
