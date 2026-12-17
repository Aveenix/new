from datetime import datetime

from odoo import http
from odoo.exceptions import UserError, ValidationError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from .test_freight_booking import portal_card_shown


class FreightDispatchCommon:
    """A container job booked, two drivers each with a truck and a trailer in Fleet."""

    @classmethod
    def _setup_dispatch(cls):
        nz = cls.env.ref('base.nz')
        Port = cls.env['freight.port']
        depot = Port.create({'name': 'Metro Depot', 'code': 'TDEPOT9', 'port_type': 'depot', 'country_id': nz.id})
        port = Port.create({'name': 'Test Port', 'code': 'TPORT9', 'port_type': 'sea', 'country_id': nz.id})
        cls.customer = cls.env['res.partner'].create({'name': 'Kiwi Exports'})
        site = cls.env['res.partner'].create({
            'name': 'Penrose Yard', 'parent_id': cls.customer.id, 'type': 'delivery',
            'street': '12 Station Rd', 'city': 'Auckland', 'country_id': nz.id,
            'freight_gate_code': '4321', 'freight_hs_instructions': 'Hi-vis on site',
        })
        cls.cycle = cls.env['freight.container.cycle'].create({
            'name': 'CMAU9915369', 'cycle_type': 'export', 'partner_id': cls.customer.id,
            'site_id': site.id, 'depot_id': depot.id, 'port_id': port.id, 'container_type': '40hc',
        })
        cls.cycle.action_create_first_job()
        cls.job = cls.cycle.first_job_id
        cls.job.write({'release_number': 'REL-55', 'pickup_datetime': datetime(2026, 12, 16, 8, 0)})
        cls.job.action_book()

        brand = cls.env['fleet.vehicle.model.brand'].create({'name': 'Isuzu'})
        model = cls.env['fleet.vehicle.model'].create({'name': 'FVZ', 'brand_id': brand.id})
        Driver = cls.env['res.partner']
        Vehicle = cls.env['fleet.vehicle']
        cls.driver, cls.other_driver = Driver.create([
            {'name': 'Harpal Singh', 'freight_driver': True},
            {'name': 'Dion Te Moni', 'freight_driver': True},
        ])
        cls.truck, cls.trailer, cls.other_truck = Vehicle.create([
            {'model_id': model.id, 'license_plate': 'MJF149', 'freight_role': 'truck', 'driver_id': cls.driver.id},
            {'model_id': model.id, 'license_plate': '3495S', 'freight_role': 'trailer', 'driver_id': cls.driver.id},
            {'model_id': model.id, 'license_plate': 'LQC639', 'freight_role': 'truck',
             'driver_id': cls.other_driver.id},
        ])


