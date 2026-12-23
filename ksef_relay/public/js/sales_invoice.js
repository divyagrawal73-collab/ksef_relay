frappe.ui.form.on("Sales Invoice", {
	setup(frm) {
		frappe.realtime.on("ksef_relay", ({ name }) => {
			if (name === frm.docname && !frm.is_dirty()) frm.reload_doc();
		});
	},

	async refresh(frm) {
		if (!frm.fields_dict.ksef_print) return;
		// The options of this field are for the print. The form fills the place by itself.
		const show = (content) => frm.set_df_property("ksef_print", "options", content);
		show("<div></div>");
		if (frm.is_new() || !(frappe.boot.ksef_companies || []).includes(frm.doc.company)) return;
		const name = frm.docname;
		const { message } = await frappe.call({
			method: "ksef_relay.api.get_record",
			type: "GET",
			args: { sales_invoice: name },
		});
		if (frm.docname !== name || !message) return;
		const { record, qr, can_send, environment, problem } = message;
		const box = $("<div>");
		const wait = record && ["Waiting", "Sending"].includes(record.status);
		if (record?.message) $("<p>").addClass("small").css("white-space", "pre-line").text(record.message).appendTo(box);
		if (wait && problem) $("<p>").addClass("small text-danger").text(problem).appendTo(box);
		if (qr) box.append(qr); // made by our own server code, which escapes its values
		if (record) {
			$("<p>")
				.addClass("small mt-2")
				.append($("<a>").attr("href", `/app/ksef-invoice/${encodeURIComponent(record.name)}`).text(__("Details, XML and receipt")))
				.appendTo(box);
			if (["Rejected", "Not ready"].includes(record.status)) {
				frm.dashboard.add_comment(
					frappe.utils.escape_html(`${__("KSeF does not have this invoice.")} ${record.message || ""}`),
					"red",
					true
				);
			}
		}
		show(box.prop("outerHTML"));
		if (can_send) {
			const label = environment === "Production" ? __("Send to KSeF") : __("Send to KSeF ({0})", [__(environment)]);
			frm.add_custom_button(label, async () => {
				await frappe.call({ method: "ksef_relay.api.send", args: { sales_invoice: name }, freeze: true });
				frm.reload_doc();
			});
		}
		if (frm.doc.docstatus === 0 && environment) {
			frm.add_custom_button(__("Check for KSeF"), async () => {
				if (frm.is_dirty()) await frm.save();
				const { message: problems } = await frappe.call({
					method: "ksef_relay.api.check",
					type: "GET",
					args: { sales_invoice: name },
				});
				frappe.msgprint({
					title: problems.length ? __("KSeF would not take this invoice") : __("Ready for KSeF"),
					message: problems.length
						? problems.map((x) => frappe.utils.escape_html(x)).join("<br><br>")
						: __("The invoice fits the official format."),
					indicator: problems.length ? "red" : "green",
				});
			});
		}
	},
});
