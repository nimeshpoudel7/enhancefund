"""Shared helpers for the AI feature tests."""
from contextlib import contextmanager
from unittest import mock

from django.contrib.auth.models import Group

from borrower.models import Borrower
from users.models import User

_counter = {"n": 0}


def make_user(role="borrower", first_name="Jane", last_name="Doe", checklist=None, **extra):
    _counter["n"] += 1
    n = _counter["n"]
    user = User.objects.create_user(
        email=f"{role}{n}@example.com",
        phone_number=f"555000{n:04d}",
        password="pass12345",
        role=role,
        first_name=first_name,
        last_name=last_name,
        checklist=checklist if checklist is not None else ["CREDIT_STATEMENT"],
        **extra,
    )
    group, _ = Group.objects.get_or_create(name=role.capitalize())
    user.groups.add(group)
    return user


def make_borrower(annual_income=60000, **user_kwargs):
    user = make_user("borrower", **user_kwargs)
    return Borrower.objects.create(user=user, employment_status="employed", annual_income=annual_income)


@contextmanager
def ai_enabled(json_reply=None, text_reply="AI text"):
    """Pretend an API key is set and stub the two AI entry points."""
    with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "test-key"}), \
            mock.patch("enhancefund.ai_service.ask_json", return_value=json_reply) as ask_json, \
            mock.patch("enhancefund.ai_service.ask_text", return_value=text_reply) as ask_text:
        yield ask_json, ask_text


@contextmanager
def ai_disabled():
    with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}):
        yield
