from datetime import timedelta

from odoo import fields, http
from odoo.exceptions import UserError
from odoo.tests import HttpCase, new_test_user, tagged

PDF = ('cv.pdf', b'%PDF-1.4 Sam Seeker CV', 'application/pdf')


def mobile_nav(html):
    """The mobile bottom bar's markup."""
    start = html.index('<nav class="av-mobile-nav">')
    return html[start:html.index('</nav>', start)]


@tagged('post_install', '-at_install')
class TestJobs(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.recruiter = new_test_user(cls.env, login='jobs_recruiter', groups='base.group_portal',
                                      name='Rita Recruiter', email='rita@example.com')
        cls.other = new_test_user(cls.env, login='jobs_other', groups='base.group_portal',
                                  name='Oscar Other', email='oscar@example.com')
        cls.seeker = new_test_user(cls.env, login='jobs_seeker', groups='base.group_portal',
                                   name='Sam Seeker', email='sam@example.com')
        cls.it = cls.env.ref('aveenix_jobs.classification_it')
        cls.trades = cls.env.ref('aveenix_jobs.classification_trades')
        cls.company = cls.env['jobs.company'].create({
            'name': 'Kauri Software', 'owner_id': cls.recruiter.id, 'city': 'Auckland',
            'about': 'We build apps.', 'state': 'approved',
        })
        cls.job = cls.env['jobs.job'].create({
            'name': 'Python Developer', 'employer_id': cls.company.id, 'classification_id': cls.it.id,
            'city': 'Auckland', 'workplace': 'hybrid', 'salary_min': 90000, 'salary_max': 110000,
            'highlights': 'Hybrid work\nFree lunch', 'description': 'Build things with us.\n- Python\n- Odoo',
        })
        cls.job.action_open()

    def _post(self, url, data, files=None, **kwargs):
        return self.url_open(url, data=dict(data, csrf_token=http.Request.csrf_token(self)), files=files, **kwargs)

    def _notified(self, record, partner, text):
        """Whether `partner` was notified of a message on `record` containing `text`."""
        return bool(self.env['mail.notification'].search_count([
            ('mail_message_id', 'in', record.message_ids.filtered(lambda m: text in (m.body or '')).ids),
            ('res_partner_id', '=', partner.id),
        ]))

    # ── Website ──────────────────────────────────────────────────────────

    def test_pages(self):
        res = self.url_open('/jobs')
        self.assertEqual(res.status_code, 200)
        self.assertIn('av-logo-jobs', res.text)
        self.assertIn('av-jobs-nav', res.text)
        self.assertNotIn('av-shop-nav', res.text)
        self.assertIn('Python Developer', res.text)
        # Footer "Our Services": Jobs before Marketplace.
        footer = res.text[res.text.index('av-footer-main'):]
        self.assertIn('<a href="/jobs">Aveenix Jobs</a>', footer)
        self.assertLess(footer.index('>Aveenix Jobs<'), footer.index('Aveenix Marketplace'))
        if self.env['ir.module.module']._get('aveenix_freight').state == 'installed':
            self.assertLess(footer.index('>Aveenix Freight<'), footer.index('>Aveenix Jobs<'))
        self.assertNotIn('av-logo-jobs', self.url_open('/').text)
        # The shop's welcome-discount bar stays on the shop.
        icp = self.env['ir.config_parameter'].sudo()
        icp.set_param('aveenix_website.welcome_discount_enabled', 'True')
        icp.set_param('aveenix_website.welcome_discount_amount', '10')
        self.assertIn('av-promo-bar', self.url_open('/').text)
        self.assertNotIn('av-promo-bar', self.url_open('/jobs').text)
        # Mobile bottom bar: the Jobs one, not the shop's.
        self.assertIn('href="/jobs/search"', mobile_nav(res.text))
        self.assertNotIn('href="/shop"', mobile_nav(res.text))
        self.assertIn('href="/shop"', mobile_nav(self.url_open('/').text))

        def found(query):
            return 'Python Developer' in self.url_open('/jobs/search?' + query).text
        self.assertTrue(found('what=python&where=auck'))
        self.assertFalse(found('what=plumber'))
        self.assertFalse(found('type=part_time'))
        self.assertTrue(found('workplace=hybrid'))
        self.assertTrue(found('pay=100000'))
        self.assertFalse(found('pay=150000'))
        self.assertTrue(found('classification=%s' % self.it.id))
        self.assertIn('Python Developer', self.url_open(self.it._website_url()).text)
        self.assertNotIn('Python Developer', self.url_open(self.trades._website_url()).text)

        page = self.url_open(self.job._website_url()).text
        self.assertIn('"@type": "JobPosting"', page)
        self.assertIn('"baseSalary"', page)
        self.assertIn('<li>Python</li>', page)
        self.assertIn('$90,000 – $110,000 per year', page)
        self.assertIn('Kauri Software', self.url_open('/jobs/companies').text)
        self.assertIn('Python Developer', self.url_open(self.company._website_url()).text)
        self.assertEqual(self.url_open('/jobs/employers').status_code, 200)

    def test_expired_ads_close(self):
        self.job.date_closing = fields.Date.today() - timedelta(days=1)
        self.assertNotIn('Python Developer', self.url_open('/jobs/search').text)
        self.assertEqual(self.url_open(self.job._website_url()).status_code, 404)
        self.env['jobs.job']._cron_close_expired()
        self.assertEqual(self.job.state, 'closed')
        # Reopened, it runs for 30 days from now.
        self.job.action_open()
        self.assertEqual(self.job.date_closing, fields.Date.today() + timedelta(days=30))
        self.assertIn('Python Developer', self.url_open('/jobs/search').text)

    # ── Recruiters ───────────────────────────────────────────────────────

    def test_company_approval(self):
        self.authenticate('jobs_other', 'jobs_other')
        self.assertIn('/my/jobs/company', self.url_open('/my/jobs/postings').url)  # a company comes first
        self.assertEqual(self.url_open('/my/jobs/company').status_code, 200)
        self._post('/my/jobs/company', {'name': 'Harbour Builders', 'city': 'Wellington',
                                        'about': 'We build houses.\n- Since 1998', 'email': 'hello@harbour.example.com'})
        company = self.env['jobs.company'].search([('owner_id', '=', self.other.id)])
        self.assertEqual((company.name, company.state), ('Harbour Builders', 'pending'))
        self._post('/my/jobs/postings/new', {
            'name': 'Builder', 'classification_id': str(self.trades.id), 'employment_type': 'full_time',
            'workplace': 'on_site', 'city': 'Wellington', 'description': 'Build houses.', 'publish': '1'})
        job = company.job_ids
        self.assertEqual(job.state, 'open')
        for url in ('/my/jobs/postings', '/my/jobs/postings/new', '/my/jobs/postings/%s' % job.id,
                    '/my/jobs/postings/%s/applicants' % job.id):
            self.assertEqual(self.url_open(url).status_code, 200, url)
        # Not live until the company is approved; its recruiter sees a preview.
        self.assertNotIn('>Builder<', self.url_open('/jobs/search').text)
        page = self.url_open(job._website_url())
        self.assertEqual(page.status_code, 200)
        self.assertIn('Preview.', page.text)
        self.authenticate(None, None)
        self.assertEqual(self.url_open(job._website_url()).status_code, 404)
        self.assertEqual(self.url_open(company._website_url()).status_code, 404)

        with self.assertRaises(UserError):
            company.action_reject()  # needs a reason
        company.action_approve()
        self.assertTrue(self._notified(company, self.other.partner_id, 'is approved'))
        self.assertIn('>Builder<', self.url_open('/jobs/search').text)
        self.assertEqual(self.url_open(company._website_url()).status_code, 200)

        # A recruiter cannot touch another company's ads or applicants.
        self.authenticate('jobs_other', 'jobs_other')
        self._post('/my/jobs/postings/%s' % self.job.id, {
            'name': 'Hacked', 'classification_id': str(self.it.id), 'employment_type': 'full_time',
            'workplace': 'on_site', 'city': 'Auckland', 'description': 'x'})
        self._post('/my/jobs/postings/%s/state' % self.job.id, {'to': 'close'})
        self.assertEqual((self.job.name, self.job.state), ('Python Developer', 'open'))
        self.assertNotIn('Python Developer', self.url_open('/my/jobs/postings/%s/applicants' % self.job.id).text)

    # ── Candidates ───────────────────────────────────────────────────────

    def test_apply(self):
        apply_url = '/jobs/job/%s/apply' % self.job.id
        res = self.url_open(apply_url, allow_redirects=False)
        self.assertIn('/web/login', res.headers['Location'])

        self.authenticate('jobs_seeker', 'jobs_seeker')
        self.assertEqual(self.url_open(apply_url).status_code, 200)
        details = {'name': 'Sam Seeker', 'city': 'Hamilton', 'work_rights': 'citizen', 'cover_letter': 'I love Python.'}
        res = self._post(apply_url, details)
        self.assertIn('Attach your CV', res.text)
        res = self._post(apply_url, details, files={'cv': ('cv.exe', b'MZ', 'application/octet-stream')})
        self.assertIn('Attach your CV as a PDF', res.text)
        self.assertFalse(self.env['jobs.application'].search([]))
        res = self._post(apply_url, details, files={'cv': PDF})
        application = self.env['jobs.application'].search([('job_id', '=', self.job.id)])
        self.assertEqual(len(application), 1)
        self.assertIn('/my/jobs/applications/%s' % application.id, res.url)
        self.assertEqual(application.candidate_id.user_id, self.seeker)
        self.assertEqual(application.candidate_id.cv_filename, 'cv.pdf')  # kept on the new profile
        self.assertTrue(self._notified(application, self.recruiter.partner_id, 'applied for Python Developer'))
        # Applying again leads to the application, not a second one.
        self.assertIn('/my/jobs/applications/%s' % application.id, self.url_open(apply_url).url)
        self.assertEqual(self.env['jobs.application'].search_count([]), 1)
        self.assertEqual(application._candidate_status(), 'Applied')
        self.assertIn('Python Developer', self.url_open('/my/jobs/applications').text)
        self.assertEqual(self.url_open('/my/jobs/applications/%s/cv' % application.id).content, PDF[1])

        # The recruiter sees the candidate's side; another recruiter does not.
        self.authenticate('jobs_other', 'jobs_other')
        self.assertEqual(self.url_open(application.access_url).status_code, 404)
        self.assertEqual(self.url_open('/my/jobs/applications/%s/cv' % application.id).status_code, 404)
        self.authenticate('jobs_recruiter', 'jobs_recruiter')
        page = self.url_open(application.access_url)
        self.assertEqual(page.status_code, 200)
        self.assertIn('I love Python.', page.text)
        self.assertEqual(self.url_open('/my/jobs/applications/%s/cv' % application.id).content, PDF[1])
        self.assertTrue(application.date_viewed)
        self.assertEqual(application._candidate_status(), 'Viewed by employer')
        self._post('/my/jobs/applications/%s/stage' % application.id, {'stage': 'shortlisted'})
        self.assertEqual(application.stage, 'shortlisted')
        self.assertTrue(self._notified(application, self.seeker.partner_id, 'shortlisted your application'))

        self.authenticate('jobs_seeker', 'jobs_seeker')
        self._post('/my/jobs/applications/%s/stage' % application.id, {'stage': 'hired'})  # not theirs to set
        self.assertEqual(application.stage, 'shortlisted')
        self._post('/my/jobs/applications/%s/withdraw' % application.id, {})
        self.assertEqual(application.stage, 'withdrawn')
        self.assertTrue(self._notified(application, self.recruiter.partner_id, 'withdrew their application'))

    def test_profile(self):
        self.authenticate('jobs_seeker', 'jobs_seeker')
        res = self.url_open('/my/jobs/profile')
        self.assertEqual(res.status_code, 200)
        # My Account pages keep the Jobs header, not the shop's.
        self.assertIn('av-logo-jobs', res.text)
        self.assertIn('av-jobs-nav', res.text)
        self.assertNotIn('av-shop-nav', res.text)
        self._post('/my/jobs/profile', {
            'name': 'Sam Seeker', 'city': 'Hamilton', 'headline': 'Junior developer', 'skills': 'Python, SQL',
            'classification_ids': [str(self.it.id), str(self.trades.id)], 'expected_salary': '70,000',
            'linkedin_url': 'linkedin.com/in/sam'})
        candidate = self.env['jobs.candidate'].search([('user_id', '=', self.seeker.id)])
        self.assertEqual(candidate.headline, 'Junior developer')
        self.assertEqual(candidate.classification_ids, self.it | self.trades)
        self.assertEqual(candidate.expected_salary, 70000)
        self.assertEqual(candidate.linkedin_url, 'https://linkedin.com/in/sam')
        self.assertEqual(candidate._skill_list(), ['Python', 'SQL'])

        self._post('/my/jobs/profile/experience/new', {
            'name': 'Intern', 'company_name': 'Acme', 'date_start': '2020-03', 'date_end': '2019-01'})
        self.assertFalse(candidate.experience_ids)  # ends before it starts
        self._post('/my/jobs/profile/experience/new', {
            'name': 'Intern', 'company_name': 'Acme', 'date_start': '2020-03', 'is_current': '1'})
        self.assertEqual(candidate.experience_ids.date_start, fields.Date.to_date('2020-03-01'))
        self._post('/my/jobs/profile/education/new', {'name': 'BSc', 'institution': 'Waikato', 'year_end': '2021'})
        self.assertEqual(candidate.education_ids.year_end, 2021)
        for url in ('/my/jobs/profile', '/my/jobs/profile/experience/%s' % candidate.experience_ids.id,
                    '/my/jobs/profile/education/new'):
            self.assertEqual(self.url_open(url).status_code, 200, url)

        # Lines are only their owner's to change.
        line = candidate.experience_ids
        self.authenticate('jobs_other', 'jobs_other')
        self._post('/my/jobs/profile/experience/%s' % line.id, {
            'name': 'Hacked', 'company_name': 'x', 'date_start': '2020-01'})
        self._post('/my/jobs/profile/experience/%s/delete' % line.id, {})
        self.assertEqual(line.exists().name, 'Intern')

    def test_saved_jobs(self):
        save_url = '/jobs/job/%s/save' % self.job.id
        self.authenticate(None, None)  # a visitor's session
        res = self._post(save_url, {}, allow_redirects=False)
        self.assertIn('/web/login', res.headers['Location'])
        self.authenticate('jobs_seeker', 'jobs_seeker')
        self._post(save_url, {'redirect': '/jobs'})
        self.assertEqual(self.seeker.jobs_saved_job_ids, self.job)
        page = self.url_open('/my/jobs/saved').text
        self.assertIn('Python Developer', page)
        self.assertIn('href="/my/jobs/saved" class="av-mobile-nav-item active"', mobile_nav(page))
        res = self._post(save_url, {'redirect': 'https://evil.example.com'})
        self.assertNotIn('evil', res.url)  # never sends the visitor off the site
        self.assertFalse(self.seeker.jobs_saved_job_ids)

    def test_my_account_section(self):
        """My Account: the Jobs cards are in the Aveenix Jobs section."""
        self.authenticate('jobs_recruiter', 'jobs_recruiter')
        page = self.url_open('/my').text
        section = page[page.index('id="portal_aveenix_jobs_category"'):]
        section = section[:section.index('id="portal_common_category"')]
        self.assertIn('href="/my/jobs/applications"', section)
        self.assertIn('href="/my/jobs/postings"', section)
