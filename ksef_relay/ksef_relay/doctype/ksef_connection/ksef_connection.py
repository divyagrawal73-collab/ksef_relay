import re
from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import date_diff, getdate, today

from ksef_relay import nip as numbers
from ksef_relay.signature import read_certificate

SECRETS = ("token", "private_key", "certificate")


class KSeFConnection(Document):
	def validate(self):
		before = self.get_doc_before_save()
		if before and before.environment != self.environment:
			self.change_system(before)
		if self.environment != "Test":
			nip = numbers.read_nip(self.nip)
			if not nip:
				frappe.throw(_("{0} is not a valid NIP.").format(self.nip or "—"))
			self.nip = nip
		for field, digits in (("krs", (10,)), ("regon", (9, 14))):
			value = numbers.clean(self.get(field))
			if value and not (value.isdigit() and len(value) in digits):
				frappe.throw(_("{0} is not a valid {1}.").format(value, field.upper()))
			self.set(field, value)
		self.valid_until = self.get_end_of_access()

	def change_system(self, before):
		"""Each system of KSeF has its own companies and tokens."""
		if frappe.db.exists("KSeF Invoice", {"connection": self.name, "status": "Sending"}):
			frappe.throw(_("An invoice is on its way to KSeF. Try again in a few minutes."))
		for field in SECRETS:
			if self.get(field) == before.get(field):
				self.set(field, None)
		if self.environment == "Test" or (before.environment == "Test" and self.nip == before.nip):
			self.nip = None
		self.update(
			{
				"purchases_until": None,
				"purchase_problem": None,
				"problem": None,
				"hold_until": None,
				"last_contact": None,
			}
		)

	def get_end_of_access(self):
		if self.sign_in_with == "Certificate" and self.environment != "Test":
			return self.certificate and read_certificate(self.certificate).not_valid_after.date()
		if self.token and not self.is_dummy_password(self.token):
			# Tokens made since November 2026 name their last day.
			end = re.search(r"\|exp-(\d{8})\|", self.token)
			return end and datetime.strptime(end[1], "%Y%m%d").date()
		return self.token and self.valid_until


def remind():
	"""Every day."""
	from ksef_relay.sending import tell

	for con in frappe.get_all(
		"KSeF Connection",
		{"enabled": 1, "environment": ("!=", "Test"), "valid_until": ("is", "set")},
		["name", "owner", "valid_until"],
	):
		days = date_diff(getdate(con.valid_until), today())
		if days in (14, 7, 3, 1, 0):
			tell(
				con.owner,
				_("The access of {0} to KSeF ends on {1}").format(
					con.name, frappe.utils.format_date(con.valid_until)
				),
				_("Make a new token or certificate in KSeF and enter it in the connection."),
				"KSeF Connection",
				con.name,
			)
