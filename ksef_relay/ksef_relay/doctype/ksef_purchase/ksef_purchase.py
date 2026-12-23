import frappe
from frappe import _
from frappe.model.document import Document


class KSeFPurchase(Document):
	def validate(self):
		"""The only thing people change here is the link to a Purchase Invoice they entered by hand."""
		if not self.has_value_changed("purchase_invoice"):
			return
		if not self.purchase_invoice:
			self.status = "New"
			return
		company, docstatus = frappe.db.get_value(
			"Purchase Invoice", self.purchase_invoice, ["company", "docstatus"]
		)
		if company != frappe.db.get_value("KSeF Connection", self.connection, "company") or docstatus == 2:
			frappe.throw(_("Choose a Purchase Invoice of this company that is not cancelled."))
		self.status = "Booked" if docstatus == 1 else "Draft"

	def on_update(self):
		before = self.get_doc_before_save()
		if before and before.purchase_invoice and before.purchase_invoice != self.purchase_invoice:
			frappe.db.set_value("Purchase Invoice", before.purchase_invoice, "ksef_number", None)
		if self.purchase_invoice and self.has_value_changed("purchase_invoice"):
			frappe.db.set_value("Purchase Invoice", self.purchase_invoice, "ksef_number", self.name)
