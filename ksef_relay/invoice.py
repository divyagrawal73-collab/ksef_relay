"""Turns a Sales Invoice into the FA(3) document that KSeF takes.

Every amount comes from the document. Where the document does not say enough, there is a
problem to show to the user, never a guess."""

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, strip_html
from lxml import etree

from ksef_relay import nip as numbers

NS = "http://crd.gov.pl/wzor/2025/06/25/13775/"
# Rate in percent: the group of totals it belongs to
RATES = {23: 1, 22: 1, 8: 2, 7: 2, 5: 3, 4: 4, 3: 4}
# Codes for lines without tax: the total they belong to
CODES = {
	"0 KR": "P_13_6_1",
	"0 WDT": "P_13_6_2",
	"0 EX": "P_13_6_3",
	"zw": "P_13_7",
	"np I": "P_13_8",
	"np II": "P_13_9",
	"oo": "P_13_10",
}
# Units that ERPNext brings along, in the words of a Polish invoice. Others stay as they are.
UNITS = {
	"Nos": "szt.",
	"Unit": "szt.",
	"Pair": "para",
	"Set": "kpl.",
	"Box": "opak.",
	"Hour": "godz.",
	"Minute": "min",
	"Day": "dzień",
	"Month": "miesiąc",
	"Year": "rok",
	"Kg": "kg",
	"Gram": "g",
	"Tonne": "t",
	"Litre": "l",
	"Meter": "m",
	"Square Meter": "m2",
	"Cubic Meter": "m3",
	"Kilometer": "km",
}
REVERSE = ("np II", "oo")  # the buyer accounts for the tax


class CannotBuild(Exception):
	def __init__(self, problems: list[str]):
		super().__init__("\n".join(problems))
		self.problems = problems


class WaitForOriginal(Exception):
	"""A credit note needs the KSeF number of its invoice, and that is still on its way."""


def build(doc, connection) -> bytes:
	return Builder(doc, connection).build()


