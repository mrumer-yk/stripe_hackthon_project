# ScopePay | Cross-Border

**Builder** Umer Yakub Kudachi

**Problem** Agencies lose money when small client requests turn into unquoted work, especially when scope, approval, and payment live in separate email threads.

**Product** ScopePay compares a new request with the agreed scope and shows the supporting agreement excerpts. The agency reviews the changes and approves itemized prices. The buyer opens a private quotation link, sets a budget, compares feasible packages, and explicitly accepts a choice. A Stripe Hosted Invoice Page collects the requested sandbox deposit. ScopePay checks signed webhook events against the matching Stripe invoice and captured payment before marking the deposit received.

**Demo** Try the synthetic Northwind project. At a $900 budget, keep WhatsApp and the chatbot for $800, or choose all three additions for $1,080. The full package requests a $324 deposit and leaves $756 outstanding after payment.

**Links** [Designated GitHub repository](https://github.com/mrumer-yk/stripe_hackthon_project) · [Existing Render service](https://scopepay-ai-1no0.onrender.com/)

**Release status** Public application deployed on Render with PostgreSQL. Live PDF upload, OpenAI connectivity, quote publication, negotiation, and an unpaid receipt were verified. The exact Northwind sample may show a labelled example if OpenAI classifications differ. The configured Stripe account and sandbox mode passed read-only verification. A paid sandbox transaction and its webhook delivery are pending confirmation of the event sandbox assignment.
