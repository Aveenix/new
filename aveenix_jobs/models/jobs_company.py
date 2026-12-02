from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .jobs_job import text_to_html

COMPANY_SIZES = [
    ('1', '1–10 employees'),
    ('11', '11–50 employees'),
    ('51', '51–200 employees'),
    ('201', '201–1,000 employees'),
    ('1001', 'More than 1,000 employees'),
]


class JobsCompany(models.Model):
    """A recruiter's company. The Aveenix team approves it once; from then on
    the job ads it opens are live on Aveenix Jobs."""

    _name = 'jobs.company'
    _description = 'Hiring Company'
    _inherit = ['mail.thread', 'image.mixin']
    _order = 'name, id'

    name = fields.Char(string='Company Name', required=True, tracking=True)
    owner_id = fields.Many2one(
        'res.users', string='Recruiter', required=True, index=True, ondelete='restrict', tracking=True,
        help='The account that manages this company and its job ads from My Account.')
    state = fields.Selection([
        ('pending', 'Waiting for Approval'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    ], required=True, default='pending', index=True, tracking=True)
    reject_reason = fields.Text(
        string='Reason for Rejecting', help='Emailed to the recruiter when the company is rejected.')
    active = fields.Boolean(default=True)
    tagline = fields.Char(help='One line under the name, e.g. "Building better homes since 1998".')
    about = fields.Text(string='About the Company',
                        help='Plain text; lines starting with "-" show as a bulleted list.')
    cover_image = fields.Image(max_width=1920, max_height=1080)
    classification_id = fields.Many2one('jobs.classification', string='Industry')
    size = fields.Selection(COMPANY_SIZES, string='Company Size')
    website = fields.Char()
    email = fields.Char()
    phone = fields.Char()
    street = fields.Char()
    city = fields.Char()
    zip = fields.Char()
    country_id = fields.Many2one('res.country', default=lambda self: self.env.ref('base.nz', raise_if_not_found=False))
    nzbn = fields.Char(string='NZBN')
    job_ids = fields.One2many('jobs.job', 'employer_id', string='Job Ads')
    open_job_count = fields.Integer(string='Live Job Ads', compute='_compute_open_job_count')

    def _compute_open_job_count(self):
        Job = self.env['jobs.job']
        counts = dict(Job.sudo()._read_group(
            Job._public_domain() + [('employer_id', 'in', self.ids)], ['employer_id'], ['__count']))
        for company in self:
            company.open_job_count = counts.get(company, 0)

    @api.model_create_multi
    def create(self, vals_list):
        companies = super().create(vals_list)
        companies._message_subscribe_owner()
        return companies

    def write(self, vals):
        res = super().write(vals)
        if 'owner_id' in vals:
            self._message_subscribe_owner()
        return res

    def _message_subscribe_owner(self):
        for company in self:
            company.message_subscribe(partner_ids=company.owner_id.partner_id.ids)

    def _website_url(self):
        self.ensure_one()
        return '/jobs/company/%s' % self.env['ir.http']._slug(self)

    def _about_html(self):
        self.ensure_one()
        return text_to_html(self.about)

    def _location(self):
        self.ensure_one()
        return ', '.join(filter(None, [self.city, self.country_id.name])) or ''

    def _notify_owner(self, body):
        self.message_post(
            body=body,
            partner_ids=self.owner_id.partner_id.ids,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

    def action_approve(self):
        for company in self.filtered(lambda c: c.state != 'approved'):
            company.write({'state': 'approved', 'reject_reason': False})
            company._notify_owner(Markup('<p>%s</p><p>%s</p>') % (
                _('%(company)s is approved on Aveenix Jobs.', company=company.name),
                _('Its open job ads are live now, and new ones go live as soon as you open them.'),
            ))

    def action_reject(self):
        for company in self:
            if not company.reject_reason:
                raise UserError(_('Write the reason for rejecting %s first; it is emailed to the recruiter.',
                                  company.name))
            company.state = 'rejected'
            company._notify_owner(Markup('<p>%s</p><p>%s</p><p>%s</p>') % (
                _('%(company)s was not approved on Aveenix Jobs.', company=company.name),
                company.reject_reason,
                _('Update the company profile from My Account and it will be checked again.'),
            ))

    def action_view_jobs(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': _('Job Ads'),
            'res_model': 'jobs.job',
            'view_mode': 'list,form',
            'domain': [('employer_id', '=', self.id)],
            'context': {'default_employer_id': self.id},
        }
