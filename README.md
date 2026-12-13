# ScopePay

ScopePay helps agencies identify billable changes, agree on an affordable scope, and request a Stripe sandbox deposit.

## Run the application

Use Python 3.12. Install dependencies with `python -m pip install -r requirements.txt`. Run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8899` and open [the local app](http://127.0.0.1:8899). The app uses a local SQLite database when DATABASE_URL is absent. The designated Render deployment requires its existing PostgreSQL URL, public base URL and private session secret. Use the deployment's existing environment settings. Put local variables in a project-local, ignored .env.

Run the suite with `python -m pip install pytest` and `python -m pytest -q`. The payment suite uses provider fixtures. It is independent of Stripe mode or API keys.

## Live demonstration

1. Select **Try a sample project**. Each demo session owns a private copy. The sample agreement and request are prefilled. Optionally select [NW-104.pdf](fixtures/NW-104.pdf) to demonstrate page evidence.
2. Confirm the agreed baseline and select **Review changes**. Point out the included mobile fix, the previously paid calendar integration, and $1,200 of new work. The page identifies whether the result came from OpenAI or the example.
3. Approve and share the quote. Open the buyer link in a private browser window. The buyer needs no account.
4. Enter $900 and select WhatsApp and chatbot as must-haves. The $800 package defers multilingual support and requires $240 now. The $1,080 full package is $180 over budget and requires $324 now.
5. Choose the full package explicitly. Enter synthetic buyer details, confirm, and open the hosted Stripe sandbox invoice. Keep the ScopePay receipt open for status updates.
6. With the designated, organizer-approved sandbox, use a Stripe test card. Check the successful provider payment and webhook delivery. The receipt and agency quotation show $324 received and $756 remaining after verification. If the webhook is pending, report it as pending.

## Deploy and verify

Preserve the designated repository history and push to main with an authorized login. Use the existing Render web service and PostgreSQL database. Build with `pip install -r requirements.txt`. Start with `uvicorn app.main:app --host 0.0.0.0 --port $PORT`. Check /healthz for the release identifier and PostgreSQL dialect. Run a fresh guest flow after deployment and retest after restarting.

After confirming the organizer assigned the configured sandbox, set STRIPE_SANDBOX_APPROVED=true. The gateway also checks the test key prefix, Stripe account identity and the balance's sandbox mode before invoice creation. Reuse /webhooks/stripe and the existing invoice.paid, invoice.payment_failed and invoice.voided subscriptions. Available models are determined by the configured OpenAI project at runtime. The demo has a labelled synthetic fallback.

ScopePay supports one sandbox merchant and USD. Password recovery, email, collecting the remaining balance, handling post-payment refunds, and production merchant onboarding are outside this release. Do not submit or demonstrate a real-money payment.
