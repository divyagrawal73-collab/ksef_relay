const call = (method, name, args = {}, type = "POST") =>
	frappe
		.call({ method: `ksef_relay.api.${method}`, type, args: { name, ...args }, freeze: type === "POST" })
		.then((r) => r.message);

const show_content = (frm, content, has_file) => {
	const field = frm.fields_dict.content_html.$wrapper.empty();
	const text = (message) => $("<p>").addClass("text-muted").text(message).appendTo(field);
	if (!content) {
		text(
			has_file
				? __("This invoice has another format. Download the XML to read it.")
				: __("The content comes with one of the next rounds. KSeF allows 64 downloads an hour.")
		);
		return;
	}
	const money = (value) => format_currency(value, frm.doc.currency);
	const table = $('<table class="table table-bordered small">').appendTo(field);
	const add = (cells, tag = "td") => {
		const row = $("<tr>").appendTo(table);
		cells.forEach((cell, i) => $(`<${tag}>`).addClass(i ? "text-right" : "").text(cell).appendTo(row));
	};
	add([__("Item"), __("Quantity"), __("Net"), __("VAT")], "th");
	for (const line of content.lines) {
		const rate = /^\d+$/.test(line.rate) ? `${line.rate}%` : line.rate;
		add([line.text, `${line.quantity || ""} ${line.unit}`.trim(), money(line.net), rate]);
	}
	for (const [name, amount] of content.taxes) add([name, "", money(amount), ""]);
	add([__("Total"), "", money(content.total), ""], "th");
	const facts = [
		[__("Due"), content.due && frappe.datetime.str_to_user(content.due)],
		[__("Bank account"), content.bank],
		[__("Our order"), content.order],
		[__("Address"), content.address.join(", ")],
		[__("Split payment"), content.split_payment && __("Yes")],
	];
	for (const [label, value] of facts) if (value) text(`${label}: ${value}`);
};

frappe.ui.form.on("KSeF Purchase", {
	setup(frm) {
		frm.set_query("purchase_invoice", () => ({ filters: { company: frm.doc.connection, docstatus: ["<", 2] } }));
	},

	async refresh(frm) {
		const name = frm.docname;
		const { content, has_file, supplier, can_make } = await call("get_content", name, {}, "GET");
		if (frm.docname !== name) return;
		show_content(frm, content, has_file);
		const open = frm.doc.status === "New";
		if (open && content && can_make) {
			if (!supplier && frm.doc.seller_nip && frappe.model.can_create("Supplier")) {
				frm.add_custom_button(__("Add as supplier"), async () => {
					await call("make_supplier", name);
					frm.reload_doc();
				});
			}
			frm.add_custom_button(__("Make Purchase Invoice"), () => {
				const make = async (args) => {
					const made = await call("make_purchase_invoice", name, args);
					if (made) frappe.set_route("Form", "Purchase Invoice", made);
				};
				if (supplier) return make({});
				const field = { fieldname: "supplier", fieldtype: "Link", options: "Supplier", reqd: 1 };
				frappe.prompt(
					[{ ...field, label: __("No supplier has the NIP {0}. Which one is it?", [frm.doc.seller_nip || "-"]) }],
					make,
					__("Make Purchase Invoice")
				);
			}).addClass("btn-primary");
		}
		if (["New", "Set aside"].includes(frm.doc.status)) {
			frm.add_custom_button(open ? __("Put aside") : __("Take back"), async () => {
				await call("set_aside", name, { aside: open });
				frm.reload_doc();
			});
		}
		if (has_file) {
			frm.add_custom_button(__("Download XML"), () =>
				window.open(`/api/method/ksef_relay.api.download_purchase?${new URLSearchParams({ name })}`)
			);
		}
	},
});
