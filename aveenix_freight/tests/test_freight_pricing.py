from datetime import date

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged


@tagged('post_install', '-at_install')
class TestFreightPricing(AccountTestInvoicingCommon):
    """Container job charges: cartage from the customer's rate card (or the
    default one), overweight surcharges, the single leg charge, depot and
    port booking fees, extras, prices set by hand, and the FAF and
    congestion rates by date."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.gst = cls.env['account.tax'].create({'name': 'GST 15%', 'amount': 15, 'type_tax_use': 'sale'})
        cls.no_gst = cls.env['account.tax'].create({'name': 'No GST', 'amount': 0, 'type_tax_use': 'sale'})
        cls.cartage = ref('aveenix_freight.product_freight_cartage')
        cls.overweight = ref('aveenix_freight.product_freight_overweight')
        cls.single_leg = ref('aveenix_freight.product_freight_single_leg')
        cls.booking_fee = ref('aveenix_freight.product_freight_booking_fee')
        cls.futile_trip = ref('aveenix_freight.product_freight_futile_trip')
        for product in cls.cartage | cls.overweight | cls.single_leg | cls.futile_trip:
            product.taxes_id = [Command.set(cls.gst.ids)]
        cls.booking_fee.taxes_id = [Command.set(cls.no_gst.ids)]

        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Metro Depot', 'code': 'PDEPOT', 'port_type': 'depot', 'country_id': country.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'PPORT', 'port_type': 'sea', 'country_id': country.id})
        Fee = cls.env['freight.port.fee']
        Fee.create({'port_id': cls.depot.id, 'name': 'VBS Fee', 'amount': 28.5})
        cls.peak_fee = Fee.create({'port_id': cls.depot.id, 'name': 'VBS Fee – Peak', 'amount': 73.5, 'auto_apply': False})
        Fee.create({'port_id': cls.port.id, 'name': 'Port VBS', 'amount': 60})

        cls.card = cls.env['freight.rate.card'].create({
            'name': 'Kiwi rates',
            'line_ids': [
                Command.create({'product_id': cls.cartage.id, 'container_size': '40', 'container_load': 'empty',
                                'price': 95}),
                Command.create({'product_id': cls.cartage.id, 'container_size': '40', 'container_load': 'full',
                                'price': 228}),
                Command.create({'product_id': cls.cartage.id, 'container_type': '20gp', 'basis': 'tonne',
                                'price': 14}),
                Command.create({'product_id': cls.overweight.id, 'container_load': 'full',
                                'min_weight_kg': 25001, 'max_weight_kg': 28000, 'price': 45}),
                Command.create({'product_id': cls.overweight.id, 'container_load': 'full',
                                'min_weight_kg': 28001, 'max_weight_kg': 31000, 'price': 100}),
                Command.create({'product_id': cls.single_leg.id, 'container_size': '40', 'container_load': 'empty',
                                'price': 55}),
                Command.create({'product_id': cls.futile_trip.id, 'price': 125}),
            ],
        })
        cls.customer = cls.env['res.partner'].create({
            'name': 'Kiwi Exports', 'is_company': True, 'freight_rate_card_id': cls.card.id,
        })
        cls.site = cls.env['res.partner'].create({
            'name': 'Penrose Yard', 'parent_id': cls.customer.id, 'type': 'delivery',
            'street': '12 Station Rd', 'city': 'Auckland', 'country_id': country.id,
        })
        # Closer than the 40' full rate: this site and port only.
        cls.card.line_ids = [Command.create({
            'product_id': cls.cartage.id, 'container_size': '40', 'container_load': 'full',
            'site_ids': [Command.set(cls.site.ids)], 'port_ids': [Command.set(cls.port.ids)], 'price': 260,
        })]

    def _cycle(self, partner=None, legs='both', container_type='40hc', number='CMAU9915369', cycle_type='export'):
        partner = partner or self.customer
        return self.env['freight.container.cycle'].create({
            'name': number,
            'cycle_type': cycle_type,
            'legs': legs,
            'partner_id': partner.id,
            'site_id': self.site.id,
            'depot_id': self.depot.id,
            'port_id': self.port.id,
            'container_type': container_type,
        })

    def _first_job(self, cycle):
        cycle.action_create_first_job()
        return cycle.first_job_id

    def _deliver(self, job):
        job.action_book()
        job.action_depart()
        job.action_deliver()

    def _charges(self, job):
        """{description: (quantity, unit price)} of the job's charges."""
        return {charge.name: (charge.quantity, charge.price_unit) for charge in job.charge_line_ids}

    def test_export_cycle_priced(self):
        cycle = self._cycle()
        empty = self._first_job(cycle)
        self.assertEqual(self._charges(empty), {
            "Container Cartage (40' High Cube, Empty)": (1.0, 95.0),
            'VBS Fee': (1.0, 28.5),
        })
        self.assertEqual(empty.amount, 123.5)
        # GST on the cartage only: the booking fee's product has none.
        self.assertAlmostEqual(empty.amount_tax, 14.25)
        self.assertAlmostEqual(empty.amount_total, 137.75)

        # The second leg: the rate for its site and port beats the general one.
        self._deliver(empty)
        full = cycle.second_job_id
        self.assertEqual(self._charges(full), {
            "Container Cartage (40' High Cube, Full)": (1.0, 260.0),
            'Port VBS': (1.0, 60.0),
        })
        self.assertFalse(full.has_missing_rate)
        self.assertEqual(full.rate_card_id, self.card)

    def test_default_rate_card_and_product_price(self):
        other = self.env['res.partner'].create({'name': 'Walk-in Customer'})
        default = self.env['freight.rate.card'].create({
            'name': 'Standard', 'is_default': True,
            'line_ids': [Command.create({'product_id': self.cartage.id, 'price': 150})],
        })
        job = self._first_job(self._cycle(partner=other))
        self.assertEqual(job.rate_card_id, default)
        self.assertEqual(job.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage').price_unit, 150)

        # No rate card at all: the product's price, and a warning when it has none.
        default.active = False
        job.action_update_charges()
        job.invalidate_recordset(['rate_card_id'])
        self.assertFalse(job.rate_card_id)
        self.assertTrue(job.has_missing_rate)
        self.cartage.list_price = 80
        job.action_update_charges()
        self.assertEqual(job.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage').price_unit, 80)
        self.assertFalse(job.has_missing_rate)

    def test_overweight_and_per_tonne(self):
        cycle = self._cycle(cycle_type='import')
        full = self._first_job(cycle)  # full import: port → site
        full.weight_kg = 26000
        self.assertEqual(self._charges(full)['Overweight Charge'], (1.0, 45.0))
        full.weight_kg = 29000
        self.assertEqual(self._charges(full)['Overweight Charge'], (1.0, 100.0))
        full.weight_kg = 20000
        self.assertNotIn('Overweight Charge', self._charges(full))
        self.assertEqual(full.amount, 260 + 60)

        scrap = self._first_job(self._cycle(container_type='20gp', number='TCLU1234567', cycle_type='import'))
        scrap.weight_kg = 17680
        cartage = scrap.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')
        self.assertEqual((cartage.quantity, cartage.price_unit, cartage.price_subtotal), (17.68, 14.0, 247.52))

    def test_single_leg_charge(self):
        cycle = self._cycle(legs='single')
        empty = self._first_job(cycle)
        self.assertEqual(self._charges(empty)["Single Leg Charge (40' High Cube, Empty)"], (1.0, 55.0))
        cycle.legs = 'both'
        self.assertFalse(empty.charge_line_ids.filtered(lambda c: c.auto_key == 'single_leg'))

        # Another carrier takes the second leg after ours is delivered.
        self._deliver(empty)
        cycle.second_job_id.action_cancel()
        cycle.legs = 'single'
        self.assertTrue(empty.charge_line_ids.filtered(lambda c: c.auto_key == 'single_leg'))
        self.assertEqual(cycle.state, 'done')

    def test_manual_prices_and_extras_kept(self):
        empty = self._first_job(self._cycle())
        cartage = empty.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')
        cartage.price_unit = 90
        self.assertTrue(cartage.price_is_manual)
        empty.charge_line_ids = [
            Command.create({'product_id': self.futile_trip.id}),
            Command.create({'product_id': self.booking_fee.id, 'port_fee_id': self.peak_fee.id}),
        ]
        self.assertEqual(self._charges(empty)['Futile Trip'], (1.0, 125.0))  # the rate card's price
        self.assertEqual(self._charges(empty)['VBS Fee – Peak'], (1.0, 73.5))

        empty.weight_kg = 3800
        empty.action_update_charges()
        self.assertEqual(self._charges(empty), {
            "Container Cartage (40' High Cube, Empty)": (1.0, 90.0),
            'VBS Fee': (1.0, 28.5),
            'Futile Trip': (1.0, 125.0),
            'VBS Fee – Peak': (1.0, 73.5),
        })
        self.assertEqual(empty.amount, 90 + 28.5 + 125 + 73.5)

        # Deleted, the charge is priced again.
        cartage.unlink()
        empty.action_update_charges()
        self.assertEqual(self._charges(empty)["Container Cartage (40' High Cube, Empty)"], (1.0, 95.0))

    def test_shipment_amount_untouched(self):
        """Shipments that are not container jobs keep the amount they are given."""
        shipment = self.env['freight.shipment'].create({
            'partner_id': self.customer.id, 'amount': 1000.0,
            'origin_port_id': self.port.id, 'destination_port_id': self.port.id,
        })
        shipment.write({'weight_kg': 5000, 'destination_port_id': self.depot.id})
        self.assertEqual(shipment.amount, 1000.0)
        self.assertFalse(shipment.charge_line_ids)
        self.assertAlmostEqual(shipment.amount_total, shipment.amount + shipment.amount_tax)

    def test_surcharge_rate_in_force(self):
        Rate = self.env['freight.surcharge.rate']
        company = self.env.company
        Rate.create([
            {'surcharge': 'faf', 'date_from': date(2026, 6, 1), 'rate': 33.66},
            {'surcharge': 'faf', 'date_from': date(2026, 7, 31), 'rate': 25.35},
            {'surcharge': 'congestion', 'date_from': date(2026, 7, 1), 'rate': 2.5},
        ])
        self.assertEqual(Rate._in_force('faf', date(2026, 7, 15), company).rate, 33.66)
        self.assertEqual(Rate._in_force('faf', date(2026, 8, 16), company).rate, 25.35)
        self.assertEqual(Rate._in_force('congestion', date(2026, 8, 16), company).rate, 2.5)
        self.assertFalse(Rate._in_force('faf', date(2026, 5, 1), company))

    def test_weight_band(self):
        with self.assertRaises(ValidationError):
            self.card.line_ids = [Command.create({
                'product_id': self.overweight.id, 'min_weight_kg': 28000, 'max_weight_kg': 25000, 'price': 1,
            })]
