import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .freight_quote import CONTAINER_TYPES

# Container cartage: a container goes round a cycle of two road movements,
# each one a job (a freight.shipment) booked by the customer on its own.
#   Export: depot (empty) → customer site, packed there → port (full)
#   Import: port (full) → customer site, devanned there → depot (empty)
CONTAINER_LEGS = [
    ('empty_delivery', 'Empty Delivery'),
    ('full_export', 'Full Export'),
    ('full_import', 'Full Import'),
    ('empty_return', 'Empty Return'),
]

# First and second leg of each kind of cycle.
CYCLE_LEGS = {
    'export': ('empty_delivery', 'full_export'),
    'import': ('full_import', 'empty_return'),
}

# The end of each leg that is the customer's site; the other end is the
# cycle's depot or port.
_SITE_IS_DESTINATION = {'empty_delivery', 'full_import'}

# Whether each leg moves the container empty or full (rate cards price them apart).
LEG_LOADS = {
    'empty_delivery': 'empty',
    'full_export': 'full',
    'full_import': 'full',
    'empty_return': 'empty',
}

# What a second-leg job takes over from the first when it is drafted.
_NEXT_LEG_FIELDS = (
    'customer_ref', 'release_number', 'truck_direction', 'door_direction',
    'site_hs_instructions', 'site_gate_code',
)

# The container's state between its two legs, at the customer's site.
SITE_STATES = [
    ('packing', 'Packing'),
    ('fcl_ready', 'FCL Ready'),
    ('devanning', 'Devanning'),
    ('mty_ready', 'MTY Ready'),
]

# The container's status as the customer follows it, across both jobs.
CYCLE_STATUSES = [
    ('draft', 'Draft'),
    ('booked', 'Booked'),
    ('in_transit', 'In Transit'),
    ('at_port', 'Arrived at Port'),
    ('delivered', 'Delivered'),
    *SITE_STATES,
    ('dehired', 'De-Hired'),
    ('cancelled', 'Cancelled'),
]

# A job moving the container: the cycle follows that job, not the other one.
_MOVING_STATES = ('in_transit', 'arrived', 'delivered')

_CONTAINER_NUMBER_FORMAT = re.compile(r'^[A-Z]{4}[0-9]{7}$')


def normalize_container_number(number):
    """'cmau 991536-9' → 'CMAU9915369': as typed off a container door."""
    return re.sub(r'[\s-]', '', number or '').upper()


def site_address(site):
    """The customer site on one line, for the job's route."""
    lines = site._display_address().splitlines() if site else []
    return ', '.join(line.strip() for line in lines if line.strip()) or site.display_name or ''


