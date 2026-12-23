app_name = "ksef_relay"
app_title = "KSeF Relay"
app_publisher = "Print Relay"
app_description = "Send ERPNext sales invoices to KSeF, the Polish e-invoice system"
app_email = "305712058+divyagrawal73-collab@users.noreply.github.com"
app_license = "gpl-3.0"
app_logo_url = "/assets/ksef_relay/images/ksef-relay-logo.svg"
required_apps = ["erpnext"]

add_to_apps_screen = [
	{
		"name": "ksef_relay",
		"logo": "/assets/ksef_relay/images/ksef-relay-logo.svg",
		"title": "KSeF Relay",
		"route": "/app/ksef-relay",
		"has_permission": "ksef_relay.install.has_app_permission",
	}
]

after_install = "ksef_relay.install.after_install"
after_migrate = ["ksef_relay.install.after_install"]
before_uninstall = "ksef_relay.install.before_uninstall"
extend_bootinfo = "ksef_relay.install.add_to_boot"

doctype_js = {"Sales Invoice": "public/js/sales_invoice.js"}
jinja = {"methods": ["ksef_relay.printing.ksef_qr"]}

doc_events = {
	"Sales Invoice": {
		"before_submit": "ksef_relay.events.before_submit",
		"on_submit": "ksef_relay.events.on_submit",
		"before_cancel": "ksef_relay.events.before_cancel",
		"on_cancel": "ksef_relay.events.on_cancel",
		"on_trash": "ksef_relay.events.on_trash",
		"before_rename": "ksef_relay.events.before_rename",
	},
	"Purchase Invoice": {
		"on_update": "ksef_relay.purchases.on_change",
		"on_submit": "ksef_relay.purchases.on_change",
		"on_cancel": "ksef_relay.purchases.on_change",
		"on_trash": "ksef_relay.purchases.on_change",
	},
}

# The record follows its invoice. It must not stop anybody from deleting a draft or a cancelled one.
ignore_links_on_delete = ["KSeF Invoice", "KSeF Purchase"]

scheduler_events = {
	"cron": {
		"*/5 * * * *": ["ksef_relay.sending.send_all"],
		"7,27,47 * * * *": ["ksef_relay.purchases.fetch_all"],
	},
	"daily": ["ksef_relay.ksef_relay.doctype.ksef_connection.ksef_connection.remind"],
}
