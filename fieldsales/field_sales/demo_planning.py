"""Area-based demo planning with no production contract or stock postings."""

import json
import math

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, flt, getdate, today

from fieldsales.field_sales.activity_access import (
	AGRONOMY, CYCLE, PLOT, RECIPE, require_cycle_officer, require_demo_configuration,
	validate_cycle_assignment, validate_parent,
)
from fieldsales.field_sales.mobile_schema import REPORT
from fieldsales.field_sales.demo_catalog import apply_fieldops_catalog

ACRE_M2 = 4046.8564224
HECTARE_M2 = 10_000
EARTH_RADIUS_M = 6371008.8
PLAN_FIELDS = ("plot", "recipe", "planting_date", "planned_area_acres", "company", "territory", "external_id")


class FieldSalesDemoPlot(Document):
	def before_insert(self):
		from fieldsales.field_sales.activity_access import can_configure_demo

		if self.flags.fieldsales_plot_survey or not can_configure_demo(self):
			from fieldsales.field_sales.access import require_officer
			from fieldsales.field_sales.demo_surveys import require_survey_farm

			scope, _ = require_officer()
			if self.farm:
				if not self.flags.fieldsales_plot_survey:
					frappe.throw(_("Link previous registrations through the mobile survey."), frappe.PermissionError)
				require_survey_farm(scope, self.farm)
			if (self.company, self.territory) != (scope.company, scope.territory):
				frappe.throw(_("This plot is outside your Field Sales scope."), frappe.PermissionError)

	def validate(self):
		if self.farm:
			validate_parent(self, REPORT, self.farm, demo_farm=True,
				check_read=not (self.flags.fieldsales_boundary_capture or self.flags.fieldsales_plot_survey))
		elif not all((self.get(key) or "").strip() for key in ("plot_name", "contact_name", "location")):
			frappe.throw(_("Enter the demo farm name, host and location."))
		prior = self.get_doc_before_save()
		if prior and any(self.get(key) != prior.get(key) for key in ("farm", "company", "territory", "external_id")):
			frappe.throw(_("The plot's farm, scope and reference are fixed."))
		if not self.boundary:
			if prior and prior.boundary:
				frappe.throw(_("Replace the existing boundary with a verified polygon."))
			self.area_m2 = self.area_acres = self.boundary_revision = 0
			return
		self.boundary, self.area_m2 = canonical_boundary(self.boundary)
		self.area_acres = self.area_m2 / ACRE_M2
		# Frappe Geolocation can save semantically identical JSON with different whitespace.
		old_boundary = canonical_boundary(prior.boundary)[0] if prior and prior.boundary else None
		self.boundary_revision = (prior.boundary_revision or 0) + int(old_boundary != self.boundary) if prior else 1


class FieldSalesDemoRecipe(Document):
	def validate(self):
		prior = self.get_doc_before_save()
		apply_fieldops_catalog(self, prior)
		if prior and prior.approved and frappe.db.exists(CYCLE, {
			"recipe": self.name, "status": ["in", ["Approved", "In Progress", "Closed"]],
		}):
			for field in ("recipe_name", "crop", "variety", "source_recipe", "recipe_version",
				"effective_from", "seed_item", "company", "fieldops_crop", "fieldops_variety", "stages", "inputs"):
				if _frozen(self.get(field)) != _frozen(prior.get(field)):
					frappe.throw(_("Create a new recipe version to change a recipe used by approved cycles."))
		stages = {row.stage_name for row in self.stages}
		if not stages or len(stages) != len(self.stages) or len(stages) > 24:
			frappe.throw(_("Add one to 24 stages with distinct stage names."))
		offsets = [row.day_offset or 0 for row in self.stages]
		if offsets != sorted(offsets) or not -365 <= offsets[0] <= offsets[-1] <= 730:
			frappe.throw(_("List stages in order with planting offsets between -365 and 730 days."))
		if not any(row.item == self.seed_item and next(
			(stage.day_offset or 0 for stage in self.stages if stage.stage_name == row.stage_name), None,
		) == 0 for row in self.inputs):
			frappe.throw(_("Include the certified seed item in a planting-day input row."))
		seen = set()
		for row in self.inputs:
			key = (row.stage_name, row.item)
			if key in seen or row.stage_name not in stages or not _positive(row.rate_per_hectare):
				frappe.throw(_("Each input needs a valid stage, positive rate and unique stage/item combination."))
			if frappe.db.get_value("Item", row.item, "stock_uom") != row.uom and not frappe.db.exists(
				"UOM Conversion Detail", {"parenttype": "Item", "parent": row.item, "uom": row.uom,
					"conversion_factor": [">", 0]},
			):
				frappe.throw(_("Set a valid planning unit for {0}.").format(row.item))
			seen.add(key)


