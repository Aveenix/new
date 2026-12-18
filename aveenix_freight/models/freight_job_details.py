from odoo import fields, models


class FreightJobDetails(models.TransientModel):
    """A Job Details file made from container jobs selected in a list,
    downloaded once by its maker (freight.shipment action_job_details_xlsx)."""
    _name = 'freight.job.details'
    _description = 'Container Job Details (Excel)'

    file = fields.Binary(string='File', attachment=False, readonly=True)
    filename = fields.Char(string='File Name', readonly=True)
