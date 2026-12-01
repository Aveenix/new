{
    'name': 'Aveenix Jobs',
    'version': '19.0.1.0.0',
    'category': 'Website/Jobs',
    'summary': 'Aveenix Jobs job portal: company profiles and job ads from '
               'recruiters, candidate profiles and applications',
    'description': """
Aveenix Jobs
============
A job portal beside Aveenix Express (the shop), News, Freight and Connect,
reached from the footer and branded with the same logo, "Jobs" in place of
"Express" / "News".

Website (/jobs)
---------------
* Home: what + where search, classifications, latest jobs, hiring companies
* Search with filters: classification, work type, workplace, pay, date posted
* Job ad page with the company, pay, save and apply; schema.org JobPosting
  data for Google for Jobs
* Company pages and a companies directory; a page for employers

Candidates (My Account)
-----------------------
* Profile: headline, summary, work rights, preferences, skills, experience,
  education and CV
* Apply with the profile, a CV and a cover letter; follow each application's
  status and message the employer; saved jobs

Recruiters (My Account)
-----------------------
* Company profile, approved once by the Aveenix team; its job ads go live
  as they are opened
* Job ads: post, edit, open, close; applicants with their profile and CV,
  stages (shortlisted, interview, offer, hired, not suitable) and messages

Backend (Jobs menu)
-------------------
* Companies to approve, job ads, applications by stage, candidates,
  classifications
    """,
    'author': 'Anantam Innovision Private Limited',
    'website': 'https://anantaminnovision.com/',
    'license': 'LGPL-3',
    'depends': [
        # aveenix_website owns the header, footer and theme this site reuses.
        'aveenix_website',
        'mail',
        'portal',
    ],
    'data': [
        'security/jobs_security.xml',
        'security/ir.model.access.csv',
        'data/jobs_classification_data.xml',
        'data/jobs_data.xml',
        'views/jobs_classification_views.xml',
        'views/jobs_company_views.xml',
        'views/jobs_job_views.xml',
        'views/jobs_application_views.xml',
        'views/jobs_candidate_views.xml',
        'views/menus.xml',
        'views/layout.xml',
        'views/jobs_templates.xml',
        'views/portal_templates.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'aveenix_jobs/static/src/css/jobs.css',
        ],
    },
    'installable': True,
    'application': True,
}
