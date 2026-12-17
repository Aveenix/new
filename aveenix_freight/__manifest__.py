{
    'name': 'Aveenix Freight',
    'version': '19.0.1.12.0',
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

Container pricing
-----------------
* Rate cards, one per customer and a default one: cartage by container size,
  empty or full, depot or port, customer site and weight band, per container
  or per tonne; surcharges (overweight), the single leg charge and extras
* Each job prices its own charges: cartage, surcharges, the single leg charge
  on single-leg cycles and the booking fees of its depot or port; the agent
  adds extras (futile trip, waiting time, storage...) and a price set by
  hand stays when the job is priced again
* Charges (products) say whether FAF and congestion apply: truck movements,
  not admin fees such as booking fees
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
* Invoice Container Jobs: the jobs delivered in a period and not invoiced
  yet, one draft invoice per customer with their charges; the invoice PDF
  shows each line's date, job and container
* FAF and congestion added on the truck movements at the rates in force on
  the invoice date; Update FAF & Congestion after changing the date
* Job Details (Excel) from the invoice: each line with its job, container,
  route, driver, truck, trailer and pickup / delivery times
* A job shows its monthly invoice and payment status; cancelling the
  invoice (or reversing it) makes its jobs invoiceable again

Customer portal (My Account)
----------------------------
* Freight quotes: see the price with GST, accept (books and invoices the
  shipment) or decline
* Freight shipments: status, history, amount due with Pay now until paid
* Containers: where each is, its jobs; book a container job (a new
  container, or its second move once packed or devanned), a request the
  freight team confirms (Booking Requests filter, a to-do for the agent)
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
        'views/freight_port_views.xml',
        'views/freight_road_service_views.xml',
        'views/freight_quote_views.xml',
        'views/freight_shipment_views.xml',
        'views/freight_extra_charge_views.xml',
        'views/freight_job_import_views.xml',
        'views/freight_container_views.xml',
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
    ],
    'assets': {
        'web.assets_frontend': [
            'aveenix_freight/static/src/css/freight.css',
        ],
    },
    'installable': True,
    'application': True,
}
