import re

from odoo import _, fields, http, tools
from odoo.http import request
from odoo.addons.portal.controllers.portal import CustomerPortal

from ..models.jobs_application import FINAL_STAGES, RECRUITER_STAGES, STAGES
from ..models.jobs_candidate import AVAILABILITY, WORK_RIGHTS
from ..models.jobs_company import COMPANY_SIZES
from ..models.jobs_job import EMPLOYMENT_TYPES, SALARY_PERIODS, WORKPLACES
from .main import (
    MAX_NOTES, AveenixJobs, read_choice, read_cv, read_image, read_int, read_text, read_url,
)

_MONTH_RE = re.compile(r'^(\d{4})-(\d{2})$')
_MAX_CLASSIFICATIONS = 5


def read_date(post, name):
    """An <input type="date"> value as a date, or False."""
    try:
        return fields.Date.to_date(post.get(name) or None) or False
    except ValueError:
        return False


def read_month(post, name):
    """An <input type="month"> value (2024-05) as the first day of the month."""
    match = _MONTH_RE.match(post.get(name) or '')
    if not match or not 1 <= int(match.group(2)) <= 12 or int(match.group(1)) < 1900:
        return False
    return fields.Date.to_date('%s-%s-01' % match.groups())


class JobsPortal(CustomerPortal):
    """My Account for Aveenix Jobs: candidates keep their profile and follow
    their applications, recruiters run their company and job ads.

    Visitors only read Jobs records (security/jobs_security.xml), so every
    change here runs as sudo, on records first checked to be the visitor's
    own."""

    def _prepare_home_portal_values(self, counters):
        values = super()._prepare_home_portal_values(counters)
        user = request.env.user
        if 'jobs_application_count' in counters:
            values['jobs_application_count'] = request.env['jobs.application'].sudo().search_count(
                [('candidate_id.user_id', '=', user.id)])
        if 'jobs_posting_count' in counters:
            values['jobs_posting_count'] = request.env['jobs.job'].sudo().search_count(
                [('employer_id.owner_id', '=', user.id)])
        return values

    def _jobs_portal_values(self, page_name, **values):
        """Portal layout values with the Jobs header, as on the /jobs pages.
        The page's own values come last: some share a name with the header's
        (employment_types)."""
        result = AveenixJobs()._jobs_values(**self._prepare_portal_layout_values())
        result.update(values, page_name=page_name)
        return result

    def _my_candidate(self):
        return request.env['jobs.candidate'].sudo().search([('user_id', '=', request.env.user.id)], limit=1)

    def _my_company(self):
        return request.env['jobs.company'].sudo().with_context(active_test=False).search(
            [('owner_id', '=', request.env.user.id)], limit=1)

    def _my_job(self, job_id):
        return request.env['jobs.job'].sudo().search(
            [('id', '=', job_id), ('employer_id.owner_id', '=', request.env.user.id)])

    def _cv_response(self, record):
        if not record.cv:
            raise request.not_found()
        return request.env['ir.binary']._get_stream_from(
            record, 'cv', filename_field='cv_filename').get_response(as_attachment=True)

    # ── Candidate profile ────────────────────────────────────────────────

    def _profile_values(self, candidate, form=None, errors=None, saved=False):
        return self._jobs_portal_values(
            'jobs_profile',
            candidate=candidate,
            form=form or {},
            errors=errors or {},
            saved=saved,
            classifications=request.env['jobs.classification'].sudo().search([]),
            selected_classifications=set(
                [read_int(i) for i in request.httprequest.form.getlist('classification_ids')]
                if form else candidate.classification_ids.ids),
            work_rights=WORK_RIGHTS,
            availability=AVAILABILITY,
            employment_types=EMPLOYMENT_TYPES,
            salary_periods=SALARY_PERIODS,
        )

    @http.route('/my/jobs/profile', type='http', auth='user', website=True, methods=['GET'])
    def portal_jobs_profile(self, saved=None, **kw):
        return request.render('aveenix_jobs.portal_jobs_profile',
                              self._profile_values(self._my_candidate(), saved=bool(saved)))

    @http.route('/my/jobs/profile', type='http', auth='user', website=True, methods=['POST'], sitemap=False)
    def portal_jobs_profile_save(self, **post):
        candidate = self._my_candidate()
        errors = {}
        classification_ids = [read_int(i) for i in request.httprequest.form.getlist('classification_ids')]
        vals = {
            'name': read_text(post, 'name'),
            'headline': read_text(post, 'headline'),
            'phone': read_text(post, 'phone', 64),
            'city': read_text(post, 'city'),
            'summary': read_text(post, 'summary', MAX_NOTES) or False,
            'work_rights': read_choice(post, 'work_rights', WORK_RIGHTS),
            'availability': read_choice(post, 'availability', AVAILABILITY),
            'employment_type': read_choice(post, 'employment_type', EMPLOYMENT_TYPES),
            'expected_salary': read_int(post.get('expected_salary')),
            'expected_salary_period': read_choice(post, 'expected_salary_period', SALARY_PERIODS) or 'year',
            'skills': read_text(post, 'skills', 2000) or False,
            'linkedin_url': read_url(post, 'linkedin_url'),
            'portfolio_url': read_url(post, 'portfolio_url'),
            'classification_ids': [fields.Command.set(request.env['jobs.classification'].sudo().search(
                [('id', 'in', classification_ids)], limit=_MAX_CLASSIFICATIONS).ids)],
        }
        if not vals['name']:
            errors['name'] = _('Enter your name.')
        if not vals['city']:
            errors['city'] = _('Enter where you live.')
        photo = read_image(request.httprequest.files.get('photo'), errors, 'photo')
        if photo:
            vals['image_1920'] = photo
        cv = read_cv(request.httprequest.files.get('cv'), errors)
        if cv:
            vals.update(cv_filename=cv[0], cv=cv[1])
        if errors:
            return request.render('aveenix_jobs.portal_jobs_profile', self._profile_values(candidate, post, errors))
        if candidate:
            candidate.write(vals)
        else:
            request.env['jobs.candidate'].sudo().create(dict(vals, user_id=request.env.user.id))
        return request.redirect('/my/jobs/profile?saved=1')

    @http.route('/my/jobs/profile/cv', type='http', auth='user', website=True, sitemap=False)
    def portal_jobs_profile_cv(self, **kw):
        return self._cv_response(self._my_candidate())

    # Experience and education lines: one form each, posted to the same URL.

    def _parse_experience(self, post, errors):
        vals = {
            'name': read_text(post, 'name'),
            'company_name': read_text(post, 'company_name'),
            'city': read_text(post, 'city') or False,
            'date_start': read_month(post, 'date_start'),
            'is_current': bool(post.get('is_current')),
            'description': read_text(post, 'description', MAX_NOTES) or False,
        }
        vals['date_end'] = False if vals['is_current'] else read_month(post, 'date_end')
        if not vals['name']:
            errors['name'] = _('Enter the job title.')
        if not vals['company_name']:
            errors['company_name'] = _('Enter the company.')
        if not vals['date_start']:
            errors['date_start'] = _('Enter when you started.')
        if vals['date_end'] and vals['date_start'] and vals['date_end'] < vals['date_start']:
            errors['date_end'] = _('The end is before the start.')
        return vals

    def _parse_education(self, post, errors):
        year = read_int(post.get('year_end'))
        vals = {
            'name': read_text(post, 'name'),
            'institution': read_text(post, 'institution'),
            'year_end': year if 1950 <= year <= fields.Date.today().year + 10 else 0,
            'description': read_text(post, 'description', MAX_NOTES) or False,
        }
        if not vals['name']:
            errors['name'] = _('Enter the qualification.')
        if not vals['institution']:
            errors['institution'] = _('Enter where you studied.')
        return vals

    _PROFILE_LINES = {
        'experience': ('jobs.candidate.experience', '_parse_experience'),
        'education': ('jobs.candidate.education', '_parse_education'),
    }

    def _profile_line(self, kind, line_id):
        """(candidate, line) of the visitor's own profile; line is empty for
        a new one, None when it is not theirs."""
        candidate = self._my_candidate()
        model = self._PROFILE_LINES[kind][0]
        if not line_id:
            return candidate, request.env[model].sudo()
        line = request.env[model].sudo().search([('id', '=', line_id), ('candidate_id', '=', candidate.id)])
        return candidate, line or None

    @http.route(['/my/jobs/profile/<any(experience,education):kind>/new',
                 '/my/jobs/profile/<any(experience,education):kind>/<int:line_id>'],
                type='http', auth='user', website=True, methods=['GET', 'POST'], sitemap=False)
    def portal_jobs_profile_line(self, kind, line_id=None, **post):
        candidate, line = self._profile_line(kind, line_id)
        if not candidate or line is None:
            return request.redirect('/my/jobs/profile')
        errors = {}
        if request.httprequest.method == 'POST':
            vals = getattr(self, self._PROFILE_LINES[kind][1])(post, errors)
            if not errors:
                if line:
                    line.write(vals)
                else:
                    line.create(dict(vals, candidate_id=candidate.id))
                return request.redirect('/my/jobs/profile#jobs-%s' % kind)
        return request.render('aveenix_jobs.portal_jobs_profile_line', self._jobs_portal_values(
            'jobs_profile_line', kind=kind, line=line, form=post, errors=errors))

    @http.route('/my/jobs/profile/<any(experience,education):kind>/<int:line_id>/delete',
                type='http', auth='user', website=True, methods=['POST'], sitemap=False)
    def portal_jobs_profile_line_delete(self, kind, line_id, **post):
        _candidate, line = self._profile_line(kind, line_id)
        if line:
            line.unlink()
        return request.redirect('/my/jobs/profile#jobs-%s' % kind)

    # ── Applications (both sides) and saved jobs ─────────────────────────

    @http.route('/my/jobs/applications', type='http', auth='user', website=True)
    def portal_jobs_applications(self, **kw):
        return request.render('aveenix_jobs.portal_jobs_applications', self._jobs_portal_values(
            'jobs_applications',
            applications=request.env['jobs.application'].sudo().search(
                [('candidate_id.user_id', '=', request.env.user.id)]),
        ))

    def _application_role(self, application_id):
        """(application as sudo, 'candidate' or 'recruiter'), or raise 404
        when the visitor is neither."""
        application = request.env['jobs.application'].sudo().browse(application_id).exists()
        user = request.env.user
        if application and application.candidate_id.user_id == user:
            return application, 'candidate'
        if application and application.employer_id.owner_id == user:
            return application, 'recruiter'
        raise request.not_found()

    @http.route('/my/jobs/applications/<int:application_id>', type='http', auth='user', website=True)
    def portal_jobs_application(self, application_id, notice=None, **kw):
        application, role = self._application_role(application_id)
        if role == 'recruiter':
            application._mark_viewed()
        application._portal_ensure_token()  # for the messages
        return request.render('aveenix_jobs.portal_jobs_application', self._jobs_portal_values(
            'jobs_application',
            application=application,
            role=role,
            candidate=application.candidate_id,
            stages=[(key, label) for key, label in STAGES if key in RECRUITER_STAGES],
            can_withdraw=application.stage not in FINAL_STAGES,
            work_rights=dict(WORK_RIGHTS),
            availability=dict(AVAILABILITY),
            employment_types=dict(EMPLOYMENT_TYPES),
            notice=notice,
        ))

    @http.route('/my/jobs/applications/<int:application_id>/cv', type='http', auth='user', website=True,
                sitemap=False)
    def portal_jobs_application_cv(self, application_id, **kw):
        application, _role = self._application_role(application_id)
        return self._cv_response(application)

    @http.route('/my/jobs/applications/<int:application_id>/withdraw', type='http', auth='user',
                website=True, methods=['POST'], sitemap=False)
    def portal_jobs_application_withdraw(self, application_id, **kw):
        application, role = self._application_role(application_id)
        if role == 'candidate' and application.stage not in FINAL_STAGES:
            application.stage = 'withdrawn'
        return request.redirect(application.access_url)

    @http.route('/my/jobs/applications/<int:application_id>/stage', type='http', auth='user',
                website=True, methods=['POST'], sitemap=False)
    def portal_jobs_application_stage(self, application_id, stage=None, **kw):
        application, role = self._application_role(application_id)
        if role == 'recruiter' and stage in RECRUITER_STAGES and application.stage != 'withdrawn':
            application.stage = stage
        return request.redirect(application.access_url + '?notice=stage')

    @http.route('/my/jobs/saved', type='http', auth='user', website=True)
    def portal_jobs_saved(self, **kw):
        jobs = request.env.user.sudo().jobs_saved_job_ids
        live = jobs.search(jobs._public_domain() + [('id', 'in', jobs.ids)])
        return request.render('aveenix_jobs.portal_jobs_saved', self._jobs_portal_values(
            'jobs_saved', jobs=jobs.sorted('date_posted', reverse=True), live_ids=set(live.ids)))

    # ── Recruiter: company ───────────────────────────────────────────────

    def _company_values(self, company, form=None, errors=None, saved=False):
        return self._jobs_portal_values(
            'jobs_company',
            company=company,
            form=form or {},
            errors=errors or {},
            saved=saved,
            classifications=request.env['jobs.classification'].sudo().search([]),
            sizes=COMPANY_SIZES,
            countries=request.env['res.country'].sudo().search([]),
        )

    @http.route('/my/jobs/company', type='http', auth='user', website=True, methods=['GET'])
    def portal_jobs_company(self, saved=None, **kw):
        return request.render('aveenix_jobs.portal_jobs_company',
                              self._company_values(self._my_company(), saved=bool(saved)))

    @http.route('/my/jobs/company', type='http', auth='user', website=True, methods=['POST'], sitemap=False)
    def portal_jobs_company_save(self, **post):
        company = self._my_company()
        errors = {}
        classification = request.env['jobs.classification'].sudo().browse(read_int(post.get('classification_id')))
        country = request.env['res.country'].sudo().browse(read_int(post.get('country_id')))
        vals = {
            'name': read_text(post, 'name'),
            'tagline': read_text(post, 'tagline') or False,
            'about': read_text(post, 'about', MAX_NOTES) or False,
            'classification_id': classification.exists().id or False,
            'size': read_choice(post, 'size', COMPANY_SIZES),
            'website': read_url(post, 'website'),
            'email': False,
            'phone': read_text(post, 'phone', 64) or False,
            'street': read_text(post, 'street') or False,
            'city': read_text(post, 'city'),
            'zip': read_text(post, 'zip', 32) or False,
            'country_id': country.exists().id or False,
            'nzbn': read_text(post, 'nzbn', 13) or False,
        }
        email = read_text(post, 'email')
        if email:
            vals['email'] = tools.email_normalize(email)
            if not vals['email']:
                errors['email'] = _('Enter a valid email address.')
        if not vals['name']:
            errors['name'] = _('Enter the company name.')
        if not vals['city']:
            errors['city'] = _('Enter the city.')
        if not vals['about']:
            errors['about'] = _('Tell candidates about the company.')
        logo = read_image(request.httprequest.files.get('logo'), errors, 'logo')
        if logo:
            vals['image_1920'] = logo
        cover = read_image(request.httprequest.files.get('cover'), errors, 'cover')
        if cover:
            vals['cover_image'] = cover
        if errors:
            return request.render('aveenix_jobs.portal_jobs_company', self._company_values(company, post, errors))
        if company:
            if company.state == 'rejected':
                vals['state'] = 'pending'  # checked again by the team
            company.write(vals)
        else:
            request.env['jobs.company'].sudo().create(dict(vals, owner_id=request.env.user.id))
        return request.redirect('/my/jobs/company?saved=1')

    # ── Recruiter: job ads and applicants ────────────────────────────────

    @http.route('/my/jobs/postings', type='http', auth='user', website=True)
    def portal_jobs_postings(self, **kw):
        company = self._my_company()
        if not company:
            return request.redirect('/my/jobs/company')
        return request.render('aveenix_jobs.portal_jobs_postings', self._jobs_portal_values(
            'jobs_postings',
            company=company,
            jobs=request.env['jobs.job'].sudo().search([('employer_id', '=', company.id)]),
            today=fields.Date.context_today(company),
        ))

    def _posting_values(self, company, job, form=None, errors=None):
        return self._jobs_portal_values(
            'jobs_posting',
            company=company,
            job=job,
            form=form or {},
            errors=errors or {},
            classifications=request.env['jobs.classification'].sudo().search([]),
            employment_types=EMPLOYMENT_TYPES,
            workplaces=WORKPLACES,
            salary_periods=SALARY_PERIODS,
        )

    @http.route(['/my/jobs/postings/new', '/my/jobs/postings/<int:job_id>'],
                type='http', auth='user', website=True, methods=['GET'])
    def portal_jobs_posting(self, job_id=None, **kw):
        company = self._my_company()
        if not company:
            return request.redirect('/my/jobs/company')
        job = self._my_job(job_id) if job_id else request.env['jobs.job'].sudo()
        if job_id and not job:
            return request.redirect('/my/jobs/postings')
        return request.render('aveenix_jobs.portal_jobs_posting', self._posting_values(company, job))

    @http.route(['/my/jobs/postings/new', '/my/jobs/postings/<int:job_id>'],
                type='http', auth='user', website=True, methods=['POST'], sitemap=False)
    def portal_jobs_posting_save(self, job_id=None, **post):
        company = self._my_company()
        if not company:
            return request.redirect('/my/jobs/company')
        job = self._my_job(job_id) if job_id else request.env['jobs.job'].sudo()
        if job_id and not job:
            return request.redirect('/my/jobs/postings')
        errors = {}
        classification = request.env['jobs.classification'].sudo().browse(read_int(post.get('classification_id')))
        vals = {
            'name': read_text(post, 'name'),
            'classification_id': classification.exists().id,
            'employment_type': read_choice(post, 'employment_type', EMPLOYMENT_TYPES),
            'workplace': read_choice(post, 'workplace', WORKPLACES),
            'city': read_text(post, 'city'),
            'salary_min': read_int(post.get('salary_min')),
            'salary_max': read_int(post.get('salary_max')),
            'salary_period': read_choice(post, 'salary_period', SALARY_PERIODS) or 'year',
            'highlights': '\n'.join(filter(None, (read_text(post, 'highlight_%s' % i, 80) for i in range(3)))) or False,
            'description': read_text(post, 'description', MAX_NOTES),
            'date_closing': read_date(post, 'date_closing'),
        }
        if not vals['name']:
            errors['name'] = _('Enter the job title.')
        if not vals['classification_id']:
            errors['classification_id'] = _('Choose a classification.')
        if not vals['employment_type']:
            errors['employment_type'] = _('Choose the work type.')
        if not vals['workplace']:
            errors['workplace'] = _('Choose where the work is done.')
        if not vals['city']:
            errors['city'] = _('Enter the location.')
        if not vals['description']:
            errors['description'] = _('Describe the job.')
        if vals['salary_min'] and vals['salary_max'] and vals['salary_min'] > vals['salary_max']:
            errors['salary_max'] = _('"Pay to" is less than "Pay from".')
        if vals['date_closing'] and vals['date_closing'] < fields.Date.context_today(company):
            errors['date_closing'] = _('The closing date has passed.')
        if errors:
            return request.render('aveenix_jobs.portal_jobs_posting', self._posting_values(company, job, post, errors))
        if job:
            job.write(vals)
        else:
            job = job.create(dict(vals, employer_id=company.id))
        if post.get('publish'):
            job.action_open()
        return request.redirect('/my/jobs/postings')

    @http.route('/my/jobs/postings/<int:job_id>/state', type='http', auth='user', website=True,
                methods=['POST'], sitemap=False)
    def portal_jobs_posting_state(self, job_id, to=None, **kw):
        job = self._my_job(job_id)
        if job and to == 'open':
            job.action_open()
        elif job and to == 'close':
            job.action_close()
        return request.redirect('/my/jobs/postings')

    @http.route('/my/jobs/postings/<int:job_id>/applicants', type='http', auth='user', website=True)
    def portal_jobs_applicants(self, job_id, stage=None, **kw):
        job = self._my_job(job_id)
        if not job:
            return request.redirect('/my/jobs/postings')
        applications = job.application_ids
        counts = {key: len(applications.filtered(lambda a, key=key: a.stage == key)) for key, _label in STAGES}
        if stage in dict(STAGES):
            applications = applications.filtered(lambda a: a.stage == stage)
        return request.render('aveenix_jobs.portal_jobs_applicants', self._jobs_portal_values(
            'jobs_applicants',
            job=job,
            applications=applications,
            stage=stage if stage in dict(STAGES) else None,
            stages=STAGES,
            counts=counts,
        ))
