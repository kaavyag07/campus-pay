import json
import hashlib
import hmac
import mimetypes
import os
import re
import secrets
from datetime import timedelta
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import IntegrityError, connection, transaction
from django.db.models import F, Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from . import throttle
from .models import EmailOTP, MarketplaceListing, ModerationLog, StudentAccount

WEB_DIR = Path(getattr(settings, 'WEB_DIR', Path(__file__).resolve().parent.parent / 'web'))
SRM_EMAIL_DOMAINS = ('srmist.edu.in', 'srmap.edu.in')
SESSION_KEY = 'student_account_id'
PENDING_SIGNUP_KEY = 'pending_signup_id'
USERNAME_RE = re.compile(r'^[\w .\-]{2,50}$')
GENERIC_OTP_ERROR = 'Invalid or expired code.'
GENERIC_LOGIN_ERROR = 'Invalid registration number or password.'


def allow(*methods):
    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if request.method not in methods:
                return _json_error('Method not allowed', 405)
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def _json_body(request):
    try:
        return json.loads(request.body.decode('utf-8') or '{}')
    except Exception:
        return {}


def _json_error(message, status=400, **extra):
    payload = {'error': message}
    payload.update(extra)
    return JsonResponse(payload, status=status)


def _normalize_regno(regno):
    return str(regno or '').strip()[:32].upper()


def _normalize_email(email):
    return str(email or '').strip()[:254].lower()


def _is_valid_regno(regno):
    regno = _normalize_regno(regno)
    return regno.startswith('RA') and 8 <= len(regno) <= 32 and regno.isalnum()


def _is_valid_srm_email(email):
    email = _normalize_email(email)
    try:
        validate_email(email)
    except ValidationError:
        return False
    return email.rsplit('@', 1)[1] in SRM_EMAIL_DOMAINS


def _requested_role(raw_role, regno, email):
    if email in getattr(settings, 'ADMIN_EMAILS', []):
        return StudentAccount.ROLE_ADMIN
    return StudentAccount.ROLE_USER


def _serialize_account(account):
    data = {
        'name': account.name,
        'username': account.username,
        'regno': account.regno,
        'email': account.email,
        'role': account.role,
        'is_email_verified': account.is_email_verified,
    }
    return data


def _serialize_listing(listing, include_private_seller=False, include_phone=False):
    seller = {
        'name': listing.seller.name,
        'username': listing.seller.username,
        'is_email_verified': listing.seller.is_email_verified,
    }
    if include_private_seller:
        seller['regno'] = listing.seller.regno
        seller['email'] = listing.seller.email
    data = {
        'id': listing.id,
        'title': listing.title,
        'category': listing.category,
        'condition': listing.condition,
        'description': listing.description,
        'estimated_price': listing.estimated_price,
        'photo_url': listing.photo_url,
        'moderation_status': listing.moderation_status,
        'moderation_notes': listing.moderation_notes,
        'flag_reason': listing.flag_reason,
        'seller': seller,
        'reviewed_by': listing.reviewed_by.username if listing.reviewed_by else '',
        'reviewed_at': listing.reviewed_at.isoformat() if listing.reviewed_at else '',
        'created_at': listing.created_at.isoformat(),
    }
    if include_phone:
        data['phone'] = listing.phone
    return data


def _otp_expiry():
    return timezone.now() + timedelta(minutes=getattr(settings, 'OTP_TTL_MINUTES', 10))


def _generate_otp():
    return f'{secrets.randbelow(1000000):06d}'


def _hash_otp(account_id, purpose, code):
    message = f'{account_id}:{purpose}:{code}'.encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def _latest_valid_otp(account, purpose):
    return account.otps.filter(
        purpose=purpose,
        consumed_at__isnull=True,
        expires_at__gte=timezone.now(),
        attempts__lt=EmailOTP.MAX_ATTEMPTS,
    ).first()


def _otp_send_allowed(account, purpose):
    now = timezone.now()
    cooldown = getattr(settings, 'OTP_RESEND_COOLDOWN_SECONDS', 60)
    latest = account.otps.filter(purpose=purpose).first()
    if latest and (now - latest.created_at).total_seconds() < cooldown:
        wait = int(cooldown - (now - latest.created_at).total_seconds()) + 1
        return False, f'Please wait {wait} seconds before requesting another code.'
    recent = account.otps.filter(purpose=purpose, created_at__gte=now - timedelta(hours=1)).count()
    if recent >= getattr(settings, 'OTP_MAX_PER_HOUR', 5):
        return False, 'Too many codes requested. Please try again in an hour.'
    return True, ''


