"""Talks to the KSeF API 2.0 of the Polish Ministry of Finance. Knows nothing about ERPNext.

Documentation: https://github.com/CIRFMF/ksef-api"""

import base64
import hashlib
import os
import re
import time
from datetime import datetime, timezone

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ksef_relay.signature import sign

HOSTS = {
	"Test": ("https://api-test.ksef.mf.gov.pl/v2", "https://qr-test.ksef.mf.gov.pl"),
	"Demo": ("https://api-demo.ksef.mf.gov.pl/v2", "https://qr-demo.ksef.mf.gov.pl"),
	"Production": ("https://api.ksef.mf.gov.pl/v2", "https://qr.ksef.mf.gov.pl"),
}
FORM = {"systemCode": "FA (3)", "schemaVersion": "1-0E", "value": "FA"}
TIMEOUT = 30


class KsefError(Exception):
	"""KSeF answered, and the answer is no."""

	def __init__(self, message: str, code: int = 0):
		super().__init__(message)
		self.code = code


class KsefUnavailable(Exception):
	"""No answer, or one that says to try again later. A request may have arrived all the same."""

	def __init__(self, message: str, wait: int = 0):
		super().__init__(message)
		self.wait = wait


def b64(data: bytes) -> str:
	return base64.b64encode(data).decode()


def sha256(data: bytes) -> bytes:
	return hashlib.sha256(data).digest()


class Client:
	def __init__(self, environment: str, nip: str):
		self.url, self.qr_url = HOSTS[environment]
		self.nip = nip
		self.http = requests.Session()
		self.access = None  # the short-lived token of this connection
		self.keys = None

	# ---------------------------------------------------------------- requests

	def call(self, method: str, path: str, data=None, token: str | None = None, xml: bytes | None = None):
		headers = {"Accept": "application/json, application/xml", "X-Error-Format": "problem-details"}
		token = token or self.access
		if token:
			headers["Authorization"] = f"Bearer {token}"
		if xml is not None:
			headers["Content-Type"] = "application/xml"
		try:
			answer = self.http.request(
				method,
				self.url + path,
				json=data,
				data=xml,
				headers=headers,
				timeout=TIMEOUT,
				allow_redirects=False,
			)
		except requests.RequestException as e:
			raise KsefUnavailable(f"KSeF did not answer ({type(e).__name__})") from None
		if answer.status_code == 429:
			wait = answer.headers.get("Retry-After", "")
			raise KsefUnavailable("KSeF asks to slow down", int(wait) if wait.isdigit() else 60)
		if answer.status_code >= 500:
			raise KsefUnavailable(f"KSeF is not available (HTTP {answer.status_code})")
		if answer.status_code >= 300:
			raise KsefError(explain(answer), answer.status_code)
		if "json" in answer.headers.get("Content-Type", ""):
			return answer.json()
		return answer.content

	def get_key(self, usage: str):
		"""The newest public key of the Ministry for this purpose, and its id."""
		if self.keys is None:
			self.keys = self.call("GET", "/security/public-key-certificates")
		now = datetime.now(timezone.utc)
		usable = [
			k
			for k in self.keys
			if usage in k["usage"] and parse_time(k["validFrom"]) <= now <= parse_time(k["validTo"])
		]
		if not usable:
			raise KsefUnavailable("KSeF offers no key for encryption")
		newest = max(usable, key=lambda k: parse_time(k["validFrom"]))
		certificate = x509.load_der_x509_certificate(base64.b64decode(newest["certificate"]))
		return certificate.public_key(), newest["publicKeyId"]

	def encrypt(self, usage: str, data: bytes) -> dict:
		key, key_id = self.get_key(usage)
		oaep = rsa_padding.OAEP(rsa_padding.MGF1(hashes.SHA256()), hashes.SHA256(), None)
		return {"value": b64(key.encrypt(data, oaep)), "publicKeyId": key_id}

	# ---------------------------------------------------------------- signing in

	def sign_in(self, ksef_token: str) -> None:
		challenge = self.call("POST", "/auth/challenge")
		secret = self.encrypt("KsefTokenEncryption", f"{ksef_token}|{challenge['timestampMs']}".encode())
		started = self.call(
			"POST",
			"/auth/ksef-token",
			{
				"challenge": challenge["challenge"],
				"contextIdentifier": {"type": "Nip", "value": self.nip},
				"encryptedToken": secret["value"],
				"publicKeyId": secret["publicKeyId"],
			},
		)
		self.finish_sign_in(started)

	def sign_in_with_certificate(self, key, certificate) -> None:
		challenge = self.call("POST", "/auth/challenge")["challenge"]
		request = (
			'<AuthTokenRequest xmlns="http://ksef.mf.gov.pl/auth/token/2.0">'
			f"<Challenge>{challenge}</Challenge><ContextIdentifier><Nip>{self.nip}</Nip></ContextIdentifier>"
			"<SubjectIdentifierType>certificateSubject</SubjectIdentifierType></AuthTokenRequest>"
		)
		self.finish_sign_in(self.call("POST", "/auth/xades-signature", xml=sign(request, key, certificate)))

	def finish_sign_in(self, started: dict) -> None:
		token = started["authenticationToken"]["token"]
		for wait in (0.3, 0.7, 1, 2, 3, 5, 8, 10):
			status = self.call("GET", f"/auth/rev2/{started['referenceNumber']}", token=token)["status"]
			if status["code"] == 200:
				self.access = self.call("POST", "/auth/token/redeem", token=token)["accessToken"]["token"]
				return
			if status["code"] != 100:
				raise KsefError(describe(status), status["code"])
			time.sleep(wait)
		raise KsefUnavailable("KSeF is slow to sign in")

	# ---------------------------------------------------------------- sending

	def open_session(self) -> "InvoiceSession":
		return InvoiceSession(self)

	def get_invoice(self, session: str, reference: str) -> dict:
		return self.call("GET", f"/sessions/{session}/invoices/{reference}")

	def get_receipt(self, session: str, number: str) -> bytes:
		"""The UPO: the signed proof that KSeF has the invoice."""
		return self.call("GET", f"/sessions/{session}/invoices/ksef/{number}/upo")

	def download(self, number: str) -> bytes:
		return self.call("GET", f"/invoices/ksef/{number}")

	def get_link(self, date: str, digest: bytes) -> str:
		"""The address in the QR code. Dates are day-month-year there."""
		year, month, day = date.split("-")
		code = base64.urlsafe_b64encode(digest).decode().rstrip("=")
		return f"{self.qr_url}/invoice/{self.nip}/{day}-{month}-{year}/{code}"


