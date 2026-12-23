"""Takes invoices to KSeF and brings back their numbers.

KSeF refuses a second invoice with the same seller, kind and number for ten years. So after an
attempt with an unclear end, the very same file goes again: either it was not there yet, or KSeF
names the first one, and its content is compared with ours."""

import base64
import contextlib
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_days, add_to_date, get_datetime, getdate, now_datetime

from ksef_relay.client import Client, KsefError, KsefUnavailable, describe, sha256
from ksef_relay.invoice import CannotBuild, WaitForOriginal, build
from ksef_relay.signature import read_certificate, read_key

BATCH = 100
PATIENCE = 40  # seconds to wait for the answers of one round
MAX_TRIES = 5
BUSY = (100, 150)
TRY_AGAIN = (500, 550)
DUPLICATE = 440


def date_in_poland():
	"""KSeF refuses invoices from tomorrow, and the site may be ahead of Poland."""
	return datetime.now(ZoneInfo("Europe/Warsaw")).date()


# ---------------------------------------------------------------- the record of an invoice


def queue(doc, connection, send: bool = True):
	"""Makes or renews the record of a submitted Sales Invoice."""
	name = frappe.db.exists("KSeF Invoice", doc.name)
	record = frappe.get_doc("KSeF Invoice", name, for_update=True) if name else frappe.new_doc("KSeF Invoice")
	final = name and record.environment in (connection.environment, "Production")
	if name and (record.status == "Sending" or (final and record.status == "Accepted")):
		frappe.throw(_("KSeF has this invoice already, or is about to."))
	record.update(
		{
			"sales_invoice": doc.name,
			"connection": connection.name,
			"environment": connection.environment,
			"customer": doc.customer_name or doc.customer,
			"posting_date": doc.posting_date,
			"currency": doc.currency,
			"amount": doc.grand_total,
			"status": "Waiting",
			"tries": 0,
			**dict.fromkeys(
				(
					"message",
					"xml",
					"digest",
					"session",
					"reference",
					"ksef_number",
					"link",
					"accepted_on",
					"receipt",
				)
			),
		}
	)
	prepare(record, doc, connection)
	record.flags.ignore_links = True
	record.save(ignore_permissions=True)
	show_on_invoice(record)
	if send and record.status == "Waiting":
		send_soon(connection.name)
	return record


def prepare(record, doc, connection) -> None:
	"""Writes the file. From here on it does not change, unless KSeF refuses it."""
	try:
		xml = build(doc, connection)
	except WaitForOriginal as e:
		record.message = str(e)
	except CannotBuild as e:
		record.status, record.message = "Not ready", str(e)
	except Exception:
		# A mistake of ours in one invoice must not hold up the others.
		record.status, record.message = "Not ready", _("Unexpected error. See the Error Log.")
		frappe.log_error(title=f"KSeF Relay: {doc.name}")
	else:
		record.xml, record.message = xml.decode(), None
		record.digest = base64.b64encode(sha256(xml)).decode()
		if getdate(doc.posting_date) > date_in_poland():
			record.message = _("Goes out on the day of the invoice.")


def show_on_invoice(record) -> None:
	frappe.db.set_value(
		"Sales Invoice",
		record.sales_invoice,
		{"ksef_status": record.status, "ksef_number": record.ksef_number or ""},
		update_modified=False,
	)
	frappe.publish_realtime(
		"ksef_relay",
		{"name": record.sales_invoice},
		doctype="Sales Invoice",
		docname=record.sales_invoice,
		after_commit=True,
	)


def note(record, **values) -> None:
	"""Keeps what happened, even if the next step fails."""
	record.update(values)
	frappe.db.set_value("KSeF Invoice", record.name, values)
	if "status" in values or "ksef_number" in values:
		show_on_invoice(record)
	frappe.db.commit()  # nosemgrep


# ---------------------------------------------------------------- when to send


def send_soon(connection: str) -> None:
	frappe.enqueue(
		"ksef_relay.sending.send_waiting",
		queue="short",
		timeout=280,
		job_id=f"ksef_relay_{connection}",
		deduplicate=True,
		enqueue_after_commit=True,
		connection=connection,
	)


def send_all() -> None:
	"""Every five minutes."""
	for name in frappe.get_all("KSeF Connection", {"enabled": 1}, pluck="name"):
		if frappe.db.exists("KSeF Invoice", get_work(name)) or get_missing_receipts(name):
			send_soon(name)


