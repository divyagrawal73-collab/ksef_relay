"""The QR code for printed invoices. In a print format: {{ ksef_qr(doc) }}"""

import base64
import io

import frappe
import pyqrcode
from frappe.utils import escape_html


def ksef_qr(doc) -> str:
	"""The code and the KSeF number, or nothing while KSeF does not have the invoice."""
	if doc.get("doctype") != "Sales Invoice" or not doc.get("name"):
		return ""
	record = frappe.db.get_value(
		"KSeF Invoice",
		{"sales_invoice": doc.name, "status": "Accepted"},
		["link", "ksef_number", "environment"],
		as_dict=True,
	)
	if not record or not record.link:
		return ""
	test = (
		""
		if record.environment == "Production"
		else f"<div><b>{escape_html(record.environment.upper())}</b></div>"
	)
	return (
		'<div class="ksef-qr" style="display: inline-block; text-align: center; font-size: 8pt; page-break-inside: avoid;">'
		f'<a href="{escape_html(record.link)}"><img src="{make_image(record.link)}" alt="KSeF" style="width: 32mm; height: 32mm;"></a>'
		f"<div>{escape_html(record.ksef_number)}</div>{test}</div>"
	)


def make_image(link: str) -> str:
	picture = io.BytesIO()
	pyqrcode.create(link, error="M").svg(picture, scale=4, quiet_zone=4, background="#fff")
	return "data:image/svg+xml;base64," + base64.b64encode(picture.getvalue()).decode()
