from odoo import Command, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request
from odoo.addons.portal.controllers.portal import pager as portal_pager

from ..models.freight_shipment import DISPATCH_STATES
from .portal import _MAX_NOTES, _MAX_TEXT, _PPG, _SUMMARY_MONTHS, FreightPortal

# The vendor's job list, by tab.
_VENDOR_TABS = ('dispatch', 'progress', 'offered', 'done', 'rejected')


def _amount(value):
    """A price typed in a form: a number, 0 or more; None when left empty."""
    value = (value or '').strip()
    if not value:
        return None
    amount = float(value)
    if amount < 0:
        raise ValueError(value)
    return amount


class FreightVendorPortal(FreightPortal):
    """My Account > Jobs, Drivers & Vehicles: a vendor's people run its
    container jobs. They take the jobs offered to every vendor, dispatch
    their drivers, trucks and trailers, set their prices and extras, mark
    the jobs done for drivers without My Account, or hand a job back; and
    they invite their drivers and keep their trucks and trailers.

    Jobs, drivers and vehicles are not open to portal users: these pages
    read and write them as sudo, only the vendor's own (the jobs it does or
    that are offered to it), and only for its people, not its drivers."""

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        if 'freight_vendor_job_count' in counters:
            values['freight_vendor_job_count'] = (
                len(self._vendor_offered_jobs()) + len(self._vendor_jobs(self._tab_domain('dispatch'))))
        return values

    def _vendor_jobs(self, domain, **kwargs):
        vendor = self._vendor()
        if not vendor:
            return request.env['freight.shipment']
        return request.env['freight.shipment'].sudo().search(
            [('vendor_id', '=', vendor.id), ('cycle_id', '!=', False), *domain],
            **{'order': 'pickup_datetime, id', **kwargs})

    def _vendor_offered_jobs(self, domain=()):
        """Booked jobs of the website's freight company offered to every
        vendor, except the ones this vendor handed back."""
        vendor = self._vendor()
        if not vendor:
            return request.env['freight.shipment']
        return request.env['freight.shipment'].sudo().search([
            ('vendor_offered', '=', True), ('state', '=', 'booked'), ('cycle_id', '!=', False),
            ('vendor_id', '=', False), ('driver_id', '=', False),
            ('company_id', '=', request.website._aveenix_freight_company().id),
            '!', ('rejection_ids.vendor_id', '=', vendor.id), *domain,
        ], order='pickup_datetime, id')

    def _vendor_job(self, job_id):
        job = self._vendor_jobs([('id', '=', job_id), ('state', 'not in', ('draft', 'cancelled'))])
        if not job:
            raise request.not_found()
        return job

    @staticmethod
    def _tab_domain(filterby):
        return {
            # Booked, no driver yet (or offered to the vendor's drivers).
            'dispatch': [('state', '=', 'booked'), ('driver_id', '=', False)],
            'progress': [('state', 'in', DISPATCH_STATES), ('driver_id', '!=', False)],
            'done': [('state', '=', 'delivered')],
        }[filterby]

    def _vendor_drivers(self, vendor):
        return request.env['res.partner'].sudo().search([
            ('commercial_partner_id', '=', vendor.id), ('id', '!=', vendor.id), ('freight_driver', '=', True),
        ], order='name')

    def _vendor_vehicles(self, vendor):
        return request.env['fleet.vehicle'].sudo().search(
            [('freight_vendor_id', '=', vendor.id)], order='freight_role desc, license_plate')

    def _month_summary(self, vendor):
        """Its completed jobs of the last months: (month, jobs, its charges)."""
        groups = request.env['freight.shipment'].sudo()._read_group(
            [('vendor_id', '=', vendor.id), ('cycle_id', '!=', False), ('state', '=', 'delivered'),
             ('actual_delivery_datetime', '!=', False)],
            ['actual_delivery_datetime:month'], ['__count', 'cost_total:sum'],
            order='actual_delivery_datetime:month desc', limit=_SUMMARY_MONTHS)
        return [{'month': month, 'count': count, 'cost': cost} for month, count, cost in groups]

    # ── Jobs ─────────────────────────────────────────────────────────────

    @http.route(['/my/freight/vendor/jobs', '/my/freight/vendor/jobs/page/<int:page>'],
                type='http', auth='user', website=True)
    def portal_vendor_jobs(self, filterby='dispatch', page=1, message=None, **kw):
        """Jobs, by tab: To Dispatch, In Progress, Offered (to take),
        Completed (with the months summed up) and Rejected (handed back)."""
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        filterby = filterby if filterby in _VENDOR_TABS else 'dispatch'
        values = {
            'filterby': filterby, 'message': message, 'page_name': 'freight_vendor_jobs',
            'dispatch_count': len(self._vendor_jobs(self._tab_domain('dispatch'))),
            'progress_count': len(self._vendor_jobs(self._tab_domain('progress'))),
            'offered_count': len(self._vendor_offered_jobs()),
        }
        if filterby in ('done', 'rejected'):
            if filterby == 'done':
                Model, domain, order = request.env['freight.shipment'].sudo(), [
                    ('vendor_id', '=', vendor.id), ('cycle_id', '!=', False), *self._tab_domain('done'),
                ], 'actual_delivery_datetime desc, id desc'
                values.update(summary=self._month_summary(vendor),
                              summary_currency=request.website._aveenix_freight_company().currency_id)
            else:
                Model, domain, order = request.env['freight.job.rejection'].sudo(), [
                    ('vendor_id', '=', vendor.id)], 'create_date desc, id desc'
            pager = portal_pager(url='/my/freight/vendor/jobs', url_args={'filterby': filterby},
                                 total=Model.search_count(domain), page=page, step=_PPG)
            values.update(pager=pager, records=Model.search(domain, order=order, limit=_PPG, offset=pager['offset']))
        elif filterby == 'offered':
            values['records'] = self._vendor_offered_jobs()
        else:
            values['records'] = self._vendor_jobs(self._tab_domain(filterby))
        return request.render('aveenix_freight.portal_vendor_jobs', self._portal_values(**values))

    @http.route('/my/freight/vendor/jobs/<int:job_id>', type='http', auth='user', website=True)
    def portal_vendor_job(self, job_id, message=None, **kw):
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        job = self._vendor_jobs([('id', '=', job_id), ('state', 'not in', ('draft', 'cancelled'))])
        offered = not job
        if offered:
            job = self._vendor_offered_jobs([('id', '=', job_id)])
            if not job:
                raise request.not_found()
        vehicles = self._vendor_vehicles(vendor)
        return request.render('aveenix_freight.portal_vendor_job', self._portal_values(
            job=job, offered=offered, message=message, page_name='freight_vendor_job',
            estimate=job._vendor_cost_estimate(vendor) if offered else 0.0,
            drivers=self._vendor_drivers(vendor),
            trucks=vehicles.filtered(lambda v: v.freight_role == 'truck'),
            trailers=vehicles.filtered(lambda v: v.freight_role == 'trailer'),
            extras=request.env['product.product'].sudo().search([('freight_charge_type', '=', 'extra')], order='name'),
            can_change=not offered and job._vendor_can_change_charges(),
            dispatch_states=DISPATCH_STATES,
        ))

    @http.route('/my/freight/vendor/jobs/<int:job_id>/take', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_vendor_job_take(self, job_id, **kw):
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        job = self._vendor_offered_jobs([('id', '=', job_id)])
        if not job:
            # Another vendor took it first, or we dispatched it.
            return request.redirect('/my/freight/vendor/jobs?filterby=offered&message=gone')
        job._vendor_take(vendor)
        return request.redirect('/my/freight/vendor/jobs/%s?message=taken' % job.id)

    @http.route('/my/freight/vendor/jobs/<int:job_id>/reject', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_vendor_job_reject(self, job_id, reason=None, **kw):
        job = self._vendor_job(job_id)
        try:
            job._vendor_reject((reason or '')[:_MAX_NOTES])
        except ValidationError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=reason' % job.id)
        except UserError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=moved' % job.id)
        return request.redirect('/my/freight/vendor/jobs?filterby=rejected&message=rejected')

    @http.route('/my/freight/vendor/jobs/<int:job_id>/dispatch', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_vendor_job_dispatch(self, job_id, driver_id=None, truck_id=None, trailer_id=None,
                                   driver_instructions=None, offer=None, **kw):
        job = self._vendor_job(job_id)
        vendor = job.vendor_id
        vehicles = self._vendor_vehicles(vendor)
        try:
            driver = self._vendor_drivers(vendor).filtered(lambda d: d.id == int(driver_id or 0))
            truck = vehicles.filtered(lambda v: v.id == int(truck_id or 0) and v.freight_role == 'truck')
            trailer = vehicles.filtered(lambda v: v.id == int(trailer_id or 0) and v.freight_role == 'trailer')
        except ValueError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=invalid' % job.id)
        if (driver_id and not driver) or (truck_id and not truck) or (trailer_id and not trailer):
            return request.redirect('/my/freight/vendor/jobs/%s?message=invalid' % job.id)
        try:
            job._vendor_dispatch(driver, truck=truck, trailer=trailer,
                                 instructions=(driver_instructions or '').strip()[:_MAX_NOTES], offer=bool(offer))
        except ValidationError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=invalid' % job.id)
        except UserError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=moved' % job.id)
        return request.redirect('/my/freight/vendor/jobs/%s?message=dispatched' % job.id)

    @http.route('/my/freight/vendor/jobs/<int:job_id>/charges', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_vendor_job_charges(self, job_id, **post):
        """Its prices (cost_<charge>), an extra (extra_product, extra_qty,
        extra_cost: its rate when empty) and the extras it removes
        (remove_<charge>)."""
        job = self._vendor_job(job_id)
        costs = {}
        extra = None
        try:
            for charge in job.charge_line_ids:
                cost = _amount(post.get('cost_%s' % charge.id))
                if cost is not None:
                    costs[charge] = cost
            remove = job.charge_line_ids.filtered(lambda c: post.get('remove_%s' % c.id))
            product_id = int(post.get('extra_product') or 0)
            if product_id:
                product = request.env['product.product'].sudo().browse(product_id).exists()
                extra = (product, _amount(post.get('extra_qty')) or 0.0, _amount(post.get('extra_cost')))
        except ValueError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=invalid' % job.id)
        try:
            job._vendor_change_charges(costs=costs, extra=extra, remove=remove)
        except ValidationError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=invalid' % job.id)
        except UserError:
            return request.redirect('/my/freight/vendor/jobs/%s?message=invoiced' % job.id)
        return request.redirect('/my/freight/vendor/jobs/%s?message=charges' % job.id)

    @http.route('/my/freight/vendor/jobs/<int:job_id>/step/<string:step>', type='http', auth='user',
                website=True, methods=['POST'])
    def portal_vendor_job_step(self, job_id, step, cash=None, **kw):
        job = self._vendor_job(job_id)
        try:
            cash = float(cash) if cash not in (None, '') else None
        except ValueError:
            cash = -1.0
        try:
            job._vendor_step(step, cash=cash)
        except ValidationError:
            # No driver yet, or no cash amount on delivery.
            step = 'cash' if job.driver_id else 'driver'
        except UserError:
            step = 'moved'
        return request.redirect('/my/freight/vendor/jobs/%s?message=%s' % (job.id, step))

    # ── Drivers & Vehicles ───────────────────────────────────────────────

    @http.route('/my/freight/vendor/fleet', type='http', auth='user', website=True)
    def portal_vendor_fleet(self, message=None, **kw):
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        drivers = self._vendor_drivers(vendor)
        users = drivers.with_context(active_test=False).user_ids
        return request.render('aveenix_freight.portal_vendor_fleet', self._portal_values(
            drivers=drivers, vehicles=self._vendor_vehicles(vendor), message=message,
            # Whether each driver signs in: invited (no sign-in yet), or not at all.
            access={driver.id: (users.filtered(lambda u: u.partner_id == driver and u.active)[:1]) for driver in drivers},
            page_name='freight_vendor_fleet'))

    @http.route('/my/freight/vendor/drivers/invite', type='http', auth='user', website=True, methods=['POST'])
    def portal_vendor_driver_invite(self, name=None, email=None, phone=None, **kw):
        """A new driver of the vendor, invited by email to sign in and see
        the jobs it dispatches to them."""
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        name, email, phone = ((value or '').strip()[:_MAX_TEXT] for value in (name, email, phone))
        if not (name and email):
            return request.redirect('/my/freight/vendor/fleet?message=missing')
        try:
            with request.env.cr.savepoint():
                driver = request.env['res.partner'].sudo().create({
                    'name': name, 'email': email, 'phone': phone or False, 'parent_id': vendor.id,
                    'type': 'contact', 'freight_driver': True,
                })
                wizard = request.env['portal.wizard'].sudo().create({'partner_ids': [Command.set(driver.ids)]})
                wizard.user_ids.with_company(request.website._aveenix_freight_company()).action_grant_access()
        except (UserError, ValidationError):
            # Not an email address, or one that already signs in.
            return request.redirect('/my/freight/vendor/fleet?message=email')
        return request.redirect('/my/freight/vendor/fleet?message=invited')

    @http.route('/my/freight/vendor/drivers/<int:driver_id>/remove', type='http', auth='user', website=True,
                methods=['POST'])
    def portal_vendor_driver_remove(self, driver_id, **kw):
        """A driver who no longer drives for the vendor: no more sign-in,
        off its trucks and trailers. Their past jobs keep their name."""
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        driver = self._vendor_drivers(vendor).filtered(lambda d: d.id == driver_id)
        if not driver:
            raise request.not_found()
        wizard = request.env['portal.wizard'].sudo().create({'partner_ids': [Command.set(driver.ids)]})
        for wizard_user in wizard.user_ids.filtered('is_portal'):
            wizard_user.action_revoke_access()
        self._vendor_vehicles(vendor).filtered(lambda v: v.driver_id == driver).driver_id = False
        driver.active = False
        return request.redirect('/my/freight/vendor/fleet?message=removed')

    @http.route('/my/freight/vendor/vehicles/add', type='http', auth='user', website=True, methods=['POST'])
    def portal_vendor_vehicle_add(self, license_plate=None, role=None, driver_id=None, **kw):
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        plate = (license_plate or '').strip().upper()[:_MAX_TEXT]
        try:
            driver = self._vendor_drivers(vendor).filtered(lambda d: d.id == int(driver_id or 0))
        except ValueError:
            driver = None
        # A driver given must be one of the vendor's.
        if not plate or role not in ('truck', 'trailer') or driver is None or (driver_id and not driver):
            return request.redirect('/my/freight/vendor/fleet?message=vehicle_missing')
        request.env['fleet.vehicle'].sudo().create({
            'model_id': request.env.ref('aveenix_freight.fleet_model_vendor_%s' % role).id,
            'license_plate': plate,
            'freight_role': role,
            'freight_vendor_id': vendor.id,
            'driver_id': driver.id,
            'company_id': request.website._aveenix_freight_company().id,
        })
        return request.redirect('/my/freight/vendor/fleet?message=vehicle_added')

    @http.route('/my/freight/vendor/vehicles/<int:vehicle_id>/<string:action>', type='http', auth='user',
                website=True, methods=['POST'])
    def portal_vendor_vehicle_update(self, vehicle_id, action, driver_id=None, **kw):
        """Its usual driver changed, or the vehicle removed (archived: the
        jobs done with it keep it)."""
        vendor = self._vendor()
        if not vendor:
            raise request.not_found()
        vehicle = self._vendor_vehicles(vendor).filtered(lambda v: v.id == vehicle_id)
        if not vehicle or action not in ('driver', 'remove'):
            raise request.not_found()
        if action == 'remove':
            vehicle.active = False
            return request.redirect('/my/freight/vendor/fleet?message=vehicle_removed')
        try:
            driver = self._vendor_drivers(vendor).filtered(lambda d: d.id == int(driver_id or 0))
        except ValueError:
            driver = None
        if driver is None or (driver_id and not driver):
            return request.redirect('/my/freight/vendor/fleet?message=vehicle_missing')
        vehicle.driver_id = driver
        return request.redirect('/my/freight/vendor/fleet?message=saved')
