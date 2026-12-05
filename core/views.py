import json
import mimetypes
import os
import random
from datetime import timedelta
from pathlib import Path

import requests
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.db.models import Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from .models import EmailOTP, MarketplaceListing, StudentAccount

WEB_DIR = Path(getattr(settings, 'WEB_DIR', Path(__file__).resolve().parent.parent / 'web'))
SRM_EMAIL_DOMAINS = ('srmist.edu.in', 'srmap.edu.in')
SESSION_KEY = 'student_account_id'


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
    return (regno or '').strip().upper()


def _normalize_email(email):
    return (email or '').strip().lower()


def _is_valid_regno(regno):
    regno = _normalize_regno(regno)
    return regno.startswith('RA') and len(regno) >= 8 and regno.isalnum()


def _is_valid_srm_email(email):
    email = _normalize_email(email)
    if '@' not in email:
        return False
    return email.split('@', 1)[1] in SRM_EMAIL_DOMAINS


def _requested_role(raw_role, regno, email):
    if regno in getattr(settings, 'ADMIN_REGNOS', []) or email in getattr(settings, 'ADMIN_EMAILS', []):
        return StudentAccount.ROLE_ADMIN
    return StudentAccount.ROLE_USER


def _serialize_account(account):
    return {
        'name': account.name,
        'username': account.username,
        'regno': account.regno,
        'email': account.email,
        'role': account.role,
        'is_email_verified': account.is_email_verified,
    }


def _serialize_listing(listing, include_private_seller=False):
    seller = {
        'name': listing.seller.name,
        'username': listing.seller.username,
        'is_email_verified': listing.seller.is_email_verified,
    }
    if include_private_seller:
        seller['regno'] = listing.seller.regno
        seller['email'] = listing.seller.email
    return {
        'id': listing.id,
        'title': listing.title,
        'category': listing.category,
        'condition': listing.condition,
        'description': listing.description,
        'estimated_price': listing.estimated_price,
        'phone': listing.phone,
        'photo_url': listing.photo_url,
        'moderation_status': listing.moderation_status,
        'moderation_notes': listing.moderation_notes,
        'flag_reason': listing.flag_reason,
        'seller': seller,
        'reviewed_by': listing.reviewed_by.username if listing.reviewed_by else '',
        'reviewed_at': listing.reviewed_at.isoformat() if listing.reviewed_at else '',
        'created_at': listing.created_at.isoformat(),
    }


def _otp_expiry():
    return timezone.now() + timedelta(minutes=getattr(settings, 'OTP_TTL_MINUTES', 10))


def _generate_otp():
    return f'{random.randint(0, 999999):06d}'


def _latest_valid_otp(account, purpose):
    return account.otps.filter(
        purpose=purpose,
        consumed_at__isnull=True,
        expires_at__gte=timezone.now(),
    ).first()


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
    EmailOTP.objects.create(account=account, purpose=purpose, code=code, expires_at=_otp_expiry())
    _send_otp_email(account, code, purpose)


def _current_account(request):
    account_id = request.session.get(SESSION_KEY)
    if not account_id:
        return None
    try:
        return StudentAccount.objects.get(id=account_id)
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


def _flag_reason(title, description, category):
    haystack = f'{title} {description} {category}'.lower()
    matched = [keyword for keyword in getattr(settings, 'MODERATION_BLOCKLIST', []) if keyword in haystack]
    if matched:
        return f'Blocked keywords detected: {", ".join(matched)}'
    return ''


def health(request):
    return JsonResponse({
        'ok': True,
        'ai': bool(os.getenv('CEREBRAS_API_KEY')),
        'email_configured': bool(getattr(settings, 'EMAIL_HOST', '') or 'console.EmailBackend' in settings.EMAIL_BACKEND),
    })


@csrf_exempt
def auth_signup(request):
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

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
    if len(password) < 6:
        return _json_error('Password should be at least 6 characters long.')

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
        account.name = name
        account.username = username
        account.regno = regno
        account.email = email
        account.role = role
        account.password_hash = make_password(password)
        account.is_email_verified = False
        account.save(update_fields=['name', 'username', 'regno', 'email', 'role', 'password_hash', 'is_email_verified', 'updated_at'])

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


