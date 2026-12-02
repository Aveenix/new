import re
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.tools.json import scriptsafe as json_scriptsafe

EMPLOYMENT_TYPES = [
    ('full_time', 'Full time'),
    ('part_time', 'Part time'),
    ('casual', 'Casual'),
    ('contract', 'Contract / Temp'),
    ('internship', 'Internship'),
]
WORKPLACES = [
    ('on_site', 'On-site'),
    ('hybrid', 'Hybrid'),
    ('remote', 'Remote'),
]
SALARY_PERIODS = [
    ('hour', 'per hour'),
    ('year', 'per year'),
]
# Hourly pay × 40 hours × 52 weeks, to compare it with yearly pay.
HOURS_PER_YEAR = 2080
# How long a job ad stays open when the recruiter sets no closing date.
DAYS_OPEN = 30
# schema.org JobPosting employmentType values.
_SCHEMA_EMPLOYMENT = {
    'full_time': 'FULL_TIME',
    'part_time': 'PART_TIME',
    'casual': 'PER_DIEM',
    'contract': 'CONTRACTOR',
    'internship': 'INTERN',
}
_SCHEMA_PERIOD = {'hour': 'HOUR', 'year': 'YEAR'}
_BULLET_RE = re.compile(r'^\s*[-*•]\s+')


def text_to_html(text):
    """Text typed in a form as HTML: lines starting with "-", "*" or "•"
    make a bulleted list, blank lines separate paragraphs."""
    blocks, paragraph, items = [], [], []

    def flush():
        if paragraph:
            blocks.append(Markup('<p>%s</p>') % Markup('<br/>').join(paragraph))
            paragraph.clear()
        if items:
            blocks.append(Markup('<ul>%s</ul>') % Markup('').join(Markup('<li>%s</li>') % item for item in items))
            items.clear()

    for line in (text or '').splitlines():
        if _BULLET_RE.match(line):
            if paragraph:
                flush()
            items.append(_BULLET_RE.sub('', line).strip())
        elif line.strip():
            if items:
                flush()
            paragraph.append(line.strip())
        else:
            flush()
    flush()
    return Markup('').join(blocks)