@tagged('post_install', '-at_install')
class TestFreightDispatch(FreightDispatchCommon, TransactionCase):
    """Dispatching container jobs to drivers, with their trucks and trailers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_dispatch()

    def test_driver_brings_truck_and_trailer(self):
        self.job.driver_id = self.driver
        self.assertEqual(self.job.truck_id, self.truck)
        self.assertEqual(self.job.trailer_id, self.trailer)
        # Another truck chosen by hand stays while the driver does.
        self.job.write({'truck_id': self.other_truck.id, 'release_number': 'REL-56'})
        self.assertEqual(self.job.truck_id, self.other_truck)
        # A new driver brings their own (no trailer of theirs in Fleet).
        self.job.driver_id = self.other_driver
        self.assertEqual(self.job.truck_id, self.other_truck)
        self.assertFalse(self.job.trailer_id)
        # Taken off the driver, the job has no vehicles either.
        self.job.driver_id = False
        self.assertFalse(self.job.truck_id)

    def test_pickup_and_delivery_times(self):
        self.job.driver_id = self.driver
        self.job.action_depart()
        self.assertTrue(self.job.actual_pickup_datetime)
        self.assertFalse(self.job.actual_delivery_datetime)
        # Entered by hand first (cleared after the fact): kept.
        entered = datetime(2026, 12, 15, 14, 30)
        self.job.actual_delivery_datetime = entered
        self.job.action_deliver()
        self.assertEqual(self.job.actual_delivery_datetime, entered)
        self.assertEqual(self.cycle.status, 'delivered')

    def test_mark_delivered(self):
        self.job.action_mark_delivered()
        self.assertEqual(self.job.state, 'delivered')
        self.assertTrue(self.job.actual_delivery_datetime)
        # The second leg, drafted on delivery, is not booked yet.
        with self.assertRaises(UserError):
            self.cycle.second_job_id.action_mark_delivered()

    def test_driver_accepts_their_job(self):
        self.job.driver_id = self.driver
        self.assertTrue(self.job.driver_assigned_at)
        self.assertFalse(self.job.driver_accepted_at)
        self.job._driver_step('accept')
        self.assertTrue(self.job.driver_accepted_at)
        with self.assertRaises(UserError):
            self.job._driver_step('accept')
        # Dispatched to another driver, the job waits for their answer.
        self.job.driver_id = self.other_driver
        self.assertFalse(self.job.driver_accepted_at)
        # Picking it up is accepting it.
        self.job._driver_step('picked_up')
        self.assertTrue(self.job.driver_accepted_at)
        self.assertEqual(self.job.state, 'in_transit')

    def test_driver_rejects_their_job(self):
        self.job.driver_id = self.driver
        with self.assertRaises(ValidationError):
            self.job._driver_step('reject', reason='  ')
        self.job._driver_step('reject', reason=' Truck in for service ')
        rejection = self.job.rejection_ids
        self.assertRecordValues(rejection, [{'driver_id': self.driver.id, 'reason': 'Truck in for service'}])
        self.assertTrue(rejection.assigned_at)
        # Back to the office without a driver, its agent asked to dispatch it again.
        self.assertFalse(self.job.driver_id)
        self.assertFalse(self.job.truck_id)
        self.assertIn('Harpal Singh', self.job.activity_ids.summary)
        # Once on the road, the job can no longer be rejected.
        self.job.driver_id = self.other_driver
        self.job.action_depart()
        with self.assertRaises(UserError):
            self.job._driver_step('reject', reason='Too late')

    def test_offer_to_all_drivers(self):
        self.job.driver_id = self.driver
        with self.assertRaises(UserError):
            self.job.action_offer_to_drivers()
        self.job.driver_id = False
        self.job.action_offer_to_drivers()
        self.assertTrue(self.job.broadcast)
        self.job._driver_take(self.other_driver)
        self.assertEqual(self.job.driver_id, self.other_driver)
        self.assertEqual(self.job.truck_id, self.other_truck)
        self.assertTrue(self.job.driver_accepted_at)
        self.assertFalse(self.job.broadcast)
        with self.assertRaises(UserError):
            self.job._driver_take(self.driver)
        # Dispatched by the office meanwhile, it is no longer offered either.
        self.job.driver_id = False
        self.job.action_offer_to_drivers()
        self.job.driver_id = self.driver
        self.assertFalse(self.job.broadcast)

    def test_board_has_a_column_per_driver(self):
        # As the web client groups records (read_group_expand).
        Job = self.env['freight.shipment'].with_context(read_group_expand=True)
        domain = [('cycle_id', '!=', False)]
        groups = Job.with_context(freight_dispatch_board=True).formatted_read_group(domain, ['driver_id'], ['__count'])
        drivers = {group['driver_id'][0] for group in groups if group['driver_id']}
        self.assertLessEqual({self.driver.id, self.other_driver.id}, drivers)
        # Elsewhere, only drivers that have jobs.
        groups = Job.formatted_read_group(domain, ['driver_id'], ['__count'])
        self.assertEqual([group['driver_id'] for group in groups], [False])


@tagged('post_install', '-at_install')
class TestFreightDriverPortal(FreightDispatchCommon, HttpCase):
    """My Jobs: a driver sees the jobs dispatched to them, and only those,
    and marks them picked up and delivered."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_dispatch()
        cls.user = new_test_user(cls.env, 'driver.harpal', groups='base.group_portal', partner_id=cls.driver.id)
        new_test_user(cls.env, 'driver.dion', groups='base.group_portal', partner_id=cls.other_driver.id)
        cls.job.driver_id = cls.driver

    def _post(self, url, **data):
        response = self.url_open(url, data={'csrf_token': http.Request.csrf_token(self), **data})
        # The request changed the job through its own environment.
        self.env.invalidate_all()
        return response

    def test_driver_jobs(self):
        self.authenticate('driver.harpal', 'driver.harpal')
        home = self.url_open('/my').text
        self.assertFalse(portal_card_shown(home, '/my/freight/containers'))
        html = self.url_open('/my/freight/jobs').text
        self.assertIn('CMAU9915369', html)
        page = self.url_open('/my/freight/jobs/%s' % self.job.id)
        self.assertEqual(page.status_code, 200)
        self.assertIn('REL-55', page.text)
        self.assertIn('Hi-vis on site', page.text)
        self.assertNotIn('Freight Charges', page.text)

        self._post('/my/freight/jobs/%s/picked_up' % self.job.id)
        self.assertEqual(self.job.state, 'in_transit')
        self.assertTrue(self.job.actual_pickup_datetime)
        self.assertTrue(self.job.driver_accepted_at)
        # Pressed again (another tab): nothing happens.
        response = self._post('/my/freight/jobs/%s/picked_up' % self.job.id)
        self.assertIn('message=moved', response.url)
        self.assertEqual(self.job.state, 'in_transit')

        self._post('/my/freight/jobs/%s/delivered' % self.job.id)
        self.assertEqual(self.job.state, 'delivered')
        self.assertEqual(self.cycle.status, 'delivered')
        # Delivered, it leaves the list for Completed, its page still open to the driver.
        self.assertNotIn('CMAU9915369', self.url_open('/my/freight/jobs').text)
        self.assertIn('CMAU9915369', self.url_open('/my/freight/jobs?filterby=done').text)
        self.assertEqual(self.url_open('/my/freight/jobs/%s' % self.job.id).status_code, 200)

    def test_cash_on_delivery(self):
        self.job.cash_to_collect = 115
        self.authenticate('driver.harpal', 'driver.harpal')
        url = '/my/freight/jobs/%s' % self.job.id
        self.assertIn('Collect cash from the customer', self.url_open(url).text)
        self._post(url + '/picked_up')
        self.assertIn('name="cash"', self.url_open(url).text)
        response = self._post(url + '/delivered', cash='')
        self.assertIn('message=cash', response.url)
        self.assertEqual(self.job.state, 'in_transit')
        self._post(url + '/delivered', cash='115')
        self.assertEqual(self.job.state, 'delivered')
        self.assertEqual(self.job.cash_collected, 115)
        self.assertIn('Cash with you', self.url_open('/my/freight/jobs').text)

    def test_accept_or_reject(self):
        self.authenticate('driver.harpal', 'driver.harpal')
        url = '/my/freight/jobs/%s' % self.job.id
        page = self.url_open(url).text
        self.assertIn('/accept', page)
        self.assertNotIn('/picked_up', page)
        self._post(url + '/accept')
        self.assertTrue(self.job.driver_accepted_at)
        page = self.url_open(url).text
        self.assertIn('/picked_up', page)
        self.assertNotIn('/accept"', page)

        # A reason is asked for.
        response = self._post(url + '/reject', reason='')
        self.assertIn('message=reason', response.url)
        self.assertEqual(self.job.driver_id, self.driver)
        response = self._post(url + '/reject', reason='Truck in for service')
        self.assertIn('filterby=rejected', response.url)
        self.assertFalse(self.job.driver_id)
        self.assertIn('Truck in for service', response.text)
        self.assertIn('CMAU9915369', response.text)
        self.assertEqual(self.url_open(url).status_code, 404)

    def test_offered_job_taken_by_the_first_driver(self):
        self.job.driver_id = False
        self.job.action_offer_to_drivers()
        url = '/my/freight/jobs/%s' % self.job.id
        self.authenticate('driver.dion', 'driver.dion')
        # A driver with nothing to do still has My Jobs, to take offered jobs.
        self.assertTrue(portal_card_shown(self.url_open('/my').text, '/my/freight/jobs'))
        self.assertIn('CMAU9915369', self.url_open('/my/freight/jobs?filterby=offered').text)
        page = self.url_open(url)
        self.assertEqual(page.status_code, 200)
        self.assertIn('Take this job', page.text)
        # Not theirs yet: no steps on it.
        self.assertEqual(self._post(url + '/picked_up').status_code, 404)
        self._post(url + '/take')
        self.assertEqual(self.job.driver_id, self.other_driver)
        self.assertTrue(self.job.driver_accepted_at)

        self.authenticate('driver.harpal', 'driver.harpal')
        response = self._post(url + '/take')
        self.assertIn('message=gone', response.url)
        self.assertEqual(self.job.driver_id, self.other_driver)
        self.assertNotIn('CMAU9915369', self.url_open('/my/freight/jobs?filterby=offered').text)
        self.assertEqual(self.url_open(url).status_code, 404)

    def test_other_driver_cannot_see_job(self):
        self.authenticate('driver.dion', 'driver.dion')
        self.assertNotIn('CMAU9915369', self.url_open('/my/freight/jobs').text)
        self.assertEqual(self.url_open('/my/freight/jobs/%s' % self.job.id).status_code, 404)
        self.assertEqual(self._post('/my/freight/jobs/%s/picked_up' % self.job.id).status_code, 404)
        self.assertEqual(self.job.state, 'booked')
