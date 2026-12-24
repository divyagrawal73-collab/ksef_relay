"""Brings the invoices of suppliers from KSeF, and makes drafts of Purchase Invoices from them."""

import base64
from datetime import datetime, timedelta, timezone

import frappe
from erpnext.accounts.party import get_party_account
from frappe import _
from frappe.utils import escape_html, flt, get_datetime, getdate, now_datetime, today
from lxml import etree

from ksef_relay import nip as numbers
from ksef_relay.client import KsefError, KsefUnavailable, parse_time, sha256
from ksef_relay.invoice import UNITS

PAGE = 250
# KSeF allows 16 downloads a minute and 64 an hour. The rest comes with the next rounds.
DOWNLOADS = 15
WINDOW = timedelta(days=90)  # KSeF allows 100
READABLE = ("Vat", "Upr")


# ---------------------------------------------------------------- fetching


def fetch_soon(connection: str) -> None:
	frappe.enqueue(
		"ksef_relay.purchases.fetch",
		queue="long",
		timeout=900,
		job_id=f"ksef_relay_purchases_{connection}",
		deduplicate=True,
		connection=connection,
	)


def fetch_all() -> None:
	"""Every 20 minutes. KSeF asks for at least 15 between two rounds."""
	for name in frappe.get_all("KSeF Connection", {"enabled": 1, "fetch_purchases": 1}, pluck="name"):
		fetch_soon(name)


def fetch(connection: str) -> None:
	from ksef_relay import sending

	con = frappe.get_doc("KSeF Connection", connection)
	if con.hold_until and get_datetime(con.hold_until) > now_datetime():
		return
	if con.environment == "Test" and not con.get_password("token", raise_exception=False):
		return
	try:
		client = sending.sign_in(con)
		list_new(con, client)
		problem = download_missing(con, client)
	except KsefUnavailable:
		return  # the next round goes on from here
	except (KsefError, frappe.AuthenticationError) as e:
		problem = str(e)
	except Exception as e:
		# Our own mistake. Without this nobody would notice that nothing arrives any more.
		frappe.db.rollback()
		frappe.log_error(title="KSeF Relay: fetching the invoices of suppliers")
		problem = f"{type(e).__name__}: {e}"
	note(con, purchase_problem=problem)


def note(con, **values) -> None:
	con.update(values)
	frappe.db.set_value("KSeF Connection", con.name, values, update_modified=False)
	frappe.db.commit()  # nosemgrep


def list_new(con, client) -> None:
	now = datetime.now(timezone.utc)
	if con.purchases_until:
		start = parse_time(con.purchases_until)
	else:
		start = datetime.combine(getdate(con.start_date), datetime.min.time(), timezone.utc) - timedelta(
			days=1
		)  # the day begins earlier in Poland
	while start < now:
		end = start + WINDOW
		complete_until, more = list_window(con, client, start, end if end < now else None)
		if not complete_until or complete_until <= start:
			return
		start = complete_until
		note(con, purchases_until=start.isoformat())
		if end >= now and not more:
			return


def list_window(con, client, start, end) -> tuple[datetime | None, bool]:
	"""Returns the moment up to which nothing can be missing any more, and if KSeF cut the list off there."""
	dates = {
		"dateType": "PermanentStorage",
		"from": start.isoformat(),
		"restrictToPermanentStorageHwmDate": True,
	}
	if end:
		dates["to"] = end.isoformat()
	page = 0
	while True:
		answer = client.call(
			"POST",
			f"/invoices/query/metadata?sortOrder=Asc&pageSize={PAGE}&pageOffset={page}",
			{"subjectType": "Subject2", "dateRange": dates},
		)
		for found in answer["invoices"]:
			add(con, found)
		frappe.db.commit()  # nosemgrep
		if answer.get("isTruncated") and answer["invoices"]:
			# Too many for one search. Look again from the last one we saw.
			return parse_time(answer["invoices"][-1]["permanentStorageDate"]), True
		if not answer.get("hasMore"):
			known = answer.get("permanentStorageHwmDate")
			known = parse_time(known) if known else None
			return (min(known, end) if known and end else known or end), False
		page += 1


def add(con, found: dict) -> None:
	if frappe.db.exists("KSeF Purchase", found["ksefNumber"]):
		return
	frappe.get_doc(
		{
			"doctype": "KSeF Purchase",
			"ksef_number": found["ksefNumber"],
			"connection": con.name,
			"environment": con.environment,
			"seller": (found["seller"].get("name") or "")[:140],
			"seller_nip": found["seller"].get("nip"),
			"bill_no": found["invoiceNumber"][:140],
			"bill_date": found["issueDate"][:10],
			"kind": found["invoiceType"],
			"currency": found["currency"] if frappe.db.exists("Currency", found["currency"]) else None,
			"net": found["netAmount"],
			"total": found["grossAmount"],
			"digest": found["invoiceHash"],
		}
	).insert(ignore_permissions=True)


