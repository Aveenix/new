from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestShopCategories(HttpCase):
    """The header's All Categories menu lists, for a signed-in customer as for
    a visitor, only categories with a published product: Odoo refuses them
    an empty one (a 403 before)."""

    def test_all_categories_menu_portal(self):
        Category = self.env['product.public.category']
        empty = Category.create({'name': 'Empty Test Category', 'sequence': -1})
        full = Category.create({'name': 'Full Test Category', 'sequence': -1})
        self.env['product.template'].create({
            'name': 'Categorised Test Product', 'sale_ok': True, 'is_published': True,
            'public_categ_ids': [(6, 0, full.ids)],
        })
        new_test_user(self.env, login='categ_customer', password='categ_customer', groups='base.group_portal')
        self.authenticate('categ_customer', 'categ_customer')
        page = self.url_open('/shop')
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'/shop?category={full.id}"', page.text)
        self.assertNotIn(f'/shop?category={empty.id}"', page.text)
        self.assertEqual(self.url_open(f'/shop?category={full.id}').status_code, 200)
