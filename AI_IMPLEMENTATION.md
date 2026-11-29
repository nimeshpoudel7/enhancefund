# Where AI is used in EnhanceFund

Model: **Claude Haiku 5.5** (`claude-haiku-5-5`), set by `AI_MODEL` in `.env`.
Key: `ANTHROPIC_API_KEY` in `.env`. If it is empty, every feature falls back to plain rules (no AI).

**Rule used everywhere:** Python does the math and makes decisions. AI only reads, labels, turns
text into filters and writes explanations. AI never decides a score and never writes SQL.

---

## 1. Shared AI client (used by every feature)

| File | What it does |
|---|---|
| `enhancefund/ai_service.py` | The only place that calls Claude. `ask_json()` (structured JSON output), `ask_text()` (plain text), `redact()` (masks account numbers before sending), error handling, `is_configured()` |
| `enhancefund/ai_context.py` | Collects the facts AI is allowed to see: user, KYC status, loan, EMIs, investor wallet. No account numbers or passwords |

---

## 2. Bank statement analysis + risk score (borrower)

**Endpoint:** `POST /api/borrower/credit-statement/`
**UI:** `/bank-statement` → `enhancefund-react/src/components/borrower/BankStatementUpload.jsx`

| Step | File / function | AI? |
|---|---|---|
| Read PDF text | `borrower/statement_analysis.py` → `read_pdf()` | No |
| Extract transactions + categories (any bank) | `extract_with_ai()` | **Yes**: Claude returns JSON |
| Fallback (no key): Scotia/RBC regex + keyword labels | `extract_with_regex()`, `categorize_by_keywords()` | No |
| Income, DTI, NSF, gambling, buffer, declared vs verified | `compute_metrics()` | No (Python) |
| Fraud flags (balances, name vs KYC, edited PDF) | `detect_flags()` | No (Python) |
| Risk score 0-100 + tier A-E + reasons | `score_risk()` | No (fixed rules) |
| 3-4 line investor note | `explain()` | **Yes**: Claude writes text (template fallback) |
| Saved to DB | `borrower/views.py` → `CreditStatementAnalysis` | No |

**Uses the result:**
- `loans/pricing.py`: interest rate by tier (A -2% … E +7%). Not AI.
- `enhancefund-react/src/components/ai/RiskInsight.jsx`: shows the tier, AI note and "Why this score?".
- `borrower/management/commands/seed_dev_risk.py`: dev-only random ratings, scored with the real rules. Not AI.

---

## 3. AI loan search (investor)

**Endpoint:** `POST /api/loan/ai-search/`
**UI:** Browse Loans search bar → `enhancefund-react/src/components/ai/AiLoanSearch.jsx`

| Step | File / function | AI? |
|---|---|---|
| Text → filter JSON (tier, term, rate, amount, purpose, sort) | `loans/ai_search.py` → `interpret_query()` | **Yes** |
| Fallback (no key) | `parse_query_rules()` | No |
| Validate every value | `normalize_filters()` | No |
| Run Django ORM query | `apply_filters()`; view `AILoanSearch` in `loans/views.py` | No |

---

## 4. Support chatbot (all users)

**Endpoint:** `POST /api/assistant/chat/`
**UI:** "Ask EnhanceFund" button (+ Help & Support) → `enhancefund-react/src/components/ai/AssistantWidget.jsx`

| Step | File / function | AI? |
|---|---|---|
| Help-centre knowledge | `enhancefund/assistant_faq.md` | (data) |
| User's own data | `enhancefund/ai_context.py` → `user_context()` | No |
| Answer the question | `users/ai_assistant.py` → `answer()` | **Yes** |
| Fallback (no key) | `fallback_answer()` | No |
| View | `users/views.py` → `AssistantChatView` | No |

---

## 5. Staff loan summary (staff)

**Endpoint:** `GET /api/staff/loans/<id>/summary/` (list: `GET /api/staff/loans/`)
**UI:** Staff Portal → Loan Review → `enhancefund-react/src/components/staff/StaffLoanReviewPage.jsx`

| Step | File / function | AI? |
|---|---|---|
| Gather borrower + loan facts | `enhancefund/ai_context.py` | No |
| Paragraph + suggested decision + key points + concerns | `staff/ai.py` → `summarize_loan()` | **Yes** |
| Fallback (no key) | `template_summary()` | No |
| Business rules AI cannot override (no "approve" if KYC not verified or statement flagged) | `guard_recommendation()` | No |

---

## 6. Staff analytics in plain English (staff)

**Endpoint:** `POST /api/staff/analytics/`
**UI:** Staff Portal → Ask Analytics → `enhancefund-react/src/components/staff/StaffAnalyticsPage.jsx`

| Step | File / function | AI? |
|---|---|---|
| Question → pick 1 of 14 built-in reports + period + filters | `staff/ai.py` → `interpret_question()` | **Yes** |
| Fallback (no key) | `parse_question_rules()` | No |
| Run the report (Django ORM, no SQL generated) | `REPORTS` + `run_analytics()` | No |

---

## Tests that cover the AI features

Backend: `python manage.py test borrower loans users staff --settings=enhancefund.test_settings`
Frontend: `npm test` (in `enhancefund-react`)

AI calls are **mocked** in tests (`enhancefund/testing.py` → `ai_enabled()` / `ai_disabled()`),
so tests run without an API key and cost nothing.

| Feature | Backend test file | Frontend test file |
|---|---|---|
| Statement analysis + risk score | `borrower/tests.py` (metrics, scoring, flags, AI extraction, no-key fallback, real PDF, dev seed) | `src/components/ai/ai.test.jsx` (RiskInsight), `src/components/borrower/onboarding.test.jsx` |
| Risk-based interest rate | `loans/tests.py` → `PricingTests` | — |
| AI loan search | `loans/tests.py` → `FilterParsingTests`, `AISearchViewTests` | `src/components/ai/ai.test.jsx` (AiLoanSearch), `src/components/investor/dashboard/BrowseLoansPage.test.jsx` |
| Chatbot | `users/tests.py` → `AssistantTests` | `src/components/ai/ai.test.jsx` (AssistantWidget) |
| Staff loan summary | `staff/tests.py` → `StaffAITests` (summary, guard, template) | `src/components/staff/staff.test.jsx` |
| Staff analytics | `staff/tests.py` → `StaffAITests` (AI, rules, every report) | `src/components/staff/staff.test.jsx` |
| Staff access / security | `staff/tests.py` → `StaffAccountTests` | — |

**Not tested yet:** a real call to Claude (needs `ANTHROPIC_API_KEY`).
