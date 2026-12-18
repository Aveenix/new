from datetime import datetime

import pytz
from psycopg2 import IntegrityError

from odoo import _, fields, http
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError
from odoo.http import request
from odoo.addons.account.controllers.portal import PortalAccount
from odoo.addons.portal.controllers.portal import CustomerPortal, pager as portal_pager

from ..models.freight_container import CONTAINER_LEGS, CYCLE_STATUSES, normalize_container_number
from ..models.freight_quote import CONTAINER_TYPES
from ..models.freight_shipment import DISPATCH_STATES, DRIVER_STEPS, SHIPMENT_STATES
from .main import AveenixFreight

_PPG = 20
_MAX_TEXT = 64
_MAX_NOTES = 2000

# What a customer books online: (cycle type, legs, the job's leg).
BOOKING_SERVICES = {
    'export_both': ('export', 'both', 'empty_delivery'),
    'export_empty_delivery': ('export', 'single', 'empty_delivery'),
    'export_full_export': ('export', 'single', 'full_export'),
    'import_both': ('import', 'both', 'full_import'),
    'import_full_import': ('import', 'single', 'full_import'),
    'import_empty_return': ('import', 'single', 'empty_return'),
}
# The job details a customer gives, as typed (short text).
_BOOKING_TEXT_FIELDS = (
    'customer_ref', 'release_number', 'booking_number', 'entry_number', 'express_pin', 'random_number',
    'seal_number',
)


