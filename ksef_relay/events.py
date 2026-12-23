"""What happens to a Sales Invoice."""

import frappe
from frappe import _
from frappe.utils import cint, getdate

from ksef_relay import sending
from ksef_relay.invoice import CannotBuild, WaitForOriginal, build


def get_connection(doc):
	"""The connection this invoice has to go through, if there is one."""
	name = frappe.db.exists("KSeF Connection", {"name": doc.company, "enabled": 1})
	if not name:
		return None
	connection = frappe.get_cached_doc("KSeF Connection", name)
	return connection if getdate(doc.posting_date) >= getdate(connection.start_date) else None


def is_needed(doc, connection) -> bool:
	if doc.is_opening == "Yes":
		return False
	number = doc.tax_id or frappe.get_cached_value("Customer", doc.customer, "tax_id")
	private = (
		not number and frappe.get_cached_value("Customer", doc.customer, "customer_type") == "Individual"
	)
	return not private or bool(connection.send_private)


def before_submit(doc, method=None):
	connection = get_connection(doc)
	if not connection or not is_needed(doc, connection) or not cint(connection.check_first):
		return
	try:
		build(doc, connection)
	except WaitForOriginal:
		pass
	except CannotBuild as e:
		frappe.throw(e.problems, title=_("KSeF would not take this invoice"), as_list=True)
	except Exception:
		# A mistake of ours must not stop anybody from selling. The record will say what is wrong.
		frappe.log_error(title=f"KSeF Relay: {doc.name}")


def on_submit(doc, method=None):
	connection = get_connection(doc)
	if not connection:
		return
	if is_needed(doc, connection):
		if cint(connection.send_on_submit):
			sending.queue(doc, connection)
	else:
		doc.db_set("ksef_status", "Not needed", update_modified=False)


def before_cancel(doc, method=None):
	if not frappe.db.exists("KSeF Invoice", doc.name):
		return
	record = frappe.get_doc("KSeF Invoice", doc.name, for_update=True)
	if record.status == "Accepted" and record.environment == "Production":
		frappe.throw(
			_(
				"KSeF has this invoice as {0}, and an invoice cannot be taken back there. Create a credit note with Create > Return instead."
			).format(record.ksef_number),
			title=_("Already in KSeF"),
		)
	if record.status == "Sending":
		frappe.throw(_("This invoice is on its way to KSeF. Wait until its status is clear."))


def on_cancel(doc, method=None):
	if frappe.db.exists("KSeF Invoice", doc.name):
		frappe.db.set_value("KSeF Invoice", doc.name, {"status": "Cancelled", "message": None})
		doc.db_set("ksef_status", "Cancelled", update_modified=False)


def on_trash(doc, method=None):
	if frappe.db.exists("KSeF Invoice", doc.name):
		frappe.delete_doc("KSeF Invoice", doc.name, ignore_permissions=True, force=True)


def before_rename(doc, method=None, old=None, new=None, merge=False):
	if frappe.db.get_value("KSeF Invoice", old, "status") in ("Accepted", "Sending"):
		frappe.throw(_("KSeF has this invoice under the number {0}.").format(old))
