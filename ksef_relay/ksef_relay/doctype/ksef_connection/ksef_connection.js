const call = (frm, method, args = {}, type = "POST") =>
	frappe
		.call({ method: `ksef_relay.api.${method}`, type, args: { connection: frm.docname, ...args }, freeze: type === "POST" })
		.then((r) => r.message);

const read_file = (file) =>
	new Promise((resolve, reject) => {
		const reader = new FileReader();
		reader.onload = () => resolve(reader.result);
		reader.onerror = reject;
		reader.readAsText(file);
	});

frappe.ui.form.on("KSeF Connection", {
	setup(frm) {
		frm.set_query("bank_account", () => ({ filters: { is_company_account: 1, company: frm.doc.company } }));
	},

	refresh(frm) {
		frm.trigger("show_setup");
		if (frm.is_new()) return;
		frm.add_custom_button(__("Invoices"), () =>
			frappe.set_route("List", "KSeF Invoice", { connection: frm.docname })
		);
		frm.trigger("show_overview");
	},

	environment(frm) {
		// Each system of KSeF has its own companies and tokens.
		frm.set_value({ nip: "", token: "" });
		frm.trigger("show_setup");
	},
	sign_in_with: (frm) => frm.trigger("show_setup"),

	show_setup(frm) {
		const field = frm.fields_dict.setup_html.$wrapper.empty().addClass("mb-4");
		const text = (message) => $("<p>").text(message).appendTo(field);
		const button = (label, action, kind = "primary") =>
			$(`<button class="btn btn-${kind} btn-sm mr-2 mb-2">`).text(label).appendTo(field).on("click", action);
		const test = frm.doc.environment === "Test";

		if (test) {
			text(
				__(
					"The test system is open to everybody. KSeF Relay makes up a company there, so you need nothing. Before sending, it replaces the names, addresses, tax numbers and items of your invoices. Dates, numbers and amounts stay."
				)
			);
		} else if (frm.doc.sign_in_with === "Certificate") {
			text(
				__(
					"Make a certificate of the type “Authentication” in the taxpayer application of KSeF. It lasts up to two years."
				)
			);
			button(__("Choose certificate and key"), () => frm.trigger("ask_certificate"), "default");
		} else {
			text(__("A token lasts 90 days unless you choose a longer time, up to a year. A certificate lasts longer."));
		}
		button(test ? __("Connect to the test system") : __("Test the connection"), async () => {
			if (frm.is_dirty() || frm.is_new()) await frm.save();
			const answer = await call(frm, "connect");
			await frm.reload_doc();
			if (answer.ok) {
				frappe.show_alert({ message: __("KSeF let us in"), indicator: "green" });
			} else {
				frappe.msgprint({
					title: __("KSeF did not let us in"),
					message: frappe.utils.escape_html(answer.message),
					indicator: "red",
				});
			}
		});
	},

	ask_certificate(frm) {
		const picker = (id, label, accept) =>
			`<div class="form-group"><label for="${id}">${label}</label><input type="file" id="${id}" accept="${accept}" class="d-block"></div>`;
		const dialog = new frappe.ui.Dialog({
			title: __("Certificate"),
			fields: [
				{
					fieldname: "files",
					fieldtype: "HTML",
					options:
						picker("ksef-certificate", __("Certificate (.crt)"), ".crt,.pem,.cer") +
						picker("ksef-key", __("Key (.key)"), ".key,.pem"),
				},
				{ fieldname: "password", fieldtype: "Password", label: __("Password of the key") },
			],
			primary_action_label: __("Save"),
			async primary_action({ password }) {
				const [certificate, key] = ["#ksef-certificate", "#ksef-key"].map((x) => dialog.$wrapper.find(x)[0].files[0]);
				if (!certificate || !key) {
					frappe.msgprint(__("Choose both files."));
					return;
				}
				if (frm.is_dirty() || frm.is_new()) await frm.save();
				await call(frm, "set_certificate", {
					certificate: await read_file(certificate),
					key: await read_file(key),
					password,
				});
				dialog.hide();
				frm.reload_doc();
			},
		});
		// The browser must not offer to save this one.
		dialog.fields_dict.password.$input.attr("autocomplete", "new-password");
		dialog.show();
	},

	async show_overview(frm) {
		const { counts, missing } = await call(frm, "get_overview", {}, "GET");
		const [, doctype, name] = frappe.get_route();
		if (doctype !== frm.doctype || name !== frm.docname) return;
		const failed = (counts.Rejected || 0) + (counts["Not ready"] || 0);
		const waiting = (counts.Waiting || 0) + (counts.Sending || 0);
		const parts = [__("{0} in KSeF", [counts.Accepted || 0])];
		if (waiting) parts.push(__("{0} waiting", [waiting]));
		if (failed) parts.push(__("{0} need attention", [failed]));
		if (missing) parts.push(__("{0} not sent", [missing]));
		frm.dashboard.clear_headline();
		frm.dashboard.set_headline(
			frappe.utils.escape_html(`${__("Invoices")}: ${parts.join(", ")}`),
			failed ? "red" : "blue"
		);
		if (missing && frm.doc.enabled && frm.perm[0].write) {
			frm.add_custom_button(__("Send earlier invoices ({0})", [missing]), () =>
				frappe.confirm(
					__("Send all {0} invoices since {1} that KSeF does not have yet?", [
						missing,
						frappe.datetime.str_to_user(frm.doc.start_date),
					]),
					async () => {
						await call(frm, "queue_missing");
						frappe.show_alert({ message: __("They go out in the background"), indicator: "blue" });
						frm.remove_custom_button(__("Send earlier invoices ({0})", [missing]));
					}
				)
			);
		}
	},
});
