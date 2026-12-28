from datetime import date

from odoo import Command, http
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged

from .test_freight_booking import portal_card_shown


class FreightVendorJobsCommon:
    """Two vendors, one with a rate card, its driver, truck and trailer; a
    free customer and one done by the first vendor; our own driver."""

    @classmethod
    def _setup_vendor_jobs(cls, company):
        cls.company = company
        nz = cls.env.ref('base.nz')
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Metro Depot', 'code': 'VDEPOT1', 'port_type': 'depot', 'country_id': nz.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'VPORT1', 'port_type': 'sea', 'country_id': nz.id})
        Product = cls.env['product.product']
        cls.move = Product.create({'name': 'Container Move', 'type': 'service', 'freight_charge_type': 'cartage'})
        # Not sold on the shop, as freight charges are not.
        cls.waiting = Product.create({'name': 'Waiting Time', 'type': 'service', 'freight_charge_type': 'extra',
                                      'sale_ok': False})
        Partner = cls.env['res.partner']
        cls.vendor, cls.other_vendor = Partner.create([
            {'name': 'Haulage Co', 'is_company': True, 'freight_vendor': True},
            {'name': 'Road Kings', 'is_company': True, 'freight_vendor': True},
        ])
        Card = cls.env['freight.rate.card']
        Card.create({
            'name': 'Master', 'is_default': True, 'company_id': company.id, 'markup_percent': 10,
            'line_ids': [
                Command.create({'product_id': cls.move.id, 'price_20': 100, 'price_40': 100}),
                Command.create({'product_id': cls.waiting.id, 'price_20': 50, 'price_40': 50}),
            ],
        })
        # The vendor's price 80, sold at 100 with its 25% markup.
        Card.create({
            'name': 'Haulage Co Rates', 'vendor_id': cls.vendor.id, 'company_id': company.id, 'markup_percent': 25,
            'line_ids': [Command.create({'product_id': cls.move.id, 'price_20': 80, 'price_40': 80})],
        })
        cls.agent = new_test_user(cls.env, 'vendor.jobs.agent', groups='aveenix_freight.group_freight_user')
        cls.free_customer, cls.vendor_customer = Partner.create([
            {'name': 'Kiwi Exports', 'is_company': True},
            {'name': 'Tasman Timber', 'is_company': True, 'freight_vendor_id': cls.vendor.id},
        ])
        cls.driver, cls.other_vendor_driver, cls.our_driver = Partner.create([
            {'name': 'Wiremu Driver', 'parent_id': cls.vendor.id, 'freight_driver': True, 'email': 'wiremu@haulage.example.com'},
            {'name': 'Kings Driver', 'parent_id': cls.other_vendor.id, 'freight_driver': True},
            {'name': 'Harpal Singh', 'freight_driver': True},
        ])
        Vehicle = cls.env['fleet.vehicle'].sudo()
        truck_model = cls.env.ref('aveenix_freight.fleet_model_vendor_truck')
        trailer_model = cls.env.ref('aveenix_freight.fleet_model_vendor_trailer')
        cls.truck, cls.trailer, cls.other_truck = Vehicle.create([
            {'model_id': truck_model.id, 'license_plate': 'HCO101', 'freight_role': 'truck',
             'freight_vendor_id': cls.vendor.id, 'driver_id': cls.driver.id, 'company_id': company.id},
            {'model_id': trailer_model.id, 'license_plate': 'HCT202', 'freight_role': 'trailer',
             'freight_vendor_id': cls.vendor.id, 'driver_id': cls.driver.id, 'company_id': company.id},
            {'model_id': truck_model.id, 'license_plate': 'RKS303', 'freight_role': 'truck',
             'freight_vendor_id': cls.other_vendor.id, 'company_id': company.id},
        ])

    @classmethod
    def _job(cls, customer, number, legs='single'):
        """An export's first job for the customer, booked."""
        cycle = cls.env['freight.container.cycle'].create({
            'name': number, 'cycle_type': 'export', 'legs': legs, 'partner_id': customer.id,
            'site_id': customer.id, 'depot_id': cls.depot.id, 'port_id': cls.port.id,
            'container_type': '40hc', 'company_id': cls.company.id, 'user_id': cls.agent.id,
        })
        cycle.action_create_first_job()
        job = cycle.first_job_id
        job.action_book()
        return job

    @staticmethod
    def _cartage(job):
        return job.charge_line_ids.filtered(lambda charge: charge.auto_key == 'cartage')


