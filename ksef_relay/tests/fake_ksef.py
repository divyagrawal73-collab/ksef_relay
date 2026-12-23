"""Behaves like the client for KSeF, and can go wrong on demand."""

import base64
from hashlib import sha256

from ksef_relay.client import KsefError, KsefUnavailable
from ksef_relay.invoice import NS, find_errors


class FakeKsef:
	def __init__(self):
		self.accepted = {}  # invoice number: (KSeF number, file, session)
		self.answers = {}  # reference: status
		self.sessions = 0
		self.received = []
		self.lose_answers = 0  # invoices that arrive without us hearing about it
		self.next_status = []
		self.hidden = False

	# as the client

	def open_session(self):
		self.sessions += 1
		self.reference = f"S{self.sessions}"
		return self

	def close(self):
		pass

	def send(self, xml, offline=False):
		from lxml import etree

		assert not find_errors(xml)
		root = etree.fromstring(xml)
		number = root.findtext(f".//{{{NS}}}P_2")
		reference = f"R{len(self.received)}"
		self.received.append(xml)
		if self.next_status:
			self.answers[reference] = {"status": self.next_status.pop(0)}
		elif number in self.accepted:
			first = self.accepted[number]
			self.answers[reference] = {
				"status": {
					"code": 440,
					"description": "Duplikat faktury",
					"extensions": {
						"originalKsefNumber": first[0],
						"originalSessionReferenceNumber": first[2],
					},
				}
			}
		else:
			ksef_number = f"1111111111-20261224-0000000000{len(self.accepted):02d}-AA"
			self.accepted[number] = (ksef_number, xml, self.reference)
			self.answers[reference] = {"status": {"code": 200}, "ksefNumber": ksef_number}
		if self.lose_answers:
			self.lose_answers -= 1
			raise KsefUnavailable("The answer got lost")
		return reference

	def get_invoice(self, session, reference):
		return self.answers[reference]

	def download(self, number):
		if self.hidden:
			raise KsefError("Not there yet")
		return next(x[1] for x in self.accepted.values() if x[0] == number)

	def get_receipt(self, session, number):
		assert next(x[2] for x in self.accepted.values() if x[0] == number) == session
		return b"<UPO/>"

	def get_link(self, date, digest):
		return f"https://qr.example/{date}/{base64.urlsafe_b64encode(digest).decode()}"

	def digest_of(self, number):
		return base64.b64encode(sha256(self.accepted[number][1]).digest()).decode()
