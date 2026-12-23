"""Behaves like the client for KSeF, and can go wrong on demand."""

import base64
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from ksef_relay.client import KsefError, KsefUnavailable, parse_time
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
		self.purchases = []  # (entry of the list, file)
		self.searches = []
		self.page = 2
		self.limit = 1000
		self.downloads = 0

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

	def add_purchase(self, xml, moment, kind="Vat", total=None):
		"""An invoice that a supplier sent to us."""
		from lxml import etree

		root = etree.fromstring(xml)
		get = lambda tag: root.findtext(f".//{{{NS}}}{tag}")  # noqa: E731
		entry = {
			"ksefNumber": f"2222222222-20261224-0000000000{len(self.purchases):02d}-BB",
			"invoiceNumber": get("P_2"),
			"issueDate": get("P_1"),
			"permanentStorageDate": moment.isoformat(),
			"seller": {"nip": get("NIP"), "name": get("Nazwa")},
			"currency": get("KodWaluty"),
			"invoiceType": kind,
			"netAmount": 416.55,
			"grossAmount": total or float(get("P_15")),
			"invoiceHash": base64.b64encode(sha256(xml).digest()).decode(),
		}
		self.purchases.append((entry, xml))
		return entry["ksefNumber"]

	def call(self, method, path, data=None):
		assert path.startswith("/invoices/query/metadata?") and data["subjectType"] == "Subject2"
		dates = data["dateRange"]
		start = parse_time(dates["from"])
		end = parse_time(dates["to"]) if "to" in dates else datetime.now(timezone.utc)
		assert end - start <= timedelta(days=100)
		self.searches.append((start, end))
		inside = lambda x: start <= parse_time(x["permanentStorageDate"]) <= end  # noqa: E731
		found = sorted(
			(x[0] for x in self.purchases if inside(x[0])), key=lambda x: x["permanentStorageDate"]
		)
		first = int(path.split("pageOffset=")[1]) * self.page
		reached = found[: self.limit]
		return {
			"invoices": reached[first : first + self.page],
			"hasMore": len(reached) > first + self.page,
			"isTruncated": len(found) > self.limit,
			"permanentStorageHwmDate": datetime.now(timezone.utc).isoformat(),
		}

	def download(self, number):
		self.downloads += 1
		if found := next((x[1] for x in self.purchases if x[0]["ksefNumber"] == number), None):
			return found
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