@tagged('post_install', '-at_install')
class TestFreightVendorJobs(FreightVendorJobsCommon, AccountTestInvoicingCommon):
    """The vendors' side of container jobs: offered to every vendor or
    done by the customer's, taken, dispatched with the vendor's drivers and
    vehicles, repriced by the vendor, handed back."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_vendor_jobs(cls.env.company)

    def test_free_job_offered_and_taken(self):
        job = self._job(self.free_customer, 'CMAU7000001')
        self.assertTrue(job.vendor_offered)
        self.assertFalse(job.vendor_id)
        cartage = self._cartage(job)
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (100, 110))
        # What it pays the vendor at its rates, before it takes it.
        self.assertEqual(job._vendor_cost_estimate(self.vendor), 80)
        self.assertEqual(job._vendor_cost_estimate(self.other_vendor), 100)

        job._vendor_take(self.vendor)
        self.assertEqual(job.vendor_id, self.vendor)
        self.assertFalse(job.vendor_offered)
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (80, 100))
        with self.assertRaises(UserError):
            job._vendor_take(self.other_vendor)

        # The customer's vendor does its jobs: not offered.
        own = self._job(self.vendor_customer, 'CMAU7000002')
        self.assertEqual(own.vendor_id, self.vendor)
        self.assertFalse(own.vendor_offered)
        # Dispatched to our own driver: no longer offered.
        ours = self._job(self.free_customer, 'CMAU7000003')
        ours.driver_id = self.our_driver
        self.assertFalse(ours.vendor_offered)
        with self.assertRaises(UserError):
            ours.action_offer_to_vendors()

    def test_vendor_dispatch(self):
        job = self._job(self.vendor_customer, 'CMAU7000001')
        for driver in (self.other_vendor_driver, self.our_driver):
            with self.assertRaises(ValidationError):
                job._vendor_dispatch(driver)
        job._vendor_dispatch(self.driver, instructions='Gate 3, call on arrival')
        self.assertEqual(job.driver_id, self.driver)
        # The driver's own truck and trailer.
        self.assertEqual((job.truck_id, job.trailer_id), (self.truck, self.trailer))
        self.assertEqual(job.driver_instructions, 'Gate 3, call on arrival')
        with self.assertRaises(ValidationError):
            job._vendor_dispatch(self.driver, truck=self.other_truck)
        # No driver: offered to the vendor's drivers.
        job._vendor_dispatch(self.env['res.partner'], offer=True)
        self.assertFalse(job.driver_id)
        self.assertTrue(job.broadcast)

        # Done for the driver.
        with self.assertRaises(ValidationError):
            job._vendor_step('picked_up')
        job._vendor_dispatch(self.driver)
        job._vendor_step('picked_up')
        self.assertEqual(job.state, 'in_transit')
        job._vendor_step('delivered')
        self.assertEqual(job.state, 'delivered')

    def test_vendor_charges(self):
        job = self._job(self.vendor_customer, 'CMAU7000001')
        cartage = self._cartage(job)
        job._vendor_change_charges(costs={cartage: 90})
        self.assertEqual((cartage.cost_unit, cartage.price_unit, cartage.cost_is_manual), (90, 112.5, True))
        self.assertTrue(job.vendor_changed_charges)
        self.assertIn('Haulage Co changed its charges', job.message_ids[0].body)
        # Priced again (e.g. its weight changed): the vendor's price stays.
        job._update_charges()
        self.assertEqual(cartage.cost_unit, 90)

        # An extra at its rate (the master's: the vendor has none), and one at the vendor's price.
        job._vendor_change_charges(extra=(self.waiting, 2, None))
        extra = job.charge_line_ids.filtered('added_by_vendor')
        self.assertEqual((extra.quantity, extra.cost_unit, extra.price_unit), (2, 50, 62.5))
        job._vendor_change_charges(extra=(self.waiting, 1, 30))
        self.assertEqual(sorted(job.charge_line_ids.filtered('added_by_vendor').mapped('cost_unit')), [30, 50])
        with self.assertRaises(ValidationError):
            job._vendor_change_charges(extra=(self.move, 1, 10))
        with self.assertRaises(ValidationError):
            job._vendor_change_charges(remove=cartage)
        job._vendor_change_charges(remove=extra)
        self.assertFalse(extra.exists())

        # Invoiced: its charges can no longer change.
        job.action_depart()
        job.action_deliver()
        self.env['freight.monthly.invoice'].create({
            'date_from': date(2000, 1, 1), 'date_to': date(2100, 1, 1), 'invoice_date': date.today(),
        }).action_create_invoices()
        self.assertFalse(job._vendor_can_change_charges())
        with self.assertRaises(UserError):
            job._vendor_change_charges(costs={cartage: 95})

    def test_vendor_hands_job_back(self):
        job = self._job(self.vendor_customer, 'CMAU7000001')
        job._vendor_dispatch(self.driver)
        job._vendor_change_charges(costs={self._cartage(job): 90}, extra=(self.waiting, 1, None))
        with self.assertRaises(ValidationError):
            job._vendor_reject(' ')
        job._vendor_reject('No trucks free that day')
        self.assertFalse(job.vendor_id)
        self.assertFalse(job.driver_id)
        self.assertTrue(job.vendor_offered)
        self.assertFalse(job.vendor_changed_charges)
        # Its extra and price go: priced on the master card until another vendor takes it.
        self.assertFalse(job.charge_line_ids.filtered('added_by_vendor'))
        cartage = self._cartage(job)
        self.assertEqual((cartage.cost_unit, cartage.price_unit, cartage.cost_is_manual), (100, 110, False))
        self.assertEqual((job.rejection_ids.vendor_id, job.rejection_ids.reason),
                         (self.vendor, 'No trucks free that day'))
        self.assertIn(self.agent.partner_id, job.message_ids[0].partner_ids)
        job._vendor_take(self.other_vendor)
        self.assertEqual(job.vendor_id, self.other_vendor)

    def test_driver_rejects_vendor_job(self):
        """Back to the vendor, which dispatched them: no to-do for the agent."""
        job = self._job(self.vendor_customer, 'CMAU7000001')
        job._vendor_dispatch(self.driver)
        job._driver_reject('Flat tyre')
        self.assertFalse(job.driver_id)
        self.assertEqual(job.vendor_id, self.vendor)
        self.assertFalse(job.activity_ids)
        self.assertIn('Back to Haulage Co', job.message_ids[0].body)

    def test_second_leg_done_by_the_same_vendor(self):
        job = self._job(self.free_customer, 'CMAU7000001', legs='both')
        job._vendor_take(self.vendor)
        job._vendor_dispatch(self.driver)
        job._vendor_step('picked_up')
        job._vendor_step('delivered')
        second = job.cycle_id.second_job_id
        self.assertEqual(second.vendor_id, self.vendor)
        self.assertEqual(self._cartage(second).cost_unit, 80)


@tagged('post_install', '-at_install')
class TestFreightVendorJobsPortal(FreightVendorJobsCommon, HttpCase):
    """My Account > Jobs, Drivers & Vehicles: a vendor's people run its jobs;
    its drivers, other vendors and customers do not reach them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_vendor_jobs(cls.env.ref('website.default_website')._aveenix_freight_company())
        Partner = cls.env['res.partner']
        office = Partner.create({'name': 'Mere Office', 'parent_id': cls.vendor.id})
        new_test_user(cls.env, 'haulage.office', groups='base.group_portal', partner_id=office.id)
        office = Partner.create({'name': 'Kings Office', 'parent_id': cls.other_vendor.id})
        new_test_user(cls.env, 'kings.office', groups='base.group_portal', partner_id=office.id)
        new_test_user(cls.env, 'haulage.driver', groups='base.group_portal', partner_id=cls.driver.id,
                      name=cls.driver.name)
        new_test_user(cls.env, 'our.driver', groups='base.group_portal', partner_id=cls.our_driver.id,
                      name=cls.our_driver.name)
        contact = Partner.create({'name': 'Aroha', 'parent_id': cls.free_customer.id})
        new_test_user(cls.env, 'kiwi.customer', groups='base.group_portal', partner_id=contact.id)

    def _post(self, url, **data):
        response = self.url_open(url, data={'csrf_token': http.Request.csrf_token(self), **data})
        # The request changed records through its own environment.
        self.env.invalidate_all()
        return response

    def test_vendor_runs_a_job(self):
        job = self._job(self.free_customer, 'CMAU7000001')
        self.authenticate('haulage.office', 'haulage.office')
        home = self.url_open('/my').text
        for url in ('/my/freight/vendor/jobs', '/my/freight/vendor/fleet', '/my/freight/rates'):
            self.assertTrue(portal_card_shown(home, url), url)
        self.assertFalse(portal_card_shown(home, '/my/freight/containers'))
        self.assertFalse(portal_card_shown(home, '/my/freight/jobs'))

        self.assertIn('CMAU7000001', self.url_open('/my/freight/vendor/jobs?filterby=offered').text)
        page = self.url_open('/my/freight/vendor/jobs/%s' % job.id).text
        self.assertIn('Take this job', page)
        self.assertIn('80.00', page)
        response = self._post('/my/freight/vendor/jobs/%s/take' % job.id)
        self.assertIn('message=taken', response.url)
        self.assertEqual(job.vendor_id, self.vendor)
        self.assertIn('CMAU7000001', self.url_open('/my/freight/vendor/jobs').text)

        url = '/my/freight/vendor/jobs/%s' % job.id
        page = self.url_open(url).text
        for field in ('driver_id', 'truck_id', 'trailer_id', 'driver_instructions', 'offer', 'reason'):
            self.assertIn('name="%s"' % field, page)
        self.assertIn('<option value="%s">Waiting Time</option>' % self.waiting.id, page)
        # Another vendor's driver: nothing saved.
        response = self._post(url + '/dispatch', driver_id=str(self.other_vendor_driver.id))
        self.assertIn('message=invalid', response.url)
        self.assertFalse(job.driver_id)
        self._post(url + '/dispatch', driver_id=str(self.driver.id), driver_instructions='Gate 3')
        self.assertEqual((job.driver_id, job.truck_id, job.driver_instructions), (self.driver, self.truck, 'Gate 3'))

        cartage = self._cartage(job)
        response = self._post(url + '/charges', **{
            'cost_%s' % cartage.id: '90', 'extra_product': str(self.waiting.id), 'extra_qty': '2', 'extra_cost': ''})
        self.assertIn('message=charges', response.url)
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (90, 112.5))
        extra = job.charge_line_ids.filtered('added_by_vendor')
        self.assertEqual((extra.quantity, extra.cost_unit), (2, 50))
        page = self.url_open(url).text
        # The vendor sees its prices, not ours.
        self.assertIn('190.00', page)
        self.assertNotIn('112.50', page)
        response = self._post(url + '/charges', **{'cost_%s' % cartage.id: '-5'})
        self.assertIn('message=invalid', response.url)
        self._post(url + '/charges', **{'remove_%s' % extra.id: '1'})
        self.assertFalse(extra.exists())

        self._post(url + '/step/picked_up')
        self.assertEqual(job.state, 'in_transit')
        self._post(url + '/step/delivered')
        self.assertEqual(job.state, 'delivered')
        done = self.url_open('/my/freight/vendor/jobs?filterby=done').text
        self.assertIn('CMAU7000001', done)
        self.assertIn('Your completed jobs by month', done)

    def test_offers_and_hand_back(self):
        job = self._job(self.vendor_customer, 'CMAU7000001')
        self.authenticate('kings.office', 'kings.office')
        # Not offered (the customer's vendor does it), and not the other vendor's to open.
        self.assertNotIn('CMAU7000001', self.url_open('/my/freight/vendor/jobs?filterby=offered').text)
        self.assertEqual(self.url_open('/my/freight/vendor/jobs/%s' % job.id).status_code, 404)
        self.assertEqual(self._post('/my/freight/vendor/jobs/%s/dispatch' % job.id).status_code, 404)

        self.authenticate('haulage.office', 'haulage.office')
        url = '/my/freight/vendor/jobs/%s' % job.id
        response = self._post(url + '/reject', reason='')
        self.assertIn('message=reason', response.url)
        response = self._post(url + '/reject', reason='No trucks free')
        self.assertIn('message=rejected', response.url)
        self.assertFalse(job.vendor_id)
        self.assertIn('No trucks free', self.url_open('/my/freight/vendor/jobs?filterby=rejected').text)
        # Handed back: not offered to it again, offered to the others.
        self.assertNotIn('CMAU7000001', self.url_open('/my/freight/vendor/jobs?filterby=offered').text)
        self.assertEqual(self.url_open(url).status_code, 404)
        self.authenticate('kings.office', 'kings.office')
        self.assertIn('CMAU7000001', self.url_open('/my/freight/vendor/jobs?filterby=offered').text)
        self._post(url + '/take')
        self.assertEqual(job.vendor_id, self.other_vendor)
        # Taken meanwhile: gone for the others.
        self.authenticate('haulage.office', 'haulage.office')
        response = self._post(url + '/take')
        self.assertIn('message=gone', response.url)

    def test_drivers_see_their_vendors_jobs_only(self):
        job = self._job(self.vendor_customer, 'CMAU7000001')
        job._vendor_dispatch(self.env['res.partner'], offer=True, instructions='Back in by 5')
        # The vendor's driver: offered, and not a vendor's office.
        self.authenticate('haulage.driver', 'haulage.driver')
        home = self.url_open('/my').text
        self.assertTrue(portal_card_shown(home, '/my/freight/jobs'))
        for url in ('/my/freight/vendor/jobs', '/my/freight/rates'):
            self.assertFalse(portal_card_shown(home, url), url)
            self.assertEqual(self.url_open(url).status_code, 404, url)
        self.assertIn('CMAU7000001', self.url_open('/my/freight/jobs?filterby=offered').text)
        self._post('/my/freight/jobs/%s/take' % job.id)
        self.assertEqual(job.driver_id, self.driver)
        self.assertIn('Back in by 5', self.url_open('/my/freight/jobs/%s' % job.id).text)
        # Our driver never saw it offered.
        other = self._job(self.vendor_customer, 'CMAU7000002')
        other._vendor_dispatch(self.env['res.partner'], offer=True)
        self.authenticate('our.driver', 'our.driver')
        self.assertNotIn('CMAU7000002', self.url_open('/my/freight/jobs?filterby=offered').text)

    def test_drivers_and_vehicles(self):
        self.authenticate('haulage.office', 'haulage.office')
        self.assertIn('Wiremu Driver', self.url_open('/my/freight/vendor/fleet').text)
        response = self._post('/my/freight/vendor/drivers/invite', name='Tane Driver', email='tane@haulage.example.com',
                              phone='021 555 123')
        self.assertIn('message=invited', response.url)
        tane = self.env['res.partner'].search([('email', '=', 'tane@haulage.example.com')])
        self.assertEqual((tane.parent_id, tane.freight_driver), (self.vendor, True))
        self.assertTrue(tane.user_ids._is_portal())
        # Already signs in, or not an email address.
        for email in ('tane@haulage.example.com', 'not-an-email'):
            response = self._post('/my/freight/vendor/drivers/invite', name='Again', email=email)
            self.assertIn('message=email', response.url, email)
        self.assertEqual(self.env['res.partner'].search_count([('name', '=', 'Again')]), 0)

        response = self._post('/my/freight/vendor/vehicles/add', license_plate='hco 404', role='truck',
                              driver_id=str(tane.id))
        self.assertIn('message=vehicle_added', response.url)
        truck = self.env['fleet.vehicle'].search([('license_plate', '=', 'HCO 404')])
        self.assertEqual((truck.freight_vendor_id, truck.freight_role, truck.driver_id), (self.vendor, 'truck', tane))
        # Another vendor's driver: not added.
        response = self._post('/my/freight/vendor/vehicles/add', license_plate='X1', role='truck',
                              driver_id=str(self.other_vendor_driver.id))
        self.assertIn('message=vehicle_missing', response.url)
        self._post('/my/freight/vendor/vehicles/%s/driver' % truck.id, driver_id=str(self.driver.id))
        self.assertEqual(truck.driver_id, self.driver)
        self._post('/my/freight/vendor/vehicles/%s/remove' % truck.id)
        self.assertFalse(truck.active)
        # Not its own: not found.
        self.assertEqual(self._post('/my/freight/vendor/vehicles/%s/remove' % self.other_truck.id).status_code, 404)

        self._post('/my/freight/vendor/drivers/%s/remove' % tane.id)
        self.assertFalse(tane.active)
        self.assertFalse(tane.with_context(active_test=False).user_ids.active)
        self.assertEqual(
            self._post('/my/freight/vendor/drivers/%s/remove' % self.other_vendor_driver.id).status_code, 404)

    def test_not_a_vendor(self):
        job = self._job(self.free_customer, 'CMAU7000001')
        self.authenticate('kiwi.customer', 'kiwi.customer')
        home = self.url_open('/my').text
        self.assertFalse(portal_card_shown(home, '/my/freight/vendor/jobs'))
        for url in ('/my/freight/vendor/jobs', '/my/freight/vendor/jobs/%s' % job.id, '/my/freight/vendor/fleet'):
            self.assertEqual(self.url_open(url).status_code, 404, url)
        self.assertEqual(self._post('/my/freight/vendor/jobs/%s/take' % job.id).status_code, 404)
        self.assertFalse(job.vendor_id)