class FieldSalesDemoCycle(Document):
	def before_insert(self):
		require_demo_configuration(self)

	def validate(self):
		prior = self.get_doc_before_save()
		if not self.flags.fieldsales_progress:
			require_demo_configuration(self)
			validate_cycle_assignment(self)
		if prior and prior.status != "Draft":
			self._validate_approved(prior)
			return
		approving = bool(prior and self.status == "Approved")
		plot = validate_parent(self, PLOT, self.plot)
		if approving:
			if not set(frappe.get_roles()) & {"System Manager", AGRONOMY}:
				frappe.throw(_("Agronomy approval is required."), frappe.PermissionError)
			plot = frappe.get_doc(PLOT, plot.name, for_update=True)
		recipe = frappe.get_doc(RECIPE, self.recipe, for_update=approving)
		recipe.check_permission("read")
		if recipe.company != self.company or not recipe.approved or getdate(recipe.effective_from) > getdate(self.planting_date):
			frappe.throw(_("Select an approved demo recipe effective by the planting date for this company."))
		measured_area = flt(plot.area_m2)
		area = flt(self.planned_area_acres) * ACRE_M2 if self.planned_area_acres else measured_area
		if (not prior or approving) and not measured_area:
			frappe.throw(_("Map the plot boundary before starting or approving this demo cycle."))
		if measured_area and (not _positive(area) or area > measured_area + 0.01):
			frappe.throw(_("The planting area must fit within the measured plot."))
		if approving:
			if frappe.db.get_value(CYCLE, {"plot": plot.name, "status": ["in", ["Approved", "In Progress"]]},
				"name", for_update=True):
				frappe.throw(_("This plot already has an active demo cycle."))
		elif self.status != "Draft":
			frappe.throw(_("Save the draft before approving the cycle."))
		self._snapshot(plot, recipe, area if measured_area else 0)

	def _snapshot(self, plot, recipe, area):
		self.area_m2 = area
		self.recipe_version = recipe.recipe_version
		self.planned_crop, self.planned_variety = recipe.crop, recipe.variety
		self.seed_item = recipe.seed_item
		self.seed_batch = self.planted_on = self.outcome = None
		self.boundary_revision = plot.boundary_revision
		self.boundary_snapshot = plot.boundary
		offsets = {row.stage_name: row.day_offset or 0 for row in recipe.stages}
		dates = {stage: add_days(self.planting_date, offset) for stage, offset in offsets.items()}
		self.set("stages", [
			{"stage_name": stage, "day_offset": offset, "due_on": dates[stage]}
			for stage, offset in offsets.items()
		])
		planted_hectares = area / HECTARE_M2
		self.set("inputs", [{
			"stage_name": row.stage_name, "item": row.item, "uom": row.uom,
			"rate_per_hectare": row.rate_per_hectare, "required_by": dates[row.stage_name],
			"planned_qty": flt(row.rate_per_hectare * planted_hectares, 6),
		} for row in recipe.inputs] if area else [])

	def _validate_approved(self, prior):
		if any(self.get(key) != prior.get(key) for key in PLAN_FIELDS):
			frappe.throw(_("An approved plan is fixed. Cancel an unplanted cycle to create a replacement."))
		state_fields = ("area_m2", "boundary_revision", "boundary_snapshot", "recipe_version",
			"planned_crop", "planned_variety", "seed_item")
		if any(self.get(key) != prior.get(key) for key in state_fields):
			frappe.throw(_("The approved measurements and recipe snapshot are fixed."))
		state = ("planted_on", "seed_batch", "outcome", "stages", "inputs")
		if self.flags.fieldsales_progress:
			return
		if any(_frozen(self.get(key)) != _frozen(prior.get(key)) for key in state):
			frappe.throw(_("Record progress through the demo cycle actions."))
		if self.status != prior.status and (prior.status, self.status) != ("Approved", "Cancelled"):
			frappe.throw(_("Use the demo cycle actions to record this change."))


