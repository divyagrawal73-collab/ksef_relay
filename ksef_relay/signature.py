"""Signs the sign-in request with a certificate (XAdES, enveloped)."""

import base64
from datetime import datetime, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from lxml import etree

DS, XADES = "http://www.w3.org/2000/09/xmldsig#", "http://uri.etsi.org/01903/v1.3.2#"
C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
SHA = "http://www.w3.org/2001/04/xmlenc#sha256"
METHODS = "http://www.w3.org/2001/04/xmldsig-more#"


def b64(data: bytes) -> str:
	return base64.b64encode(data).decode()


def digest(data: bytes) -> str:
	algorithm = hashes.Hash(hashes.SHA256())
	algorithm.update(data)
	return b64(algorithm.finalize())


def canonical(element) -> bytes:
	return etree.tostring(element, method="c14n", exclusive=True)


def read_certificate(text: str) -> x509.Certificate:
	"""PEM, or the bare base64 that some programs save."""
	text = text.strip()
	if text.startswith("-----"):
		return x509.load_pem_x509_certificate(text.encode())
	return x509.load_der_x509_certificate(base64.b64decode(text))


def read_key(text: str, password: str | None = None):
	key = serialization.load_pem_private_key(text.strip().encode(), password.encode() if password else None)
	if not isinstance(key, rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey):
		raise ValueError("Only RSA and EC keys can sign")
	return key


def write_key(key) -> str:
	return key.private_bytes(
		serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
	).decode()


def belong_together(certificate, key) -> bool:
	return certificate.public_key().public_numbers() == key.public_key().public_numbers()


def sign_bytes(key, data: bytes) -> bytes:
	if isinstance(key, rsa.RSAPrivateKey):
		return key.sign(data, padding.PKCS1v15(), hashes.SHA256())
	# XML signatures want the two numbers one after the other, not wrapped in DER.
	size = (key.curve.key_size + 7) // 8
	r, s = decode_dss_signature(key.sign(data, ec.ECDSA(hashes.SHA256())))
	return r.to_bytes(size, "big") + s.to_bytes(size, "big")


def sign(xml: str, key, certificate) -> bytes:
	root = etree.fromstring(xml.encode())
	der = certificate.public_bytes(serialization.Encoding.DER)
	method = "rsa-sha256" if isinstance(key, rsa.RSAPrivateKey) else "ecdsa-sha256"
	body = digest(canonical(root))
	signature = etree.fromstring(
		f"""<ds:Signature xmlns:ds="{DS}" Id="Signature"><ds:SignedInfo><ds:CanonicalizationMethod Algorithm="{C14N}"/>
<ds:SignatureMethod Algorithm="{METHODS}{method}"/>
<ds:Reference URI=""><ds:Transforms><ds:Transform Algorithm="{DS}enveloped-signature"/><ds:Transform Algorithm="{C14N}"/></ds:Transforms>
<ds:DigestMethod Algorithm="{SHA}"/><ds:DigestValue>{body}</ds:DigestValue></ds:Reference>
<ds:Reference URI="#SignedProperties" Type="http://uri.etsi.org/01903#SignedProperties"><ds:Transforms><ds:Transform Algorithm="{C14N}"/></ds:Transforms>
<ds:DigestMethod Algorithm="{SHA}"/><ds:DigestValue/></ds:Reference></ds:SignedInfo><ds:SignatureValue/>
<ds:KeyInfo><ds:X509Data><ds:X509Certificate>{b64(der)}</ds:X509Certificate></ds:X509Data></ds:KeyInfo>
<ds:Object><xades:QualifyingProperties xmlns:xades="{XADES}" Target="#Signature"><xades:SignedProperties Id="SignedProperties"><xades:SignedSignatureProperties>
<xades:SigningTime>{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}</xades:SigningTime>
<xades:SigningCertificate><xades:Cert><xades:CertDigest><ds:DigestMethod Algorithm="{SHA}"/><ds:DigestValue>{digest(der)}</ds:DigestValue></xades:CertDigest>
<xades:IssuerSerial><ds:X509IssuerName/><ds:X509SerialNumber>{certificate.serial_number}</ds:X509SerialNumber></xades:IssuerSerial></xades:Cert></xades:SigningCertificate>
</xades:SignedSignatureProperties></xades:SignedProperties></xades:QualifyingProperties></ds:Object></ds:Signature>"""
	)
	signature.find(f".//{{{DS}}}X509IssuerName").text = certificate.issuer.rfc4514_string()
	root.append(signature)
	properties = signature.find(f".//{{{XADES}}}SignedProperties")
	signature.findall(f".//{{{DS}}}Reference/{{{DS}}}DigestValue")[1].text = digest(canonical(properties))
	info = canonical(signature.find(f"{{{DS}}}SignedInfo"))
	signature.find(f"{{{DS}}}SignatureValue").text = b64(sign_bytes(key, info))
	return etree.tostring(root, xml_declaration=True, encoding="UTF-8")
