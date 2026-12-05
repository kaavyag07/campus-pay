# Campus Pay SRM

Django marketplace prototype for SRM students. One SRM-verified account can browse approved listings, submit items for moderation, estimate prices in INR, and use the Cerebras assistant.

The project uses Django only. The static frontend lives in `web/`, and Django serves the API and frontend through `core/`.

Quick start (Django):
```bash
# Install Python 3.12+
py -3 -m pip install -r requirements.txt

# Apply database migrations
py -3 manage.py migrate

# Run the Django dev server on port 3001
py -3 manage.py runserver 127.0.0.1:3001
# open http://localhost:3001
```

Enable AI by setting `CEREBRAS_API_KEY` in `.env` and restarting Django. The local price estimator is a prototype benchmark based on sample India-market data; it is not a live marketplace feed or a commercial valuation.

For SRM email OTP verification, configure SMTP in `.env` before running the server:
```dotenv
EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend
EMAIL_HOST=smtp.gmail.com
EMAIL_PORT=587
EMAIL_HOST_USER=your_email@example.com
EMAIL_HOST_PASSWORD=your_app_password
EMAIL_USE_TLS=1
DEFAULT_FROM_EMAIL=Campus Pay SRM <your_email@example.com>
OTP_TTL_MINUTES=10
ADMIN_REGNOS=replace-with-admin-regno
ADMIN_EMAILS=admin@example.com
# Optional override for suspicious listing keywords:
# MODERATION_BLOCKLIST=weapon,drugs,narcotic,alcohol,cigarette,vape,tobacco,knife,gun,adult,fake id,illegal
```

For production, set `DATABASE_URL` to PostgreSQL. Do not use SQLite on Vercel because serverless filesystems are not persistent. Configure `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `DJANGO_SECRET_KEY`, SMTP, and `CEREBRAS_API_KEY` as deployment environment variables.

Security note: never commit `.env`, database files, student records, API keys, or sample passwords. The current prototype does not process payments; add Razorpay or Cashfree only after defining an order state machine and completing the required legal review.

