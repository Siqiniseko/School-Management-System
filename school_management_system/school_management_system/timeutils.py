"""All dates in the app are stored and compared in the school's local time.

Forms send local times, so comparing them with UTC made deadlines and virtual
classes two hours out for South African schools.
"""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

SCHOOL_TZ = ZoneInfo(os.environ.get('SCHOOL_TIMEZONE', 'Africa/Johannesburg'))


def local_now():
    return datetime.now(SCHOOL_TZ).replace(tzinfo=None)


def today():
    return local_now().date()


def current_term(day=None):
    """School term by calendar quarter."""
    return f'Term {((day or today()).month - 1) // 3 + 1}'


def current_year():
    return str(today().year)
