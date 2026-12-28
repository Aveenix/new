from odoo import models, tools


class ResUsers(models.Model):
    _inherit = 'res.users'

    @tools.ormcache('self.id')
    def _get_company_ids(self):
        """A customer (portal user) or the website's visitor reaches every
        company of their company's group: Aveenix Global and all its
        branches. Their orders are Aveenix Express's (the website's company),
        their freight invoices Aveenix Freight's. The portal rules still show
        them only their own records. Employees keep the companies they are
        given."""
        company_ids = super()._get_company_ids()
        if not self.sudo().share or not company_ids:
            return company_ids
        Company = self.env['res.company'].sudo()
        group = Company.search([
            ('id', 'child_of', Company.browse(company_ids).root_id.ids), ('id', 'not in', list(company_ids)),
        ])
        return company_ids + group._ids
