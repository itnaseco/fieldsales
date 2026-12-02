import json
import math

import frappe
from frappe import _


OUTLET_GPS = "outlet_gps"
ADDRESS_LOCATION = "custom_fieldsales_outlet_location"


def can_capture_outlet_gps(doc):
	field = doc.meta.get_field(ADDRESS_LOCATION)
	return bool(
		field
		and field.fieldtype == "Geolocation"
		and not field.read_only
		and (not field.permlevel or doc.has_permlevel_access_to(ADDRESS_LOCATION, field, "write"))
	)


def encode_outlet_gps(doc, coordinates):
	if not can_capture_outlet_gps(doc):
		frappe.throw(_("Outlet GPS is unavailable for this account or site."), frappe.PermissionError)
	if (
		not isinstance(coordinates, dict)
		or set(coordinates) != {"latitude", "longitude"}
		or not _valid_axis(coordinates["latitude"], 90)
		or not _valid_axis(coordinates["longitude"], 180)
	):
		frappe.throw(_("Capture a valid latitude and longitude for the outlet."))
	return json.dumps({
		"type": "FeatureCollection",
		"features": [{
			"type": "Feature",
			"geometry": {"type": "Point", "coordinates": [coordinates["longitude"], coordinates["latitude"]]},
			"properties": {},
		}],
	}, separators=(",", ":"))


def outlet_gps_fields(doc):
	raw = doc.get(ADDRESS_LOCATION)
	# Only display a single outlet pin. Desk also accepts other GeoJSON shapes.
	try:
		data = json.loads(raw)
		if data["type"] != "FeatureCollection":
			return []
		feature, = data["features"]
		geometry = feature["geometry"]
		if geometry["type"] != "Point":
			return []
		longitude, latitude = geometry["coordinates"]
		if _valid_axis(latitude, 90) and _valid_axis(longitude, 180):
			return [
				{"key": "latitude", "label": _("Latitude"), "value": f"{latitude:.6f}"},
				{"key": "longitude", "label": _("Longitude"), "value": f"{longitude:.6f}"},
			]
	except (KeyError, TypeError, ValueError):
		pass
	return []


def _valid_axis(value, limit):
	return type(value) in (int, float) and -limit <= value <= limit and math.isfinite(value)