def _send_otp_email(account, code, purpose):
    ttl = getattr(settings, 'OTP_TTL_MINUTES', 10)
    action = 'complete your signup' if purpose == EmailOTP.PURPOSE_SIGNUP else 'finish signing in'
    message = (
        f'Hi {account.name},\n\n'
        f'Your Campus Pay SRM OTP is {code}.\n'
        f'Use this code to {action}. It will expire in {ttl} minutes.\n\n'
        f'Registration number: {account.regno}\n'
        f'Role: {account.role}\n'
        f'If you did not request this, you can ignore this email.'
    )
    send_mail('Campus Pay SRM verification code', message, settings.DEFAULT_FROM_EMAIL, [account.email], fail_silently=False)


def _create_and_send_otp(account, purpose):
    account.otps.filter(purpose=purpose, consumed_at__isnull=True).update(consumed_at=timezone.now())
    code = _generate_otp()
    record = EmailOTP.objects.create(account=account, purpose=purpose, code=_hash_otp(account.id, purpose, code), expires_at=_otp_expiry())
    try:
        _send_otp_email(account, code, purpose)
    except Exception:
        record.delete()
        raise


def _current_account(request):
    account_id = request.session.get(SESSION_KEY)
    if not account_id:
        return None
    try:
        return StudentAccount.objects.get(id=account_id, is_email_verified=True)
    except StudentAccount.DoesNotExist:
        request.session.pop(SESSION_KEY, None)
        return None


def _require_auth(request):
    account = _current_account(request)
    if not account:
        return None, _json_error('Authentication required.', 401)
    return account, None


def _require_admin(request):
    account, error = _require_auth(request)
    if error:
        return None, error
    if account.role != StudentAccount.ROLE_ADMIN:
        return None, _json_error('Admin access required.', 403)
    return account, None


def _start_session(request, account):
    request.session.cycle_key()
    request.session[SESSION_KEY] = account.id
    request.session.pop(PENDING_SIGNUP_KEY, None)


def _normalize_phone(raw):
    cleaned = re.sub(r'[\s\-().]', '', raw or '')
    match = re.fullmatch(r'(?:\+?91|0)?([6-9]\d{9})', cleaned)
    return match.group(1) if match else None


def _clean_photo_url(raw):
    raw = raw.strip() if isinstance(raw, str) else ''
    if not raw or len(raw) > 500 or re.search(r'[\s"\'<>]', raw):
        return ''
    parsed = urlparse(raw)
    return raw if parsed.scheme == 'https' and parsed.netloc else ''


def _parse_price(value):
    try:
        number = int(float(value or 0))
    except (TypeError, ValueError, OverflowError):
        return None
    return number if 0 <= number <= 1000000 else None


def _flag_reason(title, description, category):
    haystack = f'{title} {description} {category}'.lower()
    matched = [keyword for keyword in getattr(settings, 'MODERATION_BLOCKLIST', []) if keyword in haystack]
    if matched:
        return f'Blocked keywords detected: {", ".join(matched)}'
    return ''


def health(request):
    try:
        connection.ensure_connection()
    except Exception:
        return JsonResponse({'ok': False}, status=503)
    return JsonResponse({'ok': True})


def api_not_found(request):
    return _json_error('Not found', 404)


