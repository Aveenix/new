{
    'name': 'Aveenix Freight',
    'version': '19.0.1.18.0',
    'category': 'Inventory/Freight',
    'summary': 'Aveenix Freight website (quotes, tracking, services) and '
               'freight management backend',
    'description': """
Aveenix Freight
===============
A third Aveenix site beside Aveenix Express (the shop) and Aveenix News,
reached from the footer and branded with the same logo, "Freight" in place
of "Express" / "News".

Website (/freight)
------------------
* Home: quote and tracking widget, services, how it works, why Aveenix
* Service pages: Ocean FCL / LCL, Air, Road & Rail, Customs, Warehousing
* Get a Quote form, creating a quote request for the freight team
* Shipment tracking by tracking number, with the milestone timeline

Backend (Freight menu)
----------------------
* Quote requests: qualify, price, send and convert into a shipment
* Shipments: modes, ports, carrier, containers, ETD / ETA, milestones
* Tracking events published to the website tracker
* Ports & airports master data, with a starter set of major hubs
* Road services (FCL / LCL trucks, Hiab, linehaul, courier), managed by the
  team and offered on the website when a customer picks Road Freight
* GST on freight charges: 15% at home, 0% when the route crosses a border
  (Invoicing settings: International Freight), shown on quotes before acceptance
* Invoices made, confirmed and emailed as soon as a shipment is booked; the
  customer pays online (card, PayPal) any time from booking to delivery
* Extra charges after booking (customs, storage...), each on an invoice of its
  own, emailed for the customer to pay like the first
* Payment status on every shipment (To Invoice / Not Paid filters), a note to
  the freight agent and a "payment received" email to the customer when an
  invoice is paid, and Freight > Invoices

Container cartage (Freight > Containers)
----------------------------------------
* The container number as the reference: a container goes round an export
  cycle (empty from the depot to the customer, full to the port) or an
  import cycle (full from the port to the customer, empty back to the
  depot), one open cycle at a time
* Each movement is a job (a shipment) booked on its own; the second leg is
  drafted when the first is delivered. Single Leg when another carrier does
  the other job
* Container status across both jobs: Booked, In Transit, Arrived at Port,
  Delivered, Packing / FCL Ready, Devanning / MTY Ready, De-Hired
* Driver instructions on each job (release, booking, PIN, gate code, door
  direction, H&S...), the customer site's gate code and H&S as defaults
* Import cycles carry the de-hire date, the empty return's last free day;
  jobs whose last free day is today or past show Due, within 3 days Due Soon
* Containers > Import from Excel: jobs booked in bulk from a template, all
  rows or none, the rows to correct listed
* Confirm Booking on many draft jobs at once (second legs, online requests),
  and Job Details (Excel) of the jobs selected in a list, before invoicing
* Container jobs are not invoiced one by one on booking, as shipments are
* A quote for road freight of full containers (FCL Trucks), once accepted, is
  booked container by container (New Container on the quote, or the customer
  from My Account), not as one shipment; the quote counts its containers and
  the agent gets a to-do to set the customer up
* Configuration lists airports, ocean ports, rail ports and container
  depots apart
* Website > Freight Company: the company of the website company's group
  (Aveenix Freight, a branch of Aveenix Global) whose freight is booked
  online: quote requests and container bookings, and the shipments, jobs and
  invoices that follow

Container pricing
-----------------
* Rate cards laid out as a price list: a row per charge with its 20FT and
  40FT price; the PDF lists every price as "20FT FCL Container Move <25T 2 Way
  Move $181.00". The master rate card's rows are the template every vendor
  prices, and it prices the jobs no vendor does
* Import from Excel: the price list's Rate Card sheet (Name, Freight Charge,
  20FT, 40FT, FAF, Congestion) and Zone sheet (zones, their surcharge, the
  postcodes in each); charges are found by name or made from their words
* Charges (products) are the rows of the template: cartage, surcharges,
  depot / port booking fees (VBS) and extras, each with the jobs it applies
  to (empty or full, 2 or 1 way move, depot / port, zone, weight band,
  dangerous goods), whether it is added automatically, and whether FAF and
  congestion are charged on it
* Zones by postcode: customer sites take the zone of their postcode, for the
  zone surcharges; a zone not serviced needs a quote
* Each job prices its own charges: the master card's cartage row that fits it
  most closely (a route to a depot / port first), and the surcharges and
  booking fees that apply to it; the agent adds extras (futile trip, waiting
  time, storage...) and a price set by hand stays when the job is priced again
* Vendors (Dispatch > Vendors): transport companies doing container jobs, a
  customer's own vendor set on the customer (none: a free customer). A job is
  priced on its vendor's rates, a row the vendor has no price for at the
  master card's; the customer pays the vendor's price plus the markup of the
  vendor's rate card (the master's when the job has no vendor). Each charge
  shows the vendor price and the customer price, the job its vendor cost and
  margin
* Vendor Rates: a vendor's people enter its prices in My Account > My Rates,
  the standard (master) prices beside them, and send them for approval; once
  approved they price its jobs, or they are sent back with a note
* Vendor jobs (My Account > Jobs): the customer's vendor gets its jobs once
  booked; a free customer's job is offered to every vendor by itself on
  booking (or Offer to Vendors), the first to take it does it, at its rates
  (each sees what it pays before taking it). The vendor dispatches its own
  drivers, trucks and trailers (or offers the job to all its drivers), gives
  its driver instructions, marks the job picked up / delivered for drivers
  without My Account, changes its prices and adds extras (the customer pays
  them plus the markup; the job is marked Vendor Changed Charges and listed
  on the monthly invoice's to-do), or hands the job back saying why: it is
  offered to the other vendors and the agent is told. A second leg goes to
  the vendor of the first. Completed jobs summed up by month
* Drivers & Vehicles (My Account): a vendor invites its drivers by email
  (contacts of the vendor, who see only the jobs it dispatches to them) and
  keeps its trucks and trailers (Fleet vehicles of the vendor) with who
  usually drives each
* FAF and congestion percentages by date

Drivers and dispatch (Freight > Dispatch)
-----------------------------------------
* Drivers: contacts flagged Freight Driver; trucks and trailers are Fleet
  vehicles (Freight Use), each with the driver who usually takes it
* Dispatch board: the container jobs to do, a column per driver; drag a job
  onto a driver to dispatch it, the driver's truck and trailer following
  (another can be chosen). A list to dispatch many jobs at once, and a
  calendar by pickup date / time
* Each job records when it was picked up and delivered; Mark Delivered
  clears jobs in bulk, keeping a delivery time entered by hand
* Shift board: the jobs to do by pickup shift, day (06:00-18:00) or night
  (18:00-06:00) in the company's timezone, and by job type; drag a job onto
  another shift to move its pickup. A booked job not picked up by the end of
  its shift moves to the next one by itself
* My Jobs for drivers with portal access: their jobs to do, the pickup and
  delivery instructions of each; Accept or Reject (saying why) a new job,
  then Picked Up / Delivered; their completed and rejected jobs
* A rejected job goes back without a driver, its agent asked to dispatch it
  again (Dispatch > Rejected Jobs); the board shows whether each driver
  accepted their job
* Offer to All Drivers: booked jobs with no driver, shown to every driver in
  My Jobs > Offered; the first to take it is dispatched to it
* Cash on delivery: the Cash to Collect on a job is shown to its driver, who
  enters the cash collected on delivery (another amount is noted for the
  agent); the Cash Wallet shows the cash each driver holds, and Receive Cash
  makes the customer payments, settling the jobs' confirmed invoices

Monthly container invoice (Freight > Invoicing)
-----------------------------------------------
* Made by themselves on the 1st of each month: one draft invoice per
  customer for the container jobs delivered before that month and not
  invoiced yet, dated the month's last day, with a "Check Monthly Invoice"
  to-do for the customer's salesperson (else the jobs' agent)
* Invoice Container Jobs: the same by hand, for any period or customers
* A summary invoice: the PDF (and the portal) shows each charge once with
  its quantity and total, then on the following pages the job details
  (date, job, container, charge)
* Confirm & Send (invoice form, or the invoices selected in Freight >
  Invoicing > Invoices, filter To Check): confirms the drafts and emails
  them in the background, with the Job Details (Excel) attached
* FAF and congestion added on the charges marked for each, at the rates in
  force on the invoice date; Update FAF & Congestion after changing the date
* Job Details (Excel) from the invoice: each line with its job, container,
  route, driver, truck, trailer and pickup / delivery times
* A job shows its monthly invoice and payment status; cancelling the
  invoice (or reversing it) makes its jobs invoiceable again
* Vendor bills: on the 1st each vendor's monthly bill is drafted too (Bill
  Vendors by hand), its jobs at its prices with FAF and congestion at the
  same rates, on the company's self-billing purchase journal (made the
  first time: a buyer-created tax invoice); Freight > Invoicing > Vendor
  Bills, To Check, Confirm & Send emails it to the vendor with the Job
  Details; paid, the vendor gets a remittance email

Documents and emails
--------------------
* Job Docket / POD (PDF): the job, its route and times, vendor, driver,
  truck and trailer; once delivered, who received it and their signature,
  signed on the driver's phone in My Jobs (or delivered without one)
* Emails, in the light layout with a link to the right page in My Account:
  the customer when a job is booked and when it is delivered (with its
  POD); the vendor when it has a new job, every vendor when a job is
  offered; the driver when a job is dispatched to them (with the
  instructions); the vendor and the driver when the customer changes or
  cancels it. Logged on the job as notes, followers not copied
* My Account: the customer downloads each job's POD, its rates for
  container jobs (its vendor's prices, else ours, plus the markup) and its
  monthly job summary; a vendor its approved rates

Customer portal (My Account)
----------------------------
* Freight quotes: see the price with GST, accept (books and invoices the
  shipment) or decline; accepting gives the customer My Account (an email
  invites them to set a password)
* Container cartage quotes from the website (FCL Trucks, with the site's
  postcode and both ways or one way) are priced from the rate card and sent
  at once; ones it cannot price stay with the team, with a note
* Freight shipments: status, history, amount due with Pay now until paid
* Containers: where each is, its jobs and their prices, the completed jobs
  summed up by month; book a container job (a new container, or its second
  move once packed or devanned) with everything the job needs: container
  type, DG, truck and door direction, grid location, a new site with its
  gate code and H&S rules, and the price of each move shown as the form is
  filled in
* Bookings are accepted by themselves (Settings > Freight: Auto-accept
  Online Bookings), except for customers marked Check Bookings and jobs no
  rate prices: those wait for the agent (Online Booking to-do), who accepts
  or rejects them saying why (the customer sees it and is told)
* The customer changes or cancels a move until it is picked up; the agent
  (and the vendor) see what changed
    """,
    'author': 'Anantam Innovision Private Limited',
    'website': 'https://anantaminnovision.com/',
    'license': 'LGPL-3',
    'depends': [
        # aveenix_website owns the header, footer and theme this site reuses.
        'aveenix_website',
        'account',  # account.incoterms on quotes and shipments
        # Freight invoices are paid from the customer portal ("Pay now") with
        # the published payment providers: card, PayPal, bank transfer.
        'account_payment',
        # Trucks and trailers dispatched with the drivers on container jobs.
        'fleet',
        # The company's timezone, which pickup shifts (day / night) follow.
        'resource',
        'mail',
        'portal',
    ],
    'data': [
        'security/freight_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'data/freight_port_data.xml',
        'data/freight_road_service_data.xml',
        'data/product_data.xml',
        'data/mail_template_data.xml',
        'data/ir_cron_data.xml',
        'data/mail_activity_data.xml',
        'data/fleet_data.xml',
        'views/freight_port_views.xml',
        'views/freight_road_service_views.xml',
        'views/freight_quote_views.xml',
        'views/freight_shipment_views.xml',
        'views/freight_extra_charge_views.xml',
        'views/freight_job_import_views.xml',
        'views/freight_container_views.xml',
        'report/freight_rate_card_report.xml',
        'report/freight_job_reports.xml',
        'data/mail_template_jobs.xml',
        'views/freight_zone_views.xml',
        'views/freight_rate_card_views.xml',
        'views/freight_charge_views.xml',
        'views/res_partner_views.xml',
        'views/freight_dispatch_views.xml',
        'views/freight_invoice_views.xml',
        'views/menus.xml',
        'views/res_config_settings_views.xml',
        'views/layout.xml',
        'views/freight_templates.xml',
        'views/portal_templates.xml',
        'views/portal_vendor_templates.xml',
    ],
    'assets': {
        'web.assets_frontend': [
            'aveenix_freight/static/src/css/freight.css',
            'aveenix_freight/static/src/js/booking_estimate.js',
        ],
    },
    'installable': True,
    'application': True,
}
