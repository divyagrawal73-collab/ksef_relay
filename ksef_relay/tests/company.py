"""A Polish company with customers, items and taxes for the tests."""

import frappe
from frappe.utils import add_days, getdate, today

COMPANY = "KSeF Relay Test"
CUSTOMERS = {
	"_KR Klient Kraków": ("Poland", "PL 526-025-02-74", "Company"),
	"_KR Kunde Berlin": ("Germany", "DE123456788", "Company"),
	"_KR Client Boston": ("United States", "12-3456789", "Company"),
	"_KR Osoba Prywatna": ("Poland", None, "Individual"),
	"_KR Bez Numeru": ("Poland", None, "Company"),
	"_KR Klient w Euro": ("Poland", "5260250274", "Company"),
}
POLISH, GERMAN, AMERICAN, PERSON, NO_NUMBER, IN_EURO = CUSTOMERS
ITEM = "_KR Usługa"


def ensure(doctype, name, **values):
	if not frappe.db.exists(doctype, name):
		frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True)
	return name


def set_up_erpnext():
	"""A new site has no units, territories and the like until somebody went through the setup."""
	if frappe.db.count("Company"):
		return
	from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

	setup_complete(
		{
			"currency": "PLN",
			"full_name": "Test User",
			"company_name": "First Company",
			"company_abbr": "FC",
			"timezone": "Europe/Warsaw",
			"country": "Poland",
			"fy_start_date": f"{getdate().year}-01-01",
			"fy_end_date": f"{getdate().year}-12-31",
			"language": "English",
			"email": "test@example.com",
			"password": "test",
			"chart_of_accounts": "Standard",
		}
	)
	frappe.set_user("Administrator")


def find_account(name):
	return frappe.db.get_value("Account", {"company": COMPANY, "account_name": name, "is_group": 0})


def make_account(name, parent, account_type, **more):
	if not find_account(name):
		parent = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_name": ["like", f"{parent}%"], "is_group": 1}
		)
		values = {
			"account_name": name,
			"company": COMPANY,
			"parent_account": parent,
			"account_type": account_type,
		}
		frappe.get_doc({"doctype": "Account", **values, **more}).insert()
	return find_account(name)


def make_address(kind, name, country):
	ensure(
		"Address",
		f"{name}-Billing",
		address_title=name,
		address_type="Billing",
		address_line1="ul. Długa 5",
		city="Kraków",
		pincode="30-001",
		country=country,
		is_primary_address=1,
		is_your_company_address=int(kind == "Company"),
		links=[{"link_doctype": kind, "link_name": name}],
	)


def make_company():
	set_up_erpnext()
	covered = frappe.get_all(
		"Fiscal Year", {"year_start_date": ("<=", today()), "year_end_date": (">=", today())}, limit=1
	)
	if not covered:
		year = getdate().year
		dates = {"year_start_date": f"{year}-01-01", "year_end_date": f"{year}-12-31"}
		frappe.get_doc({"doctype": "Fiscal Year", "year": f"KR {year}", **dates}).insert()
	ensure("Company", COMPANY, company_name=COMPANY, abbr="KRT", default_currency="PLN", country="Poland")
	make_address("Company", COMPANY, "Poland")
	groups = {
		d: frappe.db.get_value(d, {"is_group": 0}) for d in ("Customer Group", "Item Group", "Territory")
	}
	for name, (country, number, kind) in CUSTOMERS.items():
		ensure(
			"Customer",
			name,
			customer_name=name,
			customer_type=kind,
			tax_id=number,
			customer_group=groups["Customer Group"],
			territory=groups["Territory"],
		)
		make_address("Customer", name, country)
	ensure("Item", ITEM, item_code=ITEM, item_group=groups["Item Group"], stock_uom="Nos", is_stock_item=0)
	for rate in (23, 8, 5):
		make_account(f"VAT należny {rate}%", "Duties and Taxes", "Tax")
	make_account("Klienci EUR", "Accounts Receivable", "Receivable", account_currency="EUR")
	for title, rate, code, basis in (
		("KR 8%", 8, None, None),
		("KR 5%", 5, None, None),
		("KR zw", 0, "zw", "art. 43 ust. 1 pkt 26 ustawy o VAT"),
	):
		if not frappe.db.exists("Item Tax Template", {"title": title, "company": COMPANY}):
			frappe.get_doc(
				{
					"doctype": "Item Tax Template",
					"title": title,
					"company": COMPANY,
					"ksef_vat_code": code,
					"ksef_legal_basis": basis,
					"taxes": [
						{"tax_type": find_account(f"VAT należny {r}%"), "tax_rate": r if r == rate else 0}
						for r in (23, 8, 5)
					],
				}
			).insert()


def item_tax(title):
	return frappe.db.get_value("Item Tax Template", {"title": title, "company": COMPANY})


def make_invoice(customer=POLISH, items=None, rates=(23,), submit=True, **values):
	"""items: (quantity, price, item tax template)"""
	company = frappe.get_cached_doc("Company", COMPANY)
	doc = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": COMPANY,
			"customer": customer,
			"set_posting_time": 1,
			"posting_date": today(),
			"due_date": add_days(values.get("posting_date") or today(), 14),
			"company_address": f"{COMPANY}-Billing",
			"disable_rounded_total": 1,
			"currency": "PLN",
			"conversion_rate": 1,
			"selling_price_list": "Standard Selling",
			"plc_conversion_rate": 1,
			"ignore_pricing_rule": 1,
			"items": [
				{
					"item_code": ITEM,
					"qty": quantity,
					"rate": price,
					"item_tax_template": tax and item_tax(tax),
					"income_account": company.default_income_account,
					"cost_center": company.cost_center,
				}
				for quantity, price, tax in items or [(2, 100, None)]
			],
			"taxes": [
				{
					"charge_type": "On Net Total",
					"account_head": find_account(f"VAT należny {rate}%"),
					"description": f"VAT {rate}%",
					"rate": rate if len(rates) == 1 or rate == 23 else 0,
					"cost_center": company.cost_center,
				}
				for rate in rates
			],
			**values,
		}
	).insert()
	return doc.submit() if submit else doc
