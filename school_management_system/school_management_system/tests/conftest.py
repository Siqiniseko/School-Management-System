import os
import sys
import tempfile

os.environ['INSTANCE_DIR'] = tempfile.mkdtemp()
os.environ['DEMO_MODE'] = '1'
for key in ('DATABASE_URL', 'STRIPE_SECRET_KEY', 'PAYPAL_CLIENT_ID', 'MAIL_USERNAME', 'TWILIO_ACCOUNT_SID',
            'AFRICASTALKING_USERNAME', 'UPLOAD_FOLDER', 'REPORT_FOLDER'):
    os.environ.pop(key, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from flask import g  # noqa: E402

from app import app  # noqa: E402

app.config['TESTING'] = True


def _reset():
    # The ctx fixture keeps one app context open, so Flask-Login would otherwise
    # remember the previous client's user. Real requests each get their own.
    g.pop('_login_user', None)


app.before_request_funcs[None].insert(0, _reset)


@pytest.fixture
def ctx():
    with app.app_context():
        yield


@pytest.fixture
def login():
    """login('teacher') -> a signed-in client. CSRF is checked in its own test."""
    app.config['WTF_CSRF_ENABLED'] = False

    def make(role=None, username=None, password=None):
        client = app.test_client()
        data = {'role': role} if role else {'username': username, 'password': password}
        response = client.post('/login', data=data)
        assert response.status_code == 302, response.text
        return client
    yield make
    app.config['WTF_CSRF_ENABLED'] = True
