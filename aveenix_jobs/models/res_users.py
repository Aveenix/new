from odoo import fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    jobs_saved_job_ids = fields.Many2many(
        'jobs.job', 'jobs_job_saved_rel', 'user_id', 'job_id', string='Saved Jobs')
