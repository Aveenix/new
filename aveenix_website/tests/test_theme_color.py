from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestThemeColor(HttpCase):
    """The colour theme a signed-in customer picks in the topbar is kept on
    their account, for their PDFs and emails."""

    def test_theme_color_saved(self):
        user = new_test_user(self.env, login='colour_customer', password='colour_customer', groups='base.group_portal')
        self.authenticate('colour_customer', 'colour_customer')
        self.assertTrue(self.make_jsonrpc_request('/aveenix/theme_color', {'color': '#E91E63'}))
        self.assertEqual(user.partner_id.aveenix_theme_color, '#E91E63')
        # Not a colour: refused, the one saved stays.
        self.assertFalse(self.make_jsonrpc_request('/aveenix/theme_color', {'color': 'red;}'}))
        self.assertEqual(user.partner_id.aveenix_theme_color, '#E91E63')
        # The site's default again.
        self.assertTrue(self.make_jsonrpc_request('/aveenix/theme_color', {'color': False}))
        self.assertFalse(user.partner_id.aveenix_theme_color)
