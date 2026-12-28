from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestProductRating(HttpCase):
    """A visitor opens a product that has imported reviews: the stars and the
    average show. rating_avg is for internal users only, so the page reads it
    as sudo (a 403 before)."""

    def test_product_page_with_imported_rating(self):
        product = self.env['product.template'].create({
            'name': 'Rated Test Product',
            'list_price': 20.0,
            'sale_ok': True,
            'is_published': True,
            'imported_rating_count': 3,
            'imported_rating_avg': 4.5,
        })
        response = self.url_open(product.website_url)
        self.assertEqual(response.status_code, 200)
        self.assertIn('4.50', response.text)
        self.assertIn('Based on 3 ratings', response.text)
