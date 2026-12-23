"""What the buttons call."""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import today

from ksef_relay import events, purchases, sandbox, sending
from ksef_relay.client import KsefError, KsefUnavailable
from ksef_relay.invoice import CannotBuild, WaitForOriginal, build
from ksef_relay.signature import belong_together, read_certificate, read_key, write_key


def get_own(connection: str):
	doc = frappe.get_doc("KSeF Connection", connection)
	doc.check_permission("write")
	return doc


@frappe.whitelist(methods=["POST"])
def connect(connection: str) -> dict:
	"""Signs in, to see that it works. For the test system it makes the account as well."""
	doc = get_own(connection)
	try:
		if doc.environment == "Test" and not doc.get_password("token", raise_exception=False):
			nip = sandbox.make_nip()
			doc.update({"nip": nip, "token": sandbox.make_token(nip)})
			doc.save()
		sending.sign_in(doc)
	except (KsefError, KsefUnavailable, ValueError, frappe.AuthenticationError) as e:
		return {"ok": False, "message": str(e)}
	doc.db_set({"problem": None, "hold_until": None, "last_contact": frappe.utils.now_datetime()})
	sending.send_soon(doc.name)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def set_certificate(connection: str, certificate: str, key: str, password: str | None = None) -> None:
	doc = get_own(connection)
	try:
		certificate_, key_ = read_certificate(certificate), read_key(key, password)
	except (ValueError, TypeError):
		frappe.throw(_("The certificate, the key or its password is wrong."))
	if not belong_together(certificate_, key_):
		frappe.throw(_("This key does not belong to this certificate."))
	doc.update({"sign_in_with": "Certificate", "certificate": certificate, "private_key": write_key(key_)})
	doc.save()


def get_missing(doc) -> list[str]:
	invoice, record = frappe.qb.DocType("Sales Invoice"), frappe.qb.DocType("KSeF Invoice")
	rows = (
		frappe.qb.from_(invoice)
		.left_join(record)
		.on((record.sales_invoice == invoice.name) & record.environment.isin([doc.environment, "Production"]))
		.select(invoice.name, invoice.customer, invoice.tax_id, invoice.is_opening)
		.where(
			(invoice.company == doc.company)
			& (invoice.docstatus == 1)
			& (invoice.posting_date >= doc.start_date)
			& (invoice.posting_date <= today())
			& record.name.isnull()
		)
		.orderby(invoice.posting_date, invoice.creation)
	).run(as_dict=True)
	return [row.name for row in rows if events.is_needed(row, doc)]


@frappe.whitelist(methods=["GET"])
def get_overview(connection: str) -> dict:
	doc = frappe.get_doc("KSeF Connection", connection)
	doc.check_permission("read")
	missing = get_missing(doc)
	counts = frappe.get_all(
		"KSeF Invoice",
		{"connection": doc.name, "environment": doc.environment},
		["status", "count(name) as n"]
		if frappe.__version__ < "16"
		else ["status", {"COUNT": "name", "as": "n"}],
		group_by="status",
	)
	new = frappe.db.count(
		"KSeF Purchase", {"connection": doc.name, "environment": doc.environment, "status": "New"}
	)
	return {"missing": len(missing), "counts": {x.status: x.n for x in counts}, "purchases": new}


@frappe.whitelist(methods=["POST"])
def queue_missing(connection: str) -> int:
	"""Invoices that were submitted before the connection was there, or while it was off."""
	doc = get_own(connection)
	if not doc.enabled:
		frappe.throw(_("Switch the connection on first."))
	missing = get_missing(doc)
	frappe.enqueue(
		"ksef_relay.api.queue_all",
		queue="long",
		timeout=3600,
		job_id=f"ksef_relay_queue_{doc.name}",
		deduplicate=True,
		connection=doc.name,
		names=missing,
	)
	return len(missing)


def queue_all(connection: str, names: list[str]) -> None:
	doc = frappe.get_doc("KSeF Connection", connection)
	for name in names:
		# Somebody may have sent or cancelled it in the meantime.
		if frappe.db.get_value("Sales Invoice", name, "docstatus") != 1:
			continue
		if not frappe.db.exists("KSeF Invoice", {"name": name, "environment": doc.environment}):
			sending.queue(frappe.get_doc("Sales Invoice", name), doc, send=False)
			frappe.db.commit()  # nosemgrep
	sending.send_soon(doc.name)


def get_invoice(name: str, permission: str):
	doc = frappe.get_doc("Sales Invoice", name)
	doc.check_permission(permission)
	connection = events.get_connection(doc)
	if not connection:
		frappe.throw(_("There is no KSeF connection for this company and date."))
	return doc, connection


