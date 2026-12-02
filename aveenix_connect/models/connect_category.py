import re

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# One entry of a category's industry codes: a BIC code or the start of one
# (division letter, then up to six digits), e.g. E, E32, H451110.
_INDUSTRY_CODE_RE = re.compile(r'^[A-Z]\d{0,6}$')

# Starter mapping of the seeded categories to New Zealand Business Industry
# Classification codes (ANZSIC 2006 based), set once at install. Industries
# left out (farming, manufacturing, wholesale, finance, property holding...)
# are not imported from the bulk data file until a category takes them.
DEFAULT_INDUSTRY_CODES = {
    'category_restaurants': 'H45, C1174',
    'category_travel': 'H44, N7220',
    'category_trades': 'E, N7311, N7312, S942, S949, O7712, C251130, C251140, C251150, L663947',
    'category_home_garden': 'N7313, G421, G423, S9531',
    'category_health': 'Q84, Q85, Q86, G4271, Q8790',
    'category_beauty': 'S951, R9111, S953942, S953950, S953960, S953970',
    'category_automotive': 'G39, G400, S941, L6611',
    'category_shopping': 'G41, G42, G43',
    'category_professional': 'M69, M70, N721, K6420, J5420, C1611',
    'category_education': 'P, Q8710',
    'category_entertainment': 'R, J5511, N729920, N729930, L663922, L663933',
    'category_real_estate': 'L672',
    'category_transport': 'I',
}


class ConnectCategory(models.Model):
    """A directory category (Restaurants, Plumbers, ...). Top-level categories
    make up the Connect nav; searching a category includes its subcategories.
    Their photos take turns as the background of the Connect home page."""

    _name = 'connect.category'
    _description = 'Connect Category'
    _inherit = ['image.mixin']
    _parent_store = True
    _order = 'sequence, name'

    name = fields.Char(string='Name', required=True, translate=True)
    parent_id = fields.Many2one('connect.category', string='Parent Category', index=True, ondelete='cascade')
    parent_path = fields.Char(index=True)
    child_ids = fields.One2many('connect.category', 'parent_id', string='Subcategories')
    sequence = fields.Integer(default=10)
    icon = fields.Char(
        string='Icon', default='fa-briefcase',
        help='Font Awesome 4 icon class shown on the website, e.g. fa-cutlery.',
    )
    active = fields.Boolean(default=True)
    industry_codes = fields.Char(
        string='Industry Codes',
        help='Business Industry Classification (BIC) codes, or the start of them, separated by commas, '
             'e.g. "E, N7311" or "H451". Businesses in the NZBN bulk data file whose industry code starts '
             'with one of them are imported into this category; when several categories match, the one '
             'with the longest code wins. Businesses no category takes are not imported.',
    )
    business_count = fields.Integer(string='Published Listings', compute='_compute_business_count')

    @api.constrains('parent_id')
    def _check_parent_id(self):
        if self._has_cycle():
            raise ValidationError(_('A category cannot be its own parent.'))

    @api.constrains('industry_codes')
    def _check_industry_codes(self):
        for category in self:
            wrong = [code for code in category._industry_code_list() if not _INDUSTRY_CODE_RE.match(code)]
            if wrong:
                raise ValidationError(_(
                    'Industry codes are a letter followed by up to six digits, e.g. E32 or H451110; '
                    'check "%(codes)s" on %(category)s.', codes=', '.join(wrong), category=category.name))

    def _industry_code_list(self):
        self.ensure_one()
        return [code.strip().upper() for code in (self.industry_codes or '').split(',') if code.strip()]

    @api.model
    def _industry_matcher(self):
        """A function giving the category id for a BIC code (or None), from
        the industry codes of the active categories; the longest match wins."""
        prefixes = sorted(
            ((code, category.id) for category in self.sudo().search([('industry_codes', '!=', False)])
             for code in category._industry_code_list()),
            key=lambda item: -len(item[0]))

        def match(code):
            code = (code or '').strip().upper()
            return next((category_id for prefix, category_id in prefixes if code.startswith(prefix)), None)
        return match

    @api.model
    def _set_default_industry_codes(self):
        """Give the seeded categories their starter industry codes, leaving
        alone any the team has already set or deleted."""
        for xmlid, codes in DEFAULT_INDUSTRY_CODES.items():
            category = self.env.ref('aveenix_connect.%s' % xmlid, raise_if_not_found=False)
            if category and not category.industry_codes:
                category.industry_codes = codes

    def _compute_business_count(self):
        counts = dict(self.env['connect.business'].sudo()._read_group(
            [('is_published', '=', True), ('category_ids', 'in', self.ids)],
            ['category_ids'], ['__count'],
        ))
        for category in self:
            category.business_count = counts.get(category, 0)