class FreightPortal(CustomerPortal):
    """My Account > Freight: the customer's quote requests and shipments.

    Reads go through the portal record rules (security/freight_security.xml),
    so a customer only ever reaches their own company's records; the two
    writes (accept / decline) run as sudo after that same access check.
    """

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'freight_quote_count' in counters:
            values['freight_quote_count'] = request.env['freight.quote'].search_count([]) \
                if request.env['freight.quote'].has_access('read') else 0
        if 'freight_shipment_count' in counters:
            values['freight_shipment_count'] = request.env['freight.shipment'].search_count([]) \
                if request.env['freight.shipment'].has_access('read') else 0
        if 'freight_container_count' in counters:
            values['freight_container_count'] = request.env['freight.container.cycle'].sudo().search_count(
                self._customer_cycles_domain([]))
        if 'freight_driver_job_count' in counters:
            values['freight_driver_job_count'] = len(self._driver_jobs([('state', 'in', DISPATCH_STATES)]))
        return values

    def _freight_list(self, model, url, page, template, key, page_name):
        Model = request.env[model]
        total = Model.search_count([])
        pager = portal_pager(url=url, total=total, page=page, step=_PPG)
        records = Model.search([], limit=_PPG, offset=pager['offset'])
        # The Freight header, as on the /freight pages.
        values = AveenixFreight()._freight_values(**self._prepare_portal_layout_values())
        values.update({key: records, 'pager': pager, 'page_name': page_name,
                       'state_labels': dict(SHIPMENT_STATES)})
        return request.render(template, values)

    @http.route(['/my/freight/quotes', '/my/freight/quotes/page/<int:page>'],
                type='http', auth='user', website=True)
    def portal_freight_quotes(self, page=1, **kw):
        return self._freight_list('freight.quote', '/my/freight/quotes', page,
                                  'aveenix_freight.portal_freight_quotes', 'quotes', 'freight_quotes')

    @http.route(['/my/freight/shipments', '/my/freight/shipments/page/<int:page>'],
                type='http', auth='user', website=True)
    def portal_freight_shipments(self, page=1, **kw):
        return self._freight_list('freight.shipment', '/my/freight/shipments', page,
                                  'aveenix_freight.portal_freight_shipments', 'shipments', 'freight_shipments')

    @http.route('/my/freight/quotes/<int:quote_id>', type='http', auth='public', website=True)
    def portal_freight_quote(self, quote_id, access_token=None, message=None, **kw):
        try:
            quote = self._document_check_access('freight.quote', quote_id, access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        values = self._get_page_view_values(
            quote, access_token,
            AveenixFreight()._freight_values(quote=quote, page_name='freight_quote', message=message),
            'my_freight_quotes_history', False)
        return request.render('aveenix_freight.portal_freight_quote', values)

    @http.route('/my/freight/quotes/<int:quote_id>/<string:answer>', type='http', auth='public',
                website=True, methods=['POST'])
    def portal_freight_quote_answer(self, quote_id, answer, access_token=None, reason=None, **kw):
        try:
            quote = self._document_check_access('freight.quote', quote_id, access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        try:
            if answer == 'accept':
                shipment = quote.action_portal_accept()
                if not shipment:  # container cartage: the customer books each container
                    return request.redirect(quote.get_portal_url(query_string='&message=accepted'))
                return request.redirect(shipment.get_portal_url(query_string='&message=booked'))
            if answer == 'decline':
                quote.action_portal_decline((reason or '').strip()[:255] or None)
                return request.redirect(quote.get_portal_url(query_string='&message=declined'))
        except UserError:
            # Answered twice (another tab, or the team moved it on meanwhile).
            return request.redirect(quote.get_portal_url(query_string='&message=closed'))
        return request.redirect(quote.get_portal_url())

    @http.route('/my/freight/shipments/<int:shipment_id>', type='http', auth='public', website=True)
    def portal_freight_shipment(self, shipment_id, access_token=None, message=None, **kw):
        try:
            shipment = self._document_check_access('freight.shipment', shipment_id, access_token)
        except (AccessError, MissingError):
            return request.redirect('/my')
        invoices = shipment._invoices().filtered(lambda m: m.state == 'posted')
        values = self._get_page_view_values(
            shipment, access_token, AveenixFreight()._freight_values(
                shipment=shipment,
                events=shipment._public_events(),
                invoices=invoices,
                unpaid_invoices=invoices.filtered(lambda m: m._has_to_be_paid()),
                state_labels=dict(SHIPMENT_STATES),
                message=message,
                page_name='freight_shipment',
            ),
            'my_freight_shipments_history', False)
        return request.render('aveenix_freight.portal_freight_shipment', values)

    # ── My Jobs: a driver's container jobs ───────────────────────────────
    # A driver is not the job's customer, so the portal record rules do not
    # open jobs to them. These pages read as sudo the jobs dispatched to the
    # driver, and the ones offered to every driver, and show what the driver
    # needs, not the prices.

    def _driver(self):
        partner = request.env.user.partner_id
        return partner if partner.freight_driver else request.env['res.partner']

    def _driver_jobs(self, domain, **kwargs):
        driver = self._driver()
        if not driver:
            return request.env['freight.shipment']
        return request.env['freight.shipment'].sudo().search(
            [('driver_id', '=', driver.id), ('cycle_id', '!=', False), *domain],
            **{'order': 'pickup_datetime, id', **kwargs})

    def _offered_jobs(self, domain=()):
        """Booked jobs with no driver, offered to every driver of the company."""
        if not self._driver():
            return request.env['freight.shipment']
        return request.env['freight.shipment'].sudo().search([
            ('broadcast', '=', True), ('state', '=', 'booked'), ('driver_id', '=', False), ('cycle_id', '!=', False),
            ('company_id', 'in', request.env.user.company_ids.ids), *domain,
        ], order='pickup_datetime, id')

    def _driver_job(self, job_id):
        job = self._driver_jobs([('id', '=', job_id), ('state', 'not in', ('draft', 'cancelled'))])
        if not job:
            raise request.not_found()
        return job

    def _portal_values(self, **values):
        values = AveenixFreight()._freight_values(**{**self._prepare_portal_layout_values(), **values})
        values['state_labels'] = dict(SHIPMENT_STATES)
        return values

    @http.route(['/my/freight/jobs', '/my/freight/jobs/page/<int:page>'], type='http', auth='user', website=True)
    def portal_driver_jobs(self, filterby='todo', page=1, message=None, **kw):
        """My Jobs, by tab: To Do (dispatched to the driver), Offered (to take),
        Completed (delivered) and Rejected (turned down)."""
        driver = self._driver()
        held = self._driver_jobs([('cash_state', '=', 'with_driver')])
        values = {'filterby': filterby, 'message': message, 'page_name': 'freight_jobs',
                  'todo_count': len(self._driver_jobs([('state', 'in', DISPATCH_STATES)])),
                  'offered_count': len(self._offered_jobs()),
                  # The cash collected on deliveries, not handed in yet.
                  'cash_held': sum(held.mapped('cash_collected')),
                  'cash_currency': held.currency_id[:1] or request.env.company.currency_id}
        if filterby in ('done', 'rejected') and driver:
            if filterby == 'done':
                Model, domain, order = request.env['freight.shipment'].sudo(), [
                    ('driver_id', '=', driver.id), ('cycle_id', '!=', False), ('state', '=', 'delivered'),
                ], 'actual_delivery_datetime desc, id desc'
            else:
                Model, domain, order = request.env['freight.job.rejection'].sudo(), [
                    ('driver_id', '=', driver.id)], 'create_date desc, id desc'
            pager = portal_pager(url='/my/freight/jobs', url_args={'filterby': filterby},
                                 total=Model.search_count(domain), page=page, step=_PPG)
            values.update(pager=pager, records=Model.search(domain, order=order, limit=_PPG, offset=pager['offset']))
        elif filterby == 'offered':
            values['records'] = self._offered_jobs()
        else:
            values.update(filterby='todo', records=self._driver_jobs([('state', 'in', DISPATCH_STATES)]))
        return request.render('aveenix_freight.portal_driver_jobs', self._portal_values(**values))

    @http.route('/my/freight/jobs/<int:job_id>', type='http', auth='user', website=True)
    def portal_driver_job(self, job_id, message=None, **kw):
        job = self._driver_jobs([('id', '=', job_id), ('state', 'not in', ('draft', 'cancelled'))]) \
            or self._offered_jobs([('id', '=', job_id)])
        if not job:
            raise request.not_found()
        return request.render('aveenix_freight.portal_driver_job', self._portal_values(
            job=job, offered=job.driver_id != self._driver(), message=message, driver_steps=DRIVER_STEPS,
            page_name='freight_job'))

    @http.route('/my/freight/jobs/<int:job_id>/take', type='http', auth='user', website=True, methods=['POST'])
    def portal_driver_job_take(self, job_id, **kw):
        job = self._offered_jobs([('id', '=', job_id)])
        if not job:
            # Another driver took it first, or the office dispatched it.
            return request.redirect('/my/freight/jobs?filterby=offered&message=gone')
        job._driver_take(self._driver())
        return request.redirect('/my/freight/jobs/%s?message=taken' % job.id)

    @http.route('/my/freight/jobs/<int:job_id>/<string:step>', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_driver_job_step(self, job_id, step, reason=None, cash=None, **kw):
        job = self._driver_job(job_id)
        try:
            cash = float(cash) if cash not in (None, '') else None
        except ValueError:
            cash = -1.0
        try:
            job._driver_step(step, reason=(reason or '')[:_MAX_NOTES], cash=cash)
        except ValidationError:
            # No reason given to reject, or no cash amount on delivery.
            step = 'reason' if step == 'reject' else 'cash'
        except UserError:
            # Pressed twice, or the office moved the job on meanwhile.
            step = 'moved'
        if step == 'reject':
            return request.redirect('/my/freight/jobs?filterby=rejected&message=rejected')
        return request.redirect('/my/freight/jobs/%s?message=%s' % (job.id, step))

    # ── Containers: a customer's container cycles, booked online ─────────
    # Read and booked as sudo, only for the user's own company: the portal
    # record rules do not open cycles, and customers do not create records.

    def _customer(self):
        return request.env.user.partner_id.commercial_partner_id

    def _customer_cycles_domain(self, domain):
        return [('partner_id', 'child_of', self._customer().id), *domain]

    def _customer_cycles(self, domain, **kwargs):
        return request.env['freight.container.cycle'].sudo().search(self._customer_cycles_domain(domain), **kwargs)

    def _customer_cycle(self, cycle_id):
        cycle = self._customer_cycles([('id', '=', cycle_id)])
        if not cycle:
            raise request.not_found()
        return cycle

    def _booking_options(self):
        """The customer's sites, and the depots and ports of the company's
        country, to choose from."""
        customer = self._customer()
        Port = request.env['freight.port'].sudo()
        country = request.env.company.account_fiscal_country_id
        return {
            'sites': request.env['res.partner'].sudo().search([
                '|', ('id', '=', customer.id),
                '&', ('id', 'child_of', customer.id), ('type', '=', 'delivery'),
            ]),
            'ports': Port.search([('port_type', '=', 'sea'), ('country_id', '=', country.id)]),
            'depots': Port.search([('port_type', '=', 'depot'), ('country_id', '=', country.id)]),
            'container_types': CONTAINER_TYPES,
        }

    def _parse_booking_details(self, post, errors):
        """The job details a customer posts, checked rather than trusted:
        short texts, dates, the pickup time in their time zone, a weight."""
        vals = {name: (post.get(name) or '').strip()[:_MAX_TEXT] for name in _BOOKING_TEXT_FIELDS if name in post}
        if 'delivery_instructions' in post:
            vals['delivery_instructions'] = (post.get('delivery_instructions') or '').strip()[:_MAX_NOTES]
        for name in ('last_free_day',):
            if post.get(name):
                try:
                    vals[name] = fields.Date.to_date(post[name])
                except ValueError:
                    errors[name] = _('Enter a date.')
        if post.get('pickup_datetime'):
            try:
                local = datetime.fromisoformat(post['pickup_datetime'])
            except ValueError:
                errors['pickup_datetime'] = _('Enter a date and time.')
            else:
                tz = request.env.tz
                vals['pickup_datetime'] = tz.localize(local).astimezone(pytz.utc).replace(tzinfo=None)
        if post.get('weight_kg'):
            try:
                vals['weight_kg'] = max(float(post['weight_kg']), 0.0)
            except ValueError:
                errors['weight_kg'] = _('Enter a number.')
        if post.get('door_direction') in ('rear', 'forward'):
            vals['door_direction'] = post['door_direction']
        return vals

    def _parse_booking(self, post):
        """A new container booking → (cycle values, the job's leg, job values, errors)."""
        errors = {}
        service = BOOKING_SERVICES.get(post.get('service'))
        if not service:
            errors['service'] = _('Choose what you need.')
            service = BOOKING_SERVICES['export_both']
        cycle_type, legs, leg = service
        number = normalize_container_number(post.get('container_number'))[:_MAX_TEXT]
        if not number:
            errors['container_number'] = _('Enter the container number.')
        options = self._booking_options()

        def option(name, records):
            raw = post.get(name)
            return records.filtered(lambda r: str(r.id) == raw)[:1].id

        site = option('site_id', options['sites']) or self._customer().id
        customer = self._customer()
        agent = customer.user_id if customer.user_id and customer.user_id._is_internal() else False
        cycle_vals = {
            'name': number,
            'cycle_type': cycle_type,
            'legs': legs,
            'partner_id': customer.id,
            'customer_ref': (post.get('customer_ref') or '').strip()[:_MAX_TEXT],
            'container_type': post.get('container_type') in dict(CONTAINER_TYPES) and post['container_type'],
            'site_id': site,
            'port_id': option('port_id', options['ports']),
            'depot_id': option('depot_id', options['depots']),
            'user_id': agent and agent.id,
            'company_id': request.env.company.id,
        }
        if cycle_type == 'import' and post.get('dehire_date'):
            try:
                cycle_vals['dehire_date'] = fields.Date.to_date(post['dehire_date'])
            except ValueError:
                errors['dehire_date'] = _('Enter a date.')
        job_vals = self._parse_booking_details(post, errors)
        return cycle_vals, leg, job_vals, errors

    def _booking_form(self, post=None, errors=None):
        return request.render('aveenix_freight.portal_freight_container_book', self._portal_values(
            page_name='freight_container_book', form=post or {}, errors=errors or {},
            services=BOOKING_SERVICES, **self._booking_options()))

    @http.route(['/my/freight/containers', '/my/freight/containers/page/<int:page>'],
                type='http', auth='user', website=True)
    def portal_freight_containers(self, page=1, **kw):
        total = request.env['freight.container.cycle'].sudo().search_count(self._customer_cycles_domain([]))
        pager = portal_pager(url='/my/freight/containers', total=total, page=page, step=_PPG)
        return request.render('aveenix_freight.portal_freight_containers', self._portal_values(
            cycles=self._customer_cycles([], limit=_PPG, offset=pager['offset']), pager=pager,
            status_labels=dict(CYCLE_STATUSES), page_name='freight_containers'))

    @http.route('/my/freight/containers/book', type='http', auth='user', website=True)
    def portal_freight_container_book(self, **post):
        if request.httprequest.method != 'POST':
            return self._booking_form()
        cycle_vals, leg, job_vals, errors = self._parse_booking(post)
        if not errors:
            try:
                with request.env.cr.savepoint():
                    job = request.env['freight.container.cycle'].sudo()._book(cycle_vals, leg, job_vals, online=True)
                    request.env.flush_all()
            except IntegrityError:
                errors['container_number'] = _('This container is already on an open cycle with us: see Containers.')
            except (ValidationError, UserError) as error:
                errors['container_number'] = str(error)
            else:
                return request.redirect('/my/freight/containers/%s?message=requested' % job.cycle_id.id)
        return self._booking_form(post, errors)

    @http.route('/my/freight/containers/<int:cycle_id>', type='http', auth='user', website=True)
    def portal_freight_container(self, cycle_id, message=None, **kw):
        cycle = self._customer_cycle(cycle_id)
        second = cycle.second_job_id
        can_book_second = (cycle.legs == 'both' and cycle.at_site_between_legs and second.state == 'draft'
                           and not second.portal_requested_at)  # as _request_second_leg checks
        return request.render('aveenix_freight.portal_freight_container', self._portal_values(
            cycle=cycle, message=message, can_book_second=can_book_second, form={}, errors={},
            leg_labels=dict(CONTAINER_LEGS), status_labels=dict(CYCLE_STATUSES), page_name='freight_container'))

    @http.route('/my/freight/containers/<int:cycle_id>/book_second', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_freight_container_book_second(self, cycle_id, **post):
        cycle = self._customer_cycle(cycle_id)
        errors = {}
        job_vals = self._parse_booking_details(post, errors)
        if errors:
            return request.redirect('/my/freight/containers/%s?message=invalid' % cycle.id)
        try:
            cycle._request_second_leg(job_vals)
        except UserError:
            return request.redirect('/my/freight/containers/%s?message=closed' % cycle.id)
        return request.redirect('/my/freight/containers/%s?message=requested' % cycle.id)


class FreightInvoicePortal(PortalAccount):
    """A freight invoice (Pay now from a shipment, or the link in its email)
    keeps the Freight header, as the shipment page does."""

    def _invoice_get_page_view_values(self, invoice, access_token, **kwargs):
        values = super()._invoice_get_page_view_values(invoice, access_token, **kwargs)
        if invoice.freight_shipment_id:
            values = AveenixFreight()._freight_values(**values)
        return values
