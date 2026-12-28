from odoo import models


class AccountMove(models.Model):
    _inherit = 'account.move'

    def _search_default_journal(self):
        """A branch's invoice or bill goes on the branch's own journal of
        that kind (its own numbering), not on its root company's, which
        Odoo would otherwise offer first. Without one of its own, the root's
        stays."""
        journal = super()._search_default_journal()
        company = self.company_id or self.env.company
        if not company.parent_id or journal.company_id == company or self.statement_line_ids:
            return journal
        own = self.env['account.journal'].search([
            ('company_id', '=', company.id),
            ('type', '=', journal.type),
            ('currency_id', '=', journal.currency_id.id),
        ], limit=1)
        return own or journal
