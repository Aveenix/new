from datetime import timedelta

from psycopg2 import IntegrityError

from odoo import fields

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger


@tagged('post_install', '-at_install')
class TestFreightContainer(TransactionCase):
    """Container cartage: a container number on one open cycle at a time,
    its two jobs (export: depot → site → port, import: port → site → depot)
    and the container status the customer follows across them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        nz = cls.env.ref('base.nz')
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Metro Depot', 'code': 'TDEPOT1', 'port_type': 'depot', 'country_id': nz.id})
        cls.port = Port.create({'name': 'Test Port', 'code': 'TPORT1', 'port_type': 'sea', 'country_id': nz.id})
        cls.customer = cls.env['res.partner'].create({'name': 'Kiwi Exports', 'email': 'ops@kiwi.example.com'})
        cls.site = cls.env['res.partner'].create({
            'name': 'Penrose Yard', 'parent_id': cls.customer.id, 'type': 'delivery',
            'street': '12 Station Rd', 'city': 'Auckland', 'country_id': nz.id,
            'freight_gate_code': '4321', 'freight_hs_instructions': 'Hi-vis on site',
        })

    def _cycle(self, cycle_type='export', legs='both', number='CMAU9915369'):
        return self.env['freight.container.cycle'].create({
            'name': number,
            'cycle_type': cycle_type,
            'legs': legs,
            'partner_id': self.customer.id,
            'customer_ref': 'PO-77',
            'site_id': self.site.id,
            'depot_id': self.depot.id,
            'port_id': self.port.id,
            'container_type': '40hc',
        })

    def _first_job(self, cycle):
        cycle.action_create_first_job()
        return cycle.first_job_id

    def _run(self, job, arrive=False):
        job.action_book()
        job.action_depart()
        if arrive:
            job.action_arrive()
        job.action_deliver()

    def test_confirm_bookings_together(self):
        """Draft jobs (second legs, online requests) confirmed together, as
        v14 Confirm Orders did; only drafts."""
        jobs = self._first_job(self._cycle()) | self._first_job(self._cycle(number='MSCU1234565'))
        jobs.action_confirm_bookings()
        self.assertEqual(jobs.mapped('state'), ['booked', 'booked'])
        with self.assertRaises(UserError):
            jobs.action_confirm_bookings()

    def test_site_added_from_contacts_tab(self):
        """A site added in its company's Contacts tab pop-up takes its gate
        code and H&S instructions there, and its container jobs take them."""
        agent = new_test_user(self.env, 'freight.site.agent',
                              groups='aveenix_freight.group_freight_user,base.group_partner_manager')
        with Form(self.customer.with_user(agent)) as customer:
            with customer.child_ids.new() as site:
                site.type = 'delivery'
                site.name = 'Onehunga Yard'
                site.freight_gate_code = '9090'
                site.freight_hs_instructions = 'Hard hats on'
        site = self.customer.child_ids.filtered(lambda p: p.name == 'Onehunga Yard')
        self.assertEqual((site.freight_gate_code, site.freight_hs_instructions), ('9090', 'Hard hats on'))
        cycle = self._cycle()
        cycle.site_id = site
        job = self._first_job(cycle)
        self.assertEqual((job.site_gate_code, job.site_hs_instructions), ('9090', 'Hard hats on'))

    def test_container_number_format(self):
        self.assertEqual(self._cycle(number='cmau 991536-9').name, 'CMAU9915369')
        for number in ('CMA9915369', 'CMAU991536', 'CMAU99153699'):
            with self.subTest(number=number), self.assertRaises(ValidationError):
                self._cycle(number=number)

    def test_one_open_cycle_per_container(self):
        cycle = self._cycle()
        with self.assertRaises(IntegrityError), mute_logger('odoo.sql_db'), self.cr.savepoint():
            self._cycle()
        cycle.action_cancel()
        # Once that cycle is over the number starts a new one; the old stays.
        self.assertEqual(self._cycle().state, 'open')
        self.assertEqual(self.env['freight.container.cycle'].search_count([('name', '=', 'CMAU9915369')]), 2)

    def test_export_cycle(self):
        cycle = self._cycle()
        self.assertEqual(cycle.status, 'draft')
        self.assertEqual(cycle.container_location, self.depot.display_name)

        empty = self._first_job(cycle)
        self.assertEqual((empty.container_leg, empty.mode, empty.state), ('empty_delivery', 'road', 'draft'))
        self.assertEqual(empty.origin_port_id, self.depot)
        self.assertIn('Station Rd', empty.destination_address)
        self.assertEqual(empty.container_number, 'CMAU9915369')
        self.assertEqual((empty.customer_ref, empty.site_gate_code, empty.site_hs_instructions),
                         ('PO-77', '4321', 'Hi-vis on site'))
        empty.write({'release_number': 'REL-1', 'door_direction': 'rear'})

        empty.action_book()
        self.assertEqual(cycle.status, 'booked')
        empty.action_depart()
        self.assertEqual(cycle.status, 'in_transit')
        empty.action_deliver()
        self.assertEqual((cycle.status, cycle.state), ('delivered', 'open'))
        self.assertIn('Station Rd', cycle.container_location)

        # The full leg is drafted, from the site to the port, for the
        # customer to book once the container is packed.
        full = cycle.second_job_id
        self.assertEqual((full.container_leg, full.state), ('full_export', 'draft'))
        self.assertIn('Station Rd', full.origin_address)
        self.assertEqual(full.destination_port_id, self.port)
        self.assertEqual((full.release_number, full.door_direction, full.customer_ref), ('REL-1', 'rear', 'PO-77'))

        cycle.action_packing()
        self.assertEqual(cycle.status, 'packing')
        cycle.action_fcl_ready()
        self.assertEqual(cycle.status, 'fcl_ready')
        full.action_book()
        self.assertEqual(cycle.status, 'fcl_ready', 'Still at the site until the truck takes it.')
        full.action_depart()
        self.assertEqual(cycle.status, 'in_transit')
        with self.assertRaises(UserError):
            cycle.action_packing()
        full.action_deliver()
        self.assertEqual((cycle.status, cycle.state), ('delivered', 'done'))
        self.assertEqual(cycle.container_location, self.port.display_name)

        # The container number finds both jobs.
        self.assertEqual(self.env['freight.shipment'].search([('container_number', 'ilike', '9915369')]), empty | full)

    def test_import_cycle(self):
        cycle = self._cycle(cycle_type='import')
        full = self._first_job(cycle)
        self.assertEqual(full.container_leg, 'full_import')
        self.assertEqual(full.origin_port_id, self.port)
        full.action_book()
        full.action_depart()
        full.action_arrive()
        self.assertEqual(cycle.status, 'at_port')
        full.action_deliver()
        cycle.action_devanning()
        self.assertEqual(cycle.status, 'devanning')
        cycle.action_mty_ready()
        self.assertEqual(cycle.status, 'mty_ready')

        empty = cycle.second_job_id
        self.assertEqual(empty.container_leg, 'empty_return')
        self.assertEqual(empty.destination_port_id, self.depot)
        self._run(empty)
        self.assertEqual((cycle.status, cycle.state), ('dehired', 'done'))
        self.assertEqual(cycle.container_location, self.depot.display_name)

    def test_dehire_date_and_last_free_day_alerts(self):
        today = fields.Date.context_today(self.env['freight.shipment'])
        cycle = self._cycle(cycle_type='import')
        cycle.dehire_date = today + timedelta(days=2)
        full = self._first_job(cycle)
        full.last_free_day = today
        self.assertEqual(full.deadline_state, 'due')
        self._run(full, arrive=True)
        self.assertFalse(full.deadline_state, 'Done: no alert.')
        # The empty return has the de-hire date as its last free day, and
        # follows it when it changes.
        empty = cycle.second_job_id
        self.assertEqual(empty.last_free_day, today + timedelta(days=2))
        self.assertEqual(empty.deadline_state, 'warning')
        cycle.dehire_date = today + timedelta(days=10)
        self.assertEqual(empty.last_free_day, today + timedelta(days=10))
        self.assertFalse(empty.deadline_state)
        cycle.dehire_date = today - timedelta(days=1)
        Job = self.env['freight.shipment']
        self.assertEqual(Job.search([('deadline_state', 'in', ['due']), ('cycle_id', '=', cycle.id)]), empty)
        self.assertFalse(Job.search([('deadline_state', 'in', ['warning']), ('cycle_id', '=', cycle.id)]))

    def test_single_leg(self):
        # Another carrier brings the empty; we take the full one to the port.
        cycle = self._cycle(legs='single')
        cycle.action_create_second_job()
        job = cycle.second_job_id
        self.assertFalse(cycle.can_create_first)
        with self.assertRaises(ValidationError):
            cycle._create_job('empty_delivery')
        self._run(job)
        self.assertEqual((cycle.status, cycle.state), ('delivered', 'done'))
        self.assertFalse(cycle.first_job_id)

    def test_other_carrier_takes_second_leg(self):
        cycle = self._cycle()
        self._run(self._first_job(cycle))
        cycle.second_job_id.action_cancel()
        self.assertEqual(len(cycle.shipment_ids), 2, 'A cancelled second job is not drafted again.')
        self.assertEqual(cycle.state, 'open')
        cycle.legs = 'single'
        self.assertEqual(cycle.state, 'done')

    def test_cancel_cycle(self):
        cycle = self._cycle()
        first = self._first_job(cycle)
        self._run(first)
        second = cycle.second_job_id
        cycle.action_cancel()
        self.assertEqual((cycle.state, cycle.status), ('cancelled', 'cancelled'))
        self.assertEqual((first.state, second.state), ('delivered', 'cancelled'))
        self.assertEqual(len(cycle.shipment_ids), 2)

    def test_legs_fit_the_cycle(self):
        cycle = self._cycle()
        with self.assertRaises(ValidationError):
            cycle._create_job('full_import')
        self._first_job(cycle)
        with self.assertRaises(ValidationError):
            cycle._create_job('empty_delivery')
        with self.assertRaises(ValidationError):
            cycle.cycle_type = 'import'

    def test_container_job_not_invoiced_on_booking(self):
        cycle = self._cycle()
        job = self._first_job(cycle)
        job.amount = 250.0
        job.action_book()
        self.assertFalse(job.invoice_ids)
        self.assertEqual(job.payment_state, 'none')
        with self.assertRaises(UserError):
            job.action_create_invoice()
