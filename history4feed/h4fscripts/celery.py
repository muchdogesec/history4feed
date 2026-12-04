import os
from datetime import timedelta
from celery import Celery
# Set the default Django settings module for the 'celery' program.
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'history4feed.settings')

app = Celery('history4feed')


app.config_from_object('os:environ', namespace='CELERY')

# Load task modules from all registered Django apps.
app.autodiscover_tasks()


app.conf.beat_schedule = {
    "recover_running_retrieval_jobs": {
        "task": "history4feed.h4fscripts.task_helper.recover_running_retrieval_jobs",
        "schedule": timedelta(minutes=1),
    },
    "recover_pending_retrieval_jobs": {
        "task": "history4feed.h4fscripts.task_helper.recover_pending_retrieval_jobs",
        "schedule": timedelta(minutes=1),
    },
}
