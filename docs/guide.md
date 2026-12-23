# Guide

## 1. Try it

1. Open **KSeF Relay > Connections** and add a connection for your company. Leave the system at **Test**.
2. Click **Connect to the test system**. KSeF Relay makes up a company there.
3. Submit a Sales Invoice. After some seconds it shows a KSeF number and a QR code.

The test system is open to everybody, so names, addresses, tax numbers, items, purchase orders and bank accounts are replaced before sending. Dates, invoice numbers and amounts are not.

## 2. Prepare your data

| What | Where |
| --- | --- |
| Address of your company, with country | Address, linked to the company |
| Tax ID and address of each business customer | Customer |
| Private persons | Customer type *Individual*, no Tax ID |
| One tax account with one VAT rate per line | Sales Taxes and Charges Template, Item Tax Template |
| Why a line has no VAT | *KSeF VAT code* in the tax template, or on the invoice |

The codes: **0 KR** 0 % in Poland, **0 WDT** goods to another EU country, **0 EX** export, **zw** exempt (also enter the legal basis), **np I** outside Poland, **np II** services to a business in the EU (art. 100 ust. 1 pkt 4), **oo** reverse charge. The item comes first, then the invoice, then the tax template. If you are not sure which one is right, ask your accountant: KSeF does not check it.

Shipping and other charges have to be an item. KSeF has no place for them among the taxes.

## 3. Go live

1. In the taxpayer application of KSeF, make a **token** with the permissions to issue and to view invoices, or a **certificate** of the type *Authentication*. A certificate lasts up to two years, a token one year at most.
2. Change the connection to **Demo** or **Production**, and enter the NIP and the token or certificate. Demo knows your real company but has no legal effect.
3. Set **Start with invoices of**. Earlier ones stay out of KSeF.
4. Click **Test the connection**.
5. Send one invoice, open it with **Look it up in KSeF**, and compare it with yours.

Invoices you submitted since that day appear under **Send earlier invoices**.

## 4. Get the invoices of suppliers

1. In the connection, tick **Fetch the invoices of suppliers** and choose the **Account for input VAT**. The token or certificate needs the permission to view invoices.
2. New ones appear under **From suppliers**, every 20 minutes. KSeF itself shows an invoice after two to three minutes. The first round goes back to the day in **Start with invoices of**.
3. Open one. If the supplier is new, click **Add as supplier**.
4. Click **Make Purchase Invoice**. Check the saved draft and its accounts, then submit it. If its total differs from the one in KSeF, you are told.

An invoice in another currency needs a payable account in that currency. Check the exchange rate in the draft: ERPNext uses its own, not the one the supplier used for the VAT. A simplified invoice becomes one row, because it has no amounts per item.

Rows have no item, unless a barcode or the *Supplier Part Number* in the item matches. If a price has more digits than ERPNext keeps, the row has the quantity 1 and the exact amount, and the real quantity is in its text.

Corrections, advance and settlement invoices can be read here, but not turned into a draft. Enter them by hand and choose them in the field **Purchase Invoice**. Use **Put aside** for what you do not want to book. Whether you may deduct the VAT is not checked.

In the test system, **Suppliers > Send us a sample invoice** lets a made-up company send you one.

## What a status means

| Status | Meaning |
| --- | --- |
| Waiting | Goes out within five minutes. A credit note waits for the invoice it corrects, a future invoice for its day (in Poland). |
| Sending | On its way. The invoice cannot be cancelled now. |
| Accepted | KSeF has it. In production it cannot be cancelled any more. Make a credit note. |
| Rejected | KSeF refused it. Read the message, repair the cause and click **Send to KSeF**. |
| Not ready | Something is missing in ERPNext. |
| Not needed | A private person, or an opening invoice. |

Who made the invoice gets a notification when it is rejected.

## Good to know

- **The date counts.** An invoice that arrives after its date is treated by KSeF as issued offline, and has to arrive by the next working day. So look at *Waiting* before you go home.
- **The number has to be new.** KSeF accepts each invoice number once in ten years.
- **Credit notes:** make them from the invoice with *Create > Return*. They hold the difference, with negative quantities. A credit note for an invoice from before KSeF is marked as such.
- **Point of sale:** ERPNext sums up the sales of a shift in Sales Invoices. Those are sent, if the customer is a business.
- **Rounded totals:** the invoice total stays exact, and the rounding is shown as a separate settlement.
- **Own print formats:** put `{{ ksef_qr(doc) }}` where the QR code should be. It stays empty until KSeF has the invoice.
- **Your own numbers:** two companies in one site are fine. Each has its own connection.
- **Uninstalling** removes the KSeF fields and the stored receipts. Download what you want to keep first.

This guide is not tax advice.