@frappe.whitelist(methods=["GET"])
def check(sales_invoice: str) -> list[str]:
	"""What KSeF would have against this invoice."""
	doc, connection = get_invoice(sales_invoice, "read")
	try:
		build(doc, connection)
	except CannotBuild as e:
		return e.problems
	except WaitForOriginal:
		pass
	return []


@frappe.whitelist(methods=["POST"])
def send(sales_invoice: str) -> dict:
	doc, connection = get_invoice(sales_invoice, "submit")
	if doc.docstatus != 1:
		frappe.throw(_("Only submitted invoices go to KSeF."))
	record = sending.queue(doc, connection)
	return {"status": record.status, "message": record.message}


@frappe.whitelist(methods=["GET"])
def get_record(sales_invoice: str) -> dict | None:
	"""For the form of the Sales Invoice."""
	doc = frappe.get_doc("Sales Invoice", sales_invoice)
	doc.check_permission("read")
	from ksef_relay.printing import ksef_qr

	record = frappe.db.get_value(
		"KSeF Invoice",
		doc.name,
		["status", "message", "ksef_number", "environment", "link", "name"],
		as_dict=True,
	)
	connection = events.get_connection(doc)
	result = {
		"record": record,
		"qr": ksef_qr(doc),
		"environment": connection and connection.environment,
		"problem": connection and frappe.db.get_value("KSeF Connection", connection.name, "problem"),
	}
	result["can_send"] = bool(
		connection
		and doc.docstatus == 1
		and doc.has_permission("submit")
		and (
			not record
			or record.status in ("Rejected", "Not ready")
			or (
				record.environment not in (connection.environment, "Production")
				and record.status != "Sending"
			)
		)
	)
	return result


# ---------------------------------------------------------------- invoices of suppliers


@frappe.whitelist(methods=["POST"])
@rate_limit(key="connection", limit=4, seconds=600)
def fetch_now(connection: str) -> None:
	purchases.fetch_soon(get_own(connection).name)


@frappe.whitelist(methods=["POST"])
@rate_limit(key="connection", limit=4, seconds=600)
def send_sample(connection: str) -> None:
	doc = get_own(connection)
	if doc.environment != "Test" or not doc.nip:
		frappe.throw(_("Only for the test system, after connecting."))
	try:
		sandbox.send_sample(doc.nip)
	except (KsefError, KsefUnavailable) as e:
		frappe.throw(str(e))


def get_purchase(name: str, permission: str = "read"):
	doc = frappe.get_doc("KSeF Purchase", name)
	doc.check_permission(permission)
	return doc


@frappe.whitelist(methods=["GET"])
def get_content(name: str) -> dict:
	doc = get_purchase(name)
	return {
		"content": doc.xml and purchases.read(doc.xml),
		"has_file": bool(doc.xml),
		"supplier": purchases.find_supplier(doc.seller_nip),
		"can_make": doc.kind in purchases.READABLE,
	}


@frappe.whitelist(methods=["POST"])
def make_purchase_invoice(name: str, supplier: str | None = None) -> str:
	frappe.has_permission("Purchase Invoice", "create", throw=True)
	return purchases.make_draft(get_purchase(name), supplier).name


@frappe.whitelist(methods=["POST"])
def make_supplier(name: str) -> str:
	doc = get_purchase(name)
	if found := purchases.find_supplier(doc.seller_nip):
		return found
	if same := frappe.db.get_value("Supplier", {"supplier_name": doc.seller}):
		frappe.throw(
			_(
				"Supplier {0} has this name, but not the NIP {1}. Enter the NIP there as Tax ID if it is the same one."
			).format(same, doc.seller_nip)
		)
	supplier = frappe.get_doc(
		{
			"doctype": "Supplier",
			"supplier_name": doc.seller,
			"supplier_type": "Company",
			"tax_id": doc.seller_nip,
			"country": "Poland",
		}
	)
	return supplier.insert().name


@frappe.whitelist(methods=["POST"])
def set_aside(name: str, aside: bool) -> None:
	doc = get_purchase(name, "write")
	if doc.status not in ("New", "Set aside"):
		frappe.throw(_("There is a Purchase Invoice for it."))
	doc.db_set("status", "Set aside" if frappe.utils.sbool(aside) else "New")


@frappe.whitelist(methods=["GET"])
def download_purchase(name: str) -> None:
	doc = get_purchase(name)
	if not doc.xml:
		raise frappe.DoesNotExistError
	frappe.local.response.filename = f"{doc.name}.xml"
	frappe.local.response.filecontent = doc.xml.encode()
	frappe.local.response.type = "download"
