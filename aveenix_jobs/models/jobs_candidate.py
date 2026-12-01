from odoo import fields, models

from .jobs_job import EMPLOYMENT_TYPES, SALARY_PERIODS

WORK_RIGHTS = [
    ('citizen', 'NZ citizen or resident'),
    ('visa', 'Work visa'),
    ('sponsor', 'Need visa sponsorship'),
]
AVAILABILITY = [
    ('now', 'Now'),
    ('2w', 'In 2 weeks'),
    ('1m', 'In a month'),
    ('later', 'In more than a month'),
]


class JobsCandidate(models.Model):
    """A job seeker's profile, one per account. Employers see it only on the
    applications sent to their own job ads."""

    _name = 'jobs.candidate'
    _description = 'Candidate'
    _inherit = ['image.mixin']
    _order = 'name, id'

    user_id = fields.Many2one('res.users', string='Account', required=True, index=True, ondelete='cascade')
    name = fields.Char(required=True)
    email = fields.Char(related='user_id.partner_id.email', string='Email')
    phone = fields.Char()
    city = fields.Char(string='Location')
    headline = fields.Char(help='One line about you, e.g. "Qualified electrician with 8 years\' experience".')
    summary = fields.Text(string='About')
    work_rights = fields.Selection(WORK_RIGHTS, string='Right to Work in NZ')
    availability = fields.Selection(AVAILABILITY, string='Available')
    classification_ids = fields.Many2many('jobs.classification', string='Fields of Work')
    employment_type = fields.Selection(EMPLOYMENT_TYPES, string='Preferred Work Type')
    expected_salary = fields.Integer()
    expected_salary_period = fields.Selection(SALARY_PERIODS, default='year')
    skills = fields.Text(help='Separated by commas, e.g. "Excel, forklift licence, customer service".')
    linkedin_url = fields.Char(string='LinkedIn')
    portfolio_url = fields.Char(string='Website or Portfolio')
    cv = fields.Binary(string='CV', attachment=True)
    cv_filename = fields.Char(string='CV File Name')
    experience_ids = fields.One2many('jobs.candidate.experience', 'candidate_id', string='Experience')
    education_ids = fields.One2many('jobs.candidate.education', 'candidate_id', string='Education')
    application_ids = fields.One2many('jobs.application', 'candidate_id', string='Applications')

    _user_uniq = models.Constraint('UNIQUE(user_id)', 'An account has one candidate profile.')

    def _skill_list(self):
        self.ensure_one()
        return [skill.strip() for skill in (self.skills or '').split(',') if skill.strip()]

    def _expected_salary_text(self):
        self.ensure_one()
        if not self.expected_salary:
            return ''
        return '${:,} {}'.format(self.expected_salary, dict(SALARY_PERIODS)[self.expected_salary_period or 'year'])


class JobsCandidateExperience(models.Model):
    _name = 'jobs.candidate.experience'
    _description = 'Candidate Work Experience'
    _order = 'is_current desc, date_start desc, id desc'

    candidate_id = fields.Many2one('jobs.candidate', required=True, index=True, ondelete='cascade')
    name = fields.Char(string='Job Title', required=True)
    company_name = fields.Char(string='Company', required=True)
    city = fields.Char(string='Location')
    date_start = fields.Date(string='From', required=True)
    date_end = fields.Date(string='To')
    is_current = fields.Boolean(string='I work here now')
    description = fields.Text()


class JobsCandidateEducation(models.Model):
    _name = 'jobs.candidate.education'
    _description = 'Candidate Education'
    _order = 'year_end desc, id desc'

    candidate_id = fields.Many2one('jobs.candidate', required=True, index=True, ondelete='cascade')
    name = fields.Char(string='Qualification', required=True, help='e.g. "Bachelor of Commerce" or "NCEA Level 3".')
    institution = fields.Char(required=True)
    year_end = fields.Integer(string='Year Finished', help='Or the year you expect to finish.')
    description = fields.Text()
