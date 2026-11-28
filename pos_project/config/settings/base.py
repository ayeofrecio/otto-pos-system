"""
Base settings shared by all environments.
No secrets live here — all credentials come from .env via python-dotenv.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # pos_project/

# Load .env from the project root (same folder as manage.py)
load_dotenv(BASE_DIR / '.env')

# ---------------------------------------------------------------------------
# Security — values come from .env
# ---------------------------------------------------------------------------

SECRET_KEY = os.environ['SECRET_KEY']
CARD_HASH_PEPPER = os.environ["CARD_HASH_PEPPER"]

AUTH_USER_MODEL = 'users.Users'  # Use our custom user model
# ---------------------------------------------------------------------------
# Application definition
# ---------------------------------------------------------------------------

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    # POS apps
    'sales.apps.SalesConfig',
    'reports.apps.ReportsConfig',
    'setup.apps.SetupConfig',
    'settings.apps.SettingsConfig',
    'users.apps.UsersConfig',
    'auditlog.apps.AuditlogConfig',
    'django.contrib.humanize',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    # Request context (request id, user, terminal) for audit/exception logging
    'auditlog.middleware.AuditContextMiddleware',
    # Custom middleware to enforce Z-reading before allowing POS actions
    'sales.middleware.POSGuardMiddleware',  
    # ================================================
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# ---------------------------------------------------------------------------
# Database — MySQL, credentials from .env
# ---------------------------------------------------------------------------

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.mysql',
        'NAME':     os.environ.get('DB_NAME'),
        'USER':     os.environ.get('DB_USER'),
        'PASSWORD': os.environ.get('DB_PASSWORD'),
        'HOST':     os.environ.get('DB_HOST'),
        'PORT':     os.environ.get('DB_PORT'),
        'OPTIONS': {
            'charset': 'utf8mb4',
            'connect_timeout': 5,  # fail fast if the DB server is unreachable
            'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
        },
    }
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# ---------------------------------------------------------------------------
# Password validation
# ---------------------------------------------------------------------------

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# ---------------------------------------------------------------------------
# Internationalisation
# ---------------------------------------------------------------------------

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Manila'
USE_I18N = True
USE_TZ = False   # Store naive datetimes — matches Clarion's date handling

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = [BASE_DIR / 'static']

# ---------------------------------------------------------------------------
# Session security — Django defaults kept, not disabled
# ---------------------------------------------------------------------------

SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'

# ---------------------------------------------------------------------------
# Logging skeleton — both environments inherit this
# ---------------------------------------------------------------------------

LOGS_DIR = BASE_DIR / 'logs'
LOGS_DIR.mkdir(exist_ok=True)

from config.logging_config import build_logging  # noqa: E402

LOGGING = build_logging(LOGS_DIR, level=os.environ.get('LOG_LEVEL', 'INFO'))

# Audit / exception tables (defaults live in auditlog/conf.py)
AUDITLOG = {
    # 'enabled': True,
    # 'slow_request_seconds': 2.0,
    # 'audit_retention_days': 730,
    # 'error_retention_days': 90,
}

# ---------------------------------------------------------------------------
# Transaction archive and receipt reprint (see sales/archive.py)
# All values are optional and can be set in .env
# ---------------------------------------------------------------------------


def _env_flag(name):
    """On unless .env sets the value to 0 / false / no / off."""
    return os.environ.get(name, '').strip().lower() not in ('0', 'false', 'no', 'off')


# Save receipts, voids and Z-Readings as files, one folder per business year
TRANSACTION_ARCHIVE_ENABLED = _env_flag('TRANSACTION_ARCHIVE_ENABLED')
TRANSACTION_ARCHIVE_DIR = Path(
    os.environ.get('TRANSACTION_ARCHIVE_DIR') or BASE_DIR / 'transaction_archive'
)

# Show the Reprint button/hotkey and allow reprinting saved receipts
RECEIPT_REPRINT_ENABLED = _env_flag('RECEIPT_REPRINT_ENABLED')

# Reloading the receipt page does not print a second (unmarked) copy
RECEIPT_PRINT_ONCE = _env_flag('RECEIPT_PRINT_ONCE')

# ---------------------------------------------------------------------------
# Login URL for @login_required and similar decorators  
# ---------------------------------------------------------------------------

LOGIN_URL = 'pos_login'

