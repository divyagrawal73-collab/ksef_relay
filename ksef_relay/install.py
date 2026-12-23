import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

CODES = "\n0 KR\n0 WDT\n0 EX\nzw\nnp I\nnp II\noo"
STATUS = "\nWaiting\nSending\nAccepted\nRejected\nNot ready\nNot needed\nCancelled"
CODE_HELP = (
	"Why there is no VAT. 0 KR: 0% in Poland, 0 WDT: goods to another EU country, 0 EX: export, "
	"zw: exempt, np I: outside Poland, np II: services to a business in the EU, oo: reverse charge"
)
OURS = "eval:(frappe.boot.ksef_companies || []).includes(doc.company)"


def field(fieldname, fieldtype, label, **more):
	return {
		"fieldname": fieldname,
		"fieldtype": fieldtype,
		"label": label,
		"print_hide": 1,
		"translatable": 0,
		**more,
	}


def codes(after, **more):
	return [
		field(
			"ksef_vat_code",
			"Select",
			"KSeF VAT code",
			options=CODES,
			insert_after=after,
			description=CODE_HELP,
			**more,
		),
		field(
			"ksef_legal_basis",
			"Data",
			"Legal basis of the exemption",
			insert_after="ksef_vat_code",
			depends_on="eval:doc.ksef_vat_code == 'zw'",
			description="For example: art. 43 ust. 1 pkt 26 ustawy o VAT",
			**more,
		),
	]


FIELDS = {
	"Item Tax Template": codes("company"),
	"Sales Taxes and Charges Template": codes("company"),
	"Purchase Invoice": [
		field("ksef_number", "Data", "KSeF number", insert_after="bill_date", read_only=1, no_copy=1),
	],
	"Sales Invoice": [
		field(
			"ksef_section",
			"Section Break",
			"KSeF",
			insert_after="product_bundle_help",
			depends_on=OURS,
		),
		*codes("ksef_section"),
		field(
			"ksef_delivery_date",
			"Date",
			"Date of delivery or service",
			insert_after="ksef_legal_basis",
			no_copy=1,
			description="If it is not the date of the invoice",
		),
		field(
			"ksef_reason",
			"Data",
			"Reason for the correction",
			insert_after="ksef_delivery_date",
			no_copy=1,
			depends_on="eval:doc.is_return || doc.is_debit_note",
		),
		field(
			"ksef_split_payment",
			"Check",
			"Split payment (mechanizm podzielonej płatności)",
			insert_after="ksef_reason",
		),
		field(
			"ksef_reverse_charge",
			"Check",
			"The buyer accounts for the VAT (odwrotne obciążenie)",
			insert_after="ksef_split_payment",
			description="Set by itself for np II and oo",
		),
		field("ksef_column", "Column Break", "", insert_after="ksef_reverse_charge"),
		field(
			"ksef_status",
			"Select",
			"KSeF status",
			options=STATUS,
			insert_after="ksef_column",
			read_only=1,
			no_copy=1,
			allow_on_submit=1,
			in_standard_filter=1,
		),
		field(
			"ksef_number",
			"Data",
			"KSeF number",
			insert_after="ksef_status",
			read_only=1,
			no_copy=1,
			allow_on_submit=1,
		),
		field(
			"ksef_print", "HTML", "", insert_after="ksef_number", options="{{ ksef_qr(doc) }}", print_hide=0
		),
	],
}


def after_install():
	create_custom_fields(FIELDS)


def before_uninstall():
	for doctype, fields in FIELDS.items():
		for x in fields:
			name = f"{doctype}-{x['fieldname']}"
			frappe.delete_doc("Custom Field", name, ignore_missing=True, ignore_permissions=True, force=True)


def add_to_boot(bootinfo):
	bootinfo.ksef_companies = frappe.get_all("KSeF Connection", pluck="name")


def has_app_permission() -> bool:
	return bool({"System Manager", "Accounts Manager", "Accounts User"} & set(frappe.get_roles()))
