from odoo import Command, http
from odoo.tests import HttpCase, new_test_user, tagged

from .test_freight_booking import portal_card_shown


@tagged('post_install', '-at_install')
class TestFreightVendorPortal(HttpCase):
    """My Rates: a vendor's people price the master rate card's rows, the
    standard prices beside them, and send them for approval; nobody else
    reaches the page."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Product = cls.env['product.product']
        cls.move = Product.create({
            'name': 'FCL Container Move <25T 2 Way Move', 'type': 'service', 'freight_charge_type': 'cartage',
        })
        cls.fee = Product.create({'name': 'Booking Admin Fee', 'type': 'service', 'freight_charge_type': 'booking_fee'})
        cls.company = cls.env.ref('website.default_website')._aveenix_freight_company()
        cls.env['freight.rate.card'].create({
            'name': 'Master', 'is_default': True, 'company_id': cls.company.id, 'markup_percent': 20,
            'line_ids': [
                Command.create({'product_id': cls.move.id, 'price_20': 181, 'price_40': 250}),
                # No 40FT price: the row does not price 40' containers.
                Command.create({'product_id': cls.fee.id, 'price_20': 15}),
            ],
        })
        Partner = cls.env['res.partner']
        cls.vendor = Partner.create({'name': 'Haulage Co', 'is_company': True, 'freight_vendor': True})
        contact = Partner.create({'name': 'Wiremu', 'parent_id': cls.vendor.id})
        new_test_user(cls.env, 'haulage.portal', groups='base.group_portal', partner_id=contact.id)
        customer = Partner.create({'name': 'Kiwi Exports', 'is_company': True})
        contact = Partner.create({'name': 'Aroha', 'parent_id': customer.id})
        new_test_user(cls.env, 'kiwi.portal', groups='base.group_portal', partner_id=contact.id)

    def _post(self, url, **data):
        response = self.url_open(url, data={'csrf_token': http.Request.csrf_token(self), **data})
        # The request changed the rate card through its own environment.
        self.env.invalidate_all()
        return response

    def _card(self):
        return self.env['freight.rate.card']._for_vendor(self.vendor, self.company)

    def test_vendor_rates(self):
        self.authenticate('haulage.portal', 'haulage.portal')
        home = self.url_open('/my').text
        self.assertTrue(portal_card_shown(home, '/my/freight/rates'))
        self.assertFalse(portal_card_shown(home, '/my/freight/containers'))
        html = self.url_open('/my/freight/rates').text
        self.assertIn('FCL Container Move', html)
        self.assertIn('placeholder="181.00"', html)
        self.assertIn('name="p20_%s"' % self.fee.id, html)
        self.assertNotIn('name="p40_%s"' % self.fee.id, html)

        # Nothing priced: no rate card.
        self._post('/my/freight/rates/save', **{'p20_%s' % self.move.id: ''})
        self.assertFalse(self._card())

        response = self._post('/my/freight/rates/save', **{
            'p20_%s' % self.move.id: '170', 'p40_%s' % self.move.id: '240',
            # Ignored: the row has no 40FT price.
            'p40_%s' % self.fee.id: '10',
        })
        self.assertIn('message=saved', response.url)
        card = self._card()
        self.assertEqual((card.state, card.markup_percent, card.name), ('draft', 20, 'Haulage Co Rates'))
        line = card._line_for(self.move)
        self.assertEqual((line.price_40, line.new_price_20, line.new_price_40, line.has_change), (0, 170, 240, True))
        self.assertFalse(card._line_for(self.fee))
        self.assertIn('value="170.00"', self.url_open('/my/freight/rates').text)

        response = self._post('/my/freight/rates/save', submit='1', **{
            'p20_%s' % self.move.id: '170', 'p40_%s' % self.move.id: '240'})
        self.assertIn('message=sent', response.url)
        self.assertEqual(card.state, 'submitted')
        self.assertIn('waiting for our approval', self.url_open('/my/freight/rates').text)

        # Not a price: nothing saved.
        response = self._post('/my/freight/rates/save', **{'p20_%s' % self.move.id: 'abc'})
        self.assertIn('message=invalid', response.url)
        self.assertEqual((card.state, line.new_price_20), ('submitted', 170))

        card.review_note = 'Too high for 40FT'
        card.action_send_back()
        self.assertIn('Too high for 40FT', self.url_open('/my/freight/rates').text)
        card.action_approve()
        self.assertEqual((line.price_20, line.price_40, card.state), (170, 240, 'approved'))
        response = self._post('/my/freight/rates/save', submit='1', **{
            'p20_%s' % self.move.id: '170', 'p40_%s' % self.move.id: '240'})
        self.assertIn('message=nothing', response.url)

    def test_not_a_vendor(self):
        self.authenticate('kiwi.portal', 'kiwi.portal')
        self.assertFalse(portal_card_shown(self.url_open('/my').text, '/my/freight/rates'))
        self.assertEqual(self.url_open('/my/freight/rates').status_code, 404)
        self.assertEqual(self._post('/my/freight/rates/save', **{'p20_%s' % self.move.id: '1'}).status_code, 404)
        self.assertFalse(self.env['freight.rate.card'].search([('vendor_id', '!=', False)]))
