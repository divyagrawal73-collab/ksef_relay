"""An account on the open test system of KSeF: a made-up company with a self-signed seal, which
the Ministry allows there and only there. Nobody has to sign up for it."""

import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ksef_relay import nip as numbers
from ksef_relay.client import Client, KsefUnavailable


def make_nip() -> str:
	while True:
		# Not a secret, only a number that nobody has to know.
		nine = str(random.randint(100_000_000, 999_999_999))  # noqa: S311
		for last in "0123456789":
			if numbers.is_nip(nine + last):
				return nine + last


def make_seal(nip: str):
	key = ec.generate_private_key(ec.SECP256R1())
	name = x509.Name(
		[
			x509.NameAttribute(NameOID.COUNTRY_NAME, "PL"),
			x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Firma Testowa"),
			x509.NameAttribute(NameOID.ORGANIZATION_IDENTIFIER, f"VATPL-{nip}"),
			x509.NameAttribute(NameOID.COMMON_NAME, "Firma Testowa"),
		]
	)
	now = datetime.now(timezone.utc)
	certificate = (
		x509.CertificateBuilder()
		.subject_name(name)
		.issuer_name(name)
		.public_key(key.public_key())
		.serial_number(x509.random_serial_number())
		.not_valid_before(now - timedelta(hours=1))
		.not_valid_after(now + timedelta(days=2))
		.sign(key, hashes.SHA256())
	)
	return key, certificate


def send_sample(buyer: str) -> None:
	"""Another made-up company sends an invoice to ours."""
	seller = make_nip()
	client = Client("Test", seller)
	client.sign_in_with_certificate(*make_seal(seller))
	session = client.open_session()
	session.send(make_sample(seller, buyer))
	session.close()


def make_sample(seller: str, buyer: str) -> bytes:
	now = datetime.now(ZoneInfo("Europe/Warsaw"))
	xml = (Path(__file__).parent / "schema" / "sample.xml").read_text("utf-8")
	for key, value in {
		"SELLER": seller,
		"BUYER": buyer,
		"MOMENT": f"{now.astimezone(timezone.utc):%Y-%m-%dT%H:%M:%SZ}",
		"TODAY": f"{now:%Y-%m-%d}",
		"DUE": f"{now + timedelta(days=14):%Y-%m-%d}",
		"NUMBER": f"{now:%Y%m%d/%H%M%S}",
	}.items():
		xml = xml.replace("{" + key + "}", value)
	return xml.encode()


def make_token(nip: str) -> str:
	client = Client("Test", nip)
	client.sign_in_with_certificate(*make_seal(nip))
	valid_to = datetime.now(timezone.utc) + timedelta(days=360)
	made = client.call(
		"POST",
		"/tokens/rev2",
		{
			"permissions": ["InvoiceRead", "InvoiceWrite"],
			"description": "Test connection",
			"validTo": valid_to.isoformat(),
		},
	)
	for _ in range(20):
		if client.call("GET", f"/tokens/rev2/{made['referenceNumber']}")["status"]["code"] == "Active":
			return made["token"]
		time.sleep(0.5)
	raise KsefUnavailable("The test token did not become active")