@allow('POST')
def auth_signup(request):
    if not throttle.hit(f'signup-ip:{throttle.client_ip(request)}', 10, 3600):
        return _json_error('Too many signup attempts. Please try again later.', 429)

    data = _json_body(request)
    name = (data.get('name') or '').strip()
    username = (data.get('username') or '').strip()
    regno = _normalize_regno(data.get('regno'))
    email = _normalize_email(data.get('email'))
    password = data.get('password') or ''
    role = _requested_role(data.get('role'), regno, email)

    if not all([name, username, regno, email, password]):
        return _json_error('Please fill all fields.')
    if not _is_valid_regno(regno):
        return _json_error('Use a valid SRM registration number starting with RA.')
    if not _is_valid_srm_email(email):
        return _json_error('Use an SRM email ending in srmist.edu.in or srmap.edu.in.')
    if not USERNAME_RE.match(username):
        return _json_error('Username must be 2-50 characters: letters, numbers, spaces, dots, dashes or underscores.')
    try:
        validate_password(password)
    except ValidationError as exc:
        return _json_error(' '.join(exc.messages))

    existing = StudentAccount.objects.filter(Q(regno=regno) | Q(email=email)).first()
    if existing and existing.is_email_verified:
        return _json_error('An account with this registration number or SRM email already exists.')

    if existing is None:
        account = StudentAccount.objects.create(
            name=name,
            username=username,
            regno=regno,
            email=email,
            role=role,
            password_hash=make_password(password),
            is_email_verified=False,
        )
    else:
        account = existing
        if request.session.get(PENDING_SIGNUP_KEY) != account.id and account.updated_at >= timezone.now() - timedelta(hours=1):
            return _json_error('A signup for this email or registration number is already in progress. Verify the code we emailed you, or try again later.', 409)
        account.name = name
        account.username = username
        account.regno = regno
        account.email = email
        account.role = role
        account.password_hash = make_password(password)
        account.is_email_verified = False
        account.save(update_fields=['name', 'username', 'regno', 'email', 'role', 'password_hash', 'is_email_verified', 'updated_at'])

    request.session[PENDING_SIGNUP_KEY] = account.id
    allowed, message = _otp_send_allowed(account, EmailOTP.PURPOSE_SIGNUP)
    if not allowed:
        return _json_error(message, 429)

    try:
        _create_and_send_otp(account, EmailOTP.PURPOSE_SIGNUP)
    except Exception:
        return _json_error('Could not send OTP email. Check email settings and try again.', 500)

    return JsonResponse({
        'ok': True,
        'message': f'OTP sent to {account.email}.',
        'email': account.email,
        'regno': account.regno,
        'role': account.role,
        'purpose': EmailOTP.PURPOSE_SIGNUP,
    })