class InvoiceSession:
	"""An open session. Every invoice in it is encrypted with the same key."""

	def __init__(self, client: Client):
		self.client = client
		self.key, self.iv = os.urandom(32), os.urandom(16)
		secret = client.encrypt("SymmetricKeyEncryption", self.key)
		self.reference = client.call(
			"POST",
			"/sessions/online",
			{
				"formCode": FORM,
				"encryption": {
					"encryptedSymmetricKey": secret["value"],
					"initializationVector": b64(self.iv),
					"publicKeyId": secret["publicKeyId"],
				},
			},
		)["referenceNumber"]

	def send(self, xml: bytes, offline: bool = False) -> str:
		padder = padding.PKCS7(128).padder()
		padded = padder.update(xml) + padder.finalize()
		encryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).encryptor()
		secret = encryptor.update(padded) + encryptor.finalize()
		return self.client.call(
			"POST",
			f"/sessions/online/{self.reference}/invoices",
			{
				"invoiceHash": b64(sha256(xml)),
				"invoiceSize": len(xml),
				"encryptedInvoiceHash": b64(sha256(secret)),
				"encryptedInvoiceSize": len(secret),
				"encryptedInvoiceContent": b64(secret),
				"offlineMode": offline,
			},
		)["referenceNumber"]

	def close(self) -> None:
		self.client.call("POST", f"/sessions/online/{self.reference}/close")


def parse_time(text: str) -> datetime:
	"""Python before 3.11 does not read more or fewer than six digits of a second."""
	text = re.sub(r"\.\d+", "", text).replace("Z", "+00:00")
	return datetime.fromisoformat(text)


def describe(status: dict) -> str:
	return ": ".join([status.get("description") or "", " ".join(status.get("details") or [])]).strip(": ")


def explain(answer) -> str:
	try:
		body = answer.json()
	except ValueError:
		return f"KSeF answered HTTP {answer.status_code}"
	parts = [str(body.get(k)) for k in ("title", "detail") if body.get(k)]
	for item in body.get("errors") or []:
		parts += [str(item.get("description") or ""), *[str(x) for x in item.get("details") or []]]
	return " ".join(dict.fromkeys(p for p in parts if p)) or f"KSeF answered HTTP {answer.status_code}"
