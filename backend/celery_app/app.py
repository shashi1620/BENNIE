import logging
from celery import Celery
from backend.celery_app.config import CELERY_CONFIG

logger = logging.getLogger("bennie.celery.app")

celery_app = Celery("bennie")
celery_app.conf.update(CELERY_CONFIG)
celery_app.autodiscover_tasks(["backend.celery_app"])
import backend.celery_app.tasks  # noqa: F401, E402

logger.info(f"Celery application initialized with broker={CELERY_CONFIG['broker_url']}")