def download_missing(con, client) -> str | None:
	"""Goes on after a file that cannot be had, and tries that one again after all others."""
	problem = None
	names = frappe.get_all(
		"KSeF Purchase",
		{"connection": con.name, "environment": con.environment, "xml": ("is", "not set")},
		pluck="name",
		order_by="modified asc",
		limit=DOWNLOADS,
	)
	for name in names:
		try:
			xml = client.download(name)
			if base64.b64encode(sha256(xml)).decode() != frappe.db.get_value("KSeF Purchase", name, "digest"):
				raise KsefError("The file differs from its digest")
			text = xml.decode()
		except (KsefError, UnicodeDecodeError) as e:
			if getattr(e, "code", 0) in (401, 403):
				raise
			problem = f"{name}: {e}"
			text = None
		frappe.db.set_value("KSeF Purchase", name, "xml", text)  # also changes "modified"
		frappe.db.commit()  # nosemgrep
	return problem


# ---------------------------------------------------------------- reading


def read(xml: str) -> dict | None:
	"""What a person wants to see. None if it is not an invoice of the usual kind."""
	parser = etree.XMLParser(resolve_entities=False, no_network=True)
	root = etree.fromstring(xml.encode(), parser)
	for node in root.iter(etree.Element):
		node.tag = etree.QName(node).localname
	body = root.find("Fa")
	if body is None:
		return None

	def amount(node, tag):
		return flt(node.findtext(tag))

	lines = []
	for row in body.iterfind("FaWiersz"):
		rate = row.findtext("P_12") or ""
		net = amount(row, "P_11")
		if row.find("P_11") is None and row.find("P_11A") is not None:
			net = flt(amount(row, "P_11A") / (1 + flt(rate) / 100 if rate.isdigit() else 1), 2)
		lines.append(
			{
				"text": row.findtext("P_7") or "",
				"code": row.findtext("Indeks") or "",
				"gtin": row.findtext("GTIN") or "",
				"quantity": amount(row, "P_8B"),
				"unit": row.findtext("P_8A") or "",
				"net": net,
				"rate": rate,
			}
		)
	names = {1: "23%", 2: "8%", 3: "5%", 4: "4%", 5: "OSS"}
	taxes = [(f"VAT {names[i]}", amount(body, f"P_14_{i}")) for i in names if amount(body, f"P_14_{i}")]
	return {
		"lines": lines,
		"taxes": taxes,
		"total": amount(body, "P_15"),
		"due": max((x.text for x in body.iterfind("Platnosc/TerminPlatnosci/Termin")), default=None),
		"bank": body.findtext("Platnosc/RachunekBankowy/NrRB"),
		"order": body.findtext("WarunkiTransakcji/Zamowienia/NrZamowienia"),
		"split_payment": body.findtext("Adnotacje/P_18A") == "1",
		"address": [x.text for x in root.iterfind("Podmiot1/Adres/*") if x.tag in ("AdresL1", "AdresL2")],
	}


def find_supplier(nip: str | None) -> str | None:
	if not nip:
		return None
	for name, tax_id in frappe.get_all(
		"Supplier", {"tax_id": ("is", "set"), "disabled": 0}, ["name", "tax_id"], as_list=True
	):
		if numbers.read_nip(tax_id) == nip:
			return name
	return None


def find_item(line: dict, supplier: str | None) -> str | None:
	if line["gtin"] and (item := frappe.db.get_value("Item Barcode", {"barcode": line["gtin"]}, "parent")):
		return item
	if not line["code"] or not supplier:
		return None
	return frappe.db.get_value(
		"Item Supplier", {"supplier": supplier, "supplier_part_no": line["code"]}, "parent"
	)


# ---------------------------------------------------------------- booking


def make_draft(record, supplier: str | None = None):
	"""Saved, because the form of a new Purchase Invoice would work out another due date."""
	con = frappe.get_doc("KSeF Connection", record.connection)
	if record.purchase_invoice:
		frappe.throw(_("{0} was made from this invoice already.").format(record.purchase_invoice))
	if record.kind not in READABLE:
		frappe.throw(_("Enter corrections, advance and settlement invoices by hand and link them here."))
	content = record.xml and read(record.xml)
	if not content:
		frappe.throw(_("The content of this invoice is not here yet, or cannot be read."))
	supplier = supplier or find_supplier(record.seller_nip)
	if not supplier:
		frappe.throw(_("Choose the supplier first."))
	if not frappe.get_cached_value("Company", con.company, "default_expense_account"):
		frappe.throw(
			_("Choose a Default Cost of Goods Sold Account in the company {0} first.").format(con.company)
		)
	doc = frappe.new_doc("Purchase Invoice")
	doc.update(
		{
			"company": con.company,
			"supplier": supplier,
			"bill_no": record.bill_no,
			"bill_date": record.bill_date,
			"posting_date": today(),
			"currency": record.currency,
			"ksef_number": record.name,
			"disable_rounded_total": 1,
		}
	)
	if content["due"] and getdate(content["due"]) >= getdate(today()):
		doc.update({"due_date": content["due"], "ignore_default_payment_terms_template": 1})
	doc.credit_to = find_payable_account(con.company, supplier, record.currency)
	for line in get_rows(content):
		doc.append("items", make_row(line, find_item(line, supplier), con.company))
	for description, amount in content["taxes"]:
		if con.purchase_tax_account:
			add_amount(doc, con.purchase_tax_account, description, amount)
	round_off = frappe.get_cached_value("Company", con.company, "round_off_account")
	if round_off and (rest := get_rounding(content)):
		add_amount(doc, round_off, _("Rounding"), rest)
	if record.kind == "Upr" and not content["taxes"]:
		frappe.msgprint(
			_("This simplified invoice does not say how much VAT it holds. Enter the VAT yourself.")
		)
	return doc.insert()


