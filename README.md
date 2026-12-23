# KSeF Relay

Send the sales invoices of ERPNext to KSeF, the Polish e-invoice system, and get the invoices of your suppliers from there. *[Po polsku](docs/przewodnik.md)*

> **New app.** Invoices made in ERPNext with every VAT case below, corrections, other currencies and discounts were accepted by the official **test** system of the Ministry of Finance. Nobody has used it in production yet. Start with the test or demo system, let your accountant look at the results, and please [tell us](docs/support.md) how it went.

- **Submit, and it is sent.** The invoice goes out in the background. The KSeF number and the QR code appear on the invoice and on every print.
- **Mistakes show up early.** Every invoice is checked against the official schema before you can submit it. The message says what is missing, for example a wrong NIP.
- **Never twice.** If the connection breaks in the middle, KSeF Relay asks KSeF what arrived. It compares the content before it calls an invoice accepted.
- **Try it without signing up.** The test system needs one click. Names, addresses, tax numbers and items are replaced before anything goes there.
- **Invoices of suppliers arrive by themselves.** Look at one, and make a draft of a Purchase Invoice from it with one click.
- **Your proof.** The XML and the official receipt (UPO) are kept with each invoice.
- **No server in between.** Your site talks to the Ministry directly.

## What it can do

- VAT of 23, 22, 8, 7, 5, 4 and 3 %, several rates on one invoice, discounts, prices with tax
- 0 % in Poland, goods to other EU countries, export, exempt, outside Poland, reverse charge
- Other currencies, with the VAT in PLN at the rate of the invoice
- Credit notes and debit notes, linked to the KSeF number of the invoice they correct
- Split payment, cash accounting, billing periods, purchase order numbers, bank account, KRS, REGON and BDO
- Invoices of suppliers: lines, VAT and total as in KSeF, supplier found by NIP, items by barcode or supplier part number
- Signing in with a KSeF token or a KSeF certificate, and a reminder before it ends
- Screens in English and Polish

## What it does not do

- **Advance and settlement invoices** (ZAL, ROZ), **margin schemes**, self-billing, attachments, and the invoices of VAT groups or local government units
- **Corrections, advance and settlement invoices of suppliers** arrive and can be read, but you enter them in ERPNext by hand. Nothing is booked without you.
- **Very many purchases.** KSeF allows 64 downloads an hour; the app uses up to 45, and the rest follows later.
- **Offline certificates.** While KSeF is away, invoices wait and go out later. They carry no second QR code, so do not hand them to a customer before they have a KSeF number.
- **JPK files** and other returns
- Companies whose books are not kept in PLN

## What it needs

ERPNext 15 or 16. For real invoices, a token or certificate from the taxpayer application of KSeF.

## Help

[Guide](docs/guide.md) · [Przewodnik](docs/przewodnik.md) · [Support](docs/support.md) · [Privacy](docs/privacy.md) · [Terms](docs/terms.md)

## Tests

```bash
bench --site test.localhost run-tests --app ksef_relay
```

## License

GPL-3.0. The files in `ksef_relay/schema` are the official schemas of the Ministry of Finance; only the place of one import was changed. This app is not made or endorsed by the Ministry.