def log_progress(name, scope, action, day=None, notes=None, batch=None, stage=None, expected_modified=None):
	doc = frappe.get_doc(CYCLE, name, for_update=True)
	require_cycle_officer(doc, scope)
	if str(doc.modified) != expected_modified:
		frappe.throw(_("The cycle changed. Refresh it before recording progress."))
	if day:
		try:
			datestamp = getdate(day)
		except (TypeError, ValueError):
			frappe.throw(_("Enter a valid activity date."))
		if str(datestamp) != day or datestamp > getdate(today()):
			frappe.throw(_("Enter an activity date on or before today."))
	else:
		datestamp = getdate(today())
	if notes is not None and (not isinstance(notes, str) or len(notes) > 1500):
		frappe.throw(_("Keep progress notes within 1,500 characters."))
	if action == "plant" and doc.status == "Approved":
		_confirm_planting(doc, datestamp, batch)
	elif action == "stage" and doc.status in ("Approved", "In Progress"):
		pending = next((row for row in doc.stages if not row.completed_on), None)
		previous = next((row for row in reversed(doc.stages) if row.completed_on), None)
		if (not pending or pending.name != stage or doc.status == "Approved" and pending.day_offset >= 0
			or previous and datestamp < getdate(previous.completed_on)):
			frappe.throw(_("Complete the next stage using a date on or after the previous milestone."))
		pending.completed_on = datestamp
		pending.notes = notes
	elif action == "close" and doc.status == "In Progress" and all(row.completed_on for row in doc.stages):
		if not notes or not notes.strip():
			frappe.throw(_("Describe the grain harvest outcome before closing."))
		doc.outcome = notes.strip()
		doc.status = "Closed"
	else:
		frappe.throw(_("This action is unavailable at the current demo cycle stage."))
	doc.flags.fieldsales_progress = True
	doc.save(ignore_permissions=True)
	return {"name": doc.name}


def _confirm_planting(doc, day, batch):
	if batch and (frappe.db.get_value("Batch", batch, "item") != doc.seed_item
		or not frappe.has_permission("Batch", "read", doc=batch)):
		frappe.throw(_("Choose a batch of the planned certified seed item."))
	doc.planted_on = day
	doc.seed_batch = batch
	doc.status = "In Progress"
	previous = next((row for row in reversed(doc.stages) if row.completed_on), None)
	if previous and day < getdate(previous.completed_on):
		frappe.throw(_("Planting cannot be earlier than a completed milestone."))
	pending = next((row for row in doc.stages if not row.completed_on), None)
	dates = {}
	for row in doc.stages:
		if not row.completed_on:
			row.due_on = add_days(day, row.day_offset or 0)
			dates[row.stage_name] = row.due_on
	if pending and pending.day_offset == 0 and pending.stage_name.strip().casefold() == "planting":
		pending.completed_on = day
	for row in doc.inputs:
		if row.stage_name in dates:
			row.required_by = dates[row.stage_name]


def cycle_details(doc):
	return {
		"input_plan_area_acres": flt(doc.area_m2) / ACRE_M2 if doc.inputs else None,
		"stages": [{"name": row.name, "stage": row.stage_name,
			"due": str(row.due_on), "completed": str(row.completed_on) if row.completed_on else None,
			"notes": row.notes, "day_offset": row.day_offset} for row in doc.stages],
		"planned_inputs": [{"stage": row.stage_name, "item": row.item, "quantity": row.planned_qty,
			"uom": row.uom, "rate_per_hectare": row.rate_per_hectare, "due": str(row.required_by)} for row in doc.inputs],
		"can_record_progress": doc.assigned_officer == frappe.session.user,
		"demo_plot": plot_details(doc),
	}


def plot_details(cycle):
	from fieldsales.field_sales.demo_surveys import survey_details

	plot = validate_parent(cycle, PLOT, cycle.plot, check_read=False)
	return {
		**survey_details(plot),
		"approved_boundary": cycle.boundary_snapshot if cycle.status != "Draft" else None,
		"approved_revision": cycle.boundary_revision if cycle.status != "Draft" else None,
		"can_map": cycle.assigned_officer == frappe.session.user and cycle.status in ("Draft", "Approved", "In Progress"),
	}


