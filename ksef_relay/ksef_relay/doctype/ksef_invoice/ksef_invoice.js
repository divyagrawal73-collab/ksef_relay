frappe.ui.form.on("KSeF Invoice", {
	refresh(frm) {
		frm.disable_save();
		const colors = { Accepted: "green", Rejected: "red", "Not ready": "red", Cancelled: "gray" };
		frm.page.set_indicator(__(frm.doc.status), colors[frm.doc.status] || "orange");
		const open = (what) =>
			window.open(
				`/api/method/ksef_relay.ksef_relay.doctype.ksef_invoice.ksef_invoice.download?${new URLSearchParams({
					name: frm.docname,
					what,
				})}`
			);
		if (frm.doc.xml) frm.add_custom_button(__("Download XML"), () => open("invoice"));
		if (frm.doc.receipt) frm.add_custom_button(__("Download receipt (UPO)"), () => open("receipt"));
		if (frm.doc.link) {
			frm.add_custom_button(__("Look it up in KSeF"), () => window.open(frm.doc.link, "_blank", "noopener"));
		}
	},
});