class Builder:
	def __init__(self, doc, connection):
		self.doc = doc
		self.connection = connection
		self.problems = []
		self.is_correction = bool(doc.is_return or doc.get("is_debit_note"))
		# The test system is open to everybody, so nothing about real people or companies goes there.
		self.disguise = connection.environment == "Test"

	def build(self) -> bytes:
		doc = self.doc
		if frappe.get_cached_value("Company", doc.company, "default_currency") != "PLN":
			raise CannotBuild([_("The books of {0} are not kept in PLN.").format(doc.company)])
		lines = self.read_lines()
		totals = self.sum_up(lines)
		root = etree.Element(f"{{{NS}}}Faktura", nsmap={None: NS})
		self.add_header(root)
		self.add_seller(root)
		self.add_buyer(root)
		self.add_invoice(root, lines, totals)
		self.add_footer(root)
		if self.problems:
			raise CannotBuild(list(dict.fromkeys(self.problems)))
		xml = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
		if errors := find_errors(xml):
			raise CannotBuild(errors)
		return xml

	# ------------------------------------------------------------ amounts

	def read_lines(self) -> list[dict]:
		taxes = []
		for row in self.doc.get("taxes"):
			if row.charge_type == "On Net Total":
				taxes.append(row)
			elif flt(row.tax_amount):
				self.problems.append(
					_(
						"Tax row {0} is of the type “{1}”. KSeF only knows VAT on the net amount. Add shipping and other charges as an item."
					).format(row.idx, _(row.charge_type))
				)
		return [self.read_line(item, taxes) for item in self.doc.items]

	def read_line(self, item, taxes) -> dict:
		overrides = json.loads(item.item_tax_rate or "{}")
		applied = []
		for row in taxes:
			rate = overrides.get(row.account_head, row.rate)
			# ERPNext 16 writes "N/A" where a tax does not apply to an item.
			if isinstance(rate, int | float) and flt(rate):
				applied.append((row, flt(rate)))
		line = {"item": item, "net": flt(item.net_amount, 2), "row": None, "rate": 0, "code": None}
		if len(applied) > 1:
			self.problems.append(_("Row {0} has more than one tax.").format(item.idx))
		elif applied:
			line["row"], line["rate"] = applied[0]
			if line["rate"] not in RATES:
				self.problems.append(
					_("Row {0}: {1}% is not a Polish VAT rate.").format(item.idx, f"{line['rate']:g}")
				)
		else:
			line["code"], line["basis"] = self.get_code(item)
			if not line["code"]:
				self.problems.append(
					_(
						"Row {0} has no VAT. Say why: choose the KSeF VAT code in the KSeF section of the invoice or in the tax template."
					).format(item.idx)
				)
			elif line["code"] == "zw" and not line["basis"]:
				self.problems.append(
					_("Row {0} is exempt from VAT. Enter the legal basis next to the KSeF VAT code.").format(
						item.idx
					)
				)
		return line

	def get_code(self, item) -> tuple:
		"""The most particular place wins: the item, then the invoice, then the tax template."""
		doc = self.doc
		if item.item_tax_template:
			code = read_code("Item Tax Template", item.item_tax_template)
			if code[0]:
				return code
		if doc.get("ksef_vat_code"):
			return doc.ksef_vat_code, doc.get("ksef_legal_basis")
		if doc.taxes_and_charges:
			return read_code("Sales Taxes and Charges Template", doc.taxes_and_charges)
		return None, None

	def sum_up(self, lines) -> dict:
		"""Fields of the totals. The tax is the one of the document, not calculated again."""
		totals = {}

		def add(field, amount):
			totals[field] = flt(totals.get(field, 0) + amount, 2)

		for line in lines:
			if line["code"]:
				add(CODES[line["code"]], line["net"])
			elif line["rate"] in RATES:
				add(f"P_13_{RATES[line['rate']]}", line["net"])
		for row in {
			line["row"].name or line["row"].idx: line["row"] for line in lines if line["row"]
		}.values():
			mine = [x for x in lines if x["row"] is row and x["rate"] in RATES]
			for suffix, amount, factor in (
				("", row.tax_amount_after_discount_amount, 1),
				("W", row.base_tax_amount_after_discount_amount, flt(self.doc.conversion_rate) or 1),
			):
				if suffix and self.doc.currency == "PLN":
					continue
				for rate, share in self.split_tax(row, mine, flt(amount, 2), factor).items():
					add(f"P_14_{RATES[rate]}{suffix}", share)
		if not self.problems:
			total = sum(v for k, v in totals.items() if not k.endswith("W"))
			if abs(total - flt(self.doc.grand_total, 2)) > 0.004:
				self.problems.append(
					_("The net amounts and the VAT add up to {0}, but the grand total is {1}.").format(
						f"{total:.2f}", f"{flt(self.doc.grand_total):.2f}"
					)
				)
		return totals

	def split_tax(self, row, lines, amount: float, factor: float) -> dict:
		"""One tax account may carry several rates. The odd grosz goes to the largest."""
		shares = {}
		for line in lines:
			shares[line["rate"]] = shares.get(line["rate"], 0) + line["net"] * line["rate"] / 100 * factor
		if not shares:
			return {}
		shares = {rate: flt(share, 2) for rate, share in shares.items()}
		rest = flt(amount - sum(shares.values()), 2)
		if abs(rest) > 0.01 * max(factor, 1) * (len(lines) + 1):
			self.problems.append(
				_("The tax in tax row {0} does not match the rates of the items.").format(row.idx)
			)
		largest = max(shares, key=lambda rate: abs(shares[rate]))
		shares[largest] = flt(shares[largest] + rest, 2)
		return shares

	# ------------------------------------------------------------ parties

	def add_header(self, root):
		head = put(root, "Naglowek")
		form = put(head, "KodFormularza", "FA")
		form.set("kodSystemowy", "FA (3)")
		form.set("wersjaSchemy", "1-0E")
		put(head, "WariantFormularza", "3")
		put(head, "DataWytworzeniaFa", f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}")
		put(head, "SystemInfo", "KSeF Relay")

	def add_seller(self, root):
		doc = self.doc
		party = put(root, "Podmiot1")
		ids = put(party, "DaneIdentyfikacyjne")
		put(ids, "NIP", self.connection.nip)
		put(ids, "Nazwa", "Firma Testowa" if self.disguise else text(doc.company, 512))
		address = doc.company_address or find_address("Company", doc.company)
		if not address and not self.disguise:
			self.problems.append(_("The invoice has no company address."))
		self.add_address(party, address)

	def add_buyer(self, root):
		doc = self.doc
		party = put(root, "Podmiot2")
		ids = put(party, "DaneIdentyfikacyjne")
		address = doc.customer_address or find_address("Customer", doc.customer)
		country = get_country(address)
		number = doc.tax_id or frappe.get_cached_value("Customer", doc.customer, "tax_id")
		self.add_buyer_number(ids, number, country)
		put(
			ids, "Nazwa", "Nabywca Testowy" if self.disguise else text(doc.customer_name or doc.customer, 512)
		)
		if address:
			self.add_address(party, address)
		elif number:
			self.problems.append(_("The invoice has no address of the customer."))
		put(party, "JST", "2")
		put(party, "GV", "2")

	def add_buyer_number(self, ids, number, country):
		if not number:
			if frappe.get_cached_value("Customer", self.doc.customer, "customer_type") != "Individual":
				self.problems.append(
					_("Customer {0} has no Tax ID. Only private persons can be without one.").format(
						self.doc.customer
					)
				)
			put(ids, "BrakID", "1")
			return
		polish = numbers.read_nip(number)
		if polish and country in ("PL", ""):
			put(ids, "NIP", "1111111111" if self.disguise else polish)
		elif country in ("PL", ""):
			self.problems.append(
				_("{0} is not a valid NIP (Tax ID of customer {1}).").format(number, self.doc.customer)
				if country
				else _("Customer {0} has no address, so the country of its Tax ID is unknown.").format(
					self.doc.customer
				)
			)
		elif european := numbers.read_eu(number, country):
			put(ids, "KodUE", european[0])
			put(ids, "NrVatUE", "123456789" if self.disguise else european[1])
		else:
			put(ids, "KodKraju", country)
			put(ids, "NrID", "123456789" if self.disguise else text(number, 50))

	def add_address(self, party, name):
		node = put(party, "Adres")
		if self.disguise:
			put(node, "KodKraju", get_country(name) or "PL")
			put(node, "AdresL1", "ul. Testowa 1")
			return
		if not name:
			return
		address = frappe.get_cached_doc("Address", name)
		country = get_country(name)
		if not country:
			self.problems.append(_("Address {0} has no country.").format(name))
		put(node, "KodKraju", country)
		put(
			node,
			"AdresL1",
			text(", ".join(x for x in (address.address_line1, address.address_line2) if x), 512),
		)
		place = " ".join(x for x in (address.pincode, address.city) if x)
		if place:
			put(node, "AdresL2", text(place, 512))

	# ------------------------------------------------------------ the invoice

	def add_invoice(self, root, lines, totals):
		doc = self.doc
		node = put(root, "Fa")
		put(node, "KodWaluty", doc.currency)
		put(node, "P_1", str(getdate(doc.posting_date)))
		if self.connection.place and not self.disguise:
			put(node, "P_1M", text(self.connection.place, 256))
		put(node, "P_2", doc.name)
		self.add_delivery(node)
		for field in [
			f"P_{kind}_{i}{w}" for i in range(1, 5) for kind, w in ((13, ""), (14, ""), (14, "W"))
		] + [*CODES.values()]:
			if field in totals:
				put(node, field, money(totals[field]))
		put(node, "P_15", money(doc.grand_total))
		self.add_notes(node, lines)
		put(node, "RodzajFaktury", "KOR" if self.is_correction else "VAT")
		if self.is_correction:
			self.add_original(node)
		for number, line in enumerate(lines, 1):
			self.add_line(node, number, line)
		self.add_rounding(node)
		self.add_payment(node)
		if doc.po_no and not self.disguise:
			order = put(put(node, "WarunkiTransakcji"), "Zamowienia")
			if doc.po_date:
				put(order, "DataZamowienia", str(getdate(doc.po_date)))
			put(order, "NrZamowienia", text(doc.po_no, 256))

	def add_delivery(self, node):
		doc = self.doc
		if doc.get("ksef_delivery_date"):
			put(node, "P_6", str(getdate(doc.ksef_delivery_date)))
		elif doc.from_date and doc.to_date:
			period = put(node, "OkresFa")
			put(period, "P_6_Od", str(getdate(doc.from_date)))
			put(period, "P_6_Do", str(getdate(doc.to_date)))
		elif (
			not self.is_correction
			and (date := self.get_delivery_date())
			and date != getdate(doc.posting_date)
		):
			put(node, "P_6", str(date))

	def get_delivery_date(self):
		"""The last delivery note, when all lines come from delivery notes."""
		notes = {item.delivery_note for item in self.doc.items}
		if not all(notes):
			return None
		dates = frappe.get_all("Delivery Note", {"name": ("in", list(notes))}, pluck="posting_date")
		return max([getdate(date) for date in dates], default=None)

	def add_notes(self, node, lines):
		doc = self.doc
		codes = {line["code"] for line in lines}
		notes = put(node, "Adnotacje")
		put(notes, "P_16", yes_no(self.connection.cash_method))
		put(notes, "P_17", "2")
		put(notes, "P_18", yes_no(doc.get("ksef_reverse_charge") or codes.intersection(REVERSE)))
		put(notes, "P_18A", yes_no(doc.get("ksef_split_payment")))
		exempt = put(notes, "Zwolnienie")
		if "zw" in codes:
			put(exempt, "P_19", "1")
			reasons = dict.fromkeys(line["basis"] for line in lines if line["code"] == "zw" and line["basis"])
			put(exempt, "P_19A", text("; ".join(reasons), 256))
		else:
			put(exempt, "P_19N", "1")
		put(put(notes, "NoweSrodkiTransportu"), "P_22N", "1")
		put(notes, "P_23", "2")
		put(put(notes, "PMarzy"), "P_PMarzyN", "1")

	def add_original(self, node):
		doc = self.doc
		if doc.get("ksef_reason") and not self.disguise:
			put(node, "PrzyczynaKorekty", text(doc.ksef_reason, 256))
		if not doc.return_against:
			self.problems.append(
				_(
					"A credit note needs the invoice it corrects. Create it from that invoice with Create > Return."
				)
			)
			return
		original = put(node, "DaneFaKorygowanej")
		date = frappe.db.get_value("Sales Invoice", doc.return_against, "posting_date")
		put(original, "DataWystFaKorygowanej", str(getdate(date)))
		put(original, "NrFaKorygowanej", doc.return_against)
		number = self.get_original_number()
		if number:
			put(original, "NrKSeF", "1")
			put(original, "NrKSeFFaKorygowanej", number)
		else:
			put(original, "NrKSeFN", "1")

	def get_original_number(self) -> str | None:
		"""None if the original was never meant for KSeF, such as one from before it was mandatory."""
		original = frappe.db.get_value(
			"KSeF Invoice",
			{"sales_invoice": self.doc.return_against, "environment": self.connection.environment},
			["status", "ksef_number"],
			as_dict=True,
		)
		if not original:
			return None
		if original.status == "Accepted":
			return original.ksef_number
		raise WaitForOriginal(
			_("Waits until KSeF has accepted {0}, which it corrects.").format(self.doc.return_against)
		)

	def add_line(self, node, number: int, line: dict):
		item = line["item"]
		row = put(node, "FaWiersz")
		put(row, "NrWierszaFa", str(number))
		put(row, "P_7", f"Pozycja {number}" if self.disguise else describe(item))
		if item.item_code and not self.disguise:
			put(row, "Indeks", text(item.item_code, 50))
		quantity = flt(item.qty, 6)
		if quantity:
			if item.uom:
				put(row, "P_8A", text(UNITS.get(item.uom, item.uom), 256))
			put(row, "P_8B", trim(quantity, 6))
			put(row, "P_9A", trim(get_price(item, quantity, line["net"]), 8))
		put(row, "P_11", money(line["net"]))
		put(row, "P_12", line["code"] or f"{line['rate']:g}")
		if self.doc.currency != "PLN" and line["rate"]:
			put(row, "KursWaluty", trim(flt(self.doc.conversion_rate), 6))

	def add_rounding(self, node):
		"""Rounding to whole zloty changes what the buyer pays, not the total of the invoice."""
		doc = self.doc
		rounding = flt(doc.rounding_adjustment, 2) if flt(doc.rounded_total) else 0
		if not rounding or self.is_correction:
			return
		settle = put(node, "Rozliczenie")
		kind, total = ("Obciazenia", "SumaObciazen") if rounding > 0 else ("Odliczenia", "SumaOdliczen")
		entry = put(settle, kind)
		put(entry, "Kwota", money(abs(rounding)))
		put(entry, "Powod", "Zaokrąglenie")
		put(settle, total, money(abs(rounding)))
		put(settle, "DoZaplaty", money(doc.rounded_total))

	def add_payment(self, node):
		doc = self.doc
		if self.is_correction:
			return
		total = flt(doc.rounded_total) or flt(doc.grand_total)
		paid = cint(doc.is_pos) and total and flt(doc.paid_amount) >= total
		payment = etree.Element(f"{{{NS}}}Platnosc")
		if paid:
			put(payment, "Zaplacono", "1")
			put(payment, "DataZaplaty", str(getdate(doc.posting_date)))
		else:
			dates = sorted({getdate(x.due_date) for x in doc.payment_schedule if x.due_date})
			for date in dates or ([getdate(doc.due_date)] if doc.due_date else []):
				put(put(payment, "TerminPlatnosci"), "Termin", str(date))
			self.add_bank(payment)
		if len(payment):
			node.append(payment)

	def add_bank(self, payment):
		name = self.connection.bank_account
		if not name or self.disguise:
			return
		account = frappe.get_cached_doc("Bank Account", name)
		currency = account.account and frappe.get_cached_value("Account", account.account, "account_currency")
		if currency and currency != self.doc.currency:
			return
		number = numbers.clean(account.iban or account.bank_account_no)
		if not 10 <= len(number) <= 34:
			self.problems.append(_("Bank Account {0} has no usable IBAN.").format(name))
			return
		put(payment, "FormaPlatnosci", "6")
		bank = put(payment, "RachunekBankowy")
		put(bank, "NrRB", number)
		if account.bank:
			put(bank, "NazwaBanku", text(account.bank, 256))

	def add_footer(self, root):
		if self.disguise:
			return
		fields = [(tag, numbers.clean(self.connection.get(tag.lower()))) for tag in ("KRS", "REGON", "BDO")]
		if any(value for tag, value in fields):
			registers = put(put(root, "Stopka"), "Rejestry")
			for tag, value in fields:
				if value:
					put(registers, tag, value)


