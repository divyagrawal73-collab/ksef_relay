"""Tax numbers: the Polish NIP and those of other countries."""

import re

WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)
EU = [
	"AT",
	"BE",
	"BG",
	"CY",
	"CZ",
	"DK",
	"EE",
	"FI",
	"FR",
	"DE",
	"EL",
	"HR",
	"HU",
	"IE",
	"IT",
	"LV",
	"LT",
	"LU",
	"MT",
	"NL",
	"PT",
	"RO",
	"SK",
	"SI",
	"ES",
	"SE",
	"XI",
]


def is_nip(number: str) -> bool:
	if not re.fullmatch(r"[1-9]((\d[1-9])|([1-9]\d))\d{7}", number, re.ASCII):
		return False
	return sum(int(d) * w for d, w in zip(number, WEIGHTS, strict=False)) % 11 == int(number[9])


def clean(number: str | None) -> str:
	return re.sub(r"[\s.\-/]", "", number or "").upper()


def read_nip(number: str | None) -> str | None:
	number = clean(number).removeprefix("PL")
	return number if is_nip(number) else None


def read_eu(number: str | None, country: str) -> tuple[str, str] | None:
	"""Country prefix and number of an EU tax number. The prefix may be missing."""
	number = clean(number)
	prefix = {"GR": "EL"}.get(number[:2], number[:2])
	if prefix in EU:
		number = number[2:]
	else:
		prefix = {"GR": "EL"}.get(country, country)
	if prefix in EU and re.fullmatch(r"[0-9A-Z+*]{1,12}", number, re.ASCII):
		return prefix, number
	return None