@allow('POST')
def auth_verify_otp(request):
    if not throttle.hit(f'verify-ip:{throttle.client_ip(request)}', 30, 600):
        return _json_error('Too many attempts. Please wait a few minutes.', 429)

    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    otp = (data.get('otp') or '').strip()
    purpose = EmailOTP.PURPOSE_SIGNUP
    if not regno or not re.fullmatch(r'\d{6}', otp):
        return _json_error('Enter the 6-digit code from your email.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        return _json_error(GENERIC_OTP_ERROR)

    record = _latest_valid_otp(account, purpose)
    if record is None or not hmac.compare_digest(record.code, _hash_otp(account.id, purpose, otp)):
        if record:
            EmailOTP.objects.filter(pk=record.pk).update(attempts=F('attempts') + 1)
        return _json_error(GENERIC_OTP_ERROR)

    record.mark_consumed()
    if purpose == EmailOTP.PURPOSE_SIGNUP:
        account.is_email_verified = True
        account.save(update_fields=['is_email_verified', 'updated_at'])

    _start_session(request, account)
    return JsonResponse({'ok': True, 'message': 'Email verified successfully.', 'account': _serialize_account(account)})


@allow('POST')
def auth_login(request):
    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    password = data.get('password') if isinstance(data.get('password'), str) else ''
    if not regno or not password:
        return _json_error('Registration number and password are required.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        make_password('campus-pay-dummy-password')
        return _json_error(GENERIC_LOGIN_ERROR, 401)

    if not check_password(password, account.password_hash):
        return _json_error(GENERIC_LOGIN_ERROR, 401)
    if not account.is_email_verified:
        try:
            allowed, _ = _otp_send_allowed(account, EmailOTP.PURPOSE_SIGNUP)
            if allowed:
                _create_and_send_otp(account, EmailOTP.PURPOSE_SIGNUP)
        except Exception:
            pass
        return _json_error(
            'Email not verified. We sent a fresh OTP to your SRM email.',
            403,
            requires_verification=True,
            regno=account.regno,
            email=account.email,
            purpose=EmailOTP.PURPOSE_SIGNUP,
        )

    _start_session(request, account)
    return JsonResponse({'ok': True, 'message': 'Signed in successfully.', 'account': _serialize_account(account)})


@allow('POST')
def auth_logout(request):
    request.session.flush()
    return JsonResponse({'ok': True})


@ensure_csrf_cookie
def auth_session(request):
    account = _current_account(request)
    return JsonResponse({'authenticated': bool(account), 'account': _serialize_account(account) if account else None})


@allow('POST')
def auth_resend_otp(request):
    if not throttle.hit(f'resend-ip:{throttle.client_ip(request)}', 10, 3600):
        return _json_error('Too many requests. Please try again later.', 429)

    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    purpose = EmailOTP.PURPOSE_SIGNUP
    if not regno:
        return _json_error('Registration number is required.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        return JsonResponse({'ok': True, 'message': 'If a pending signup exists, a new code was sent.', 'regno': regno, 'purpose': purpose})

    allowed, message = _otp_send_allowed(account, purpose)
    if not allowed:
        return _json_error(message, 429)

    try:
        _create_and_send_otp(account, purpose)
    except Exception:
        return _json_error('Could not send OTP email. Check email settings and try again.', 500)

    return JsonResponse({'ok': True, 'message': f'OTP resent to {account.email}.', 'email': account.email, 'regno': account.regno, 'purpose': purpose})


@allow('GET', 'POST')
def listings_collection(request):
    account = _current_account(request)
    if request.method == 'GET':
        if not account:
            return _json_error('Authentication required.', 401)
        listings = MarketplaceListing.objects.select_related('seller', 'reviewed_by').filter(moderation_status=MarketplaceListing.STATUS_APPROVED)[:200]
        return JsonResponse({'listings': [_serialize_listing(listing) for listing in listings], 'account': _serialize_account(account)})

    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    account, error = _require_auth(request)
    if error:
        return error
    if account.role not in {StudentAccount.ROLE_USER, StudentAccount.ROLE_SELLER, StudentAccount.ROLE_ADMIN}:
        return _json_error('You do not have permission to create listings.', 403)

    if MarketplaceListing.objects.filter(seller=account, created_at__gte=timezone.now() - timedelta(days=1)).count() >= settings.LISTINGS_PER_DAY:
        return _json_error('Daily listing limit reached. Please try again tomorrow.', 429)
    data = _json_body(request)
    title = str(data.get('title') or '').strip()[:121]
    category = str(data.get('category') or '').strip()[:65]
    condition = str(data.get('condition') or '').strip()[:33]
    description = str(data.get('description') or '').strip()[:2001]
    phone = _normalize_phone(str(data.get('phone') or '').strip()[:32])
    estimated_price = _parse_price(data.get('estimated_price'))
    photo_url = _clean_photo_url(data.get('photo_url'))

    if not all([title, category, condition]) or phone is None:
        return _json_error('Title, category, condition, and a valid Indian phone number are required.')
    if estimated_price is None:
        return _json_error('Price must be a number between 0 and 10,00,000.')

    reason = _flag_reason(title, description, category)
    status = MarketplaceListing.STATUS_FLAGGED if reason else MarketplaceListing.STATUS_PENDING
    if account.role == StudentAccount.ROLE_ADMIN and not reason:
        status = MarketplaceListing.STATUS_APPROVED

    listing = MarketplaceListing.objects.create(
        seller=account,
        title=title,
        category=category,
        condition=condition,
        description=description,
        phone=phone,
        estimated_price=max(0, estimated_price),
        photo_url=photo_url,
        moderation_status=status,
        flag_reason=reason,
        moderation_notes='Awaiting admin review.' if status != MarketplaceListing.STATUS_APPROVED else 'Approved automatically for admin listing.',
    )

    return JsonResponse({
        'ok': True,
        'listing': _serialize_listing(listing, include_phone=True),
        'message': 'Listing submitted for admin review.' if status != MarketplaceListing.STATUS_APPROVED else 'Listing published successfully.',
    })


def listings_mine(request):
    account, error = _require_auth(request)
    if error:
        return error
    listings = MarketplaceListing.objects.select_related('seller', 'reviewed_by').filter(seller=account)[:200]
    return JsonResponse({'listings': [_serialize_listing(listing, include_phone=True) for listing in listings]})


@allow('GET')
def listing_contact(request, listing_id):
    account, error = _require_auth(request)
    if error:
        return error
    if not throttle.hit(f'contact:{account.id}', settings.CONTACT_REVEALS_PER_HOUR, 3600):
        return _json_error('You have viewed many contact numbers. Please try again later.', 429)
    listing = MarketplaceListing.objects.filter(id=listing_id, moderation_status=MarketplaceListing.STATUS_APPROVED).first()
    if not listing:
        return _json_error('Listing not found.', 404)
    return JsonResponse({'phone': listing.phone, 'title': listing.title})


def admin_listings(request):
    admin, error = _require_admin(request)
    if error:
        return error
    queryset = MarketplaceListing.objects.select_related('seller', 'reviewed_by')
    status_filter = (request.GET.get('status') or '').strip().lower()
    if status_filter:
        queryset = queryset.filter(moderation_status=status_filter)
    return JsonResponse({
        'account': _serialize_account(admin),
        'listings': [_serialize_listing(listing, include_private_seller=True, include_phone=True) for listing in queryset[:500]],
    })


@allow('POST')
def admin_review_listing(request, listing_id):
    admin, error = _require_admin(request)
    if error:
        return error
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    data = _json_body(request)
    decision = (data.get('decision') or '').strip().lower()
    notes = (data.get('notes') or '').strip()
    if decision not in {MarketplaceListing.STATUS_APPROVED, MarketplaceListing.STATUS_REJECTED, MarketplaceListing.STATUS_FLAGGED}:
        return _json_error('Decision must be approved, rejected, or flagged.')

    with transaction.atomic():
        listing = MarketplaceListing.objects.select_related('seller', 'reviewed_by').filter(id=listing_id).first()
        if not listing:
            return _json_error('Listing not found.', 404)
        previous = listing.moderation_status
        listing.moderation_status = decision
        listing.moderation_notes = notes or listing.moderation_notes
        listing.reviewed_by = admin
        listing.reviewed_at = timezone.now()
        listing.save(update_fields=['moderation_status', 'moderation_notes', 'reviewed_by', 'reviewed_at', 'updated_at'])
        ModerationLog.objects.create(listing=listing, admin=admin, decision=decision, previous_status=previous, notes=notes)

    return JsonResponse({'ok': True, 'listing': _serialize_listing(listing)})


@allow('POST')
def api_chat(request):
    account, auth_error = _require_auth(request)
    if auth_error:
        return auth_error
    if not (throttle.hit(f'chat10:{account.id}', settings.CHAT_RATE_PER_10_MIN, 600) and throttle.hit(f'chatday:{account.id}', settings.CHAT_RATE_PER_DAY, 86400)):
        return _json_error('You are sending messages too quickly. Please wait a bit.', 429)
    api_key = os.getenv('CEREBRAS_API_KEY')
    if not api_key:
        return JsonResponse({'error': 'AI not configured'}, status=501)
    data = _json_body(request)
    messages = []
    for item in data.get('messages', []) if isinstance(data.get('messages', []), list) else []:
        if isinstance(item, dict) and item.get('role') in {'user', 'assistant'} and isinstance(item.get('content'), str) and item['content'].strip():
            messages.append({'role': item['role'], 'content': item['content'].strip()[:settings.CHAT_MAX_CHARS_PER_MESSAGE]})
    messages = messages[-settings.CHAT_MAX_MESSAGES:]
    if not messages or messages[-1]['role'] != 'user':
        return _json_error('Send at least one user message.')
    system_message = {'role': 'system', 'content': 'You are the Campus Pay assistant for SRM students in India. Use INR for prices. Prefer India-relevant resale benchmarks and clearly label estimates.'}
    messages = [system_message, *messages]
    requested_model = data.get('model')
    model = requested_model if requested_model in settings.CHAT_ALLOWED_MODELS else settings.CHAT_DEFAULT_MODEL
    url = os.getenv('CEREBRAS_API_URL', 'https://api.cerebras.ai/v1/chat/completions')
    try:
        response = requests.post(
            url,
            headers={'Authorization': f'Bearer {api_key}', 'Content-Type': 'application/json'},
            json={'model': model, 'messages': messages, 'temperature': 0.3, 'max_tokens': 512},
            timeout=60,
        )
        payload = response.json()
        if not response.ok:
            return _json_error('The AI service is unavailable right now.', 502)
        text = (
            (payload.get('choices') or [{}])[0].get('message', {}).get('content')
            or (payload.get('choices') or [{}])[0].get('text')
            or ''
        )
        return JsonResponse({'text': text, 'provider': 'cerebras', 'model': model})
    except (requests.RequestException, ValueError):
        return _json_error('The AI service is unavailable right now.', 502)


def _safe_path(rel: str) -> Path:
    rel = rel.lstrip('/')
    if any(part.startswith('.') for part in Path(rel).parts):
        return WEB_DIR / '__missing__'
    p = (WEB_DIR / rel).resolve()
    if WEB_DIR in p.parents or p == WEB_DIR:
        return p
    return WEB_DIR / 'index.html'


def serve_web(request, path=''):
    if request.method not in {'GET', 'HEAD'}:
        return HttpResponse('Method not allowed', status=405)
    target = _safe_path(path or 'index.html')
    if target.is_dir():
        target = target / 'index.html'
    if not target.exists():
        if '.' in Path(path).name:
            return HttpResponse('Not found', status=404)
        target = WEB_DIR / 'index.html'
    ctype, _ = mimetypes.guess_type(str(target))
    if not ctype:
        ctype = 'application/octet-stream'
    try:
        return FileResponse(open(target, 'rb'), content_type=ctype)
    except FileNotFoundError:
        return HttpResponse('Not found', status=404)