# ---------------------------------------------------------------- small helpers


def put(parent, tag: str, value: str | None = None):
	node = etree.SubElement(parent, f"{{{NS}}}{tag}")
	if value is not None:
		node.text = value
	return node


def money(amount) -> str:
	return f"{flt(amount, 2) + 0:.2f}"


def trim(number: float, digits: int) -> str:
	return f"{number:.{digits}f}".rstrip("0").rstrip(".")


def yes_no(value) -> str:
	return "1" if value else "2"


def text(value, length: int) -> str:
	"""One line, without the characters that XML or KSeF refuse."""
	value = "".join(c if c.isprintable() else " " for c in str(value or ""))
	return " ".join(value.split())[:length].strip()


def describe(item) -> str:
	name = text(item.item_name or item.item_code, 512)
	more = text(strip_html((item.description or "").replace("<", " <")), 512)
	return (
		name if not more or more == name else text(more if more.startswith(name) else f"{name} – {more}", 512)
	)


def get_price(item, quantity: float, net: float) -> float:
	"""The price after discounts. It has to lead to the net amount of the line."""
	if flt(quantity * flt(item.net_rate), 2) == net:
		return flt(item.net_rate)
	return net / quantity


def read_code(doctype: str, name: str) -> tuple:
	values = frappe.get_cached_value(doctype, name, ["ksef_vat_code", "ksef_legal_basis"])
	return tuple(values) if values else (None, None)


def find_address(doctype: str, name: str) -> str | None:
	from frappe.contacts.doctype.address.address import get_default_address

	return get_default_address(doctype, name)


def get_country(address: str | None) -> str:
	country = address and frappe.get_cached_value("Address", address, "country")
	return ((country and frappe.get_cached_value("Country", country, "code")) or "").upper()


@lru_cache
def get_schema():
	return etree.XMLSchema(etree.parse(str(Path(__file__).parent / "schema" / "fa3.xsd")))


def find_errors(xml: bytes) -> list[str]:
	"""What the official schema has against the document. The user should never get to see this."""
	schema = get_schema()
	if schema.validate(etree.fromstring(xml)):
		return []
	return [e.message.replace(f"{{{NS}}}", "") for e in schema.error_log][:5]
