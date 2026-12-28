from odoo import models
from odoo.http import request


class IrHttp(models.AbstractModel):
    _inherit = 'ir.http'

    @classmethod
    def _frontend_pre_dispatch(cls):
        """The website works in its company (Aveenix Express, a branch) and in
        the other companies of its group the visitor may reach (Aveenix
        Global, Aveenix Freight...), so that a customer's freight invoices
        show and can be paid too. The website's company stays first: it is
        still the current company."""
        super()._frontend_pre_dispatch()
        allowed = list(request.env.context.get('allowed_company_ids') or [])
        if not allowed:
            return
        Company = request.env['res.company'].sudo()
        group = Company.search([
            ('id', 'child_of', Company.browse(allowed[0]).root_id.id), ('id', 'not in', allowed),
        ])
        user_company_ids = request.env.user._get_company_ids()
        extra = [company_id for company_id in group.ids if company_id in user_company_ids]
        if extra:
            request.update_context(allowed_company_ids=allowed + extra)
            if getattr(request, 'website', None):
                request.website = request.website.with_context(request.env.context)
