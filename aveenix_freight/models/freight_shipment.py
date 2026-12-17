import base64
import secrets
import string
from datetime import date, datetime, time, timedelta
from urllib.parse import quote

import pytz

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
_PRICING_FIELDS = ('partner_id', 'container_type', 'weight_kg', 'site_id', 'origin_port_id', 'destination_port_id')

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
        help="The customer's rate card, else the default one.",
    )
    has_missing_rate = fields.Boolean(compute='_compute_has_missing_rate')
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
    rejection_ids = fields.One2many('freight.job.rejection', 'job_id', string='Rejected by Drivers')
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

    @api.depends('partner_id.commercial_partner_id.freight_rate_card_id', 'company_id')
    def _compute_rate_card_id(self):
        for shipment in self:
            shipment.rate_card_id = shipment._rate_card()

    @api.depends('charge_line_ids.auto_key', 'charge_line_ids.price_unit')
    def _compute_has_missing_rate(self):
        for shipment in self:
            shipment.has_missing_rate = any(
                charge.auto_key in ('cartage', 'single_leg') and not charge.price_unit
                for charge in shipment.charge_line_ids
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
        """Booked by the customer from My Account: mark the request and tell
        the freight agent, who confirms the booking."""
        self.portal_requested_at = fields.Datetime.now()
        for job in self:
            job.message_post(body=_('Booking requested online by %s: confirm it.', self.env.user.name))
            if job.user_id:
                job.activity_schedule(
                    'mail.mail_activity_data_todo', user_id=job.user_id.id,
                    summary=_('Confirm the online booking'),
                    note=_('Container %s, booked online by the customer.', job.container_number))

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

    @api.depends('pickup_datetime', 'company_id.tz')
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

    @api.model
    def _read_group_driver_ids(self, drivers, domain):
        """On the dispatch board, a column for every driver, free ones too."""
        if not self.env.context.get('freight_dispatch_board'):
            return drivers
        return drivers | drivers.search([('freight_driver', '=', True)])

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
        if 'state' in vals:
            # Every status change becomes a milestone on the customer's
            # tracker, so the timeline never lags behind the backend.
            self._log_status_event(vals['state'])
            self._stamp_dispatch_times(vals['state'])
            if vals['state'] == 'delivered':
                self.cycle_id._on_job_delivered()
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
        self.write({'driver_id': driver.id, 'driver_accepted_at': fields.Datetime.now()})

    # ── Container job charges ────────────────────────────────────────────

    def _rating(self):
        """What a rate card line is matched on (freight.rate.card.line _fits)."""
        self.ensure_one()
        return {
            'size': container_size(self.container_type),
            'container_type': self.container_type,
            'load': LEG_LOADS.get(self.container_leg),
            'port': self.origin_port_id or self.destination_port_id,
            'site': self.site_id,
            'weight_kg': self.weight_kg,
        }

    def _rate_card(self):
        """The rate card pricing this job, as it stands now (rate_card_id
        shows it, but is not refreshed when a card is archived or made the
        default)."""
        self.ensure_one()
        return self.env['freight.rate.card']._for_partner(self.partner_id, self.company_id)

    def _charge_price(self, product):
        """Quantity and unit price of a charge on this job: the rate card's,
        else the product's price for one."""
        self.ensure_one()
        rating = self._rating()
        card = self._rate_card()
        line = card._find_line(rating, product=product) if card else False
        if line:
            return line._quantity(rating), line.price
        return 1.0, product.lst_price

    def _auto_charges(self):
        """The charges that follow from the job, by key: the cartage, the
        rate card's surcharges that fit it, the single leg charge on a
        single-leg cycle and the auto fees of its depot or port."""
        self.ensure_one()
        rating = self._rating()
        card = self._rate_card()
        charges = {}

        def rated(key, charge_type, default_xmlid, sequence):
            line = card._find_line(rating, charge_type=charge_type) if card else False
            product = line.product_id if line else self.env.ref(default_xmlid)
            details = ', '.join(filter(None, [
                dict(self._fields['container_type']._description_selection(self.env)).get(self.container_type),
                dict(self.env['freight.rate.card.line']._fields['container_load']._description_selection(
                    self.env)).get(rating['load']),
            ]))
            charges[key] = {
                'sequence': sequence,
                'product_id': product.id,
                'name': '%s (%s)' % (product.name, details) if details else product.name,
                'quantity': line._quantity(rating) if line else 1.0,
                'price_unit': line.price if line else product.lst_price,
            }

        rated('cartage', 'cartage', 'aveenix_freight.product_freight_cartage', 1)
        if self.cycle_id.legs == 'single':
            rated('single_leg', 'single_leg', 'aveenix_freight.product_freight_single_leg', 2)
        surcharges = card.line_ids.product_id.filtered(lambda p: p.freight_charge_type == 'surcharge')
        for product in surcharges:
            line = card._find_line(rating, product=product)
            if line:
                charges['surcharge:%s' % product.id] = {
                    'sequence': 3,
                    'product_id': product.id,
                    'name': product.name,
                    'quantity': line._quantity(rating),
                    'price_unit': line.price,
                }
        booking_fee = self.env.ref('aveenix_freight.product_freight_booking_fee')
        fees = (self.origin_port_id | self.destination_port_id).fee_ids.filtered(
            lambda fee: fee.auto_apply and fee.company_id == self.company_id)
        for fee in fees:
            charges['fee:%s' % fee.id] = {
                'sequence': 4,
                'product_id': booking_fee.id,
                'port_fee_id': fee.id,
                'name': fee.name,
                'quantity': 1.0,
                'price_unit': fee.amount,
            }
        return charges

    def _update_charges(self):
        """Price the charges that follow from these container jobs (see
        _auto_charges). A price set by hand stays, a charge that no longer
        applies goes, and the charges the agent added are left as they are."""
        Charge = self.env['freight.shipment.charge'].with_context(freight_pricing=True)
        for job in self.filtered(lambda s: s.cycle_id and s.state != 'cancelled'):
            wanted = job._auto_charges()
            for charge in job.charge_line_ids.filtered('is_auto').with_context(freight_pricing=True):
                vals = wanted.pop(charge.auto_key, None)
                if vals is None:
                    charge.unlink()
                elif not charge.price_is_manual:
                    charge.write(vals)
            Charge.create([
                {**vals, 'shipment_id': job.id, 'is_auto': True, 'auto_key': key}
                for key, vals in wanted.items()
            ])

    def action_update_charges(self):
        """Update Charges: price the job again, e.g. after its rate card changed."""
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

    def _open_invoices(self):
        """Invoices that still bill the customer: not cancelled or reversed."""
        return self._invoices().filtered(lambda m: m.state != 'cancel' and m.payment_state != 'reversed')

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
