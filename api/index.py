import os

from dotenv import load_dotenv

load_dotenv()
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'campuspay.settings')

from django.core.wsgi import get_wsgi_application

app = get_wsgi_application()


