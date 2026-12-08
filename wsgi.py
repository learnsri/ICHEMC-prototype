"""WSGI entry for Gunicorn: gunicorn -c gunicorn.conf.py wsgi:app"""
from ichemc import create_app

app = create_app()
