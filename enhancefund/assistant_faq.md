# EnhanceFund help centre (used by the AI assistant)

## About EnhanceFund
EnhanceFund is a peer-to-peer lending platform. Borrowers request loans, investors fund them, and borrowers repay in instalments (EMIs) that go back to investors with interest.

## Account setup steps
1. Register (email, phone, password, date of birth).
2. Add your address.
3. KYC identity verification through Stripe Identity (photo ID + selfie).
4. Add bank account details (used for withdrawals).
5. Borrowers only: upload a recent bank statement (PDF) for the credit analysis.

## KYC
- KYC is done by Stripe Identity. Open the KYC page and follow the Stripe link.
- "We are processing your KYC" means Stripe still needs input or is reviewing. Finish the Stripe flow, then press check status again.
- If KYC failed, start it again from the KYC page with a clear photo of a valid, non-expired ID.
- KYC normally completes within a few minutes once all photos are submitted.

## Bank statement & risk score (borrowers)
- Upload a PDF statement downloaded from online banking (not a photo or scan), max 10MB. Statements from any bank are supported.
- We read income, regular bills, other loan payments, bounced payments (NSF) and gambling spend, then compute a risk score from 0 (safest) to 100.
- Tiers: A (0-20) very low risk, B (21-40) low, C (41-60) medium, D (61-80) high, E (81-100) very high.
- The score is calculated by fixed rules, not by AI. AI only reads the statement and writes the explanation.
- Uploading a newer statement creates a new score; investors see the latest one.

## Interest rates (borrowers)
- Rate = 10% base + payment frequency adjustment (monthly +0%, every 3 months +1.5%, one-time +5.5%) + risk tier adjustment (A -2%, B 0%, C +2%, D +4.5%, E +7%).
- Borrowers without a rated statement are priced as tier C.
- A 3% platform fee is deducted from the loan amount you receive (you receive 97%).
- Use the loan calculator to see total payable and the payment schedule before applying.

## Loans (borrowers)
- You can have only one open loan at a time. Repay or close it before applying again.
- A loan is listed to investors and becomes active once it is fully funded; instalment due dates are set at that point.
- Pay EMIs from the My Loans page. Missing an EMI marks it as missed and hurts your future risk score.
- If you cannot pay on time, contact support before the due date.

## Investing (investors)
- Add money to your wallet with "Add Fund" (card payment via Stripe).
- Browse open loans, check the risk tier and AI risk note, and invest any amount up to the remaining amount.
- Expected return is shown before you invest. Investors earn 97% of the loan's interest rate (the platform keeps a 3% share).
- Returns are credited as borrowers repay. Lending carries risk: a borrower can pay late or default.
- Spread money across several loans and tiers to reduce risk.

## Wallet & withdrawals
- Your wallet balance is shown at the top of the dashboard.
- Withdraw with "Withdraw Fund". The amount must be less than or equal to your balance.
- Withdrawals are paid to your linked bank account through Stripe and show as "processing" until the bank receives them (usually 2-5 business days).

## Security
- Never share your password. EnhanceFund staff will never ask for it.
- Statements are processed only for credit assessment; account numbers are masked before AI processing.

## Contact
- For anything the assistant cannot answer, email support (address shown in the app footer) with your registered email.
