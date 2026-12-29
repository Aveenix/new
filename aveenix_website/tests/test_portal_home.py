from lxml import html

from odoo.tests import HttpCase, new_test_user, tagged


def section_links(page, section_id):
    """The card links of one My Account section."""
    return html.fromstring(page).xpath(f"//div[@id='{section_id}']//a[contains(@class, 'rounded')]/@href")


@tagged('post_install', '-at_install')
class TestPortalHome(HttpCase):
    """My Account has a section per Aveenix business: the shop's cards are in
    Aveenix Express, payment methods with the account's own cards."""

    def test_express_and_account_sections(self):
        new_test_user(self.env, login='home_customer', password='home_customer', groups='base.group_portal')
        self.authenticate('home_customer', 'home_customer')
        page = self.url_open('/my').text
        express = section_links(page, 'portal_aveenix_express_category')
        self.assertIn('/my/rewards', express)
        self.assertIn('/my/orders', express)
        self.assertIn('/my/invoices?filterby=invoices', express)
        account = section_links(page, 'portal_common_category')
        self.assertIn('/my/addresses', account)
        self.assertIn('/my/security', account)
        # Not left in core's mixed row.
        self.assertFalse(set(section_links(page, 'portal_client_category')) & {
            '/my/rewards', '/my/invoices?filterby=invoices', '/my/payment_method'})
