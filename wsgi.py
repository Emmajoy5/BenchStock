"""WSGI entry point for a production server (gunicorn, waitress, ...).

`python app.py` runs Flask's built-in development server, which is fine for
trying the app out on a lab network but isn't meant to face real traffic.
For real use, point a production server at this module instead:

    gunicorn --workers 1 --threads 8 --bind 0.0.0.0:8000 wsgi:app

Keep one worker process: the sign-in rate limits are kept in memory.

init_db_if_needed() has to run here because app.py only calls it under its
own `if __name__ == "__main__"` block, which a WSGI server never executes.
"""
from app import app, init_db_if_needed

init_db_if_needed()
