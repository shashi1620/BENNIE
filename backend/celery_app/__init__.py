"""
Celery Background Execution Layer for Bennie 2.0.
Provides bounded, resilient, out-of-process job distribution over Redis broker.
"""

from backend.celery_app.app import celery_app

__all__ = ["celery_app"]