def capture_plot_boundary(cycle_name, scope, expected_modified, boundary):
	cycle = frappe.get_doc(CYCLE, cycle_name, for_update=True)
	require_cycle_officer(cycle, scope)
	if cycle.status not in ("Draft", "Approved", "In Progress"):
		frappe.throw(_("This demo cycle is closed to plot mapping."))
	plot = frappe.get_doc(PLOT, cycle.plot, for_update=True)
	if (plot.company, plot.territory) != (scope.company, scope.territory):
		frappe.throw(_("This plot is outside your Field Sales scope."), frappe.PermissionError)
	save_measured_boundary(plot, expected_modified, boundary)
	return plot_details(cycle)


def save_measured_boundary(plot, expected_modified, boundary):
	measured = canonical_boundary(boundary)[0]
	if plot.boundary and canonical_boundary(plot.boundary)[0] == measured:
		return
	if str(plot.modified) != expected_modified:
		frappe.throw(_("The plot changed. Refresh the record before editing its boundary."), frappe.TimestampMismatchError)
	plot.boundary = measured
	plot.flags.fieldsales_boundary_capture = True
	plot.save(ignore_permissions=True)


def canonical_boundary(value):
	try:
		data = json.loads(value) if isinstance(value, str) and len(value) < 100_000 else value
		feature, = data["features"]
		geometry = feature["geometry"]
		ring, = geometry["coordinates"]
		if geometry["type"] != "Polygon" or not isinstance(ring, list) or len(ring) > 501:
			raise ValueError
		collect = []
		for lon, lat in ring:
			if type(lon) not in (int, float) or type(lat) not in (int, float) or not (-180 <= lon <= 180 and -90 <= lat <= 90):
				raise ValueError
			collect.append((round(lon, 8), round(lat, 8)))
		if collect and collect[0] == collect[-1]:
			collect.pop()
		if not 3 <= len(collect) <= 500 or len(set(collect)) != len(collect):
			raise ValueError
		props = feature.get("properties") or {}
		method = props.get("capture_method")
		if method not in (None, "gps", "drawn", "mixed"):
			raise ValueError
		accuracy = props.get("max_accuracy_m")
		if method in ("gps", "mixed") and (not _positive(accuracy) or accuracy > 10):
			raise ValueError
	except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
		frappe.throw(_("Use one valid plot boundary with three to 500 distinct vertices and good GPS fixes."))
	if not _simple(collect):
		frappe.throw(_("The plot boundary crosses itself. Redraw it and try again."))
	closed = [*collect, collect[0]]
	area = abs(sum(
		math.radians(b[0] - a[0]) * (math.sin(math.radians(a[1])) + math.sin(math.radians(b[1])))
		for a, b in zip(closed, closed[1:])
	)) * EARTH_RADIUS_M ** 2 / 2
	if not 1 <= area <= 10_000_000:
		frappe.throw(_("The boundary does not enclose a valid demo plot area."))
	properties = {"capture_method": method} if method else {}
	if accuracy and method in ("gps", "mixed"):
		properties["max_accuracy_m"] = round(accuracy, 2)
	return json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature",
		"properties": properties, "geometry": {"type": "Polygon", "coordinates": [closed]}}]},
		separators=(",", ":"), sort_keys=True), area


def _simple(points):
	edges = list(zip(points, points[1:] + points[:1]))
	for i, (a, b) in enumerate(edges):
		for j in range(i + 2, len(edges)):
			if i == 0 and j == len(edges) - 1:
				continue
			c, d = edges[j]
			if (min(a[0], b[0]) <= max(c[0], d[0]) and min(c[0], d[0]) <= max(a[0], b[0])
				and min(a[1], b[1]) <= max(c[1], d[1]) and min(c[1], d[1]) <= max(a[1], b[1])
				and _side(a, b, c) * _side(a, b, d) <= 0 and _side(c, d, a) * _side(c, d, b) <= 0):
				return False
	return True


def _side(a, b, c):
	return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _positive(value):
	return type(value) in (int, float) and math.isfinite(value) and value > 0


def _frozen(value):
	if isinstance(value, list):
		date_fields = {"due_on", "completed_on", "required_by"}
		return [{key: str(row.get(key) or "") if key in date_fields else row.get(key) for key in (
			"stage_name", "day_offset", "due_on", "completed_on", "notes", "item",
			"rate_per_hectare", "uom", "planned_qty", "required_by",
		)} for row in value]
	return value
