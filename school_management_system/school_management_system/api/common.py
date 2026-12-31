from flask import request
from flask_jwt_extended import get_jwt_identity
from flask_restful import abort

from access import profile_of
from forms import FormError
from models import db, User


def api_user():
    """The signed-in user. Blocked accounts lose access at once, even with a valid token."""
    user = db.session.get(User, int(get_jwt_identity()))
    if not user or not user.is_active:
        abort(401, error='Account not found or inactive')
    return user


def my_profile(user):
    return profile_of(user) or abort(404, error='No school record is linked to this account')


def body():
    data = request.get_json(silent=True) if request.is_json else request.form
    if data is None or not hasattr(data, 'get'):
        raise FormError('Send a JSON object')
    return data
