import base64
import binascii
from io import BytesIO

import frappe
from frappe import _
from PIL import Image, ImageOps


def decode_photo(value):
	if len(value) > 5_600_000:
		frappe.throw(_("Choose a valid JPEG or PNG photo under 4 MB."))
	try:
		content = base64.b64decode(value, validate=True)
	except (ValueError, binascii.Error):
		frappe.throw(_("Choose a readable JPEG or PNG photo."))
	if len(content) <= 4 * 1024 * 1024:
		try:
			with Image.open(BytesIO(content), formats=["JPEG", "PNG"]) as image:
				if image.width * image.height <= 20_000_000:
					extension = "jpg" if image.format == "JPEG" else "png"
					image.verify()
					return content, extension
		except (OSError, SyntaxError, Image.DecompressionBombError):
			pass
	frappe.throw(_("Choose a valid JPEG or PNG photo under 4 MB."))


def thumbnail(content):
	try:
		with Image.open(BytesIO(content), formats=["JPEG", "PNG"]) as image:
			if image.width * image.height <= 20_000_000:
				image.thumbnail((360, 360))
				output = BytesIO()
				ImageOps.exif_transpose(image).save(output, format="PNG")
				return output.getvalue()
	except (OSError, SyntaxError, Image.DecompressionBombError):
		pass
	frappe.throw(_("The receipt image could not be opened."))
