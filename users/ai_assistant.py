"""Support chatbot: answers from the help-centre FAQ + the signed-in user's own data."""
import json
import logging
from pathlib import Path

from enhancefund import ai_service
from enhancefund.ai_context import user_context
from enhancefund.ai_service import AIServiceError

logger = logging.getLogger(__name__)

FAQ_PATH = Path(__file__).resolve().parent.parent / "enhancefund" / "assistant_faq.md"
MAX_HISTORY = 8
MAX_MESSAGE_CHARS = 1000

_faq_cache = None


def faq_text():
    global _faq_cache
    if _faq_cache is None:
        _faq_cache = FAQ_PATH.read_text(encoding="utf-8")
    return _faq_cache


def system_prompt():
    # FAQ first and identical for every request, so it can be prompt-cached.
    return f"""You are the EnhanceFund support assistant inside the web app.

Answer using ONLY the help centre below and the USER DATA given with each question.
- Be short and friendly: 1-4 sentences or a few bullets. Use the user's real numbers and dates when relevant.
- If the answer is not in the help centre or the user data, say you don't know and suggest contacting support. Never guess amounts, dates or policies.
- You cannot take actions (pay, invest, withdraw, change accounts). Tell the user which page to use instead.
- Never ask for passwords, card numbers or full bank account numbers.
- Do not give personal financial or legal advice.

<help_centre>
{faq_text()}
</help_centre>"""


def clean_history(history):
    messages = []
    for item in history or []:
        if not isinstance(item, dict):
            continue
        role, content = item.get("role"), str(item.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            messages.append({"role": role, "content": content[:MAX_MESSAGE_CHARS]})
    messages = messages[-MAX_HISTORY:]
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    return messages


def fallback_answer(message, context):
    """Small rule-based answers so the widget still helps when no API key is set."""
    text = message.lower()
    loan = context.get("current_loan") or {}
    if any(word in text for word in ("emi", "next payment", "installment", "instalment", "due")):
        nxt = loan.get("next_installment")
        if nxt:
            return f"Your next EMI is instalment #{nxt['number']} for ${nxt['amount_due']:,.2f}, due {nxt['due_date']}."
        return "You have no upcoming EMI right now."
    if "balance" in text or "wallet" in text:
        balance = (context.get("investor") or {}).get("wallet_balance")
        if balance is None:
            balance = (context.get("borrower_profile") or {}).get("wallet_balance") if isinstance(context.get("borrower_profile"), dict) else None
        if balance is not None:
            return f"Your wallet balance is ${balance:,.2f}."
    if "kyc" in text or "verify" in text:
        return f"Your KYC status is: {context['kyc_status'].replace('_', ' ')}. Next step: {context['onboarding']['next_step']}."
    if "withdraw" in text:
        return "Use Withdraw Fund. The amount must be within your balance; payouts usually reach your bank in 2-5 business days."
    return "I can help with EMIs, balance, KYC, withdrawals, loans and investing. For anything else, please contact support."


def answer(user, message, history=None):
    context = user_context(user)
    if not ai_service.is_configured():
        return fallback_answer(message, context), "rules"

    messages = clean_history(history)
    messages.append({
        "role": "user",
        "content": f"USER DATA (JSON): {json.dumps(context, default=str)}\n\nQUESTION: {message}",
    })
    try:
        reply = ai_service.ask_text(system_prompt(), messages, max_tokens=1000)
        return reply, "ai"
    except AIServiceError as exc:
        logger.warning("Assistant AI failed, using fallback: %s", exc)
        return fallback_answer(message, context), "rules"
