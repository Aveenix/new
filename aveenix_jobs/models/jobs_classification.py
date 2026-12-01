from odoo import fields, models


class JobsClassification(models.Model):
    """A field of work (Accounting, Construction, IT...). Every job ad has
    one; candidates pick the ones they want and companies their industry."""

    _name = 'jobs.classification'
    _description = 'Job Classification'
    _order = 'sequence, name'

    name = fields.Char(required=True, translate=True)
    icon = fields.Char(
        default='fa-briefcase',
        help='Font Awesome 4 icon class shown on the website, e.g. fa-laptop.')
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    job_count = fields.Integer(string='Live Job Ads', compute='_compute_job_count')

    def _compute_job_count(self):
        counts = dict(self.env['jobs.job'].sudo()._read_group(
            self.env['jobs.job']._public_domain() + [('classification_id', 'in', self.ids)],
            ['classification_id'], ['__count'],
        ))
        for classification in self:
            classification.job_count = counts.get(classification, 0)

    def _website_url(self):
        self.ensure_one()
        return '/jobs/classification/%s' % self.env['ir.http']._slug(self)
