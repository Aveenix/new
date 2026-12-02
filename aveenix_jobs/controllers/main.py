import base64
from datetime import timedelta
from urllib.parse import urlencode

from odoo import _, fields, http
from odoo.http import request

from ..models.jobs_candidate import WORK_RIGHTS
from ..models.jobs_job import EMPLOYMENT_TYPES, WORKPLACES

# Job ads per results page, companies per directory page.
_PPG = 20
_COMPANIES_PER_PAGE = 24
# Caps on what a visitor can post into text fields and files.
MAX_TEXT = 255
MAX_NOTES = 8000
_MAX_IMAGE_BYTES = 5 * 1024 * 1024
_MAX_CV_BYTES = 5 * 1024 * 1024
CV_TYPES = ('.pdf', '.doc', '.docx', '.odt', '.rtf', '.txt')
# Search filters: minimum yearly pay, and days since posting.
PAY_FILTERS = [(40000, '$40k+'), (60000, '$60k+'), (80000, '$80k+'), (100000, '$100k+'), (150000, '$150k+')]
POSTED_FILTERS = [(1, 'Today'), (3, 'Last 3 days'), (7, 'Last 7 days'), (14, 'Last 14 days'), (30, 'Last 30 days')]


# ── Form helpers (also used by My Account) ───────────────────────────────

def read_text(post, name, limit=MAX_TEXT):
    return (post.get(name) or '').strip()[:limit]


def read_int(value):
    value = str(value or '').strip().replace(',', '')
    return int(value) if value.isdigit() and len(value) < 10 else 0


def read_choice(post, name, choices):
    """The posted value if it is one of the (key, label) choices, else False."""
    value = post.get(name)
    return value if value in dict(choices) else False


def read_url(post, name):
    url = read_text(post, name)
    if url and not url.startswith(('http://', 'https://')):
        url = 'https://' + url
    return url or False


def read_image(upload, errors, key):
    """An uploaded image as base64 for an Image field, or None."""
    if not upload or not upload.filename:
        return None
    data = upload.read(_MAX_IMAGE_BYTES + 1)
    if len(data) > _MAX_IMAGE_BYTES:
        errors[key] = _('Images must be 5 MB or smaller.')
        return None
    if not (upload.mimetype or '').startswith('image/'):
        errors[key] = _('Upload a JPG, PNG or WebP image.')
        return None
    return base64.b64encode(data)


def read_cv(upload, errors, key='cv'):
    """An uploaded CV as (file name, base64), or None."""
    if not upload or not upload.filename:
        return None
    data = upload.read(_MAX_CV_BYTES + 1)
    if len(data) > _MAX_CV_BYTES or not upload.filename.lower().endswith(CV_TYPES):
        errors[key] = _('Attach your CV as a PDF, Word or text file of 5 MB or less.')
        return None
    return upload.filename[-MAX_TEXT:], base64.b64encode(data)


def safe_redirect(url, default):
    """A local path to go back to, never another site."""
    return url if url and url.startswith('/') and not url.startswith('//') else default