def get_work(connection: str) -> dict:
	return {
		"connection": connection,
		"environment": frappe.db.get_value("KSeF Connection", connection, "environment"),
		"status": ("in", ["Waiting", "Sending"]),
		"posting_date": ("<=", date_in_poland()),
	}


def get_missing_receipts(connection: str) -> list[str]:
	return frappe.get_all(
		"KSeF Invoice",
		{
			"connection": connection,
			"environment": frappe.db.get_value("KSeF Connection", connection, "environment"),
			"status": "Accepted",
			"receipt": ("is", "not set"),
			"session": ("is", "set"),
			"accepted_on": (">", add_days(now_datetime(), -7)),
		},
		pluck="name",
		limit=BATCH,
	)


def send_waiting(connection: str) -> None:
	lock = frappe.cache().lock(frappe.cache().make_key(f"ksef_relay_{connection}"), timeout=300)
	if not lock.acquire(blocking=False):
		return
	try:
		Round(connection).run()
	finally:
		# After its time is up, the lock may belong to somebody else.
		if lock.owned():
			lock.release()


def sign_in(connection) -> Client:
	client = Client(connection.environment, connection.nip)
	if connection.sign_in_with == "Certificate" and connection.environment != "Test":
		key = read_key(connection.get_password("private_key"))
		client.sign_in_with_certificate(key, read_certificate(connection.certificate))
	else:
		client.sign_in(connection.get_password("token"))
	return client


# ---------------------------------------------------------------- sending


