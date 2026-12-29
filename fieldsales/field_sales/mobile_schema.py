from dataclasses import dataclass

from fieldsales.field_sales.delivery_routes import CONSOLIDATED_DROPOFF


@dataclass(frozen=True)
class Field:
	key: str
	required: bool = False
	label: str | None = None
	kind: str | None = None
	visible_when: tuple[str, str] | None = None


@dataclass(frozen=True)
class Record:
	doctype: str
	title: str
	fields: tuple[Field, ...] = ()
	status: str | None = None
	line_table: str | None = None
	lines: tuple[Field, ...] = ()
	report_type: str | None = None
	employee: bool = False


REPORT = "Field Sales Report"
ATTACHMENT = "attachment"
F = Field
CUSTOMER = F("customer", True)
OUTLET = F("outlet")
DATE = F("activity_date", True)
ITEM = F("item", True)
ORDER = F("sales_order", True)
WAREHOUSE = F("warehouse", True)
QTY = F("quantity", True)
NOTES = F("notes", True)
PHOTO = F(ATTACHMENT, kind="photo")
AMOUNT = (F("amount", True), F("currency", True))
DETAIL = (F("reference"), NOTES)


def report(report_type, *fields):
	return Record(
		REPORT, "subject", (F("subject", True, "Title"), DATE, *fields),
		"review_status", report_type=report_type,
	)


RECORDS = {
	"field_events": Record("Field Sales Event", "subject", (
		F("subject", True), F("event_type", True), F("starts_on", True), F("ends_on"),
		F("venue", True), F("organizer"), F("topic"), F("trainer"), F("audience"),
		F("attendee_count"), F("follow_up_due"), F("follow_up"), F("notes"),
		F("campaign"), F("demo_cycle"),
	), "status"),
	"event_participations": report(
		"Event Participation", F("field_event", True), F("customer", label="Customer or dealer"),
		F("notes", True, "Activities and follow-up"), PHOTO,
	),
	"demo_plots": Record("Field Sales Demo Plot", "plot_name", (
		F("plot_name", True, "Farm name"), F("contact_name", True, "Host"),
		F("location", True, "Location or GPS pin"), F("farm"), F("boundary", kind="boundary"),
	)),
	"demo_cycles": Record("Field Sales Demo Cycle", "cycle_name", (
		F("cycle_name", True), F("plot", True), F("recipe", True),
		F("planting_date", True), F("planned_area_acres"),
	), "status"),
	"customers": Record("Customer", "customer_name", (
		F("customer_name", True), F("customer_type", True), F("customer_group", True),
		F("territory", True),
	)),
	"outlets": Record("Address", "address_title", (
		CUSTOMER, F("address_title", True, "Outlet name"), F("address_type", True),
		F("address_line1", True), F("address_line2"), F("city", True),
		F("state", label="District or state"), F("country", True), F("phone"),
	)),
	"contacts": Record("Contact", "full_name", (
		CUSTOMER, F("first_name", True), F("last_name"),
		F("email_id", label="Email"), F("mobile_no", label="Mobile number"),
	)),
	"orders": Record("Sales Order", "customer_name", (
		CUSTOMER, F("shipping_address_name", True, "Delivery outlet"),
		F("delivery_date", True, "Requested delivery date"), F("po_no", label="Customer order reference"),
	), "status", "items", (
		F("item_code", True), F("qty", True), F("uom"),
	)),
	"bank_evidence": Record(REPORT, "subject", status="review_status", report_type="Bank Payment Evidence"),
	"collections": report(
		"Collection", CUSTOMER, F("sales_order"), *AMOUNT, F("payment_method", True),
		F("reference", True, "Receipt or collection reference"), F("notes"), PHOTO,
	),
	"deliveries": report(
		"Delivery Proof", CUSTOMER, ORDER, F("outlet", True, "Order outlet"), F("delivery_note"),
		F("fulfillment_route", True),
		F("location", True, "Drop-off point (name and location)",
			visible_when=("fulfillment_route", CONSOLIDATED_DROPOFF)),
		F("delivery_handover", True, visible_when=("fulfillment_route", CONSOLIDATED_DROPOFF)),
		F("reference", label="Dispatch or waybill reference"), ITEM, F("batch"),
		F("quantity", True, "Quantity accepted"), F("uom", True),
		F("contact_name", True, "Receiver"), F("notes", label="Shortage, refusal or delivery notes"), PHOTO,
	),
	"returns": report(
		"Return or Discrepancy", CUSTOMER, F("delivery_note", True), OUTLET,
		ITEM, F("batch"), QTY, F("uom", True), F("notes", True, "Reason and condition"), PHOTO,
	),
	"stock_handovers": report(
		"Stock Handover", WAREHOUSE, ITEM, F("batch"), QTY, F("uom", True),
		F("reference", True, "Stock transfer reference"), F("contact_name", True, "Handed over by"),
		F("notes", label="Shortage or exception"), PHOTO,
	),
	"stock_counts": report(
		"Stock Count", WAREHOUSE, ITEM, F("batch"),
		F("quantity", True, "Counted quantity"), F("uom", True), F("notes"), PHOTO,
	),
	"events": report(
		"Event Participation", F("event_type", True), F("location", True, "Venue"),
		F("customer", label="Customer or dealer"), F("notes", True, "Activities and follow-up"), PHOTO,
	),
	"demo_farms": Record(REPORT, "subject", (
		F("subject", True, "Farm name"), F("contact_name", True, "Host"),
		F("location", True, "Location or GPS pin"), F("activity_date", True, "Registration date"),
		F("notes", True, "Objective"), PHOTO,
	), "review_status", report_type="Demo Farm"),
	"cycle_observations": report(
		"Demo Observation", F("demo_cycle", True), F("milestone", True),
		F("location", label="Location or GPS pin"), F("notes", True, "Findings and next action"), PHOTO,
	),
	"demo_observations": report(
		"Demo Observation", F("related_report", True, "Demo farm"), F("demo_cycle"),
		F("milestone", True), F("location", label="Location or GPS pin"),
		F("notes", True, "Findings and next action"), PHOTO,
	),
	"leave": Record("Leave Application", "leave_type", (
		F("leave_type", True), F("from_date", True), F("to_date", True),
		F("half_day"), F("half_day_date"), F("description", label="Reason"),
	), "status", employee=True),
	"advances": Record("Employee Advance", "purpose", (
		F("purpose", True), F("advance_amount", True), F("posting_date", True, "Request date"),
	), "status", employee=True),
	"attendance_requests": Record("Attendance Request", "from_date", (
		F("from_date", True), F("to_date", True), F("reason", True), F("explanation", True),
	), employee=True),
	"expenses": Record("Expense Claim", "name", (), "status", "expenses", (
		F("expense_date", True), F("expense_type", True), F("amount", True), F("description"),
	), employee=True),
	"attendance": Record("Attendance", "attendance_date", status="status", employee=True),
	"commissions": Record("Employee Incentive", "payroll_date", employee=True),
	"stock": Record("Bin", "item_code"),
	"daily_close": Record(REPORT, "subject", status="review_status"),
	"customer_intakes": Record("Field Sales Customer Intake", "customer_name", status="review_status"),
	"visits": Record("Field Sales Visit", "outcome", status="review_status"),
	"complaints": Record("Field Sales Complaint", "reporter_name", status="review_status"),
	"followups": Record("Field Sales Visit", "next_action", status="review_status"),
}

REPORTS = {record.report_type: record for record in RECORDS.values() if record.report_type}
