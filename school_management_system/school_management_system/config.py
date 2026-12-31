import os
import secrets
from datetime import timedelta

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
INSTANCE_DIR = os.environ.get('INSTANCE_DIR') or os.path.join(BASE_DIR, 'instance')
os.makedirs(INSTANCE_DIR, exist_ok=True)


def env_bool(name, default):
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ('1', 'true', 'yes', 'on')


def _secret_key():
    """Use SECRET_KEY if set; otherwise create one once and keep it in instance/."""
    if os.environ.get('SECRET_KEY'):
        return os.environ['SECRET_KEY']
    path = os.path.join(INSTANCE_DIR, 'secret_key')
    if not os.path.exists(path):
        with open(path, 'w') as f:
            f.write(secrets.token_hex(32))
        os.chmod(path, 0o600)
    with open(path) as f:
        return f.read().strip()


def _database_uri():
    uri = os.environ.get('DATABASE_URL')
    if not uri:
        return 'sqlite:///' + os.path.join(INSTANCE_DIR, 'school.db')
    # Heroku/Render style URLs are rejected by SQLAlchemy
    return uri.replace('postgres://', 'postgresql://', 1)


class Config:
    SECRET_KEY = _secret_key()
    JWT_SECRET_KEY = os.environ.get('JWT_SECRET_KEY') or SECRET_KEY
    JWT_ACCESS_TOKEN_EXPIRES = timedelta(days=7)
    JWT_REFRESH_TOKEN_EXPIRES = timedelta(days=30)
    PROPAGATE_EXCEPTIONS = True  # lets JWT errors return 401 instead of 500

    SQLALCHEMY_DATABASE_URI = _database_uri()
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    PERMANENT_SESSION_LIFETIME = timedelta(hours=24)
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    SESSION_COOKIE_SECURE = env_bool('COOKIE_SECURE', False)  # set to 1 behind HTTPS
    REMEMBER_COOKIE_HTTPONLY = True
    REMEMBER_COOKIE_SAMESITE = 'Lax'
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    WTF_CSRF_TIME_LIMIT = None

    UPLOAD_FOLDER = os.environ.get('UPLOAD_FOLDER') or os.path.join(INSTANCE_DIR, 'uploads')
    REPORT_FOLDER = os.environ.get('REPORT_FOLDER') or os.path.join(INSTANCE_DIR, 'reports')
    MAX_CONTENT_LENGTH = 50 * 1024 * 1024

    # DEMO_MODE seeds sample people and shows the one-click demo logins.
    # Set DEMO_MODE=0 for a real school: only the admin account is created.
    DEMO_MODE = env_bool('DEMO_MODE', True)

    ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME', 'admin')
    ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD')
    ADMIN_EMAIL = os.environ.get('ADMIN_EMAIL', 'admin@school.com')

    # Shown on the payments page so parents can pay by EFT
    BANK_DETAILS = os.environ.get('BANK_DETAILS', '')
    STRIPE_PUBLISHABLE_KEY = os.environ.get('STRIPE_PUBLISHABLE_KEY', '')