class AveenixJobs(http.Controller):

    def _jobs_values(self, **values):
        """Every Jobs page renders inside the Aveenix layout as a sister site:
        av_site_home makes the shared header hide the shop logo word, search
        and nav, and views/layout.xml adds the Jobs ones."""
        user = request.env.user
        path = request.httprequest.full_path.rstrip('?')
        values.update({
            'is_jobs_page': True,
            'av_site_home': '/jobs',
            'jobs_nav_classifications': self._nav_classifications(),
            'jobs_saved_ids': set() if user._is_public() else set(user.sudo().jobs_saved_job_ids.ids),
            'av_login_url': '/web/login?' + urlencode({'redirect': path}),
            'jobs_post_url': '/jobs/employers' if user._is_public() else '/my/jobs/postings/new',
            'employment_types': dict(EMPLOYMENT_TYPES),
            'workplaces': dict(WORKPLACES),
        })
        return values

    def _nav_classifications(self, limit=6):
        """The classifications with the most live job ads, topped up in their
        own order while there are few ads."""
        Job = request.env['jobs.job'].sudo()
        busiest = [classification for classification, _count in Job._read_group(
            Job._public_domain(), ['classification_id'], ['__count'], order='__count desc', limit=limit)]
        if len(busiest) < limit:
            busiest += request.env['jobs.classification'].sudo().search(
                [('id', 'not in', [c.id for c in busiest])], limit=limit - len(busiest))
        return busiest

    # ── Home / search ────────────────────────────────────────────────────

    @http.route('/jobs', type='http', auth='public', website=True)
    def jobs_home(self, **kwargs):
        Job = request.env['jobs.job'].sudo()
        public = Job._public_domain()
        return request.render('aveenix_jobs.jobs_home', self._jobs_values(
            active_nav='home',
            classifications=request.env['jobs.classification'].sudo().search([]),
            latest=Job.search(public, limit=8),
            companies=Job._read_group(public, ['employer_id'], ['__count'], order='__count desc', limit=8),
            total=Job.search_count(public),
        ))

    @http.route(['/jobs/search', '/jobs/search/page/<int:page>'],
                type='http', auth='public', website=True, sitemap=False)
    def jobs_search(self, page=1, **kwargs):
        classification = request.env['jobs.classification'].sudo().browse(read_int(kwargs.get('classification')))
        return self._results('/jobs/search', page, kwargs, classification.exists())

    @http.route(['/jobs/classification/<model("jobs.classification"):classification>',
                 '/jobs/classification/<model("jobs.classification"):classification>/page/<int:page>'],
                type='http', auth='public', website=True)
    def jobs_classification(self, classification, page=1, **kwargs):
        if not classification.exists() or not classification.active:
            raise request.not_found()
        return self._results(classification._website_url(), page, kwargs, classification.sudo(), in_url=True)

    def _results(self, url, page, kwargs, classification, in_url=False):
        """Job ads matching the search form. With in_url, the classification
        is the page's own (/jobs/classification/...), not a filter."""
        what = read_text(kwargs, 'what')
        where = read_text(kwargs, 'where')
        work_type = read_choice(kwargs, 'type', EMPLOYMENT_TYPES)
        workplace = read_choice(kwargs, 'workplace', WORKPLACES)
        pay = read_int(kwargs.get('pay'))
        pay = pay if pay in dict(PAY_FILTERS) else 0
        posted = read_int(kwargs.get('posted'))
        posted = posted if posted in dict(POSTED_FILTERS) else 0
        sort = 'pay' if kwargs.get('sort') == 'pay' else 'date'

        Job = request.env['jobs.job'].sudo()
        domain = Job._public_domain()
        if what:
            domain += ['|', '|', '|', ('name', 'ilike', what), ('description', 'ilike', what),
                       ('employer_id.name', 'ilike', what), ('classification_id.name', 'ilike', what)]
        if where:
            domain += [('city', 'ilike', where)]
        if classification:
            domain += [('classification_id', '=', classification.id)]
        if work_type:
            domain += [('employment_type', '=', work_type)]
        if workplace:
            domain += [('workplace', '=', workplace)]
        if pay:
            domain += [('salary_year_max', '>=', pay)]
        if posted:
            domain += [('date_posted', '>=', fields.Datetime.now() - timedelta(days=posted))]
        order = 'salary_year_max desc, date_posted desc, id desc' if sort == 'pay' else None

        total = Job.search_count(domain)
        url_args = {k: v for k, v in (
            ('what', what), ('where', where),
            ('classification', classification.id if classification and not in_url else None),
            ('type', work_type), ('workplace', workplace), ('pay', pay), ('posted', posted),
            ('sort', 'pay' if sort == 'pay' else None),
        ) if v}
        pager = request.website.pager(url=url, total=total, page=page, step=_PPG, scope=5, url_args=url_args)
        unsorted = {k: v for k, v in url_args.items() if k != 'sort'}
        sort_urls = {
            'date': url + ('?' + urlencode(unsorted) if unsorted else ''),
            'pay': url + '?' + urlencode(dict(unsorted, sort='pay')),
        }
        return request.render('aveenix_jobs.jobs_results', self._jobs_values(
            jobs=Job.search(domain, order=order, limit=_PPG, offset=pager['offset']),
            pager=pager,
            total=total,
            what=what,
            where=where,
            classification=classification,
            classifications=request.env['jobs.classification'].sudo().search([]),
            work_type=work_type,
            workplace=workplace,
            pay=pay,
            posted=posted,
            sort=sort,
            pay_filters=PAY_FILTERS,
            posted_filters=POSTED_FILTERS,
            sort_urls=sort_urls,
            active_nav=classification.id if in_url else 'search',
        ))

    # ── Job ad ───────────────────────────────────────────────────────────

    def _visible_job(self, job):
        """(job as sudo, is_preview): live ads for everyone; the others only
        for their recruiter and the Jobs team, as a preview."""
        job = job.sudo().exists()
        if job and job._is_public():
            return job, False
        user = request.env.user
        if job and (job.employer_id.owner_id == user or user.has_group('aveenix_jobs.group_jobs_user')):
            return job, True
        raise request.not_found()

    @http.route('/jobs/job/<model("jobs.job"):job>', type='http', auth='public', website=True)
    def jobs_job(self, job, **kwargs):
        job, preview = self._visible_job(job)
        user = request.env.user
        Job = request.env['jobs.job'].sudo()
        application = request.env['jobs.application']
        if not user._is_public():
            application = application.sudo().search(
                [('job_id', '=', job.id), ('candidate_id.user_id', '=', user.id)], limit=1)
        return request.render('aveenix_jobs.jobs_job', self._jobs_values(
            job=job,
            company=job.employer_id,
            preview=preview,
            application=application,
            similar=Job.search(Job._public_domain() + [
                ('classification_id', '=', job.classification_id.id), ('id', '!=', job.id)], limit=4),
            notice=kwargs.get('notice'),
            active_nav=job.classification_id.id,
        ))

    @http.route('/jobs/job/<int:job_id>/save', type='http', auth='public', website=True,
                methods=['POST'], sitemap=False)
    def jobs_job_save(self, job_id, redirect=None, **kwargs):
        """Add the job ad to the account's saved jobs, or take it off."""
        job = request.env['jobs.job'].sudo().browse(job_id).exists()
        back = safe_redirect(redirect, job._website_url() if job else '/jobs')
        user = request.env.user
        if user._is_public():
            return request.redirect('/web/login?' + urlencode({'redirect': back}))
        saved = user.sudo().jobs_saved_job_ids
        if job in saved:
            user.sudo().jobs_saved_job_ids = saved - job
        elif job and job._is_public():
            user.sudo().jobs_saved_job_ids = saved | job
        return request.redirect(back)

    @http.route('/jobs/job/<int:job_id>/apply', type='http', auth='public', website=True,
                methods=['GET', 'POST'], sitemap=False)
    def jobs_apply(self, job_id, **post):
        job = request.env['jobs.job'].sudo().browse(job_id).exists()
        if not job or not job._is_public():
            raise request.not_found()
        user = request.env.user
        if user._is_public():
            return request.redirect('/web/login?' + urlencode({'redirect': '/jobs/job/%s/apply' % job.id}))
        Candidate = request.env['jobs.candidate'].sudo()
        Application = request.env['jobs.application'].sudo()
        candidate = Candidate.search([('user_id', '=', user.id)], limit=1)
        applied = Application.search([('job_id', '=', job.id), ('candidate_id.user_id', '=', user.id)], limit=1)
        if applied:
            return request.redirect(applied.access_url)

        errors = {}
        if request.httprequest.method == 'POST':
            profile = {}
            if not candidate:
                profile = {
                    'user_id': user.id,
                    'name': read_text(post, 'name'),
                    'phone': read_text(post, 'phone', 64),
                    'city': read_text(post, 'city'),
                    'headline': read_text(post, 'headline'),
                    'work_rights': read_choice(post, 'work_rights', WORK_RIGHTS),
                }
                if not profile['name']:
                    errors['name'] = _('Enter your name.')
                if not profile['city']:
                    errors['city'] = _('Enter where you live.')
                if not profile['work_rights']:
                    errors['work_rights'] = _('Tell employers about your right to work in New Zealand.')
            cv = read_cv(request.httprequest.files.get('cv'), errors)
            if not cv and not errors.get('cv') and (not candidate.cv or post.get('cv_choice') == 'upload'):
                errors['cv'] = _('Attach your CV.')
            if not errors:
                if not candidate:
                    candidate = Candidate.create(profile)
                if cv and not candidate.cv:
                    candidate.write({'cv_filename': cv[0], 'cv': cv[1]})
                filename, data = cv or (candidate.cv_filename, candidate.cv)
                application = Application.create({
                    'job_id': job.id,
                    'candidate_id': candidate.id,
                    'cover_letter': read_text(post, 'cover_letter', MAX_NOTES) or False,
                    'cv_filename': filename,
                    'cv': data,
                })
                return request.redirect(application.access_url + '?notice=applied')
        return request.render('aveenix_jobs.jobs_apply', self._jobs_values(
            job=job,
            company=job.employer_id,
            candidate=candidate,
            form=post,
            errors=errors,
            work_rights=WORK_RIGHTS,
            active_nav=job.classification_id.id,
        ))

    # ── Companies ────────────────────────────────────────────────────────

    @http.route(['/jobs/companies', '/jobs/companies/page/<int:page>'],
                type='http', auth='public', website=True)
    def jobs_companies(self, page=1, what='', **kwargs):
        what = (what or '').strip()[:MAX_TEXT]
        domain = [('state', '=', 'approved')]
        if what:
            domain += [('name', 'ilike', what)]
        Company = request.env['jobs.company'].sudo()
        total = Company.search_count(domain)
        pager = request.website.pager(url='/jobs/companies', total=total, page=page, step=_COMPANIES_PER_PAGE,
                                      scope=5, url_args={'what': what} if what else None)
        return request.render('aveenix_jobs.jobs_companies', self._jobs_values(
            companies=Company.search(domain, limit=_COMPANIES_PER_PAGE, offset=pager['offset']),
            pager=pager,
            total=total,
            what=what,
            active_nav='companies',
        ))

    @http.route('/jobs/company/<model("jobs.company"):company>', type='http', auth='public', website=True)
    def jobs_company(self, company, **kwargs):
        company = company.sudo().exists()
        user = request.env.user
        preview = bool(company) and company.state != 'approved'
        if not company or (preview and company.owner_id != user and not user.has_group('aveenix_jobs.group_jobs_user')):
            raise request.not_found()
        Job = request.env['jobs.job'].sudo()
        return request.render('aveenix_jobs.jobs_company', self._jobs_values(
            company=company,
            preview=preview,
            jobs=Job.search(Job._public_domain() + [('employer_id', '=', company.id)]),
            active_nav='companies',
        ))

    @http.route('/jobs/employers', type='http', auth='public', website=True)
    def jobs_employers(self, **kwargs):
        user = request.env.user
        company = request.env['jobs.company']
        if not user._is_public():
            company = company.sudo().search([('owner_id', '=', user.id)], limit=1)
        Job = request.env['jobs.job'].sudo()
        return request.render('aveenix_jobs.jobs_employers', self._jobs_values(
            company=company,
            total=Job.search_count(Job._public_domain()),
            candidate_count=request.env['jobs.candidate'].sudo().search_count([]),
            active_nav='employers',
        ))
