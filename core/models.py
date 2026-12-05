from django.db import models
from django.utils import timezone


class StudentAccount(models.Model):
    ROLE_USER = 'user'
    ROLE_SELLER = 'seller'
    ROLE_ADMIN = 'admin'
    ROLE_CHOICES = [(ROLE_USER, 'User'), (ROLE_SELLER, 'Seller'), (ROLE_ADMIN, 'Admin')]

    # Registration numbers are self-declared; verified SRM email is the identity.
    regno = models.CharField(max_length=32, unique=True)
    email = models.EmailField(unique=True)
    name = models.CharField(max_length=255)
    username = models.CharField(max_length=150)
    role = models.CharField(max_length=16, choices=ROLE_CHOICES, default=ROLE_USER)
    password_hash = models.CharField(max_length=255)
    is_email_verified = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.regno} - {self.email}"


class EmailOTP(models.Model):
    PURPOSE_SIGNUP = 'signup'
    PURPOSE_LOGIN = 'login'  # kept for old rows; no longer issued or accepted
    PURPOSE_CHOICES = [(PURPOSE_SIGNUP, 'Signup'), (PURPOSE_LOGIN, 'Login')]
    MAX_ATTEMPTS = 5

    account = models.ForeignKey(StudentAccount, on_delete=models.CASCADE, related_name='otps')
    purpose = models.CharField(max_length=16, choices=PURPOSE_CHOICES, default=PURPOSE_SIGNUP)
    # HMAC-SHA256 hex digest of the code; plaintext OTPs are never stored.
    code = models.CharField(max_length=128)
    attempts = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['account', 'purpose', '-created_at'])]

    def is_valid(self):
        return self.consumed_at is None and self.expires_at >= timezone.now() and self.attempts < self.MAX_ATTEMPTS

    def mark_consumed(self):
        self.consumed_at = timezone.now()
        self.save(update_fields=['consumed_at'])


class MarketplaceListing(models.Model):
    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_FLAGGED = 'flagged'
    STATUS_CHOICES = [(STATUS_PENDING, 'Pending'), (STATUS_APPROVED, 'Approved'), (STATUS_REJECTED, 'Rejected'), (STATUS_FLAGGED, 'Flagged')]

    seller = models.ForeignKey(StudentAccount, on_delete=models.CASCADE, related_name='listings')
    title = models.CharField(max_length=255)
    category = models.CharField(max_length=64)
    condition = models.CharField(max_length=32)
    description = models.TextField(blank=True)
    phone = models.CharField(max_length=32)
    estimated_price = models.PositiveIntegerField(default=0)
    photo_url = models.CharField(max_length=500, blank=True)
    moderation_status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    moderation_notes = models.TextField(blank=True)
    flag_reason = models.TextField(blank=True)
    reviewed_by = models.ForeignKey(StudentAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name='reviewed_listings')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['moderation_status', '-created_at']), models.Index(fields=['seller', '-created_at'])]


class ModerationLog(models.Model):
    listing = models.ForeignKey(MarketplaceListing, on_delete=models.CASCADE, related_name='moderation_log')
    admin = models.ForeignKey(StudentAccount, null=True, on_delete=models.SET_NULL, related_name='moderation_actions')
    decision = models.CharField(max_length=16)
    previous_status = models.CharField(max_length=16)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