class Round:
	"""One visit to KSeF with everything that waits."""

	def __init__(self, connection: str):
		self.connection = frappe.get_doc("KSeF Connection", connection)
		self.client = None
		self.session = None

	def run(self) -> None:
		con = self.connection
		if not con.enabled or (con.hold_until and get_datetime(con.hold_until) > now_datetime()):
			return
		names = frappe.get_all(
			"KSeF Invoice", get_work(con.name), pluck="name", order_by="posting_date, creation", limit=BATCH
		)
		receipts = get_missing_receipts(con.name)
		if not names and not receipts:
			return
		try:
			self.client = sign_in(con)
			self.set_state(None)
			self.deliver(names)
			for name in dict.fromkeys(receipts + [n for n in names if self.is_accepted(n)]):
				self.fetch_receipt(name)
		except KsefUnavailable as e:
			self.set_state(str(e), e.wait or 60)
		except KsefError as e:
			self.set_state(_("KSeF does not let us in: {0}").format(str(e)), 900)
		except (ValueError, frappe.AuthenticationError) as e:
			self.set_state(_("The token or certificate cannot be used: {0}").format(str(e)), 900)

	def set_state(self, problem: str | None, wait: int = 0) -> None:
		con = self.connection
		changed = (problem or None) != (con.problem or None)
		values = {
			"problem": problem,
			"hold_until": add_to_date(now_datetime(), seconds=wait) if wait else None,
		}
		if not problem:
			values["last_contact"] = now_datetime()
		con.update(values)
		frappe.db.set_value("KSeF Connection", con.name, values, update_modified=False)
		if changed and problem and wait >= 900:
			tell(con.owner, _("Invoices do not reach KSeF"), problem, "KSeF Connection", con.name)
		frappe.db.commit()  # nosemgrep

	def is_accepted(self, name: str) -> bool:
		return frappe.db.get_value("KSeF Invoice", name, "status") == "Accepted"

	def deliver(self, names: list[str]) -> None:
		open_records = []
		try:
			for name in names:
				record = self.take(name)
				if record and (record.reference or self.send(record)):
					open_records.append(record)
		finally:
			if self.session:
				# KSeF closes it by itself after a while
				with contextlib.suppress(KsefError, KsefUnavailable):
					self.session.close()
		self.wait_for_answers(open_records)

	def take(self, name: str):
		"""Marks the record as being sent. From then on, its Sales Invoice cannot be cancelled."""
		record = frappe.get_doc("KSeF Invoice", name, for_update=True)
		if record.status not in ("Waiting", "Sending"):
			frappe.db.commit()  # nosemgrep
			return None
		if not record.xml:
			doc = frappe.get_doc("Sales Invoice", record.sales_invoice)
			prepare(record, doc, self.connection)
			if not record.xml:
				note(record, status=record.status, message=record.message)
				if record.status == "Not ready":
					self.tell_owner(record)
				return None
		note(record, status="Sending", message=None, xml=record.xml, digest=record.digest)
		return record

	def send(self, record) -> bool:
		if base64.b64encode(sha256(record.xml.encode())).decode() != record.digest:
			self.refuse(record, _("The stored file has changed. Send the invoice again to make a new one."))
			return False
		try:
			if not self.session:
				self.session = self.client.open_session()
			reference = self.session.send(record.xml.encode())
		except KsefError as e:
			self.try_again(record, str(e))
			return False
		note(record, session=self.session.reference, reference=reference, sent_on=now_datetime())
		return True

	def try_again(self, record, message: str) -> None:
		tries = (record.tries or 0) + 1
		if tries >= MAX_TRIES:
			self.refuse(record, message)
		else:
			note(record, status="Waiting", message=message, tries=tries, session=None, reference=None)

	def wait_for_answers(self, records: list) -> None:
		end = time.monotonic() + PATIENCE
		pause = 0.5
		while records:
			records = [r for r in records if not self.settle(r)]
			if not records or time.monotonic() > end:
				return
			time.sleep(pause)
			pause = min(pause * 1.5, 5)

	def settle(self, record) -> bool:
		"""True if there is nothing to wait for any more, at least in this round."""
		try:
			answer = self.client.get_invoice(record.session, record.reference)
		except KsefError as e:
			if e.code in (401, 403):
				raise
			# KSeF does not know this attempt. The same file goes again.
			self.try_again(record, str(e))
			return True
		status = answer["status"]
		code = status["code"]
		if code in BUSY:
			return False
		if code == 200:
			self.accept(record, answer["ksefNumber"], record.session)
		elif code == DUPLICATE:
			self.compare(record, status)
		elif code in TRY_AGAIN:
			self.try_again(record, describe(status))
		else:
			self.refuse(record, describe(status))
		return True

	def compare(self, record, status: dict) -> None:
		"""KSeF has an invoice with this number. Is it ours, from an attempt whose answer got lost?"""
		first = status.get("extensions") or {}
		number = first.get("originalKsefNumber")
		if not number:
			self.refuse(record, describe(status))
			return
		try:
			same = base64.b64encode(sha256(self.client.download(number))).decode() == record.digest
		except KsefError as e:
			note(record, message=_("KSeF has {0} but does not show it yet: {1}").format(number, str(e)))
			return
		if same:
			self.accept(record, number, first.get("originalSessionReferenceNumber"))
		else:
			self.refuse(
				record,
				_("KSeF already has a different invoice with the number {0}: {1}").format(
					record.sales_invoice, number
				),
			)

	def accept(self, record, number: str, session: str | None) -> None:
		digest = base64.b64decode(record.digest)
		note(
			record,
			status="Accepted",
			message=None,
			ksef_number=number,
			session=session,
			accepted_on=now_datetime(),
			link=self.client.get_link(str(getdate(record.posting_date)), digest),
		)

	def refuse(self, record, message: str) -> None:
		note(record, status="Rejected", message=message, session=None, reference=None)
		self.tell_owner(record)

	def tell_owner(self, record) -> None:
		owner = frappe.db.get_value("Sales Invoice", record.sales_invoice, "owner")
		subject = _("KSeF does not have invoice {0}").format(record.sales_invoice)
		tell(owner, subject, record.message, "Sales Invoice", record.sales_invoice)
		frappe.db.commit()  # nosemgrep

	def fetch_receipt(self, name: str) -> None:
		record = frappe.get_doc("KSeF Invoice", name)
		if record.receipt or not record.session:
			return
		try:
			receipt = self.client.get_receipt(record.session, record.ksef_number)
		except KsefError:
			return  # it takes KSeF a moment, the next round gets it
		note(record, receipt=receipt.decode())


def tell(user: str, subject: str, message: str, doctype: str, name: str) -> None:
	frappe.get_doc(
		{
			"doctype": "Notification Log",
			"for_user": user,
			"type": "Alert",
			"subject": subject,
			"email_content": frappe.utils.escape_html(message or ""),
			"document_type": doctype,
			"document_name": name,
		}
	).insert(ignore_permissions=True)
