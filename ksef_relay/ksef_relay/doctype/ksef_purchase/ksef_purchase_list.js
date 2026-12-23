frappe.listview_settings["KSeF Purchase"] = {
	hide_name_column: true,
	get_indicator(doc) {
		const colors = { New: "blue", Draft: "orange", Booked: "green", "Set aside": "gray" };
		return [__(doc.status), colors[doc.status], `status,=,${doc.status}`];
	},
};