def find_payable_account(company: str, supplier: str, currency: str) -> str | None:
	"""ERPNext wants an account in the currency of the invoice, but does not look for one."""
	usual = get_party_account("Supplier", supplier, company)
	if usual and frappe.get_cached_value("Account", usual, "account_currency") == currency:
		return usual
	filters = {"company": company, "account_type": "Payable", "is_group": 0, "disabled": 0}
	return frappe.db.get_value("Account", {**filters, "account_currency": currency}) or usual


def add_amount(doc, account: str, description: str, amount: float) -> None:
	doc.append(
		"taxes",
		{
			"category": "Total",
			"add_deduct_tax": "Add",
			"charge_type": "Actual",
			"account_head": account,
			"description": description,
			"tax_amount": amount,
			"cost_center": frappe.get_cached_value("Company", doc.company, "cost_center"),
		},
	)


def get_net(content: dict) -> float:
	return flt(content["total"] - sum(amount for _name, amount in content["taxes"]), 2)


def get_rows(content: dict) -> list[dict]:
	"""Simplified invoices name what was sold, but the only amounts are those of the whole invoice."""
	lines = content["lines"]
	if any(x["net"] for x in lines) or not content["total"]:
		return lines
	text = ", ".join(x["text"] for x in lines if x["text"])
	return [
		{"text": text, "code": "", "gtin": "", "quantity": 1, "unit": "", "net": get_net(content), "rate": ""}
	]


def get_rounding(content: dict) -> float:
	"""Some programs round each row, others the whole invoice. A bigger difference is left for a person."""
	rows = get_rows(content)
	rest = flt(get_net(content) - sum(x["net"] for x in rows), 2)
	return rest if abs(rest) <= 0.01 * (len(rows) + 1) else 0


def make_row(line: dict, item: str | None, company: str) -> dict:
	quantity, net = line["quantity"] or 1, line["net"]
	price = flt(net / quantity, 2)
	text = line["text"]
	if flt(price * quantity, 2) != net:
		# The price has more digits than ERPNext keeps. The amount matters more than the quantity.
		text = f"{text} ({quantity:g} {line['unit']})"
		quantity, price = 1, net
	units = {ours: name for name, ours in UNITS.items() if frappe.db.exists("UOM", name)}
	unit = units.get(line["unit"].lower().rstrip(".") + ".") or units.get(line["unit"].lower())
	if not unit:
		unit = line["unit"] if line["unit"] and frappe.db.exists("UOM", line["unit"]) else "Nos"
	return {
		"item_code": item,
		"item_name": text[:140] or "-",
		"description": escape_html(text) or "-",
		"qty": quantity,
		"rate": price,
		"uom": unit,
		"conversion_factor": 1,
		"expense_account": frappe.get_cached_value("Company", company, "default_expense_account"),
		"cost_center": frappe.get_cached_value("Company", company, "cost_center"),
	}


# ---------------------------------------------------------------- what happens to a Purchase Invoice


def on_change(doc, method=None):
	"""Keeps the record in step with the Purchase Invoice that was made from it."""
	number = doc.get("ksef_number")
	if not number or not frappe.db.exists("KSeF Purchase", number):
		return
	gone = method == "on_trash" or doc.docstatus == 2
	holder = frappe.db.get_value("KSeF Purchase", number, "purchase_invoice")
	if gone and holder == doc.name:
		values = {"purchase_invoice": None, "status": "New"}
	elif not gone and holder in (None, "", doc.name):
		values = {"purchase_invoice": doc.name, "status": "Booked" if doc.docstatus == 1 else "Draft"}
	elif not gone:
		frappe.throw(_("{0} was made from this invoice already.").format(holder))
	else:
		return
	frappe.db.set_value("KSeF Purchase", number, values)
	if method == "on_update" and doc.docstatus == 0:
		compare(doc, frappe.db.get_value("KSeF Purchase", number, "total"))


def compare(doc, total) -> None:
	"""Rounding in somebody else's program, or a changed row. A person has to decide."""
	if abs(flt(doc.grand_total) - flt(total)) >= 0.005:
		frappe.msgprint(
			_("The total here is {0}, but the invoice in KSeF says {1}.").format(
				frappe.format_value(doc.grand_total, currency=doc.currency, df={"fieldtype": "Currency"}),
				frappe.format_value(total, currency=doc.currency, df={"fieldtype": "Currency"}),
			),
			indicator="orange",
			alert=True,
		)