class JobsJob(models.Model):
    """A job ad. A recruiter drafts it and opens it; it is live while it is
    open, its company is approved and its closing date has not passed."""

    _name = 'jobs.job'
    _description = 'Job Ad'
    _inherit = ['mail.thread']
    _order = 'date_posted desc, id desc'

    name = fields.Char(string='Job Title', required=True, tracking=True)
    employer_id = fields.Many2one(
        'jobs.company', string='Company', required=True, index=True, ondelete='cascade', tracking=True)
    classification_id = fields.Many2one(
        'jobs.classification', string='Classification', required=True, index=True, ondelete='restrict')
    employment_type = fields.Selection(EMPLOYMENT_TYPES, string='Work Type', required=True, default='full_time')
    workplace = fields.Selection(WORKPLACES, required=True, default='on_site')
    city = fields.Char(string='Location', required=True, help='Town or city, e.g. Auckland.')
    salary_min = fields.Integer(string='Pay From')
    salary_max = fields.Integer(string='Pay To')
    salary_period = fields.Selection(SALARY_PERIODS, string='Pay Period', default='year', required=True)
    salary_year_max = fields.Integer(
        string='Yearly Pay (up to)', compute='_compute_salary_year_max', store=True,
        help='The top of the pay range as yearly pay, for the pay filter.')
    highlights = fields.Text(
        help='Up to three short selling points, one per line, shown on the job card.')
    description = fields.Text(
        required=True, help='Plain text; lines starting with "-" show as a bulleted list.')
    state = fields.Selection([
        ('draft', 'Draft'),
        ('open', 'Open'),
        ('closed', 'Closed'),
    ], required=True, default='draft', index=True, tracking=True)
    date_posted = fields.Datetime(string='Posted On', readonly=True, index=True)
    date_closing = fields.Date(string='Applications Close', tracking=True)
    application_ids = fields.One2many('jobs.application', 'job_id', string='Applications')
    application_count = fields.Integer(compute='_compute_application_counts')
    new_application_count = fields.Integer(compute='_compute_application_counts')

    @api.depends('salary_min', 'salary_max', 'salary_period')
    def _compute_salary_year_max(self):
        for job in self:
            top = job.salary_max or job.salary_min
            job.salary_year_max = top * HOURS_PER_YEAR if job.salary_period == 'hour' else top

    def _compute_application_counts(self):
        Application = self.env['jobs.application'].sudo()
        counts = dict(Application._read_group(
            [('job_id', 'in', self.ids), ('stage', '!=', 'withdrawn')], ['job_id'], ['__count']))
        new = dict(Application._read_group(
            [('job_id', 'in', self.ids), ('stage', '=', 'new')], ['job_id'], ['__count']))
        for job in self:
            job.application_count = counts.get(job, 0)
            job.new_application_count = new.get(job, 0)

    @api.constrains('salary_min', 'salary_max')
    def _check_salary(self):
        for job in self:
            if job.salary_min < 0 or job.salary_max < 0:
                raise ValidationError(_('Pay cannot be negative.'))
            if job.salary_min and job.salary_max and job.salary_min > job.salary_max:
                raise ValidationError(_('"Pay from" is more than "Pay to" on %s.', job.name))

    @api.model
    def _public_domain(self):
        """Job ads anyone can see and apply for. The public read rule
        (security/jobs_security.xml) is this without the closing date."""
        return [
            ('state', '=', 'open'),
            ('employer_id.state', '=', 'approved'),
            ('employer_id.active', '=', True),
            '|', ('date_closing', '=', False),
            ('date_closing', '>=', fields.Date.context_today(self)),
        ]

    def _is_public(self):
        self.ensure_one()
        return bool(self.sudo().search_count(self._public_domain() + [('id', '=', self.id)]))

    def action_open(self):
        """Open the ads; one closed (or never posted) is posted afresh, and
        one without a future closing date closes DAYS_OPEN days from now."""
        today = fields.Date.context_today(self)
        for job in self.filtered(lambda j: j.state != 'open'):
            vals = {'state': 'open', 'date_posted': fields.Datetime.now()}
            if not job.date_closing or job.date_closing < today:
                vals['date_closing'] = today + timedelta(days=DAYS_OPEN)
            job.write(vals)

    def action_close(self):
        self.filtered(lambda j: j.state == 'open').state = 'closed'

    @api.model
    def _cron_close_expired(self):
        """Close the open ads whose closing date has passed."""
        self.search([
            ('state', '=', 'open'),
            ('date_closing', '<', fields.Date.context_today(self)),
        ]).action_close()

    def _website_url(self):
        self.ensure_one()
        return '/jobs/job/%s' % self.env['ir.http']._slug(self)

    def _description_html(self):
        self.ensure_one()
        return text_to_html(self.description)

    def _highlight_list(self):
        self.ensure_one()
        return [line.strip(' -•*') for line in (self.highlights or '').splitlines() if line.strip(' -•*')][:3]

    def _salary_text(self):
        """The pay as shown on the site, e.g. "$30 – $34 per hour", or ''."""
        self.ensure_one()

        def money(amount):
            return '${:,}'.format(amount)
        period = dict(SALARY_PERIODS)[self.salary_period]
        low, high = self.salary_min, self.salary_max
        if low and high:
            amount = money(low) if low == high else '%s – %s' % (money(low), money(high))
            return '%s %s' % (amount, period)
        if low:
            return _('From %(amount)s %(period)s', amount=money(low), period=period)
        if high:
            return _('Up to %(amount)s %(period)s', amount=money(high), period=period)
        return ''

    def _posted_label(self):
        """How long ago the ad was posted: "Today", "3d ago", "30+d ago"."""
        self.ensure_one()
        if not self.date_posted:
            return ''
        days = (fields.Datetime.now() - self.date_posted).days
        if days < 1:
            return _('Today')
        if days > 30:
            return _('30+d ago')
        return _('%sd ago', days)

    def _structured_data(self):
        """schema.org JobPosting JSON-LD, read by Google for Jobs."""
        self.ensure_one()
        company = self.employer_id
        base_url = self.get_base_url()
        data = {
            '@context': 'https://schema.org',
            '@type': 'JobPosting',
            'title': self.name,
            'description': str(self._description_html()),
            'datePosted': fields.Date.to_string(self.date_posted.date()) if self.date_posted else None,
            'validThrough': fields.Date.to_string(self.date_closing) if self.date_closing else None,
            'employmentType': _SCHEMA_EMPLOYMENT.get(self.employment_type),
            'directApply': True,
            'hiringOrganization': {k: v for k, v in {
                '@type': 'Organization',
                'name': company.name,
                'sameAs': company.website or base_url + company._website_url(),
                'logo': base_url + '/web/image/jobs.company/%s/image_256' % company.id if company.image_128 else None,
            }.items() if v},
            'jobLocation': {
                '@type': 'Place',
                'address': {k: v for k, v in {
                    '@type': 'PostalAddress',
                    'addressLocality': self.city,
                    'addressCountry': company.country_id.code or 'NZ',
                }.items() if v},
            },
        }
        if self.workplace == 'remote':
            data['jobLocationType'] = 'TELECOMMUTE'
            data['applicantLocationRequirements'] = {'@type': 'Country', 'name': company.country_id.name or 'New Zealand'}
        if self.salary_min or self.salary_max:
            value = {'@type': 'QuantitativeValue', 'unitText': _SCHEMA_PERIOD[self.salary_period]}
            if self.salary_min and self.salary_max:
                value.update(minValue=self.salary_min, maxValue=self.salary_max)
            else:
                value['value'] = self.salary_min or self.salary_max
            data['baseSalary'] = {'@type': 'MonetaryAmount', 'currency': 'NZD', 'value': value}
        return Markup(json_scriptsafe.dumps({k: v for k, v in data.items() if v}, ensure_ascii=False))
