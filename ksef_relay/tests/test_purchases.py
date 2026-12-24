"""Invoices of suppliers: found in a stand-in for KSeF, booked in a real ERPNext."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, getdate, today

from ksef_relay import api, purchases
from ksef_relay.client import KsefError, KsefUnavailable, parse_time
from ksef_relay.invoice import find_errors
from ksef_relay.sandbox import make_sample
from ksef_relay.tests import company as c
from ksef_relay.tests import test_ksef

SELLER = "1111111111"


class PurchaseTest(test_ksef.Base):
	def setUp(self):
		super().setUp()
		self.now = datetime.now(timezone.utc)
		account = c.make_account("VAT naliczony", "Duties and Taxes", "Tax")
		self.con.update({"fetch_purchases": 1, "purchase_tax_account": account}).save()

	def arrive(self, days=1, change=None, **more):
		xml = make_sample(SELLER, test_ksef.NIP)
		names = {"Hurtownia Testowa Sp. z o.o.": "_KR Hurtownia"}
		for old, new in {**names, **(change or {})}.items():
			self.assertIn(old.encode(), xml)
			xml = xml.replace(old.encode(), new.encode())
		return self.ksef.add_purchase(xml, self.now - timedelta(days=days), **more)

	def fetch(self):
		purchases.fetch(self.con.name)
		self.con.reload()

	def get(self, number):
		return frappe.get_doc("KSeF Purchase", number)

	def make(self, number):
		supplier = api.make_supplier(number)
		return frappe.get_doc("Purchase Invoice", api.make_purchase_invoice(number, supplier))

	def test_sample_is_valid(self):
		self.assertEqual(find_errors(make_sample(SELLER, test_ksef.NIP)), [])

	def test_fetch(self):
		number = self.arrive()
		self.fetch()
		doc = self.get(number)
		self.assertEqual((doc.status, doc.seller_nip, doc.total), ("New", SELLER, 504.87))
		self.assertEqual(doc.bill_date, getdate(doc.bill_date))
		self.assertTrue(doc.xml.startswith("<?xml"))
		self.assertFalse(self.con.purchase_problem)
		self.assertLess(self.now - parse_time(self.con.purchases_until), timedelta(minutes=1))
		searches = len(self.ksef.searches)
		self.fetch()
		self.assertEqual(len(self.ksef.searches), searches + 1)
		self.assertEqual(self.ksef.downloads, 1)
		self.assertEqual(api.get_overview(self.con.name)["purchases"], 1)

	def test_long_time_and_many_pages(self):
		self.con.db_set("start_date", add_days(today(), -250))
		numbers = [self.arrive(days) for days in (240, 200, 120, 100, 99, 98, 97, 5)]
		self.fetch()
		self.assertEqual(frappe.db.count("KSeF Purchase", {"name": ("in", numbers)}), len(numbers))

	def test_more_than_one_search_can_show(self):
		self.ksef.limit = 3
		numbers = [self.arrive(days) for days in range(20, 8, -1)]
		for _round in range(3):
			self.fetch()
		self.assertEqual(frappe.db.count("KSeF Purchase", {"name": ("in", numbers)}), len(numbers))

	def test_downloads_are_limited(self):
		numbers = [self.arrive(days) for days in range(1, purchases.DOWNLOADS + 4)]
		self.fetch()
		self.assertEqual(self.ksef.downloads, purchases.DOWNLOADS)
		self.fetch()
		self.assertEqual(self.ksef.downloads, len(numbers))

	def test_changed_file_is_not_kept(self):
		number = self.arrive()
		self.ksef.purchases[0] = (self.ksef.purchases[0][0], b"<Faktura/>")
		self.fetch()
		self.assertFalse(self.get(number).xml)
		self.fails("not here yet", api.make_purchase_invoice, number)

	def test_one_bad_file_does_not_stop_the_others(self):
		bad, good = self.arrive(1), self.arrive(2)
		download = self.ksef.download

		def refuse(number):
			if number == bad:
				raise KsefError("Not for you", 400)
			return download(number)

		self.ksef.download = refuse
		self.fetch()
		self.assertTrue(self.get(good).xml)
		self.assertFalse(self.get(bad).xml)
		self.assertIn("Not for you", self.con.purchase_problem)
		self.ksef.download = download
		self.fetch()
		self.assertTrue(self.get(bad).xml)
		self.assertFalse(self.con.purchase_problem)

	def test_very_long_number(self):
		"""KSeF allows 256 characters, a field in ERPNext 140."""
		number = self.arrive(change={"<P_2>FS/": "<P_2>" + "X" * 230})
		self.fetch()
		self.assertEqual(len(self.make(number).bill_no), 140)

	def test_surprise_is_shown(self):
		self.arrive()
		self.ksef.purchases[0][0]["issueDate"] = None
		with patch.object(frappe.db, "rollback"):  # it would take the company of the tests with it
			self.fetch()
		self.assertIn("TypeError", self.con.purchase_problem)

	def test_ksef_away(self):
		def away(*args):
			raise KsefUnavailable("away")

		self.arrive()
		self.ksef.call = away
		self.fetch()
		self.assertFalse(self.con.purchases_until)
		del self.ksef.call
		self.fetch()
		self.assertEqual(len(frappe.get_all("KSeF Purchase", {"connection": self.con.name})), 1)

	def test_book(self):
		number = self.arrive()
		self.fetch()
		doc = self.make(number)
		self.assertEqual(flt(doc.grand_total, 2), 504.87)
		self.assertEqual([flt(x.amount, 2) for x in doc.items], [219.9, 146.75, 49.9])
		self.assertEqual([x.tax_amount for x in doc.taxes], [84.33, 3.99])
		self.assertEqual((doc.items[0].qty, doc.items[0].rate, doc.items[1].qty), (10, 21.99, 1))
		self.assertIn("45.5 m", doc.items[1].item_name)
		self.assertEqual(doc.due_date, getdate(purchases.read(self.get(number).xml)["due"]))
		self.assertEqual(self.get(number).status, "Draft")
		self.fails("made from this invoice already", api.make_purchase_invoice, number)
		doc.submit()
		self.assertEqual((self.get(number).status, self.get(number).purchase_invoice), ("Booked", doc.name))
		doc.cancel()
		self.assertEqual((self.get(number).status, self.get(number).purchase_invoice), ("New", None))
		again = self.make(number)
		self.assertEqual(again.supplier, doc.supplier)
		again.delete()
		self.assertEqual(self.get(number).status, "New")

	def test_unknown_supplier(self):
		number = self.arrive()
		self.fetch()
		self.fails("Choose the supplier", api.make_purchase_invoice, number)

	def test_supplier_with_the_same_name(self):
		number = self.arrive()
		self.fetch()
		supplier = api.make_supplier(number)
		frappe.db.set_value("Supplier", supplier, "tax_id", None)
		self.fails("has this name", api.make_supplier, number)
		self.assertEqual(
			frappe.db.get_value("Purchase Invoice", api.make_purchase_invoice(number, supplier), "supplier"),
			supplier,
		)

	def test_due_date_beats_the_terms_of_the_supplier(self):
		number = self.arrive()
		self.fetch()
		term = {"invoice_portion": 100, "due_date_based_on": "Day(s) after invoice date", "credit_days": 60}
		terms = frappe.get_doc(
			{"doctype": "Payment Terms Template", "template_name": "_KR 60", "terms": [term]}
		)
		frappe.db.set_value("Supplier", api.make_supplier(number), "payment_terms", terms.insert().name)
		self.assertEqual(self.make(number).due_date, getdate(purchases.read(self.get(number).xml)["due"]))

	def test_other_total_is_told(self):
		number = self.arrive(total=505)
		self.fetch()
		frappe.clear_messages()
		self.make(number)
		self.assertIn("invoice in KSeF says", str(frappe.message_log))

	def test_other_currency(self):
		rate = {"from_currency": "EUR", "to_currency": "PLN", "exchange_rate": 4.25, "for_buying": 1}
		frappe.get_doc({"doctype": "Currency Exchange", "date": today(), **rate}).insert()
		number = self.arrive(change={"<KodWaluty>PLN": "<KodWaluty>EUR"})
		self.fetch()
		account = c.make_account("Dostawcy EUR", "Accounts Payable", "Payable", account_currency="EUR")
		doc = self.make(number)
		self.assertEqual((doc.currency, flt(doc.grand_total, 2)), ("EUR", 504.87))
		self.assertEqual(flt(doc.base_grand_total, 2), flt(504.87 * doc.conversion_rate, 2))
		self.assertGreater(doc.conversion_rate, 1)
		self.assertEqual(doc.credit_to, account)
		doc.submit()

	def test_strange_text(self):
		text = "&lt;script&gt;alert(1)&lt;/script&gt; &lt;5 mm &amp; co"
		number = self.arrive(change={"Papier biurowy A4": text})
		self.fetch()
		doc = self.make(number)
		self.assertNotIn("<script", doc.items[0].description + doc.items[0].item_name)
		self.assertIn("5 mm", doc.items[0].description)

	def test_rounding(self):
		small = self.arrive(change={"<P_15>504.87</P_15>": "<P_15>504.90</P_15>"})
		large = self.arrive(change={"<P_15>504.87</P_15>": "<P_15>510</P_15>"})
		self.fetch()
		doc = self.make(small)
		self.assertEqual((flt(doc.grand_total, 2), flt(doc.taxes[-1].tax_amount, 2)), (504.9, 0.03))
		self.assertEqual(flt(self.make(large).grand_total, 2), 504.87)

	def test_simplified_invoice(self):
		"""Only the names of the items and the amounts of the whole invoice."""
		no_amounts = {f"<P_11>{x}</P_11>": "" for x in ("219.90", "146.75", "49.90")}
		no_vat = {"<P_14_1>84.33</P_14_1>": "", "<P_14_2>3.99</P_14_2>": ""}
		usual = self.arrive(change=no_amounts, kind="Upr")
		without_vat = self.arrive(change={**no_amounts, **no_vat}, kind="Upr")
		self.fetch()
		doc = self.make(usual)
		self.assertEqual([(x.qty, flt(x.amount, 2)) for x in doc.items], [(1, 416.55)])
		self.assertIn("Kabel sieciowy", doc.items[0].description)
		self.assertEqual(flt(doc.grand_total, 2), 504.87)
		frappe.clear_messages()
		self.assertEqual(flt(self.make(without_vat).grand_total, 2), 504.87)
		self.assertIn("simplified invoice", str(frappe.message_log))

	def test_prices_with_tax(self):
		number = self.arrive(
			change={
				"<P_11>219.90</P_11>": "<P_11A>270.48</P_11A>",
				"<P_9A>21.99</P_9A>": "<P_9B>27.048</P_9B>",
			}
		)
		self.fetch()
		self.assertEqual(flt(self.make(number).grand_total, 2), 504.87)

	def test_item_of_the_supplier(self):
		number = self.arrive()
		self.fetch()
		supplier = api.make_supplier(number)
		item = frappe.get_doc("Item", c.ITEM)
		item.append("supplier_items", {"supplier": supplier, "supplier_part_no": "PAP-A4"})
		item.save()
		doc = self.make(number)
		self.assertEqual([x.item_code for x in doc.items], [c.ITEM, None, None])
		self.assertEqual(flt(doc.grand_total, 2), 504.87)

	def test_corrections_are_left_to_people(self):
		number = self.arrive(kind="Kor")
		self.fetch()
		self.fails("by hand", api.make_purchase_invoice, number)
		self.assertFalse(api.get_content(number)["can_make"])

	def test_link_and_set_aside_by_hand(self):
		first, second = self.arrive(2), self.arrive(1)
		self.fetch()
		invoice = self.make(first)
		record = self.get(first)
		record.purchase_invoice = None
		record.save()
		self.assertEqual(record.status, "New")
		self.assertFalse(frappe.db.get_value("Purchase Invoice", invoice.name, "ksef_number"))
		record.purchase_invoice = invoice.name
		record.save()
		self.assertEqual(record.status, "Draft")
		self.assertEqual(frappe.db.get_value("Purchase Invoice", invoice.name, "ksef_number"), first)
		self.fails("There is a Purchase Invoice", api.set_aside, first, True)
		api.set_aside(second, True)
		self.assertEqual(self.get(second).status, "Set aside")
		api.set_aside(second, False)
		self.assertEqual(self.get(second).status, "New")

	def test_dangerous_xml(self):
		text = '<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/hostname">]><Faktura><Fa><P_15>1</P_15><FaWiersz><P_7>&x;</P_7></FaWiersz></Fa></Faktura>'
		self.assertEqual(purchases.read(text)["lines"][0]["text"], "")

	def test_permissions(self):
		number = self.arrive()
		self.fetch()
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		for action in (api.get_content, api.make_purchase_invoice, api.make_supplier, api.download_purchase):
			self.assertRaises(frappe.PermissionError, action, number)
