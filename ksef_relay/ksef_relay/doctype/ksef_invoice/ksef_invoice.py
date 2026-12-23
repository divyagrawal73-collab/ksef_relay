import frappe
from frappe.model.document import Document


class KSeFInvoice(Document):
	pass


@frappe.whitelist(methods=["GET"])
def download(name: str, what: str) -> None:
	"""The file that KSeF got, or its receipt."""
	doc = frappe.get_doc("KSeF Invoice", name)
	doc.check_permission("read")
	content = doc.receipt if what == "receipt" else doc.xml
	if not content:
		raise frappe.DoesNotExistError
	kind = "UPO" if what == "receipt" else "FA3"
	frappe.local.response.filename = f"{kind}-{(doc.ksef_number or doc.name).replace('/', '-')}.xml"
	frappe.local.response.filecontent = content.encode()
	frappe.local.response.type = "download"
