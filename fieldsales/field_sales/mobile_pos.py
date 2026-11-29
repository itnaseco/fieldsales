import frappe
from frappe import _
from frappe.utils import getdate, nowdate
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import make_closing_entry_from_opening
from erpnext.selling.page.point_of_sale.point_of_sale import check_pos_profile_access, create_opening_voucher
from erpnext.stock.doctype.batch.batch import get_batch_qty

from fieldsales.field_sales.access import PILOT, require_officer
from fieldsales.field_sales.customers import check_customer


def access():
	scope, policy = require_officer()
	return PositionOfSale(scope, policy)


class PositionOfSale:
	def __init__(self, scope, policy):
		self.scope = scope
		self.policy = policy
		self.user = frappe.session.user
		self.profile, self.groups = self._profile()
		self.cash = self._cash_mode()
		self.sales_person = self._sales_person()

	def state(self):
		opening = self.opening()
		default_customer = self.profile.customer
		if default_customer and not self._customer_rows(default_customer, name=default_customer):
			default_customer = None
		return {
			"profile": self.profile.name, "warehouse": self.profile.warehouse,
			"currency": self.profile.currency, "cash_mode": self.cash,
			"default_customer": default_customer,
			"can_close": self.can_close(),
			"opening": self._opening_data(opening),
		}

	def can_close(self):
		return frappe.has_permission("POS Closing Entry", "create") and frappe.has_permission("POS Closing Entry", "submit")

	def lock(self):
		frappe.db.get_value("POS Profile", self.profile.name, "name", for_update=True)

	def opening(self, lock=False):
		return frappe.db.get_value("POS Opening Entry", {
			"user": self.user, "status": "Open", "docstatus": 1,
			"pos_profile": self.profile.name, "company": self.scope.company,
		}, ["name", "period_start_date"], as_dict=True, for_update=lock)

	def require_opening(self, name, today_only=False, lock=False):
		row = self.opening(lock=lock)
		if not row or row.name != name:
			frappe.throw(_("The POS shift has changed. Refresh Field POS."))
		if today_only and getdate(row.period_start_date) != getdate(nowdate()):
			frappe.throw(_("Close the previous day's shift before starting another sale."))
		return row

	def open(self, cash):
		self.lock()
		if opening := self.opening(lock=True):
			return self._opening_data(opening)
		doc = create_opening_voucher(self.profile.name, self.scope.company, [
			{"mode_of_payment": self.cash, "opening_amount": cash},
		])
		return self._opening_data(doc)

	def closing(self, name):
		self.require_opening(name)
		opening = frappe.get_doc("POS Opening Entry", name)
		opening.check_permission("read")
		doc = make_closing_entry_from_opening(opening)
		balances = {row.mode_of_payment: row.opening_amount or 0 for row in opening.balance_details}
		for row in doc.payment_reconciliation:
			row.opening_amount = balances.pop(row.mode_of_payment, 0)
			row.expected_amount += row.opening_amount
		for mode, amount in balances.items():
			doc.append("payment_reconciliation", {
				"mode_of_payment": mode, "opening_amount": amount, "expected_amount": amount,
			})
		if len(doc.payment_reconciliation) != 1 or doc.payment_reconciliation[0].mode_of_payment != self.cash:
			frappe.throw(_("Ask Finance to close this shift in Desk because it contains other payment methods."))
		return doc

	def customer(self, name):
		check_customer(None if self.policy == PILOT else self.scope.territory, name)
		if not self._customer_rows(name, name=name):
			frappe.throw(_("This customer is unavailable for this POS profile."), frappe.PermissionError)
		return name

	def customers(self, term):
		return self._customer_rows(term.strip()[:80])

	def catalog(self, term):
		rows = frappe.get_list("Item", filters=self._item_filters(),
			or_filters={"name": ["like", f"%{term}%"], "item_name": ["like", f"%{term}%"]} if term else None,
			fields=["name", "item_name", "stock_uom", "has_batch_no"], order_by="item_name asc, name asc", limit=35)
		if not rows:
			return []
		stock = frappe.get_all("Bin", filters={
			"warehouse": self.profile.warehouse, "item_code": ["in", [row.name for row in rows]],
		}, fields=["item_code", "actual_qty"])
		quantities = {row.item_code: row.actual_qty for row in stock}
		return [dict(row, available=max(0, quantities.get(row.name, 0) or 0)) for row in rows]

	def item(self, code):
		rows = frappe.get_list("Item", filters=dict(self._item_filters(), name=code),
			fields=["name", "item_name", "stock_uom", "has_batch_no"], limit=1)
		if not rows:
			frappe.throw(_("An item is unavailable for Field POS."), frappe.PermissionError)
		return rows[0]

	def batches(self, code):
		item = self.item(code)
		if not item.has_batch_no:
			return []
		rows = get_batch_qty(item_code=code, warehouse=self.profile.warehouse)
		return [
			{"name": row.batch_no, "available": row.qty}
			for row in rows if row.qty > 0 and self._batch_eligible(item.name, row.batch_no)
		]

	def check_stock(self, rows, lock):
		needed = {}
		batches = {}
		for item, qty, batch in rows:
			needed[item.name] = needed.get(item.name, 0) + qty
			if item.has_batch_no:
				if not batch or not self._batch_eligible(item.name, batch):
					frappe.throw(_("Choose an active, unexpired batch for {0}.").format(item.item_name))
				key = (item.name, batch)
				batches[key] = batches.get(key, 0) + qty
			elif batch:
				frappe.throw(_("This item does not use batches."))
		for code, qty in sorted(needed.items()):
			available = frappe.db.get_value("Bin", {
				"warehouse": self.profile.warehouse, "item_code": code,
			}, "actual_qty", for_update=lock)
			if (available or 0) < qty:
				frappe.throw(_("There is insufficient stock for {0} in the custody warehouse.").format(code))
		for (code, batch), qty in batches.items():
			if get_batch_qty(batch_no=batch, warehouse=self.profile.warehouse, item_code=code) < qty:
				frappe.throw(_("There is insufficient stock in batch {0}.").format(batch))

	def _profile(self):
		pilot = frappe.conf.get("fieldsales_pos_profiles")
		if pilot is not None and not isinstance(pilot, dict):
			frappe.throw(_("Ask your administrator to correct the Field POS pilot profile configuration."))
		doc = self._assigned_profile(pilot)
		invoice_type = frappe.db.get_single_value("POS Settings", "invoice_type")
		if invoice_type != "Sales Invoice":
			frappe.throw(_(
				"Field POS found your profile. In POS Settings, Invoice Type Created via POS Screen "
				"must be Sales Invoice. The site currently uses {0}."
			).format(invoice_type or _("no configured invoice type")))
		if {row.user for row in doc.applicable_for_users} != {self.user}:
			frappe.throw(_("Field POS requires a profile dedicated to one Product Placement Officer."))
		if not doc.update_stock or not doc.currency or not doc.selling_price_list:
			frappe.throw(_("The POS profile needs stock updates, a currency and a selling price list."))
		warehouse = frappe.db.get_value("Warehouse", doc.warehouse, ["company", "is_group", "disabled"], as_dict=True)
		if (not warehouse or warehouse.company != self.scope.company or warehouse.is_group or warehouse.disabled
			or not frappe.has_permission("Warehouse", "select", doc=doc.warehouse)):
			frappe.throw(_("The Field POS custody warehouse is unavailable."), frappe.PermissionError)
		if frappe.db.exists("POS Profile", {
			"name": ["!=", doc.name], "company": self.scope.company,
			"warehouse": doc.warehouse, "disabled": 0,
		}):
			frappe.throw(_("Choose a custody warehouse dedicated to this POS profile."))
		return doc, _profile_item_groups(doc, pilot)

	def _assigned_profile(self, pilot):
		links = frappe.get_all("POS Profile User", filters={
			"parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": self.user,
		}, fields=["parent", "default"])
		profiles = frappe.get_all("POS Profile", filters={
			"name": ["in", sorted({row.parent for row in links})], "company": self.scope.company, "disabled": 0,
		}, pluck="name") if links else []
		if not profiles:
			frappe.throw(_(
				"Add your login under Applicable for Users on an enabled POS Profile for your Field Sales company."
			), frappe.PermissionError)
		if pilot is not None:
			profiles = [name for name in profiles if name in pilot]
			if not profiles:
				frappe.throw(_(
					"Your POS Profile is assigned in ERPNext. Ask your administrator to include it in the site's Field POS pilot list."
				), frappe.PermissionError)
		if len(profiles) > 1:
			defaults = {row.parent for row in links if row.default and row.parent in profiles}
			if len(defaults) != 1:
				frappe.throw(_("Set one assigned POS Profile as Default for your user in Applicable for Users."))
			profiles = list(defaults)
		check_pos_profile_access(profiles[0])
		return frappe.get_doc("POS Profile", profiles[0])

	def _cash_mode(self):
		modes = [row.mode_of_payment for row in self.profile.payments]
		if len(modes) != 1 or not frappe.db.exists("Mode of Payment", {"name": modes[0], "enabled": 1, "type": "Cash"}):
			frappe.throw(_("Configure one approved cash payment method on this Field POS profile."))
		return modes[0]

	def _sales_person(self):
		employees = frappe.get_all("Employee", filters={
			"user_id": self.user, "company": self.scope.company, "status": "Active",
		}, pluck="name", limit=2)
		sales_people = frappe.get_all("Sales Person", filters={
			"employee": employees[0], "enabled": 1, "is_group": 0,
		}, pluck="name", limit=2) if len(employees) == 1 else []
		if len(sales_people) != 1:
			frappe.throw(_("Link the officer's active Employee to one enabled Sales Person before using Field POS."))
		return sales_people[0]

	def _customer_rows(self, term, name=None):
		filters = {"disabled": 0}
		if self.policy != PILOT:
			filters["territory"] = self.scope.territory
		if self.profile.customer_groups:
			filters["customer_group"] = ["in", sorted(_descendants(
				"Customer Group", [row.customer_group for row in self.profile.customer_groups],
			))]
		if name:
			filters["name"] = name
		return frappe.get_list("Customer", filters=filters,
			or_filters={"name": ["like", f"%{term}%"], "customer_name": ["like", f"%{term}%"]} if term and not name else None,
			fields=["name", "customer_name"], order_by="customer_name asc, name asc", limit=25)

	def _item_filters(self):
		return {"item_group": ["in", self.groups], "disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "has_serial_no": 0}

	@staticmethod
	def _batch_eligible(item, batch):
		row = frappe.db.get_value("Batch", {"name": batch, "item": item, "disabled": 0}, ["name", "expiry_date"], as_dict=True)
		return bool(row and (not row.expiry_date or getdate(row.expiry_date) >= getdate(nowdate())))

	@staticmethod
	def _opening_data(row):
		return {"name": row.name, "started": str(row.period_start_date)} if row else None


def _profile_item_groups(profile, pilot):
	if pilot is None:
		approved = [
			name for name in frappe.get_all("Item Group", pluck="name")
			if " ".join(name.casefold().replace("-", " ").replace("_", " ").split())
			in {"vegetable seed", "vegetable seeds"}
		]
		if not approved:
			frappe.throw(_("Create a Vegetable Seeds Item Group and select it on the POS Profile."))
	else:
		approved = pilot[profile.name]
		if not isinstance(approved, list) or not approved or not all(isinstance(group, str) for group in approved):
			frappe.throw(_("Configure approved vegetable-seed item groups for this profile in the pilot list."))
	groups = _descendants("Item Group", [row.item_group for row in profile.item_groups])
	if not groups or not groups <= _descendants("Item Group", approved):
		frappe.throw(_("Set Item Groups on the POS Profile to Vegetable Seeds or its approved subgroups."))
	return sorted(groups)


def _descendants(doctype, groups):
	result = set()
	for group in groups:
		bounds = frappe.db.get_value(doctype, group, ["lft", "rgt"], as_dict=True)
		if bounds:
			result.update(frappe.get_all(doctype, filters={
				"lft": [">=", bounds.lft], "rgt": ["<=", bounds.rgt],
			}, pluck="name"))
	return result