class FreightContainerCycle(models.Model):
    """One trip of a container through a customer's site, by container
    number: the industry's reference for a job. It groups the two jobs of
    an export or import cycle and shows where the container stands."""

    _name = 'freight.container.cycle'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _description = 'Container Cycle'
    _order = 'create_date desc, id desc'

    name = fields.Char(
        string='Container Number', required=True, tracking=True, index=True,
        help='4 letters and 7 digits, e.g. CMAU9915369.',
    )
    cycle_type = fields.Selection(
        [('export', 'Export'), ('import', 'Import')], string='Cycle', required=True,
        default='export', tracking=True,
        help='Export: empty from the depot to the customer, full to the port.\n'
             'Import: full from the port to the customer, empty back to the depot.',
    )
    legs = fields.Selection(
        [('both', 'Both Legs'), ('single', 'Single Leg')], string='Legs', required=True,
        default='both', tracking=True,
        help='Single Leg: another carrier does the other job, and the cycle closes after ours.',
    )
    state = fields.Selection(
        [('open', 'Open'), ('done', 'Completed'), ('cancelled', 'Cancelled')],
        string='State', default='open', required=True, tracking=True, index=True,
    )
    partner_id = fields.Many2one('res.partner', string='Customer', required=True, tracking=True)
    customer_ref = fields.Char(string='Customer Reference #')
    container_type = fields.Selection(CONTAINER_TYPES, string='Container Type')
    site_id = fields.Many2one(
        'res.partner', string='Customer Site',
        help='Where the container is packed or devanned.',
    )
    port_id = fields.Many2one(
        'freight.port', string='Ocean Port', domain=[('port_type', '=', 'sea')],
        help='Export: where the full container goes. Import: where it is collected.',
    )
    depot_id = fields.Many2one(
        'freight.port', string='Container Depot', domain=[('port_type', '=', 'depot')],
        help='Export: where the empty is collected. Import: where it is returned (de-hired).',
    )
    user_id = fields.Many2one(
        'res.users', string='Freight Agent', tracking=True,
        default=lambda self: self.env.user if self.env.user._is_internal() else False,
    )
    company_id = fields.Many2one(
        'res.company', string='Company', required=True, default=lambda self: self.env.company,
    )
    quote_id = fields.Many2one(
        'freight.quote', string='Quote', copy=False, index='btree_not_null', tracking=True,
        domain="[('mode', '=', 'road'), ('road_service_id.cargo_type', '=', 'container'), "
               "('partner_id', 'child_of', partner_id)]",
        help='The container cartage quote the customer accepted. A new container of theirs takes the '
             'oldest accepted one with containers left.',
    )
    shipment_ids = fields.One2many('freight.shipment', 'cycle_id', string='Jobs')
    job_count = fields.Integer(compute='_compute_jobs')
    first_job_id = fields.Many2one('freight.shipment', compute='_compute_jobs', string='First Job')
    second_job_id = fields.Many2one('freight.shipment', compute='_compute_jobs', string='Second Job')
    site_state = fields.Selection(SITE_STATES, string='At the Site', tracking=True, copy=False)
    dehire_date = fields.Date(
        string='De-Hire Date', tracking=True, copy=False,
        help='Import: when the empty must be back at the depot. The empty return job has it as '
             'its last free day.',
    )
    status = fields.Selection(
        CYCLE_STATUSES, string='Container Status', compute='_compute_status', store=True,
        tracking=True, index=True,
    )
    container_location = fields.Char(string='Container Location', compute='_compute_container_location')
    can_create_first = fields.Boolean(compute='_compute_buttons')
    can_create_second = fields.Boolean(compute='_compute_buttons')
    at_site_between_legs = fields.Boolean(compute='_compute_buttons')

    # A container is on one open cycle at a time; it can start a new one
    # once that is completed or cancelled, the old one staying as history.
    _open_container_uniq = models.UniqueIndex(
        "(name, company_id) WHERE state = 'open'",
        'This container is already on an open cycle: complete or cancel that one first.',
    )

    # ── Container number ─────────────────────────────────────────────────

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if 'name' in vals:
                vals['name'] = normalize_container_number(vals['name'])
        # A cycle just completed or cancelled frees its number: write that
        # before the unique index checks the new one.
        self.flush_model(['name', 'state', 'company_id'])
        cycles = super().create(vals_list)
        cycles._link_quotes()
        return cycles

    def write(self, vals):
        if 'name' in vals:
            vals['name'] = normalize_container_number(vals['name'])
        res = super().write(vals)
        if vals.get('quote_id'):
            self._win_quotes()
        if 'legs' in vals:
            # Single leg: its job takes the single leg charge (or loses it).
            self.shipment_ids._update_charges()
            # Turned single-leg after the other carrier took the second job.
            self._check_done()
        return res

    # ── Quote ────────────────────────────────────────────────────────────

    def _link_quotes(self):
        """New containers count on their customer's container cartage quote:
        the one given (New Container on the quote), else the oldest accepted
        one with containers left, however the container was booked. A quote
        booked as a shipment (before cartage quotes were booked by container)
        takes none."""
        unlinked = self.filtered(lambda c: not c.quote_id)
        groups = unlinked.grouped(lambda c: (c.partner_id.commercial_partner_id, c.company_id))
        for (customer, company), cycles in groups.items():
            quotes = self.env['freight.quote'].search([
                ('state', '=', 'won'), ('mode', '=', 'road'), ('road_service_id.cargo_type', '=', 'container'),
                ('partner_id', 'child_of', customer.id), ('company_id', '=', company.id),
                ('shipment_ids', '=', False),
            ], order='create_date, id')
            for quote in quotes:
                left = max(quote.container_qty - quote.cycle_count, 0)
                cycles[:left].quote_id = quote
                cycles = cycles[left:]
                if not cycles:
                    break
        self._win_quotes()

    def _win_quotes(self):
        """A quote still open is won by the first container booked on it."""
        self.quote_id.filtered(lambda q: q.state in ('new', 'in_progress', 'quoted')).state = 'won'

    @api.constrains('name')
    def _check_container_number(self):
        for cycle in self:
            if not _CONTAINER_NUMBER_FORMAT.match(cycle.name):
                raise ValidationError(_(
                    '%s is not a container number: it has 4 letters and 7 digits, e.g. CMAU9915369.',
                    cycle.name))

    @api.onchange('partner_id')
    def _onchange_partner_id_site(self):
        if self.partner_id and not self.site_id:
            self.site_id = self.partner_id.address_get(['delivery'])['delivery']

    # ── Jobs ─────────────────────────────────────────────────────────────

    def _legs(self):
        self.ensure_one()
        return CYCLE_LEGS[self.cycle_type]

    def _leg_job(self, leg):
        """This cycle's job for one leg, if any (cancelled ones aside)."""
        self.ensure_one()
        return self.shipment_ids.filtered(lambda s: s.container_leg == leg and s.state != 'cancelled')[:1]

    @api.depends('shipment_ids.container_leg', 'shipment_ids.state', 'cycle_type')
    def _compute_jobs(self):
        for cycle in self:
            first_leg, second_leg = cycle._legs()
            cycle.job_count = len(cycle.shipment_ids)
            cycle.first_job_id = cycle._leg_job(first_leg)
            cycle.second_job_id = cycle._leg_job(second_leg)

    def _current_job(self):
        """The job that has the container: the second once it moves it."""
        self.ensure_one()
        first, second = self.first_job_id, self.second_job_id
        if second and (not first or second.state in _MOVING_STATES):
            return second
        return first

    @api.depends('state', 'site_state', 'first_job_id', 'second_job_id',
                 'shipment_ids.state', 'shipment_ids.container_leg')
    def _compute_status(self):
        job_status = {
            'draft': 'draft',
            'booked': 'booked',
            'picked_up': 'in_transit',
            'in_transit': 'in_transit',
            'arrived': 'at_port',
            'customs': 'at_port',
            'out_for_delivery': 'in_transit',
        }
        for cycle in self:
            job = cycle._current_job()
            if cycle.state == 'cancelled':
                cycle.status = 'cancelled'
            elif not job:
                cycle.status = 'draft'
            elif job.state == 'delivered':
                if job.container_leg == 'empty_return':
                    cycle.status = 'dehired'
                elif job == cycle.first_job_id:
                    # At the customer's site until the second job takes it.
                    cycle.status = cycle.site_state or 'delivered'
                else:
                    cycle.status = 'delivered'
            else:
                cycle.status = job_status.get(job.state, 'draft')

    @api.depends('status', 'depot_id', 'port_id')
    def _compute_container_location(self):
        for cycle in self:
            job = cycle._current_job()
            if not job:
                place = cycle.depot_id if cycle.cycle_type == 'export' else cycle.port_id
                location = place.display_name
            elif job.state in ('picked_up', 'in_transit', 'out_for_delivery'):
                location = _('In transit')
            elif job.state == 'delivered':
                location = job.destination_port_id.display_name or job.destination_address
            else:
                location = job.origin_port_id.display_name or job.origin_address
            cycle.container_location = location or ''

    @api.depends('state', 'legs', 'first_job_id', 'second_job_id')
    def _compute_buttons(self):
        for cycle in self:
            first, second = cycle.first_job_id, cycle.second_job_id
            is_open = cycle.state == 'open'
            # A single-leg cycle has one job, for whichever leg is ours.
            room = cycle.legs == 'both' or not (first or second)
            cycle.can_create_first = is_open and room and not first
            cycle.can_create_second = is_open and room and not second
            cycle.at_site_between_legs = (
                is_open and cycle.legs == 'both' and first.state == 'delivered'
                and second.state not in _MOVING_STATES
            )

    @api.constrains('cycle_type', 'legs')
    def _check_jobs(self):
        """Each job is a leg of its cycle's kind, once; one job in all on a
        single-leg cycle. Cancelled jobs do not count."""
        for cycle in self:
            jobs = cycle.shipment_ids.filtered(lambda s: s.state != 'cancelled')
            legs = cycle._legs()
            for job in jobs:
                if job.container_leg not in legs:
                    raise ValidationError(_(
                        '%(job)s is a %(leg)s job, which is not part of an %(cycle)s cycle.',
                        job=job.name, leg=cycle._leg_label(job.container_leg), cycle=cycle._cycle_type_label()))
            for leg in legs:
                if len(jobs.filtered(lambda s: s.container_leg == leg)) > 1:
                    raise ValidationError(_(
                        'Container %(number)s already has a %(leg)s job on this cycle.',
                        number=cycle.name, leg=cycle._leg_label(leg)))
            if cycle.legs == 'single' and len(jobs) > 1:
                raise ValidationError(_(
                    'Container %s is on a single-leg cycle: it has one job only.', cycle.name))

    def _cycle_type_label(self):
        return dict(self._fields['cycle_type']._description_selection(self.env))[self.cycle_type]

    def _leg_label(self, leg):
        field = self.env['freight.shipment']._fields['container_leg']
        return dict(field._description_selection(self.env))[leg]

    def _leg_route(self, leg):
        """Where a leg's job goes from and to: the depot or port at one end,
        the customer's site at the other."""
        self.ensure_one()
        place = self.depot_id if leg in ('empty_delivery', 'empty_return') else self.port_id
        site = site_address(self.site_id)
        if leg in _SITE_IS_DESTINATION:
            return {'origin_port_id': place.id, 'origin_address': place.display_name or '',
                    'destination_port_id': False, 'destination_address': site}
        return {'origin_port_id': False, 'origin_address': site,
                'destination_port_id': place.id, 'destination_address': place.display_name or ''}

    def _create_job(self, leg, from_job=None, values=None):
        """Draft the job for one leg, ready for the agent to book, with the
        values given (e.g. a customer's booking)."""
        self.ensure_one()
        fcl_trucks = self.env.ref('aveenix_freight.road_service_fcl', raise_if_not_found=False)
        vals = {
            'cycle_id': self.id,
            'container_leg': leg,
            'partner_id': self.partner_id.id,
            # The cycle's agent; none for one booked online without one.
            'user_id': self.user_id.id or (self.env.user.id if self.env.user._is_internal() else False),
            'company_id': self.company_id.id,
            'mode': 'road',
            'road_service_id': fcl_trucks.id if fcl_trucks else False,
            'container_type': self.container_type,
            'container_qty': 1,
            'customer_ref': self.customer_ref,
            'site_id': self.site_id.id,
            **self._leg_route(leg),
        }
        if from_job:
            vals.update(from_job._convert_to_write({field: from_job[field] for field in _NEXT_LEG_FIELDS}))
            # The vendor that did the first leg (a free customer's too) does
            # the second.
            if from_job.vendor_id:
                vals['vendor_id'] = from_job.vendor_id.id
        vals.update(values or {})
        return self.env['freight.shipment'].create(vals)

    @api.model
    def _book(self, cycle_vals, leg, job_vals, online=False):
        """A new cycle with its job for one leg (the first, unless a single
        leg is booked), as a customer books it online or the team imports
        it: a draft for the team to confirm. Online, it is marked as a
        request and the freight agent is told."""
        # Said plainly here, rather than by the database's unique index.
        number = normalize_container_number(cycle_vals.get('name'))
        company_id = cycle_vals.get('company_id') or self.env.company.id
        open_cycles = [('name', '=', number), ('state', '=', 'open'), ('company_id', '=', company_id)]
        if number and self.search_count(open_cycles):
            raise UserError(_('Container %s is already on an open cycle: see its container.', number))
        cycle = self.create(cycle_vals)
        if leg not in cycle._legs() or (cycle.legs == 'both' and leg != cycle._legs()[0]):
            raise UserError(_('A %(cycle)s cycle booked with both legs starts with its %(leg)s job.',
                              cycle=cycle._cycle_type_label(), leg=cycle._leg_label(cycle._legs()[0])))
        job = cycle._create_job(leg, values=job_vals)
        if online:
            job._request_online()
        return job

    @api.model
    def _booking_estimate(self, values, leg):
        """What a booking costs the customer before GST, as its jobs would
        be priced (the customer's vendor's rates, else the master card's,
        plus the markup): [(leg, amount, or None where no rate prices it or
        the site's zone needs a quote)], the booked leg first, then the
        other of a both-legs cycle. values: the cycle's (partner_id,
        company_id, cycle_type, legs, container_type, site_id: a partner,
        maybe not saved yet, port_id, depot_id), plus weight_kg and
        is_hazardous for the jobs."""
        job_values = {key: values.pop(key) for key in ('weight_kg', 'is_hazardous') if key in values}
        cycle = self.new(values)
        legs = [leg] + [other for other in cycle._legs() if other != leg and cycle.legs == 'both']
        Job = self.env['freight.shipment']
        result = []
        for job_leg in legs:
            job = Job.new({
                'cycle_id': cycle, 'container_leg': job_leg, 'partner_id': cycle.partner_id,
                'company_id': cycle.company_id, 'container_type': cycle.container_type,
                'site_id': cycle.site_id, **cycle._leg_route(job_leg), **job_values,
            })
            charges = job._auto_charges()
            priced = charges['cartage']['price_unit'] and not cycle.site_id.freight_zone_id.not_serviced
            result.append((job_leg, job.currency_id.round(sum(
                vals['price_unit'] * vals['quantity'] for vals in charges.values())) if priced else None))
        return result

    def _create_leg_job(self, leg):
        self.ensure_one()
        if self.state != 'open':
            raise UserError(_('Container %s is not on an open cycle.', self.name))
        return self._create_job(leg)._get_form_action()

    def action_create_first_job(self):
        return self._create_leg_job(self._legs()[0])

    def action_create_second_job(self):
        return self._create_leg_job(self._legs()[1])

    def _on_job_delivered(self):
        """A job of these cycles is delivered. On a both-legs cycle the first
        one drafts the second, which the customer books when the container
        is ready (packed or devanned)."""
        for cycle in self.filtered(lambda c: c.state == 'open'):
            first, second = cycle.first_job_id, cycle.second_job_id
            if cycle.legs == 'both' and first.state == 'delivered' and not second:
                second = cycle._create_job(cycle._legs()[1], from_job=first)
                cycle.message_post(body=_('%s drafted for the second leg: book it when the customer does.',
                                          second._get_html_link()))
        self._check_done()

    def _check_done(self):
        """Complete an open cycle once its last job is delivered: the second
        on a both-legs cycle, the only one on a single-leg cycle."""
        for cycle in self.filtered(lambda c: c.state == 'open'):
            first, second = cycle.first_job_id, cycle.second_job_id
            last = second if cycle.legs == 'both' else (first or second)
            if last.state == 'delivered':
                cycle.state = 'done'

    # ── At the customer's site, between the legs ─────────────────────────

    def _set_site_state(self, site_state, cycle_type):
        for cycle in self:
            if cycle.cycle_type != cycle_type or not cycle.at_site_between_legs:
                raise UserError(_(
                    'Container %s is not at the customer\'s site between its two jobs.', cycle.name))
            cycle.site_state = site_state

    def action_packing(self):
        self._set_site_state('packing', 'export')

    def action_fcl_ready(self):
        self._set_site_state('fcl_ready', 'export')

    def action_devanning(self):
        self._set_site_state('devanning', 'import')

    def action_mty_ready(self):
        self._set_site_state('mty_ready', 'import')

    def _request_second_leg(self, job_vals):
        """The customer, online, books the second job of the cycle: the
        container is ready at their site (FCL Ready / MTY Ready) and the
        job drafted on the first one's delivery is requested."""
        self.ensure_one()
        job = self.second_job_id
        if (self.legs != 'both' or not self.at_site_between_legs or not job or job.state != 'draft'
                or job.portal_requested_at):
            raise UserError(_('Container %s has no second job to book now.', self.name))
        self.site_state = 'fcl_ready' if self.cycle_type == 'export' else 'mty_ready'
        job.write(job_vals)
        job._request_online()
        return job

    def action_cancel(self):
        """Cancel the cycle and its jobs not delivered yet."""
        self.state = 'cancelled'
        self.shipment_ids.filtered(lambda s: s.state not in ('delivered', 'cancelled')).action_cancel()

    def action_view_jobs(self):
        self.ensure_one()
        if len(self.shipment_ids) == 1:
            return self.shipment_ids._get_form_action()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Jobs of %s', self.name),
            'res_model': 'freight.shipment',
            'view_mode': 'list,form',
            'domain': [('cycle_id', '=', self.id)],
            'context': {'create': False},
        }
