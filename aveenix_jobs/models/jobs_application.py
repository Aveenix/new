from markupsafe import Markup

from odoo import _, api, fields, models

STAGES = [
    ('new', 'New'),
    ('shortlisted', 'Shortlisted'),
    ('interview', 'Interview'),
    ('offer', 'Offer'),
    ('hired', 'Hired'),
    ('not_suitable', 'Not Suitable'),
    ('withdrawn', 'Withdrawn'),
]
# Stages a recruiter moves an application to (withdrawn is the candidate's).
RECRUITER_STAGES = ['new', 'shortlisted', 'interview', 'offer', 'hired', 'not_suitable']
# Stages after which nothing more happens to the application.
FINAL_STAGES = ('hired', 'not_suitable', 'withdrawn')


class JobsApplication(models.Model):
    """A candidate's application to a job ad. The candidate and the company's
    recruiter follow it, so its messages reach both by email; both reach it
    at the same My Account page, which shows each their own side."""

    _name = 'jobs.application'
    _description = 'Job Application'
    _inherit = ['mail.thread', 'portal.mixin']
    _order = 'create_date desc, id desc'
    # The candidate and the recruiter only read it, and post on it.
    _mail_post_access = 'read'

    job_id = fields.Many2one('jobs.job', string='Job Ad', required=True, index=True, ondelete='cascade')
    employer_id = fields.Many2one(related='job_id.employer_id', store=True, index=True)
    candidate_id = fields.Many2one('jobs.candidate', required=True, index=True, ondelete='cascade')
    cover_letter = fields.Text()
    cv = fields.Binary(string='CV', attachment=True)
    cv_filename = fields.Char(string='CV File Name')
    stage = fields.Selection(STAGES, required=True, default='new', index=True, tracking=True,
                             group_expand='_expand_stages')
    date_viewed = fields.Datetime(string='First Viewed On', readonly=True,
                                  help='When the recruiter first opened the application.')

    _job_candidate_uniq = models.Constraint('UNIQUE(job_id, candidate_id)', 'You have already applied for this job.')

    @api.depends('candidate_id.name', 'job_id.name')
    def _compute_display_name(self):
        for application in self:
            application.display_name = '%s – %s' % (application.candidate_id.name, application.job_id.name)

    def _compute_access_url(self):
        super()._compute_access_url()
        for application in self:
            application.access_url = '/my/jobs/applications/%s' % application.id

    def _expand_stages(self, stages, domain):
        return [stage for stage, _label in STAGES]

    @api.model_create_multi
    def create(self, vals_list):
        applications = super().create(vals_list)
        for application in applications:
            application.message_subscribe(partner_ids=(
                application.candidate_id.user_id.partner_id | application.employer_id.owner_id.partner_id).ids)
            application.message_post(
                body=Markup('<p>%s</p>') % _(
                    '%(candidate)s applied for %(job)s on Aveenix Jobs.',
                    candidate=application.candidate_id.name, job=application.job_id.name),
                message_type='comment',
                subtype_xmlid='mail.mt_comment',
            )
        return applications

    def write(self, vals):
        old_stages = {application: application.stage for application in self}
        res = super().write(vals)
        if 'stage' in vals:
            for application in self.filtered(lambda a: a.stage != old_stages[a]):
                application._notify_stage()
        return res

    def _notify_stage(self):
        """Tell the candidate (or, for a withdrawal, the recruiter) where the
        application is now."""
        self.ensure_one()
        values = {'job': self.job_id.name, 'company': self.employer_id.name, 'candidate': self.candidate_id.name}
        texts = {
            'shortlisted': _('Good news: %(company)s shortlisted your application for %(job)s.', **values),
            'interview': _('%(company)s would like to interview you for %(job)s and will be in touch with the '
                           'details.', **values),
            'offer': _('%(company)s is making you an offer for %(job)s.', **values),
            'hired': _('Congratulations, %(company)s hired you for %(job)s.', **values),
            'not_suitable': _('Thank you for applying for %(job)s. %(company)s has decided not to go ahead with '
                              'your application this time.', **values),
            'withdrawn': _('%(candidate)s withdrew their application for %(job)s.', **values),
        }
        if self.stage not in texts:
            return
        partner = self.employer_id.owner_id.partner_id if self.stage == 'withdrawn' \
            else self.candidate_id.user_id.partner_id
        self.message_post(
            body=Markup('<p>%s</p>') % texts[self.stage],
            partner_ids=partner.ids,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
        )

    def _mark_viewed(self):
        self.filtered(lambda a: not a.date_viewed).sudo().date_viewed = fields.Datetime.now()

    def _candidate_status(self):
        """The status a candidate sees on their application."""
        self.ensure_one()
        if self.stage == 'new':
            return _('Viewed by employer') if self.date_viewed else _('Applied')
        if self.stage == 'not_suitable':
            return _('Not progressing')
        return dict(STAGES)[self.stage]
