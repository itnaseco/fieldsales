"""Private Field Event evidence and mobile submission."""

import base64
import binascii
import hashlib
import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from fieldsales.field_sales.activity_access import CYCLE, EVENT, EVIDENCE, require_owner, validate_parent
from fieldsales.field_sales.capture import _uuid
from fieldsales.field_sales.mobile_images import decode_photo

MAX_FILES = 8
MAX_BYTES = 4 * 1024 * 1024
MAX_ENCODED = ((MAX_BYTES + 2) // 3) * 4
ATTENDANCE = "Attendance Sheet"
CATEGORIES = {ATTENDANCE, "Photo", "Agenda", "Handout", "Other"}
TRAINING_TYPES = {"Farmer Training", "Dealer Training"}


class FieldSalesEvent(Document):
	def validate(self):
		if self.ends_on and getdate(self.ends_on) < getdate(self.starts_on):
			frappe.throw(_("The end date cannot be before the event start date."))
		if self.event_type in TRAINING_TYPES and (not self.topic or not self.trainer or not self.audience):
			frappe.throw(_("Enter the topic, trainer and audience for training events."))
		if self.attendee_count is not None and not (0 <= self.attendee_count <= 100_000 and int(self.attendee_count) == self.attendee_count):
			frappe.throw(_("Enter a valid attendee count."))
		if bool(self.follow_up_owner) != bool(self.follow_up_due):
			frappe.throw(_("Set both the follow-up owner and due date."))
		if self.demo_cycle:
			validate_parent(self, CYCLE, self.demo_cycle)
		prior = self.get_doc_before_save()
		if prior and any(prior.get(key) != self.get(key) for key in ("company", "territory", "external_id")):
			frappe.throw(_("The event's company, territory and reference are fixed."))
		if self.status == "Submitted" and attendance_required(self.event_type) and not frappe.db.exists(
			EVIDENCE, {"event": self.name, "category": ATTENDANCE}
		):
			frappe.throw(_("Attach an attendance sheet before completing this event."))


def attendance_required(event_type):
	types = frappe.conf.get("fieldsales_attendance_required_event_types")
	return isinstance(types, list) and event_type in types


def upload_event_file(event, scope, upload_id, display_name, category, data):
	doc = frappe.get_doc(EVENT, event, for_update=True)
	require_owner(doc, scope)
	key = _uuid(upload_id)
	if not isinstance(category, str) or category not in CATEGORIES:
		frappe.throw(_("Select a valid attachment category."))
	if not isinstance(display_name, str) or not display_name.strip() or len(display_name) > 120:
		frappe.throw(_("Use a file name of up to 120 characters."))
	display_name = re.sub(r"[^a-zA-Z0-9. _()-]", "_", display_name).strip(" .")
	content, content_type, suffix = _decode_attachment(data, display_name)
	digest = hashlib.sha256(content).hexdigest()
	prior = frappe.db.get_value(
		EVIDENCE, {"external_id": key}, ["name", "event", "owner", "content_hash", "category"], as_dict=True,
	)
	if prior:
		if (prior.event, prior.owner, prior.content_hash, prior.category) != (event, doc.owner, digest, category):
			frappe.throw(_("This attachment reference is already in use."))
		return {"name": prior.name}
	if frappe.db.count(EVIDENCE, {"event": event}) >= MAX_FILES:
		frappe.throw(_("An event supports up to eight files."))
	stem = display_name.rsplit(".", 1)[0][:110] or "attachment"
	safe_name = f"{stem}.{suffix}"
	evidence = frappe.get_doc({
		"doctype": EVIDENCE, "event": event, "category": category, "display_name": safe_name,
		"content_type": content_type, "content_hash": digest, "external_id": key, **scope,
	}).insert(ignore_permissions=True)
	file = frappe.get_doc({
		"doctype": "File", "file_name": f"{evidence.name}-{safe_name}", "content": content,
		"attached_to_doctype": EVIDENCE, "attached_to_name": evidence.name,
		"attached_to_field": "file_url", "is_private": 1,
	}).insert(ignore_permissions=True)
	evidence.db_set("file_url", file.file_url, update_modified=False)
	return {"name": evidence.name}


def finish_event(event, scope, upload_ids):
	doc = frappe.get_doc(EVENT, event, for_update=True)
	require_owner(doc, scope)
	if not isinstance(upload_ids, list) or len(upload_ids) > MAX_FILES:
		frappe.throw(_("Invalid attachment list."))
	keys = {_uuid(key) for key in upload_ids}
	if keys and set(frappe.get_all(EVIDENCE, filters={"event": event, "external_id": ["in", list(keys)]},
		pluck="external_id")) != keys:
		frappe.throw(_("Wait for the event's attachments to finish uploading."))
	if doc.status != "Submitted":
		doc.status = "Submitted"
		doc.save(ignore_permissions=True)
	return {"name": doc.name}


def event_files(doc):
	return frappe.get_list(
		EVIDENCE, filters={"event": doc.name}, fields=["name", "display_name", "category", "content_type"],
		order_by="creation asc", limit=MAX_FILES,
	)


def event_file_content(event, name, scope):
	doc = frappe.get_doc(EVENT, event)
	doc.check_permission("read")
	if (doc.company, doc.territory) != (scope.company, scope.territory):
		frappe.throw(_("This event is outside your scope."), frappe.PermissionError)
	evidence = frappe.get_doc(EVIDENCE, name)
	evidence.check_permission("read")
	if evidence.event != doc.name or not evidence.file_url:
		frappe.throw(_("This attachment is unavailable."), frappe.PermissionError)
	file_id = frappe.db.get_value("File", {
		"attached_to_doctype": EVIDENCE, "attached_to_name": evidence.name,
		"file_url": evidence.file_url, "is_private": 1,
	})
	if not file_id:
		frappe.throw(_("This attachment is unavailable."), frappe.PermissionError)
	payload = frappe.get_doc("File", file_id).get_content()
	return {"content": base64.b64encode(payload).decode(), "file_name": evidence.display_name,
		"content_type": evidence.content_type}


def _decode_attachment(data, display_name):
	if not isinstance(data, str) or not data or len(data) > MAX_ENCODED:
		frappe.throw(_("Choose an image or PDF under 4 MB."))
	if display_name.lower().endswith(".pdf"):
		try:
			content = base64.b64decode(data, validate=True)
		except (ValueError, binascii.Error):
			frappe.throw(_("Choose a readable PDF."))
		if len(content) > MAX_BYTES or not content.startswith(b"%PDF-") or b"%%EOF" not in content[-1024:]:
			frappe.throw(_("Choose a readable PDF under 4 MB."))
		return content, "application/pdf", "pdf"
	content, suffix = decode_photo(data)
	return content, ("image/jpeg" if suffix == "jpg" else "image/png"), suffix
