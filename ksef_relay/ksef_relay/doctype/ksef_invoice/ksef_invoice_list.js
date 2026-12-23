frappe.listview_settings["KSeF Invoice"] = {
	hide_name_column: false,
	get_indicator(doc) {
		const colors = { Accepted: "green", Rejected: "red", "Not ready": "red", Cancelled: "gray" };
		return [__(doc.status), colors[doc.status] || "orange", `status,=,${doc.status}`];
	},
};
