"""Reading and checking submitted values. A bad value raises FormError, which the
app turns into a message on the page the user came from (or a 400 for the APIs)."""
from datetime import datetime

from models import db


class FormError(ValueError):
    pass


def text(data, key, label=None, required=True, max_length=None):
    value = str(data.get(key) or '').strip()
    label = label or key.replace('_', ' ').capitalize()
    if required and not value:
        raise FormError(f'{label} is required')
    if max_length and len(value) > max_length:
        raise FormError(f'{label} is too long (maximum {max_length} characters)')
    return value or None


def choice(data, key, options, label=None, default=None):
    value = data.get(key) or default
    if value not in options:
        raise FormError(f'Choose a valid {(label or key.replace("_", " ")).lower()}')
    return value


def number(data, key, label=None, required=True, low=None, high=None, integer=False, default=None):
    raw = data.get(key)
    label = label or key.replace('_', ' ').capitalize()
    if raw is None or str(raw).strip() == '':
        if required and default is None:
            raise FormError(f'{label} is required')
        return default
    try:
        value = int(raw) if integer else float(raw)
        if value != value or value in (float('inf'), float('-inf')):
            raise ValueError
    except (TypeError, ValueError):
        raise FormError(f'{label} must be a number')
    if low is not None and value < low or high is not None and value > high:
        limits = f'between {low:g} and {high:g}' if None not in (low, high) else \
            f'at least {low:g}' if low is not None else f'at most {high:g}'
        raise FormError(f'{label} must be {limits}')
    return value


def moment(data, key, fmt, label=None, required=True):
    raw = str(data.get(key) or '').strip()
    label = label or key.replace('_', ' ').capitalize()
    if not raw:
        if required:
            raise FormError(f'{label} is required')
        return None
    try:
        return datetime.strptime(raw, fmt)
    except ValueError:
        raise FormError(f'{label} is not valid')


def day(data, key, label=None, required=True):
    value = moment(data, key, '%Y-%m-%d', label, required)
    return value.date() if value else None


def date_time(data, key, label=None, required=True):
    return moment(data, key, '%Y-%m-%dT%H:%M', label, required)


def record(data, key, model, label=None, required=True):
    """The database row whose id was submitted"""
    label = label or key.removesuffix('_id').replace('_', ' ').capitalize()
    row_id = number(data, key, label, required=required, integer=True)
    if row_id is None:
        return None
    row = db.session.get(model, row_id)
    if row is None:
        raise FormError(f'{label} was not found')
    return row
