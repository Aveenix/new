from odoo import api, models


class AccountMoveSend(models.AbstractModel):
    _inherit = 'account.move.send'

    @api.model
    def _get_invoice_extra_attachments(self, move):
        """A monthly container invoice goes with its Job Details (Excel):
        in its email, and in its documents downloaded from the portal."""
        return super()._get_invoice_extra_attachments(move) | move.freight_job_details_id

    @api.model
    def _get_move_constraints(self, move):
        """A vendor's monthly bill is a tax invoice we make for it
        (self-billing): sent to the vendor like a customer invoice."""
        constraints = super()._get_move_constraints(move)
        if move.move_type == 'in_invoice' and move.freight_has_jobs:
            constraints.pop('not_sale_document', None)
        return constraints
