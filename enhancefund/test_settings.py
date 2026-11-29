"""
Settings for running tests locally without the remote Postgres:
    python manage.py test --settings=enhancefund.test_settings

ArrayField (users.checklist) is Postgres-only; for SQLite we store lists as JSON text.
"""
import json
import sqlite3

from .settings import *  # noqa: F401,F403

sqlite3.register_adapter(list, json.dumps)

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}
STATICFILES_STORAGE = "django.contrib.staticfiles.storage.StaticFilesStorage"
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
# Investment.status has no max_length (valid on Postgres only)
SILENCED_SYSTEM_CHECKS = ["fields.E120"]

# Same behaviour as the Postgres backend: CharField without max_length -> plain varchar.
from django.db.backends.sqlite3.base import DatabaseWrapper  # noqa: E402

DatabaseWrapper.data_types = {
    **DatabaseWrapper.data_types,
    "CharField": lambda data: "varchar" if data.get("max_length") is None else "varchar(%(max_length)s)" % data,
}

# ArrayField is Postgres-only: on SQLite store it as JSON text and decode it on read.
from django.contrib.postgres.fields import ArrayField  # noqa: E402

_array_db_type = ArrayField.db_type


def _sqlite_array_db_type(self, connection):
    return "text" if connection.vendor == "sqlite" else _array_db_type(self, connection)


def _sqlite_array_from_db(self, value, expression, connection):
    if connection.vendor == "sqlite" and isinstance(value, str):
        return json.loads(value)
    return value


ArrayField.db_type = _sqlite_array_db_type
ArrayField.from_db_value = _sqlite_array_from_db

_array_placeholder = ArrayField.get_placeholder


def _sqlite_array_placeholder(self, value, compiler, connection):
    return "%s" if connection.vendor == "sqlite" else _array_placeholder(self, value, compiler, connection)


ArrayField.get_placeholder = _sqlite_array_placeholder
