import base64
import io
from datetime import date

import openpyxl
from psycopg2 import IntegrityError

from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged
from odoo.tools import mute_logger

from ..wizard.freight_rate_card_import import charge_values


@tagged('post_install', '-at_install')
class TestFreightPricing(AccountTestInvoicingCommon):
    """Container job charges from the master rate card, laid out as a price
    list: the cartage row that fits a job most closely (2 or 1 way, empty or
    full, a route to a port), the surcharges that apply to it by themselves
    (overweight, zone, dangerous goods), depot and port booking fees, extras,
    prices set by hand, the FAF and congestion rates by date, and the price
    list's import from Excel. Vendors' rates and the markup on them."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        cls.gst = cls.env['account.tax'].create({'name': 'GST 15%', 'amount': 15, 'type_tax_use': 'sale'})
        cls.no_gst = cls.env['account.tax'].create({'name': 'No GST', 'amount': 0, 'type_tax_use': 'sale'})
        for xmlid in ('cartage', 'overweight', 'single_leg', 'futile_trip'):
            ref('aveenix_freight.product_freight_%s' % xmlid).taxes_id = [Command.set(cls.gst.ids)]
        ref('aveenix_freight.product_freight_booking_fee').taxes_id = [Command.set(cls.no_gst.ids)]
        cls.futile_trip = ref('aveenix_freight.product_freight_futile_trip')

        country = cls.env.company.account_fiscal_country_id
        Port = cls.env['freight.port']
        cls.depot = Port.create({'name': 'Metro Depot', 'code': 'PDEPOT', 'port_type': 'depot', 'country_id': country.id})
        cls.port = Port.create({'name': 'City Port', 'code': 'PPORT', 'port_type': 'sea', 'country_id': country.id})
        cls.far_port = Port.create({'name': 'Far Port', 'code': 'PFAR', 'port_type': 'sea', 'country_id': country.id})
        cls.zone_2 = cls.env['freight.zone'].create({'name': 'Zone 2'})
        cls.islands = cls.env['freight.zone'].create({'name': 'Not serviced', 'not_serviced': True})

        def charge(name, charge_type, **values):
            return cls.env['product.product'].create({
                'name': name, 'type': 'service', 'freight_charge_type': charge_type,
                'taxes_id': [Command.set((cls.no_gst if charge_type == 'booking_fee' else cls.gst).ids)],
                'freight_faf': charge_type != 'booking_fee', **values,
            })

        cls.fcl_2way = charge('FCL Container Move <25T 2 Way Move', 'cartage',
                              freight_load='full', freight_move_type='two_way')
        cls.mty_2way = charge('MTY Container Move <5T 2 Way Move', 'cartage',
                              freight_load='empty', freight_move_type='two_way')
        cls.fcl_1way = charge('FCL Container Move <25T 1 Way Move', 'cartage',
                              freight_load='full', freight_move_type='one_way')
        cls.mty_1way = charge('MTY Container Move <5T 1 Way Move', 'cartage',
                              freight_load='empty', freight_move_type='one_way')
        cls.fcl_far = charge('FCL Container Move <25T Auckland-Far Port', 'cartage',
                             freight_load='full', freight_port_ids=[Command.set(cls.far_port.ids)])
        cls.scrap = charge('Scrap Metal Bulk Move', 'cartage', freight_load='full', freight_basis='tonne',
                           freight_port_ids=[Command.set(cls.port.ids)], freight_zone_ids=[Command.set(cls.zone_2.ids)])
        cls.over_28 = charge('Overweight Surcharge >25 <28T', 'surcharge',
                             freight_min_weight_kg=25000, freight_max_weight_kg=28000)
        cls.over_31 = charge('Overweight Surcharge >28 <31T', 'surcharge',
                             freight_min_weight_kg=28000, freight_max_weight_kg=31000)
        cls.zone_charge = charge('Zone Surcharge Zone 2', 'surcharge', freight_zone_ids=[Command.set(cls.zone_2.ids)])
        cls.dg = charge('DG Container', 'surcharge', freight_dangerous_goods=True, freight_faf=False)
        cls.vbs = charge('Metro Depot VBS Booking Fees', 'booking_fee', freight_port_ids=[Command.set(cls.depot.ids)])
        cls.vbs_peak = charge('Metro Depot Peak VBS Booking Fees', 'booking_fee', freight_auto=False,
                              freight_port_ids=[Command.set(cls.depot.ids)])
        cls.port_vbs = charge('City Port VBS Booking Fees', 'booking_fee', freight_port_ids=[Command.set(cls.port.ids)])

        def row(product, price_20, price_40):
            return Command.create({'product_id': product.id, 'price_20': price_20, 'price_40': price_40})

        cls.row = staticmethod(row)
        cls.card = cls.env['freight.rate.card'].create({
            'name': 'Container Cartage Rates', 'is_default': True,
            'line_ids': [
                row(cls.fcl_2way, 181, 250), row(cls.mty_2way, 66, 110),
                row(cls.fcl_1way, 190, 286), row(cls.mty_1way, 99, 165),
                row(cls.fcl_far, 1350, 1450), row(cls.scrap, 14, 14),
                row(cls.over_28, 50, 50), row(cls.over_31, 100, 100),
                row(cls.zone_charge, 100, 100), row(cls.dg, 60, 60),
                row(cls.vbs, 107.5, 107.5), row(cls.vbs_peak, 172.5, 172.5), row(cls.port_vbs, 127.5, 127.5),
                row(cls.futile_trip, 165, 165),
            ],
        })
        cls.customer = cls.env['res.partner'].create({'name': 'Kiwi Exports', 'is_company': True})
        cls.vendor = cls.env['res.partner'].create({'name': 'Haulage Co', 'is_company': True, 'freight_vendor': True})
        cls.site = cls.env['res.partner'].create({
            'name': 'Penrose Yard', 'parent_id': cls.customer.id, 'type': 'delivery',
            'street': '12 Station Rd', 'city': 'Auckland', 'zip': '1061', 'country_id': country.id,
        })

    def _cycle(self, partner=None, legs='both', container_type='40hc', number='CMAU9915369', cycle_type='export',
               port=None):
        partner = partner or self.customer
        return self.env['freight.container.cycle'].create({
            'name': number,
            'cycle_type': cycle_type,
            'legs': legs,
            'partner_id': partner.id,
            'site_id': self.site.id,
            'depot_id': self.depot.id,
            'port_id': (port or self.port).id,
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
            '40FT MTY Container Move <5T 2 Way Move': (1.0, 110.0),
            'Metro Depot VBS Booking Fees': (1.0, 107.5),
        })
        self.assertEqual(empty.amount, 217.5)
        # GST on the move only: the booking fee has none.
        self.assertAlmostEqual(empty.amount_tax, 16.5)

        self._deliver(empty)
        full = cycle.second_job_id
        self.assertEqual(self._charges(full), {
            '40FT FCL Container Move <25T 2 Way Move': (1.0, 250.0),
            'City Port VBS Booking Fees': (1.0, 127.5),
        })
        self.assertFalse(full.has_missing_rate)
        self.assertEqual(full.rate_card_id, self.card)

        # A 20' container takes the 20FT prices.
        small = self._first_job(self._cycle(container_type='20gp', number='TCLU1234567'))
        self.assertEqual(self._charges(small)['20FT MTY Container Move <5T 2 Way Move'], (1.0, 66.0))

    def test_single_leg_one_way_move(self):
        cycle = self._cycle(legs='single')
        empty = self._first_job(cycle)
        self.assertEqual(self._charges(empty)['40FT MTY Container Move <5T 1 Way Move'], (1.0, 165.0))
        cycle.legs = 'both'
        self.assertEqual(self._charges(empty)['40FT MTY Container Move <5T 2 Way Move'], (1.0, 110.0))
        self.assertEqual(len(empty.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')), 1)

    def test_route_beats_two_way(self):
        """A row for the job's port fits more closely than the 2 Way Move."""
        cycle = self._cycle(port=self.far_port, cycle_type='import')
        full = self._first_job(cycle)
        self.assertEqual(self._charges(full)['40FT FCL Container Move <25T Auckland-Far Port'], (1.0, 1450.0))
        self.assertNotIn('40FT FCL Container Move <25T 2 Way Move', self._charges(full))

    def test_overweight_dg_and_per_tonne(self):
        full = self._first_job(self._cycle(cycle_type='import'))  # full import: port → site
        full.weight_kg = 25000
        self.assertNotIn('Overweight Surcharge >25 <28T', self._charges(full))
        full.weight_kg = 26000
        self.assertEqual(self._charges(full)['Overweight Surcharge >25 <28T'], (1.0, 50.0))
        full.weight_kg = 29000
        charges = self._charges(full)
        self.assertEqual(charges['Overweight Surcharge >28 <31T'], (1.0, 100.0))
        self.assertNotIn('Overweight Surcharge >25 <28T', charges)
        full.is_hazardous = True
        self.assertEqual(self._charges(full)['DG Container'], (1.0, 60.0))
        self.assertEqual(full.amount, 250 + 127.5 + 100 + 60)

        # A row per tonne, for this port and the sites of zone 2.
        self.site.freight_zone_id = self.zone_2
        scrap = self._first_job(self._cycle(container_type='20gp', number='TCLU1234567', cycle_type='import'))
        scrap.weight_kg = 17680
        cartage = scrap.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')
        self.assertEqual(cartage.product_id, self.scrap)
        self.assertEqual((cartage.quantity, cartage.price_unit, cartage.price_subtotal), (17.68, 14.0, 247.52))

    def test_zone_from_postcode(self):
        self.assertFalse(self.site.freight_zone_id)
        postcode = self.env['freight.zone.postcode'].create({'name': '1061', 'zone_id': self.zone_2.id})
        self.assertEqual(self.site.freight_zone_id, self.zone_2)
        empty = self._first_job(self._cycle())
        self.assertEqual(empty.zone_id, self.zone_2)
        self.assertEqual(self._charges(empty)['Zone Surcharge Zone 2'], (1.0, 100.0))

        # A zone not serviced: the job needs a quote.
        postcode.zone_id = self.islands
        self.assertEqual(self.site.freight_zone_id, self.islands)
        empty.action_update_charges()
        self.assertNotIn('Zone Surcharge Zone 2', self._charges(empty))
        self.assertTrue(empty.has_missing_rate)

        # A zone chosen by hand stays when the postcode moves.
        self.site.freight_zone_id = self.zone_2
        postcode.zone_id = self.env['freight.zone'].create({'name': 'Zone 3'})
        self.assertEqual(self.site.freight_zone_id, self.zone_2)
        other = self.env['res.partner'].create({'name': 'New Site', 'zip': '1061'})
        self.assertEqual(other.freight_zone_id.name, 'Zone 3')

    def test_manual_prices_and_extras_kept(self):
        empty = self._first_job(self._cycle())
        cartage = empty.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')
        cartage.price_unit = 90
        self.assertTrue(cartage.price_is_manual)
        empty.charge_line_ids = [
            Command.create({'product_id': self.futile_trip.id}),
            Command.create({'product_id': self.vbs_peak.id}),
        ]
        # The rate card's prices.
        self.assertEqual(self._charges(empty)['Futile Trip'], (1.0, 165.0))
        self.assertEqual(self._charges(empty)['Metro Depot Peak VBS Booking Fees'], (1.0, 172.5))

        empty.weight_kg = 3800
        empty.action_update_charges()
        self.assertEqual(self._charges(empty), {
            '40FT MTY Container Move <5T 2 Way Move': (1.0, 90.0),
            'Metro Depot VBS Booking Fees': (1.0, 107.5),
            'Futile Trip': (1.0, 165.0),
            'Metro Depot Peak VBS Booking Fees': (1.0, 172.5),
        })
        self.assertEqual(empty.amount, 90 + 107.5 + 165 + 172.5)

        # Deleted, the charge is priced again.
        cartage.unlink()
        empty.action_update_charges()
        self.assertEqual(self._charges(empty)['40FT MTY Container Move <5T 2 Way Move'], (1.0, 110.0))

    def test_no_rate_card_product_price(self):
        job = self._first_job(self._cycle())
        self.assertEqual(job.rate_card_id, self.card)

        # No master rate card: the default cartage at its product's price, and a warning when it has none.
        self.card.active = False
        job.action_update_charges()
        job.invalidate_recordset(['rate_card_id'])
        self.assertFalse(job.rate_card_id)
        self.assertTrue(job.has_missing_rate)
        cartage = self.env.ref('aveenix_freight.product_freight_cartage')
        cartage.write({'list_price': 80, 'standard_price': 60})
        job.action_update_charges()
        self.assertEqual(self._charges(job), {'40FT Container Cartage': (1.0, 80.0)})
        self.assertFalse(job.has_missing_rate)
        self.assertEqual((job.cost_total, job.margin), (60.0, 20.0))

    def test_vendor_rates_and_markup(self):
        """The customer pays the vendor's price plus its markup; a row the
        vendor has no price for costs the master card's; a job no vendor does
        is priced on the master card plus its markup."""
        self.card.markup_percent = 10
        self.env['freight.rate.card'].create({
            'name': 'Haulage Rates', 'vendor_id': self.vendor.id, 'markup_percent': 30,
            'line_ids': [self.row(self.mty_2way, 50, 100)],
        })
        # A free customer: the master card plus its markup.
        job = self._first_job(self._cycle())
        self.assertFalse(job.vendor_id)
        self.assertEqual((job.rate_card_id, job.markup_percent), (self.card, 10))
        self.assertEqual(self._charges(job), {
            '40FT MTY Container Move <5T 2 Way Move': (1.0, 121.0),
            'Metro Depot VBS Booking Fees': (1.0, 118.25),
        })
        self.assertEqual((job.cost_total, job.margin), (217.5, 21.75))

        # A vendor takes it: its price, else the master's, plus its markup.
        job.vendor_id = self.vendor
        self.assertEqual(job.markup_percent, 30)
        self.assertEqual(self._charges(job), {
            '40FT MTY Container Move <5T 2 Way Move': (1.0, 130.0),
            'Metro Depot VBS Booking Fees': (1.0, 139.75),
        })
        self.assertEqual({c.name: c.cost_unit for c in job.charge_line_ids}, {
            '40FT MTY Container Move <5T 2 Way Move': 100.0,
            'Metro Depot VBS Booking Fees': 107.5,
        })
        self.assertEqual((job.cost_total, job.amount, job.margin), (207.5, 269.75, 62.25))
        # An extra added by the agent: the vendor's rates too, kept with its quantity when priced again.
        job.charge_line_ids = [Command.create({'product_id': self.futile_trip.id, 'quantity': 2})]
        extra = job.charge_line_ids.filtered(lambda c: c.product_id == self.futile_trip)
        self.assertEqual((extra.quantity, extra.cost_unit, extra.price_unit), (2.0, 165.0, 214.5))
        job.vendor_id = False
        self.assertEqual((extra.quantity, extra.cost_unit, extra.price_unit), (2.0, 165.0, 181.5))

        # A customer's vendor does its new jobs, not the ones it has.
        self.customer.freight_vendor_id = self.vendor
        self.assertFalse(job.vendor_id)
        other = self._first_job(self._cycle(number='TCLU1234567'))
        self.assertEqual(other.vendor_id, self.vendor)
        self.assertEqual(other.amount, 269.75)

    def test_vendor_and_customer_prices_by_hand(self):
        """A vendor price set by hand stays, the customer price following it
        plus the markup; a customer price set by hand stays as it is."""
        card = self.env['freight.rate.card'].create({
            'name': 'Haulage Rates', 'vendor_id': self.vendor.id, 'markup_percent': 30,
        })
        self.customer.freight_vendor_id = self.vendor
        job = self._first_job(self._cycle())
        cartage = job.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage')
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (110.0, 143.0))

        cartage.cost_unit = 120
        self.assertTrue(cartage.cost_is_manual)
        self.assertFalse(cartage.price_is_manual)
        self.assertEqual(cartage.price_unit, 156.0)
        card.markup_percent = 50
        job.action_update_charges()
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (120.0, 180.0))

        cartage.price_unit = 200
        self.assertTrue(cartage.price_is_manual)
        card.markup_percent = 40
        job.action_update_charges()
        self.assertEqual((cartage.cost_unit, cartage.price_unit), (120.0, 200.0))
        # Back to the vendor price plus the markup: it follows again.
        cartage.price_unit = 168
        self.assertFalse(cartage.price_is_manual)

        # In the job form, the customer price follows the vendor price typed.
        with Form(job) as form:
            with form.charge_line_ids.edit(0) as line:
                line.cost_unit = 100
                self.assertEqual(line.price_unit, 140)
        self.assertEqual((cartage.cost_unit, cartage.price_unit, cartage.price_is_manual), (100.0, 140.0, False))

    def test_vendor_rates_approval(self):
        """A vendor's new prices from My Account price its jobs once
        approved; sent back, they wait for the vendor with the note."""
        card = self.env['freight.rate.card'].create({
            'name': 'Haulage Rates', 'vendor_id': self.vendor.id, 'markup_percent': 30,
            'line_ids': [self.row(self.mty_2way, 50, 100)],
        })
        self.customer.freight_vendor_id = self.vendor
        job = self._first_job(self._cycle())

        card._vendor_propose({self.mty_2way: (55, 105), self.fcl_2way: (0, 0), self.dg: (40, 40)})
        self.assertEqual(card.state, 'draft')
        self.assertEqual(card.change_count, 2)
        self.assertNotIn(self.fcl_2way, card.line_ids.product_id)
        mty = card._line_for(self.mty_2way)
        self.assertEqual((mty.price_40, mty.new_price_40, mty.has_change), (100.0, 105.0, True))
        job.action_update_charges()
        self.assertEqual(job.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage').cost_unit, 100.0)

        card._vendor_submit()
        self.assertEqual(card.state, 'submitted')
        with self.assertRaises(UserError):
            card.action_send_back()
        card.review_note = 'Too high'
        card.action_send_back()
        self.assertEqual(card.state, 'draft')

        card._vendor_submit()
        self.assertFalse(card.review_note)
        card.action_approve()
        self.assertEqual(card.state, 'approved')
        self.assertEqual((mty.price_20, mty.price_40, mty.has_change), (55.0, 105.0, False))
        self.assertEqual(card._line_for(self.dg).price_20, 40.0)
        job.action_update_charges()
        self.assertEqual(job.charge_line_ids.filtered(lambda c: c.auto_key == 'cartage').cost_unit, 105.0)

        # The same prices again: nothing to send.
        card._vendor_propose({self.mty_2way: (55, 105)})
        self.assertEqual(card.state, 'approved')
        with self.assertRaises(UserError):
            card._vendor_submit()
        with self.assertRaises(UserError):
            card.action_approve()

    def test_shipment_amount_untouched(self):
        """Shipments that are not container jobs keep the amount they are given."""
        shipment = self.env['freight.shipment'].create({
            'partner_id': self.customer.id, 'amount': 1000.0,
            'origin_port_id': self.port.id, 'destination_port_id': self.port.id,
        })
        shipment.write({'weight_kg': 5000, 'destination_port_id': self.depot.id})
        self.assertEqual(shipment.amount, 1000.0)
        self.assertFalse(shipment.charge_line_ids)
        self.assertFalse(shipment.has_missing_rate)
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

    def test_constraints(self):
        with self.assertRaises(ValidationError):
            self.over_28.freight_max_weight_kg = 20000
        with self.assertRaises(ValidationError):
            self.card.line_ids = [Command.create({'product_id': self.dg.id, 'price_20': 1})]
        with self.assertRaises(ValidationError):
            self.card.vendor_id = self.vendor
        Card = self.env['freight.rate.card']
        Card.create({'name': 'Haulage Rates', 'vendor_id': self.vendor.id})
        with self.assertRaises(IntegrityError), mute_logger('odoo.sql_db'), self.cr.savepoint():
            Card.create({'name': 'Haulage Rates 2', 'vendor_id': self.vendor.id})

    def test_price_list(self):
        items = dict(self.card._price_list())
        self.assertEqual(items['20FT FCL Container Move <25T 2 Way Move'], '$181.00')
        self.assertEqual(items['40FT FCL Container Move <25T 2 Way Move'], '$250.00')
        self.assertEqual(items['Metro Depot VBS Booking Fees'], '$107.50')
        html = str(self.env['ir.actions.report']._render_qweb_html(
            'aveenix_freight.action_report_freight_rate_card', self.card.ids)[0])
        self.assertIn('MTY Container Move &lt;5T 1 Way Move', html)
        self.assertIn('$1,450.00', html)


@tagged('post_install', '-at_install')
class TestFreightRateCardImport(AccountTestInvoicingCommon):
    """Rate Card > Import from Excel: the client's price list file."""

    @classmethod
    def get_default_groups(cls):
        return super().get_default_groups() | cls.env.ref('aveenix_freight.group_freight_manager')

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.card = cls.env['freight.rate.card'].create({'name': 'Container Cartage Rates', 'is_default': True})
        cls.site = cls.env['res.partner'].create({'name': 'Silverdale Site', 'zip': '0932'})

    def _file(self, rate_rows, zone_rows=None):
        workbook = openpyxl.Workbook()
        sheet = workbook.active
        sheet.title = 'Rate Card'
        sheet.append(['Container Cartage Rates '])
        sheet.append(['Name (Albany-Takanini)', 'Freight Charge', '20FT Price ', '40FT Price ', 'FAF', 'Congestion '])
        for row in rate_rows:
            sheet.append(row)
        if zone_rows is not None:
            zones = workbook.create_sheet('Zone')
            for row in zone_rows:
                zones.append(row)
        output = io.BytesIO()
        workbook.save(output)
        return base64.b64encode(output.getvalue())

    def _import(self, file):
        wizard = self.env['freight.rate.card.import'].create({'card_id': self.card.id, 'file': file})
        wizard.action_import()
        return wizard

    def _line(self, name):
        return self.card.line_ids.filtered(lambda line: line.product_id.name == name)

    def test_import_price_list(self):
        rows = [
            ['FCL Container Move <25T', '2 Way Move', 181, 250, 'Y', 'N'],
            ['MTY Container Move <5T', '1 Way Move ', 99, 165, 'Y', 'N'],
            [None],
            ['FCL Container Move <25T', 'Onsite Move', 65, 75, 'Y', 'N'],
            ['Overweight Surcharge ', '>25 <28T', 50, 50, 'Y', 'N'],
            ['FCL Container Move <25T', 'Auckland-Hamilton', 1120, 1230, 'Y', 'N'],
            ['FCL Container Move <25T', 'Linehaul Charges P/km', 7.62, 7.62, 'Y', 'N'],
            ['Storage Container ', 'Per Day', 30, 40, 'N', 'N'],
            ['DG Container', 'Extra Charge', 60, 60, 'N', 'N'],
            ['Metroport ', 'VBS Booking Fees ', 147.5, 147.5, 'N', 'N'],
        ]
        zones = [
            ['Zone 1', 0, 'Metro: Albany to Takanini'],
            ['Zone 2', 100, 'About 30–40 km from the port'],
            ['Not serviced', 'Quote', 'Islands and anything not listed'],
            [None],
            ['Postcode', 'Area', 'Urban / Rural', 'Zone', 'Surcharge', 'Notes'],
            ['0600', 'New Lynn', 'Urban', 'Zone 1', 0, None],
            ['0932', 'Silverdale', 'Urban', 'Zone 2', 100, None],
            ['0991', 'Great Barrier Island', 'Rural', 'Not serviced', 'Quote', 'Island: barge required.'],
        ]
        wizard = self._import(self._file(rows, zones))
        self.assertEqual(wizard.state, 'done')

        fcl = self._line('FCL Container Move <25T 2 Way Move')
        self.assertEqual((fcl.price_20, fcl.price_40, fcl.faf, fcl.congestion), (181, 250, True, False))
        product = fcl.product_id
        self.assertEqual((product.freight_charge_type, product.freight_load, product.freight_move_type),
                         ('cartage', 'full', 'two_way'))
        self.assertEqual(self._line('MTY Container Move <5T 1 Way Move').product_id.freight_move_type, 'one_way')
        self.assertEqual(self._line('FCL Container Move <25T Onsite Move').charge_type, 'extra')
        overweight = self._line('Overweight Surcharge >25 <28T').product_id
        self.assertEqual((overweight.freight_charge_type, overweight.freight_min_weight_kg,
                          overweight.freight_max_weight_kg, overweight.freight_auto), ('surcharge', 25000, 28000, True))
        linehaul = self._line('FCL Container Move <25T Linehaul Charges P/km').product_id
        self.assertEqual((linehaul.freight_charge_type, linehaul.freight_basis), ('extra', 'km'))
        self.assertEqual(self._line('Storage Container Per Day').basis, 'day')
        dg = self._line('DG Container').product_id
        self.assertEqual((dg.freight_charge_type, dg.freight_dangerous_goods, dg.freight_auto),
                         ('surcharge', True, True))
        vbs = self._line('Metroport VBS Booking Fees').product_id
        self.assertEqual((vbs.freight_charge_type, vbs.freight_auto), ('booking_fee', False))
        # What the words cannot say is left to set by hand.
        self.assertIn('FCL Container Move <25T Auckland-Hamilton: a route', wizard.summary)
        self.assertIn('Metroport VBS Booking Fees: added by hand', wizard.summary)

        zone_2 = self.env['freight.zone'].search([('name', '=', 'Zone 2')])
        self.assertEqual(zone_2.description, 'About 30–40 km from the port')
        self.assertEqual(self.site.freight_zone_id, zone_2)
        self.assertEqual(self._line('Zone Surcharge Zone 2').product_id.freight_zone_ids, zone_2)
        self.assertFalse(self._line('Zone Surcharge Zone 1'))
        self.assertTrue(self.env['freight.zone'].search([('name', '=', 'Not serviced')]).not_serviced)
        self.assertEqual(self.env['freight.zone.postcode'].search([('name', '=', '0991')]).area_type, 'rural')

        # Imported again: the prices and flags change, the charges' conditions stay.
        overweight.freight_auto = False
        wizard = self._import(self._file([['Overweight Surcharge ', '>25 <28T', 55, 60, 'N', 'Y']]))
        line = self._line('Overweight Surcharge >25 <28T')
        self.assertEqual((line.price_20, line.price_40, line.faf, line.congestion), (55, 60, False, True))
        self.assertFalse(line.product_id.freight_auto)
        self.assertEqual(len(self.card.line_ids.filtered(lambda l: l.product_id == overweight)), 1)
        # The card's other rows are listed, to delete if the file replaces them.
        self.assertIn('not in the file', wizard.summary)
        self.assertIn('- FCL Container Move <25T 2 Way Move', wizard.summary)
        self.assertNotIn('- Overweight Surcharge >25 <28T', wizard.summary)

    def test_nothing_imported_on_errors(self):
        file = self._file([
            ['FCL Container Move <25T', '2 Way Move', 181, 250, 'Y', 'N'],
            ['MTY Container Move <5T', '2 Way Move', 'sixty', 110, 'Y', 'N'],
            ['Storage Container', 'Per Day', 30, 40, 'Maybe', 'N'],
        ])
        with self.assertRaises(UserError) as error:
            self._import(file)
        self.assertIn('row 4', error.exception.args[0])
        self.assertIn('row 5', error.exception.args[0])

    def test_charge_words(self):
        futile, _review = charge_values(self.env, 'Futile Trip / Cost of Job', 'Extra Charge')
        self.assertEqual(futile['freight_charge_type'], 'extra')
        reefer, _review = charge_values(self.env, 'Reefer Plugin P/D', 'Extra Charge')
        self.assertEqual(reefer['freight_basis'], 'day')
        vals, review = charge_values(self.env, 'MTY Container Move <5T', 'Tribox Bulk Metro')
        self.assertEqual((vals['freight_charge_type'], vals['freight_load']), ('cartage', 'empty'))
        self.assertTrue(review)
        vals, review = charge_values(self.env, 'Zone Surcharge ', 'Papakura ')
        self.assertEqual((vals['freight_charge_type'], vals['freight_auto']), ('surcharge', False))
        self.assertTrue(review)
