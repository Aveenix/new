from odoo import fields, models


class FreightJobRejection(models.Model):
    """A container job turned down from My Account: by its driver (v14
    Reject Pickings), who hands it back to whoever dispatched them, or by
    its vendor, which hands it back to us (offered to the other vendors)."""
    _name = 'freight.job.rejection'
    _description = 'Container Job Rejected by a Driver or Vendor'
    _order = 'create_date desc, id desc'
    _rec_name = 'job_id'

    job_id = fields.Many2one('freight.shipment', string='Job', required=True, ondelete='cascade', index=True)
    container_number = fields.Char(related='job_id.container_number')
    container_leg = fields.Selection(related='job_id.container_leg')
    partner_id = fields.Many2one(related='job_id.partner_id', string='Customer')
    driver_id = fields.Many2one('res.partner', string='Driver', index='btree_not_null')
    vendor_id = fields.Many2one('res.partner', string='Vendor', index='btree_not_null')
    assigned_at = fields.Datetime(string='Dispatched At')
    reason = fields.Text(string='Reason', required=True)
    create_date = fields.Datetime(string='Rejected At', readonly=True)
