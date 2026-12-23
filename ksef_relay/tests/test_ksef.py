"""Real ERPNext documents, checked against the official schema and sent to a stand-in for KSeF."""

import base64
from datetime import datetime, timezone
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import add_days, getdate, today
from frappe.www.printview import get_html_and_style
from lxml import etree

from ksef_relay import api, sending
from ksef_relay import nip as numbers
from ksef_relay.client import KsefError, KsefUnavailable
from ksef_relay.invoice import NS, build, find_errors
from ksef_relay.ksef_relay.doctype.ksef_connection.ksef_connection import remind
from ksef_relay.printing import ksef_qr
from ksef_relay.tests import company as c
from ksef_relay.tests.fake_ksef import FakeKsef

NIP = "5260250274"
DATE_IN_POLAND = sending.date_in_poland


class Xml:
	def __init__(self, xml):
		self.root = etree.fromstring(xml)

	def __getitem__(self, tag):
		return self.root.findtext(f".//{{{NS}}}{tag}")

	def all(self, tag):
		return [x.text for x in self.root.iter(f"{{{NS}}}{tag}")]


class Base(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		c.make_company()

	def setUp(self):
		frappe.db.savepoint("before_test")
		self.addCleanup(frappe.db.rollback, save_point="before_test")
		self.ksef = FakeKsef()
		for target, name, value in (
			(frappe.db, "commit", lambda: None),
			(sending, "sign_in", lambda connection: self.ksef),
			(sending, "send_soon", lambda connection: None),
			(sending, "PATIENCE", 0),
			(sending, "date_in_poland", lambda: getdate(today())),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		self.con = frappe.get_doc(
			{
				"doctype": "KSeF Connection",
				"company": c.COMPANY,
				"environment": "Production",
				"nip": "526-025-02-74",
				"token": "secret",
				"start_date": add_days(today(), -60),
			}
		).insert()

	def fails(self, text, action, *args, **values):
		with self.assertRaises(frappe.ValidationError) as caught:
			action(*args, **values)
		messages = " ".join(str(m.get("message", m)) for m in frappe.message_log) + str(caught.exception)
		self.assertIn(text, messages)
		frappe.clear_messages()


class KsefTest(Base):
	def build(self, doc) -> Xml:
		return Xml(build(doc, self.con))

	def send(self):
		self.con.db_set("hold_until", None)
		sending.send_waiting(self.con.name)

	def record(self, doc):
		return frappe.get_doc("KSeF Invoice", doc.name)

	# ------------------------------------------------------------ the file

	def test_plain_invoice(self):
		xml = self.build(c.make_invoice(po_no="PO 77", items=[(3, 33.33, None)]))
		self.assertEqual(
			[xml[t] for t in ("P_13_1", "P_14_1", "P_15", "P_12", "P_8A", "P_8B", "P_9A", "P_11")],
			["99.99", "23.00", "122.99", "23", "szt.", "3", "33.33", "99.99"],
		)
		self.assertEqual(xml.all("NIP"), [NIP, NIP])
		self.assertEqual(xml.all("Nazwa"), [c.COMPANY, c.POLISH])
		self.assertEqual(xml["AdresL2"], "30-001 Kraków")
		self.assertEqual(xml["NrZamowienia"], "PO 77")
		self.assertEqual(xml["Termin"], str(getdate(add_days(today(), 14))))
		self.assertEqual((xml["RodzajFaktury"], xml["P_19N"], xml["P_18"]), ("VAT", "1", "2"))

	def test_several_rates(self):
		doc = c.make_invoice(
			items=[(1, 100, None), (7, 9.99, "KR 8%"), (3, 1.11, "KR 5%"), (1, 50, "KR zw")], rates=(23, 8, 5)
		)
		xml = self.build(doc)
		self.assertEqual(xml.all("P_12"), ["23", "8", "5", "zw"])
		self.assertEqual([xml[f"P_13_{i}"] for i in (1, 2, 3, 7)], ["100.00", "69.93", "3.33", "50.00"])
		self.assertEqual([xml[f"P_14_{i}"] for i in (1, 2, 3)], ["23.00", "5.59", "0.17"])
		self.assertEqual(xml["P_19A"], "art. 43 ust. 1 pkt 26 ustawy o VAT")
		self.assertEqual(xml["P_15"], f"{doc.grand_total:.2f}")

	def test_one_account_for_all_rates(self):
		account = c.find_account("VAT należny 23%")
		doc = c.make_invoice(items=[(1, 10.02, None), (1, 10.04, None)], submit=False)
		doc.items[1].item_tax_rate = frappe.as_json({account: 8})
		doc.taxes[0].tax_amount_after_discount_amount = 3.11
		doc.grand_total = 23.17
		xml = self.build(doc)
		self.assertEqual((xml["P_14_1"], xml["P_14_2"]), ("2.31", "0.80"))

	def test_discount_and_price_with_tax(self):
		doc = c.make_invoice(items=[(3, 100, None)], submit=False)
		doc.taxes[0].included_in_print_rate = 1
		doc.apply_discount_on = "Grand Total"
		doc.discount_amount = 10
		doc.save()
		xml = self.build(doc)
		self.assertEqual(xml["P_15"], "290.00")
		self.assertAlmostEqual(float(xml["P_13_1"]) + float(xml["P_14_1"]), 290)
		self.assertAlmostEqual(float(xml["P_8B"]) * float(xml["P_9A"]), float(xml["P_11"]), 2)

	def test_other_countries(self):
		xml = self.build(c.make_invoice(c.GERMAN, rates=(), ksef_vat_code="0 WDT"))
		self.assertEqual((xml["KodUE"], xml["NrVatUE"], xml["P_13_6_2"]), ("DE", "123456788", "200.00"))
		xml = self.build(c.make_invoice(c.GERMAN, rates=(), ksef_vat_code="np II"))
		self.assertEqual((xml["P_13_9"], xml["P_18"]), ("200.00", "1"))
		xml = self.build(c.make_invoice(c.AMERICAN, rates=(), ksef_vat_code="0 EX"))
		self.assertEqual((xml["KodKraju"], xml["NrID"], xml["P_13_6_3"]), ("PL", "12-3456789", "200.00"))
		self.assertEqual(xml.all("KodKraju"), ["PL", "US", "US"])

	def test_foreign_currency(self):
		doc = c.make_invoice(
			c.IN_EURO,
			currency="EUR",
			conversion_rate=4.2537,
			debit_to=c.find_account("Klienci EUR"),
			items=[(1, 99.99, None)],
		)
		xml = self.build(doc)
		self.assertEqual((xml["KodWaluty"], xml["KursWaluty"], xml["P_14_1"]), ("EUR", "4.2537", "23.00"))
		self.assertEqual(xml["P_14_1W"], f"{doc.taxes[0].base_tax_amount_after_discount_amount:.2f}")

	def test_rounding_and_registers(self):
		self.con.update({"krs": "0000012345", "regon": "123456785"})
		doc = c.make_invoice(items=[(1, 10.1, None)], disable_rounded_total=0)
		xml = self.build(doc)
		if doc.rounding_adjustment:
			self.assertEqual((xml["P_15"], xml["DoZaplaty"], xml["Kwota"]), ("12.42", "12.00", "0.42"))
		self.assertEqual((xml["KRS"], xml["REGON"]), ("0000012345", "123456785"))

	def test_bank_account(self):
		frappe.get_doc({"doctype": "Bank", "bank_name": "_KR Bank"}).insert()
		account = frappe.get_doc(
			{
				"doctype": "Bank Account",
				"account_name": "_KR",
				"bank": "_KR Bank",
				"is_company_account": 1,
				"company": c.COMPANY,
				"iban": "PL61109010140000071219812874",
				"account": c.make_account("_KR Bank PLN", "Bank Accounts", "Bank"),
			}
		).insert()
		self.con.bank_account = account.name
		xml = self.build(c.make_invoice())
		self.assertEqual((xml["NrRB"], xml["FormaPlatnosci"]), ("PL61109010140000071219812874", "6"))

	def test_problems_are_told_before_submitting(self):
		self.fails("has no VAT", c.make_invoice, rates=())
		self.fails("legal basis", c.make_invoice, rates=(), ksef_vat_code="zw")
		self.fails("no Tax ID", c.make_invoice, c.NO_NUMBER)
		doc = c.make_invoice(submit=False)
		doc.append(
			"taxes",
			{
				"charge_type": "Actual",
				"account_head": c.find_account("VAT należny 8%"),
				"description": "Shipping",
				"tax_amount": 10,
			},
		)
		doc.save()
		self.assertIn("Add shipping", api.check(doc.name)[0])
		doc.taxes.pop()
		doc.taxes[0].rate = 19
		doc.save()
		self.assertIn("19%", api.check(doc.name)[0])

	def test_wrong_nip(self):
		doc = c.make_invoice(submit=False)
		doc.tax_id = "5260250275"
		self.fails("not a valid NIP", doc.submit)

	def test_test_system_gets_no_real_names(self):
		self.con.update({"environment": "Test", "place": "Kraków", "krs": "0000012345"})
		doc = c.make_invoice(po_no="PO 77", submit=False)
		doc.items[0].description = "Secret project"
		xml = build(doc, self.con).decode()
		for text in (c.COMPANY, c.POLISH, "Krak", "Długa", "PO 77", "Secret", c.ITEM, "0000012345"):
			self.assertNotIn(text, xml)
		self.assertEqual(xml.count(NIP), 1)  # the made-up one of the connection

	def test_schema_refuses_nonsense(self):
		xml = build(c.make_invoice(), self.con)
		self.assertFalse(find_errors(xml))
		self.assertTrue(find_errors(xml.replace(b"<P_12>23</P_12>", b"<P_12>19</P_12>")))

	def test_tax_numbers(self):
		self.assertEqual(numbers.read_nip("PL 526-025-02-74"), NIP)
		self.assertIsNone(numbers.read_nip("5260250275"))
		self.assertEqual(numbers.read_eu("GR 123456789", "GR"), ("EL", "123456789"))
		self.assertEqual(numbers.read_eu("U12345678", "AT"), ("AT", "U12345678"))
		self.assertIsNone(numbers.read_eu("123", "US"))

	# ------------------------------------------------------------ corrections

	def make_return(self, original, submit=True):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return

		doc = make_sales_return(original.name)
		doc.update({"set_posting_time": 1, "posting_date": today(), "ksef_reason": "Zwrot towaru"})
		doc.insert()
		return doc.submit() if submit else doc

	def test_credit_note(self):
		original = c.make_invoice()
		self.send()
		number = self.record(original).ksef_number
		note = self.make_return(original)
		self.send()
		xml = Xml(self.record(note).xml.encode())
		self.assertEqual(self.record(note).status, "Accepted")
		self.assertEqual((xml["RodzajFaktury"], xml["NrKSeFFaKorygowanej"]), ("KOR", number))
		self.assertEqual(
			(xml["P_15"], xml["P_8B"], xml["P_9A"], xml["P_11"]), ("-246.00", "-2", "100", "-200.00")
		)
		self.assertEqual((xml["NrFaKorygowanej"], xml["PrzyczynaKorekty"]), (original.name, "Zwrot towaru"))

	def test_credit_note_waits_for_its_invoice(self):
		original = c.make_invoice()
		note = self.make_return(original)
		self.assertEqual(self.record(note).status, "Waiting")
		self.assertFalse(self.record(note).xml)
		self.ksef.next_status = [{"code": 550, "description": "Try again"}]
		self.send()
		self.assertEqual((self.record(original).status, self.record(note).status), ("Waiting", "Waiting"))
		self.send()
		self.send()
		self.assertEqual((self.record(original).status, self.record(note).status), ("Accepted", "Accepted"))

	def test_credit_note_for_invoice_outside_ksef(self):
		original = (
			c.make_invoice(posting_date=add_days(self.con.start_date, -1))
			if getdate(add_days(self.con.start_date, -1)).year == getdate().year
			else c.make_invoice()
		)
		frappe.db.delete("KSeF Invoice", {"name": original.name})
		self.assertEqual(self.build(self.make_return(original))["NrKSeFN"], "1")

	# ------------------------------------------------------------ sending

	def test_accepted(self):
		doc = c.make_invoice()
		self.assertEqual(ksef_qr(doc), "")
		self.send()
		record = self.record(doc)
		self.assertEqual((record.status, record.receipt), ("Accepted", "<UPO/>"))
		self.assertEqual(record.digest, self.ksef.digest_of(doc.name))
		doc.reload()
		self.assertEqual((doc.ksef_status, doc.ksef_number), ("Accepted", record.ksef_number))
		self.assertIn(record.ksef_number, ksef_qr(doc))
		self.assertIn("data:image/svg+xml", ksef_qr(doc))
		html = get_html_and_style("Sales Invoice", doc.name, "Standard")["html"]
		self.assertIn("ksef-qr", html)
		self.fails("cannot be taken back", doc.cancel)
		self.fails("already", api.send, doc.name)

	def test_nothing_to_send(self):
		doc = c.make_invoice(c.PERSON)
		self.assertFalse(frappe.db.exists("KSeF Invoice", doc.name))
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "ksef_status"), "Not needed")
		self.con.db_set("send_private", 1)
		self.assertTrue(frappe.db.exists("KSeF Invoice", c.make_invoice(c.PERSON).name))

	def test_lost_answer_does_not_send_twice(self):
		doc = c.make_invoice()
		self.ksef.lose_answers = 1
		self.send()
		self.assertEqual(self.record(doc).status, "Sending")
		doc.reload()
		self.fails("on its way", doc.cancel)
		self.ksef.hidden = True
		self.send()
		self.assertEqual(self.record(doc).status, "Sending")
		self.ksef.hidden = False
		self.send()
		record = self.record(doc)
		self.assertEqual((record.status, record.ksef_number), ("Accepted", self.ksef.accepted[doc.name][0]))
		self.assertEqual(len(set(self.ksef.received)), 1)
		self.assertEqual(record.receipt, "<UPO/>")

	def test_number_taken_by_another_invoice(self):
		doc = c.make_invoice()
		self.ksef.accepted[doc.name] = ("1111111111-20261224-AAAAAAAAAAAA-AA", b"<other/>", "S0")
		self.send()
		self.assertEqual(self.record(doc).status, "Rejected")
		self.assertIn("different invoice", self.record(doc).message)

	def test_rejected_then_repaired(self):
		doc = c.make_invoice()
		self.ksef.next_status = [{"code": 450, "description": "Błąd", "details": ["NIP"]}]
		self.send()
		self.assertEqual((self.record(doc).status, self.record(doc).message), ("Rejected", "Błąd: NIP"))
		self.assertTrue(frappe.db.exists("Notification Log", {"document_name": doc.name}))
		self.assertTrue(api.get_record(doc.name)["can_send"])
		api.send(doc.name)
		self.send()
		self.assertEqual(self.record(doc).status, "Accepted")

	def test_gives_up_after_some_tries(self):
		doc = c.make_invoice()
		self.ksef.next_status = [{"code": 500, "description": "Oops"}] * 9
		for _ in range(6):
			self.send()
		self.assertEqual((self.record(doc).status, len(self.ksef.received)), ("Rejected", 5))

	def test_attempt_that_ksef_forgot(self):
		doc = c.make_invoice()
		self.ksef.lose_answers = 1
		self.send()
		record = self.record(doc)
		record.db_set({"session": "S9", "reference": "R9"})
		with patch.object(self.ksef, "get_invoice", side_effect=KsefError("Unknown", 404)):
			self.send()
		self.assertEqual(self.record(doc).status, "Waiting")
		self.send()
		self.assertEqual(self.record(doc).status, "Accepted")
		self.assertEqual(len(set(self.ksef.received)), 1)

	def test_our_own_mistake_does_not_stop_the_others(self):
		with patch("ksef_relay.invoice.describe", side_effect=KeyError("x")):
			broken = c.make_invoice()
		self.assertEqual(self.record(broken).status, "Not ready")
		good = c.make_invoice()
		self.send()
		self.assertEqual(self.record(good).status, "Accepted")

	def test_debit_note(self):
		original = c.make_invoice()
		self.send()
		doc = c.make_invoice(is_debit_note=1, return_against=original.name, items=[(1, 5, None)])
		xml = self.build(doc)
		self.assertEqual((xml["RodzajFaktury"], xml["P_15"], xml["P_11"]), ("KOR", "6.15", "5.00"))
		self.assertTrue(xml["NrKSeFFaKorygowanej"])

	def test_cancel_before_sending(self):
		doc = c.make_invoice()
		doc.cancel()
		self.assertEqual(self.record(doc).status, "Cancelled")
		self.send()
		self.assertFalse(self.ksef.received)
		frappe.delete_doc("Sales Invoice", doc.name, force=True)
		self.assertFalse(frappe.db.exists("KSeF Invoice", doc.name))

	def test_future_invoice_waits(self):
		yesterday = getdate(add_days(today(), -1))
		with patch.object(sending, "date_in_poland", lambda: yesterday):
			doc = c.make_invoice()
			self.assertIn("on the day", self.record(doc).message)
			self.send()
			self.assertFalse(self.ksef.received)
		self.send()
		self.assertEqual(self.record(doc).status, "Accepted")

	def test_date_in_poland(self):
		moment = datetime(2026, 12, 23, 23, 30, tzinfo=timezone.utc)
		with patch.object(sending, "datetime") as clock:
			clock.now.side_effect = moment.astimezone
			self.assertEqual(str(DATE_IN_POLAND()), "2026-12-24")

	def test_ksef_away_and_access_denied(self):
		doc = c.make_invoice()
		for error, wait in ((KsefUnavailable("Away", 5), 30), (KsefError("No", 450), 1000)):
			with patch.object(sending, "sign_in", side_effect=error):
				self.send()
			self.con.reload()
			self.assertTrue(self.con.problem)
			self.assertLess((self.con.hold_until - frappe.utils.now_datetime()).total_seconds(), wait)
			self.assertEqual(self.record(doc).status, "Waiting")
		self.assertTrue(frappe.db.exists("Notification Log", {"document_name": self.con.name}))
		self.send()
		self.con.reload()
		self.assertFalse(self.con.problem)
		self.assertEqual(self.record(doc).status, "Accepted")

	def test_earlier_invoices(self):
		self.con.db_set("enabled", 0)
		docs = [c.make_invoice() for _ in range(2)]
		c.make_invoice(c.PERSON)
		self.con.db_set("enabled", 1)
		self.assertEqual(api.get_overview(self.con.name)["missing"], 2)
		with patch.object(frappe, "enqueue") as enqueue:
			self.assertEqual(api.queue_missing(self.con.name), 2)
		api.queue_all(self.con.name, enqueue.call_args.kwargs["names"])
		self.send()
		self.assertEqual({self.record(d).status for d in docs}, {"Accepted"})
		self.assertEqual(
			api.get_overview(self.con.name), {"missing": 0, "counts": {"Accepted": 2}, "purchases": 0}
		)

	# ------------------------------------------------------------ the connection

	def test_changing_the_system_forgets_the_token(self):
		doc = c.make_invoice()
		self.send()
		self.con.reload()
		self.con.environment = "Test"
		self.con.save()
		self.assertFalse(self.con.nip)
		self.assertFalse(self.con.get_password("token", raise_exception=False))
		self.fails("already", api.send, doc.name)  # it is real, whatever the connection says now
		self.con.environment = "Production"
		self.fails("not a valid NIP", self.con.save)

	def test_certificate_and_reminder(self):
		from cryptography.hazmat.primitives import serialization

		from ksef_relay.sandbox import make_seal

		key, certificate = make_seal(NIP)
		pem = certificate.public_bytes(serialization.Encoding.PEM).decode()
		locked = key.private_bytes(
			serialization.Encoding.PEM,
			serialization.PrivateFormat.PKCS8,
			serialization.BestAvailableEncryption(b"pass"),
		).decode()
		self.fails("is wrong", api.set_certificate, self.con.name, pem, locked, "word")
		self.fails("does not belong", api.set_certificate, self.con.name, pem, self.pem_of(make_seal(NIP)[0]))
		api.set_certificate(self.con.name, pem, locked, "pass")
		self.con.reload()
		self.assertEqual(self.con.sign_in_with, "Certificate")
		self.assertTrue(self.con.valid_until)
		self.assertNotIn("PRIVATE", frappe.as_json(self.con))
		self.con.db_set("valid_until", add_days(today(), 7))
		remind()
		self.assertTrue(frappe.db.exists("Notification Log", {"document_name": self.con.name}))

	def pem_of(self, key):
		from ksef_relay.signature import write_key

		return write_key(key)

	def test_end_of_a_token(self):
		self.con.token = "20261223-EC-1-2-3|nip-5260250274|exp-20270615|abc"
		self.con.save()
		self.assertEqual(str(self.con.valid_until), "2027-06-15")
		self.con.reload()
		self.con.place = "Kraków"
		self.con.save()
		self.assertEqual(str(self.con.valid_until), "2027-06-15")

	def test_signature_is_valid(self):
		from cryptography.hazmat.primitives import hashes
		from cryptography.hazmat.primitives.asymmetric import ec
		from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

		from ksef_relay import signature
		from ksef_relay.sandbox import make_seal

		key, certificate = make_seal(NIP)
		root = etree.fromstring(signature.sign("<a><b/></a>", key, certificate))
		info = root.find(f".//{{{signature.DS}}}SignedInfo")
		value = base64.b64decode(root.findtext(f".//{{{signature.DS}}}SignatureValue"))
		numbers_ = [int.from_bytes(part, "big") for part in (value[:32], value[32:])]
		certificate.public_key().verify(
			encode_dss_signature(*numbers_), signature.canonical(info), ec.ECDSA(hashes.SHA256())
		)

	def test_permissions(self):
		doc = c.make_invoice()
		self.send()
		user = "ksef-relay-stranger@example.com"
		if not frappe.db.exists("User", user):
			frappe.get_doc(
				{"doctype": "User", "email": user, "first_name": "Stranger", "send_welcome_email": 0}
			).insert()
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(user)
		for action, args in (
			(api.send, [doc.name]),
			(api.check, [doc.name]),
			(api.get_record, [doc.name]),
			(api.connect, [self.con.name]),
			(api.queue_missing, [self.con.name]),
			(api.get_overview, [self.con.name]),
			(api.set_certificate, [self.con.name, "a", "b"]),
		):
			with self.assertRaises(frappe.PermissionError):
				action(*args)
