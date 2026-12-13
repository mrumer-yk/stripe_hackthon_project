# ScopePay | Cross-Border

**Builder** Umer Yakub Kudachi

**Problem** Agencies lose money when small client requests turn into unquoted work, especially when scope, approval, and payment live in separate email threads.

**Product** ScopePay compares a new request with the agreed scope and shows the supporting agreement excerpts. The agency reviews the changes and approves itemized prices. The buyer opens a private quotation link, sets a budget, compares feasible packages, and explicitly accepts a choice. A Stripe Hosted Invoice Page collects the requested sandbox deposit. ScopePay checks signed webhook events against the matching Stripe invoice and captured payment before marking the deposit received.

**Demo** Try the synthetic Northwind project. At a $900 budget, keep WhatsApp and the chatbot for $800, or choose all three additions for $1,080. The full package requests a $324 deposit and leaves $756 outstanding after payment.

**Links** [Designated GitHub repository](https://github.com/mrumer-yk/stripe_hackthon_project) · [Existing Render service](https://scopepay-ai-1no0.onrender.com/)

**Release status** Public application deployed on Render with PostgreSQL. Verified NW-104 PDF upload, live OpenAI connectivity, quote publication, budget negotiation, and Stripe sandbox receipts on the buyer and agency views. The exact synthetic example is labelled when shown after a model classification differs.

**Sandbox verification** The $1,080 package received $324 and retained a $756 balance on invoice `in_1Um5rLSWpiWQnRzIqLxkQulP`. The $800 package received $240 and retained a $560 balance on invoice `in_1Um5wwSWpiWQnRzIKjzQSSxh`. ScopePay verified signed webhook delivery. The full-package test also passed a card decline, retry on the same invoice, and replay without double credit.

**Tests** 38 local tests passed. Chrome verified desktop and 375 px buyer flows. The public deployment verified PostgreSQL persistence across redeploys. The demo supports USD and one sandbox merchant.