@csrf_exempt
def auth_verify_otp(request):
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    otp = (data.get('otp') or '').strip()
    purpose = (data.get('purpose') or EmailOTP.PURPOSE_SIGNUP).strip()
    if not regno or not otp:
        return _json_error('Registration number and OTP are required.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        return _json_error('Account not found.', 404)

    record = _latest_valid_otp(account, purpose)
    if record is None or record.code != otp:
        return _json_error('Invalid or expired OTP.')

    record.mark_consumed()
    if purpose == EmailOTP.PURPOSE_SIGNUP:
        account.is_email_verified = True
        account.save(update_fields=['is_email_verified', 'updated_at'])

    request.session[SESSION_KEY] = account.id
    return JsonResponse({'ok': True, 'message': 'Email verified successfully.', 'account': _serialize_account(account)})


@csrf_exempt
def auth_login(request):
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    password = data.get('password') or ''
    if not regno or not password:
        return _json_error('Registration number and password are required.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        return _json_error('No account found for this registration number.', 404)

    if not check_password(password, account.password_hash):
        return _json_error('Incorrect password.', 401)
    if not account.is_email_verified:
        try:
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

    request.session[SESSION_KEY] = account.id
    return JsonResponse({'ok': True, 'message': 'Signed in successfully.', 'account': _serialize_account(account)})


@csrf_exempt
def auth_logout(request):
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)
    request.session.pop(SESSION_KEY, None)
    return JsonResponse({'ok': True})


def auth_session(request):
    account = _current_account(request)
    return JsonResponse({'authenticated': bool(account), 'account': _serialize_account(account) if account else None})


@csrf_exempt
def auth_resend_otp(request):
    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    data = _json_body(request)
    regno = _normalize_regno(data.get('regno'))
    purpose = (data.get('purpose') or EmailOTP.PURPOSE_SIGNUP).strip()
    if not regno:
        return _json_error('Registration number is required.')

    try:
        account = StudentAccount.objects.get(regno=regno)
    except StudentAccount.DoesNotExist:
        return _json_error('Account not found.', 404)

    try:
        _create_and_send_otp(account, purpose)
    except Exception:
        return _json_error('Could not send OTP email. Check email settings and try again.', 500)

    return JsonResponse({'ok': True, 'message': f'OTP resent to {account.email}.', 'email': account.email, 'regno': account.regno, 'purpose': purpose})


@csrf_exempt
def listings_collection(request):
    account = _current_account(request)
    if request.method == 'GET':
        if not account:
            return _json_error('Authentication required.', 401)
        listings = MarketplaceListing.objects.select_related('seller', 'reviewed_by').filter(moderation_status=MarketplaceListing.STATUS_APPROVED)
        return JsonResponse({'listings': [_serialize_listing(listing) for listing in listings], 'account': _serialize_account(account)})

    if request.method != 'POST':
        return _json_error('Method not allowed', 405)

    account, error = _require_auth(request)
    if error:
        return error
    if account.role not in {StudentAccount.ROLE_USER, StudentAccount.ROLE_SELLER, StudentAccount.ROLE_ADMIN}:
        return _json_error('You do not have permission to create listings.', 403)

    data = _json_body(request)
    title = (data.get('title') or '').strip()
    category = (data.get('category') or '').strip()
    condition = (data.get('condition') or '').strip()
    description = (data.get('description') or '').strip()
    phone = (data.get('phone') or '').strip()
    estimated_price = int(data.get('estimated_price') or 0)
    photo_url = (data.get('photo_url') or '').strip()

    if not all([title, category, condition, phone]):
        return _json_error('Title, category, condition, and phone are required.')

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
        'listing': _serialize_listing(listing),
        'message': 'Listing submitted for admin review.' if status != MarketplaceListing.STATUS_APPROVED else 'Listing published successfully.',
    })


def listings_mine(request):
    account, error = _require_auth(request)
    if error:
        return error
    listings = MarketplaceListing.objects.select_related('seller', 'reviewed_by').filter(seller=account)
    return JsonResponse({'listings': [_serialize_listing(listing) for listing in listings]})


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
        'listings': [_serialize_listing(listing, include_private_seller=True) for listing in queryset],
    })


@csrf_exempt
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

    try:
        listing = MarketplaceListing.objects.select_related('seller', 'reviewed_by').get(id=listing_id)
    except MarketplaceListing.DoesNotExist:
        return _json_error('Listing not found.', 404)

    listing.moderation_status = decision
    listing.moderation_notes = notes or listing.moderation_notes
    listing.reviewed_by = admin
    listing.reviewed_at = timezone.now()
    listing.save(update_fields=['moderation_status', 'moderation_notes', 'reviewed_by', 'reviewed_at', 'updated_at'])

    return JsonResponse({'ok': True, 'listing': _serialize_listing(listing)})


@csrf_exempt
def api_chat(request):
    if request.method != 'POST':
        return JsonResponse({'error': 'Method not allowed'}, status=405)
    _, auth_error = _require_auth(request)
    if auth_error:
        return auth_error
    api_key = os.getenv('CEREBRAS_API_KEY')
    if not api_key:
        return JsonResponse({'error': 'AI not configured'}, status=501)
    data = _json_body(request)
    messages = data.get('messages', [])
    system_message = {
        'role': 'system',
        'content': (
            'You are the Campus Pay assistant for SRM students in India. '
            'Use INR for prices unless the user explicitly asks otherwise. '
            'When discussing resale value, prefer India-relevant benchmarks such as '
            'OLX India, Quikr, and Facebook Marketplace in Chennai, and state clearly '
            'when a recommendation is only an estimate.'
        ),
    }
    if not messages or messages[0].get('role') != 'system':
        messages = [system_message, *messages]
    else:
        messages = [system_message, *messages[1:]]
    model = data.get('model', 'llama3.1-8b')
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
            return JsonResponse({'error': payload.get('error', payload)}, status=response.status_code)
        text = (
            (payload.get('choices') or [{}])[0].get('message', {}).get('content')
            or (payload.get('choices') or [{}])[0].get('text')
            or ''
        )
        return JsonResponse({'text': text, 'provider': 'cerebras', 'model': model})
    except requests.RequestException:
        return JsonResponse({'error': 'Chat proxy error'}, status=500)


def _safe_path(rel: str) -> Path:
    rel = rel.lstrip('/')
    p = (WEB_DIR / rel).resolve()
    if WEB_DIR in p.parents or p == WEB_DIR:
        return p
    return WEB_DIR / 'index.html'


def serve_web(request, path=''):
    target = _safe_path(path or 'index.html')
    if target.is_dir():
        target = target / 'index.html'
    if not target.exists():
        target = WEB_DIR / 'index.html'
    ctype, _ = mimetypes.guess_type(str(target))
    if not ctype:
        ctype = 'application/octet-stream'
    try:
        return FileResponse(open(target, 'rb'), content_type=ctype)
    except FileNotFoundError:
        return HttpResponse('Not found', status=404)

