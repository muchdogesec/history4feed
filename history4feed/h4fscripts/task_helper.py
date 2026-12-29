import time
from uuid import uuid4
from functools import partial
from hashlib import sha256
import re
from typing import Optional
from celery import shared_task, Task as CeleryTask
import celery
from celery.result import ResultSet, AsyncResult
from celery.exceptions import Ignore, SoftTimeLimitExceeded, TimeLimitExceeded
import redis

from history4feed.h4fscripts.sitemap_helpers import fetch_posts_links_with_serper

from ..app import models
from . import h4f, wayback_helpers, logger, exceptions, retrieval_admission, wordfence
from datetime import UTC, datetime, timedelta
from history4feed.app.settings import history4feed_server_settings as settings

from urllib.parse import urlparse
from contextlib import contextmanager, nullcontext
from django.core.cache import cache, caches
from django.core.cache.backends.redis import RedisCache
from rest_framework.exceptions import APIException, Throttled
from django.db import connection, transaction
from django.db.models import Q

LOCK_EXPIRE = 60 * 60
PUBLISH_RETRY_DELAY = timedelta(minutes=5)
BACKFILL_PUBLISHED_RETRY_DELAY = timedelta(minutes=30)
HISTORICAL_PATCH_LOCK_DELAY = timedelta(minutes=1)
HISTORICAL_PATCH_DEFERRED = object()
PUBLISH_BATCH_SIZE = 32
DEFERRED_REVIEWED_REGISTRATION = "deferred_reviewed_registration"
REVIEWED_REGISTRATION_TOKEN = "reviewed_registration_dispatch_token"
REVIEWED_REGISTRATION_DISPATCH_LOCK = 0x483446524547
DISCOVERY_SOFT_LIMIT = 840
DISCOVERY_HARD_LIMIT = 900
DISCOVERY_RECOVERY_DELAY = timedelta(seconds=DISCOVERY_HARD_LIMIT + 60)
FULLTEXT_RECOVERY_BATCH_SIZE = 16
MAX_FULLTEXT_RECOVERY_ATTEMPTS = 2
INITIAL_INDEX_GENERATION_HEADER = "history4feed_initial_index_generation"


def get_lock_id(feed: models.Feed):
    lock_id = f"feed-lock-{feed.id}"
    logger.debug("using lock id %s", lock_id)
    return lock_id


def queue_lock(feed: models.Feed, job=None):
    lock_value = dict(feed_id=str(feed.id))
    if job:
        lock_value["job_id"] = str(job.id)

    status = cache.add(get_lock_id(feed), lock_value, timeout=LOCK_EXPIRE)
    return status


def is_backfill_queue(queue):
    """Recognize historical jobs already routed before a queue cutover."""
    return bool(queue) and (queue == settings.BACKFILL_QUEUE or queue in settings.DRAINING_BACKFILL_QUEUES)


def fulltext_resume_queue(job):
    queue = job.extra_data.get("worker_queue")
    if queue in settings.DRAINING_BACKFILL_QUEUES and settings.BACKFILL_QUEUE:
        return settings.BACKFILL_QUEUE
    return queue


def backfill_queue(extra_data):
    queue = settings.BACKFILL_QUEUE
    if queue and (
        extra_data.get("force_full_fetch")
        or extra_data.get("use_feed_url_only") is False
        or extra_data.get("historical_backfill")
    ):
        extra_data["worker_queue"] = queue
    return extra_data.get("worker_queue")


@transaction.atomic()
def new_job(
    feed: models.Feed, include_remote_blogs, use_feed_url_only, force_full_fetch=True,
    *, initial_index=False,
):
    earliest_item_requested = feed.latest_item_pubdate
    if feed.feed_type == models.FeedType.SEARCH_INDEX:
        earliest_item_requested = feed.freshness
    earliest_item_requested = earliest_item_requested or settings.EARLIEST_SEARCH_DATE
    if force_full_fetch:
        earliest_item_requested = settings.EARLIEST_SEARCH_DATE

    extra_data = {
        "force_full_fetch": force_full_fetch,
        "use_feed_url_only": use_feed_url_only,
        "use_scrapfly_asp": feed.use_scrapfly_asp,
    }
    if settings.RESTARTABLE_DISCOVERY:
        extra_data["restartable_discovery"] = True
    if initial_index:
        extra_data["initial_index"] = True
    backfill_queue(extra_data)
    job_obj = models.Job.objects.create(
        feed=feed,
        earliest_item_requested=earliest_item_requested,
        latest_item_requested=datetime.now(UTC),
        include_remote_blogs=include_remote_blogs,
        extra_data=extra_data,
        dispatch_after=datetime.now(UTC) + PUBLISH_RETRY_DELAY,
    )
    if not queue_lock(feed, job_obj):
        raise Throttled(
            detail={
                "message": "A job is already running for this feed",
                **(cache.get(get_lock_id(feed)) or {}),
            }
        )

    transaction.on_commit(partial(publish_retrieval, job_obj))
    return job_obj


def new_patch_posts_job(
    feed: models.Feed, posts: list[models.Post], include_remote_blogs=True,
    *, historical_backfill=False, expected_html_digests: Optional[dict[str, str]] = None,
    reviewed_archive_timestamps: Optional[dict[str, str]] = None,
    defer_reviewed_registration=False,
):
    extra_data = {
        "use_scrapfly_asp": feed.use_scrapfly_asp,
        "patch_post_ids": [str(post.id) for post in posts],
    }
    if expected_html_digests:
        if expected_html_digests.keys() - set(extra_data["patch_post_ids"]) or any(
            not re.fullmatch(r"[a-f0-9]{64}", digest)
            for digest in expected_html_digests.values()
        ):
            raise ValueError("Expected reviewed HTML digests for requested posts")
        extra_data["expected_html_digests"] = expected_html_digests.copy()
    if reviewed_archive_timestamps:
        if reviewed_archive_timestamps.keys() - (expected_html_digests or {}).keys() or any(
            not re.fullmatch(r"[0-9]{14}", timestamp)
            for timestamp in reviewed_archive_timestamps.values()
        ):
            raise ValueError("Reviewed archive snapshots require an expected HTML digest per post")
        extra_data["reviewed_archive_timestamps"] = reviewed_archive_timestamps.copy()
    if historical_backfill:
        extra_data["historical_backfill"] = True
    queue = backfill_queue(extra_data)
    if defer_reviewed_registration:
        if (
            not historical_backfill or not is_backfill_queue(queue)
            or queue != settings.BACKFILL_QUEUE or settings.REVIEWED_REGISTRATION_READY_LIMIT <= 0
            or not posts or len(set(extra_data["patch_post_ids"])) != len(posts)
            or any(post.feed_id != feed.id for post in posts)
        ):
            raise ValueError("Deferred reviewed registration requires distinct originals in a configured historical lane")
        extra_data[DEFERRED_REVIEWED_REGISTRATION] = True
    job_obj = models.Job.objects.create(
        feed=feed,
        state=models.JobState.PENDING,
        include_remote_blogs=include_remote_blogs,
        extra_data=extra_data,
        dispatch_after=datetime.now(UTC) + (timedelta() if defer_reviewed_registration else PUBLISH_RETRY_DELAY),
    )
    if not defer_reviewed_registration:
        transaction.on_commit(partial(publish_retrieval, job_obj))
    return job_obj


def publish_retrieval(job):
    queue = job.extra_data.get("worker_queue")
    if "patch_post_ids" in job.extra_data:
        token = job.extra_data.get(REVIEWED_REGISTRATION_TOKEN)
        if job.extra_data.get(DEFERRED_REVIEWED_REGISTRATION) is True and not token:
            return
        args = [job.id, job.extra_data["patch_post_ids"]]
        if token:
            args.append(token)
        task = create_celery_tasks_for_post_patch.si(*args).set(queue=queue)
    else:
        task = (
            start_job.s(job.id).set(queue=queue)
            | retrieve_posts_from_links.s(job.id).set(queue=queue)
        )
    task.stamp(job_id=str(job.id))
    task.apply_async(link_error=error_handler.s(job.id).set(queue=queue))

    if is_backfill_queue(queue) and job.dispatch_after is not None:
        # The broker accepted the task. Allow time for the backfill queue to
        # drain before retrying, while keeping failed publishes on the short
        # deadline. A worker or newer dispatcher may already own the job.
        models.Job.objects.filter(
            pk=job.id, state=models.JobState.PENDING, dispatch_after=job.dispatch_after,
        ).update(dispatch_after=datetime.now(UTC) + BACKFILL_PUBLISHED_RETRY_DELAY)


@shared_task
def recover_pending_retrieval_jobs():
    now = datetime.now(UTC)
    with transaction.atomic():
        jobs = (
            models.Job.objects.filter(state=models.JobState.PENDING, dispatch_after__lte=now)
            .exclude(
                Q(extra_data__has_key=DEFERRED_REVIEWED_REGISTRATION)
                & Q(**{f"extra_data__{DEFERRED_REVIEWED_REGISTRATION}": True})
            )
            .select_for_update(skip_locked=True)
            .prefetch_related("feed")
            .order_by("dispatch_after", "pk")[:PUBLISH_BATCH_SIZE]
        )
        for job in jobs:
            if "patch_post_ids" in job.extra_data and is_backfill_queue(
                job.extra_data.get("worker_queue")
            ):
                owner = cache.get(get_lock_id(job.feed))
                expected = {"feed_id": str(job.feed_id), "job_id": str(job.id)}
                if owner is not None and owner != expected:
                    # The lock-release callback can wake a successor earlier.
                    # Recheck periodically if the owner disappears without releasing it.
                    job.dispatch_after = now + HISTORICAL_PATCH_LOCK_DELAY
                    job.save(update_fields=["dispatch_after"])
                    continue
            job.dispatch_after = now + PUBLISH_RETRY_DELAY
            job.save(update_fields=["dispatch_after"])
            transaction.on_commit(lambda job=job: publish_retrieval(job), robust=True)
    recover_reviewed_registration_jobs(now)


def recover_reviewed_registration_jobs(now):
    queue = settings.BACKFILL_QUEUE
    limit = settings.REVIEWED_REGISTRATION_READY_LIMIT
    if not queue or limit <= 0:
        return
    reviewed_jobs = models.Job.objects.filter(
        state=models.JobState.PENDING, extra_data__worker_queue=queue,
        **{f"extra_data__{DEFERRED_REVIEWED_REGISTRATION}": True},
    )
    due = reviewed_jobs.filter(dispatch_after__lte=now)
    if not due.exists():
        return

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [REVIEWED_REGISTRATION_DISPATCH_LOCK])
            if not cursor.fetchone()[0]:
                return
        depth = retrieval_admission.ready_queue_depth(celery.current_app, queue)
        if depth is None or depth >= limit:
            return
        reserved = reviewed_jobs.filter(
            dispatch_after__gt=now, extra_data__has_key=REVIEWED_REGISTRATION_TOKEN,
        ).count()
        budget = limit - depth - reserved
        if budget <= 0:
            return
        admitted = 0
        for job in due.select_for_update(skip_locked=True).order_by("dispatch_after", "pk")[:PUBLISH_BATCH_SIZE]:
            owner = cache.get(get_lock_id(job.feed))
            expected = {"feed_id": str(job.feed_id), "job_id": str(job.id)}
            if owner is not None and owner != expected:
                defer_reviewed_registration(job, now)
                continue
            job.extra_data[REVIEWED_REGISTRATION_TOKEN] = str(uuid4())
            job.extra_data.pop("patch_publish_after", None)
            job.dispatch_after = now + PUBLISH_RETRY_DELAY
            job.save(update_fields=["dispatch_after", "extra_data"])
            transaction.on_commit(partial(publish_retrieval, job), robust=True)
            admitted += 1
            if admitted >= budget:
                break


def defer_reviewed_registration(job, now):
    job.extra_data.pop(REVIEWED_REGISTRATION_TOKEN, None)
    job.extra_data.pop("patch_publish_after", None)
    job.dispatch_after = now + HISTORICAL_PATCH_LOCK_DELAY
    job.save(update_fields=["dispatch_after", "extra_data"])


def fulltext_recovery_delay():
    return max(
        PUBLISH_RETRY_DELAY,
        timedelta(seconds=settings.FULLTEXT_FETCH_TIMEOUT_SECONDS + 80),
    )


@shared_task
def recover_running_retrieval_jobs():
    now = datetime.now(UTC)
    with transaction.atomic():
        jobs = (
            models.Job.objects.filter(state=models.JobState.RUNNING, dispatch_after__lte=now)
            .select_for_update(skip_locked=True)
            .order_by("dispatch_after", "pk")[:PUBLISH_BATCH_SIZE]
        )
        for job in jobs:
            if not job.extra_data.get("fulltext_ready"):
                if job.extra_data.get("restartable_discovery"):
                    attempts = job.extra_data.get("discovery_recovery_attempts", 0)
                    if attempts < MAX_FULLTEXT_RECOVERY_ATTEMPTS:
                        job.extra_data["discovery_recovery_attempts"] = attempts + 1
                        requeue_discovery(job, now)
                        continue
                job.info = "retrieval worker lost before article discovery completed"
                job.save(update_fields=["info"])
                job.update_state(models.JobState.FAILED)
                transaction.on_commit(partial(remove_lock, job))
                continue

            unfinished = job.fulltext_jobs.filter(status=models.FullTextState.RETRIEVING)
            recoverable = unfinished
            if job.extra_data.get("initial_index"):
                # Waiting behind another job does not consume worker-loss attempts.
                recoverable = unfinished.filter(worker_deadline__lte=now)
            attempts = job.extra_data.get("fulltext_recovery_attempts", 0)
            has_recoverable = (
                not job.extra_data.get("resume_after_worker_stop") and recoverable.exists()
            )
            if has_recoverable and attempts >= MAX_FULLTEXT_RECOVERY_ATTEMPTS:
                recoverable.update(
                    status=models.FullTextState.TIMED_OUT,
                    error_str="article retrieval repeatedly lost worker progress",
                    worker_task_id=None,
                    worker_deadline=None,
                )
            elif has_recoverable:
                job.extra_data["fulltext_recovery_attempts"] = attempts + 1

            job.dispatch_after = now + fulltext_recovery_delay()
            job.save(update_fields=["dispatch_after", "extra_data"])
            resume_options = {"queue": fulltext_resume_queue(job)}
            if generation := job.extra_data.get("initial_index_generation"):
                resume_options["headers"] = {INITIAL_INDEX_GENERATION_HEADER: generation}
            transaction.on_commit(
                lambda job_id=str(job.id), options=resume_options:
                    resume_fulltext_retrieval.apply_async((job_id,), **options),
                robust=True,
            )


def requeue_discovery(job, now):
    """Requeue discovery with the same ID and invalidate previous deliveries."""
    job.extra_data.pop("discovery_token", None)
    job.state = models.JobState.PENDING
    job.dispatch_after = now
    job.save(update_fields=["state", "extra_data", "dispatch_after"])


@shared_task(bind=True)
def resume_fulltext_retrieval(self, job_id, generation=0):
    generation = (self.request.headers or {}).get(INITIAL_INDEX_GENERATION_HEADER, generation)
    with transaction.atomic():
        job = models.Job.objects.select_for_update().get(pk=job_id)
        if job.state != models.JobState.RUNNING or not job.extra_data.get("fulltext_ready"):
            return
        if job.extra_data.get("initial_index"):
            if generation != job.extra_data.get("initial_index_generation", 0):
                return
            generation += 1
            job.extra_data["initial_index_generation"] = generation
            job.dispatch_after = datetime.now(UTC) + fulltext_recovery_delay()
            job.save(update_fields=["extra_data", "dispatch_after"])

    queue = fulltext_resume_queue(job)
    unfinished = job.fulltext_jobs.filter(status=models.FullTextState.RETRIEVING)
    available = unfinished.filter(
        Q(worker_deadline__isnull=True) | Q(worker_deadline__lte=datetime.now(UTC))
    )
    ids = list(available.order_by("pk").values_list("pk", flat=True)[:FULLTEXT_RECOVERY_BATCH_SIZE])
    if not ids:
        if not unfinished.exists():
            return self.replace(collect_and_schedule_removal.si(job_id).set(queue=queue))
        return

    tasks = [retrieve_full_text.si(pk).set(queue=queue) for pk in ids]
    continuation = resume_fulltext_retrieval.si(job_id).set(queue=queue)
    if generation:
        continuation.set(headers={INITIAL_INDEX_GENERATION_HEADER: generation})
    tasks.append(continuation)
    workflow = celery.chain(tasks)
    workflow.stamp(job_id=str(job_id))
    return self.replace(workflow)


def publish_post_patch(job, task, queue, claimed_extra):
    task.apply_async(link_error=error_handler.s(job.pk).set(queue=queue))
    if claimed_extra is not None:
        deadline = datetime.now(UTC) + BACKFILL_PUBLISHED_RETRY_DELAY
        models.Job.objects.filter(
            pk=job.pk, state=models.JobState.PENDING, extra_data=claimed_extra,
        ).update(
            extra_data={**claimed_extra, "patch_publish_after": deadline.isoformat()},
            dispatch_after=deadline,
        )


@shared_task
@transaction.atomic
def create_celery_tasks_for_post_patch(job_id, post_ids, registration_token=None):
    job_obj = models.Job.objects.select_for_update().get(pk=job_id)
    if job_obj.state != models.JobState.PENDING:
        return
    if job_obj.extra_data.get(DEFERRED_REVIEWED_REGISTRATION) is True and (
        not registration_token
        or job_obj.extra_data.get(REVIEWED_REGISTRATION_TOKEN) != registration_token
        or post_ids != job_obj.extra_data["patch_post_ids"]
    ):
        return
    queue = job_obj.extra_data.get("worker_queue")
    claimed_extra = None
    if is_backfill_queue(queue) and job_obj.dispatch_after is not None:
        now = datetime.now(UTC)
        # Older outer deliveries can still be in Redis after the inner chain
        # was accepted. Give the chain time to start before sending it again.
        publish_after = job_obj.extra_data.get("patch_publish_after")
        if publish_after and datetime.fromisoformat(publish_after) > now:
            return
        deadline = now + PUBLISH_RETRY_DELAY
        claimed_extra = {**job_obj.extra_data, "patch_publish_after": deadline.isoformat()}
        job_obj.extra_data = claimed_extra
        job_obj.dispatch_after = deadline
        job_obj.save(update_fields=["extra_data", "dispatch_after"])
    ft_jobs = []
    for post_id in post_ids:
        post = models.Post.objects.get(pk=post_id)
        ft_job = models.FulltextJob.objects.filter(
            job_id=job_obj.id, post_id=post.id
        ).order_by("pk").first()
        if ft_job is None:
            ft_job = models.FulltextJob.objects.create(
                job_id=job_obj.id, post_id=post.id, link=post.link
            )
        ft_jobs.append(retrieve_full_text.si(ft_job.pk).set(queue=queue))
    chain = celery.chain(ft_jobs)
    chain.stamp(job_id=str(job_obj.id))
    begin = start_post_job.si(job_obj.id, registration_token) if registration_token else start_post_job.si(job_obj.id)
    task = (
        begin.set(queue=queue)
        | chain
        | collect_and_schedule_removal.si(job_obj.pk).set(queue=queue)
    )
    task.stamp(job_id=str(job_obj.id))
    transaction.on_commit(partial(publish_post_patch, job_obj, task, queue, claimed_extra))


def claim_initial_retrieval(job_id, *, patch_job=False, registration_token=None, disk_available=False):
    with transaction.atomic():
        job = models.Job.objects.select_for_update().get(pk=job_id)
        reviewed_registration = job.extra_data.get(DEFERRED_REVIEWED_REGISTRATION) is True
        if job.is_cancelled() and patch_job:
            job.info = "job cancelled while in queue"
            job.save(update_fields=["info"])
            return HISTORICAL_PATCH_DEFERRED if reviewed_registration else None
        if job.state != models.JobState.PENDING:
            raise Ignore()
        if reviewed_registration:
            if (
                not patch_job or not registration_token
                or job.extra_data.get(REVIEWED_REGISTRATION_TOKEN) != registration_token
            ):
                raise Ignore()
            if not disk_available:
                defer_reviewed_registration(job, datetime.now(UTC))
                logger.info("Reviewed historical registration %s deferred by its worker disk guard", job.pk)
                return HISTORICAL_PATCH_DEFERRED
        if patch_job or job.dispatch_after is not None:
            owner = {"feed_id": str(job.feed_id), "job_id": str(job.id)}
            if cache.get(get_lock_id(job.feed)) != owner and not queue_lock(job.feed, job):
                if reviewed_registration:
                    defer_reviewed_registration(job, datetime.now(UTC))
                    return HISTORICAL_PATCH_DEFERRED
                if (
                    patch_job
                    and job.dispatch_after is not None
                    and is_backfill_queue(job.extra_data.get("worker_queue"))
                    and "patch_post_ids" in job.extra_data
                ):
                    # The database scheduler owns the next attempt. Old
                    # inner deliveries must not extend its deadline.
                    deadline = min(
                        job.dispatch_after, datetime.now(UTC) + HISTORICAL_PATCH_LOCK_DELAY
                    )
                    if deadline != job.dispatch_after or "patch_publish_after" in job.extra_data:
                        job.dispatch_after = deadline
                        job.extra_data.pop("patch_publish_after", None)
                        job.save(update_fields=["dispatch_after", "extra_data"])
                    return HISTORICAL_PATCH_DEFERRED
                if job.dispatch_after is not None:
                    job.dispatch_after = datetime.now(UTC) + PUBLISH_RETRY_DELAY
                    job.save(update_fields=["dispatch_after"])
                # Retry outside the transaction so the new deadline survives.
                return False
        if job.dispatch_after is not None:
            if patch_job:
                job.extra_data["fulltext_ready"] = True
                job.dispatch_after = datetime.now(UTC) + fulltext_recovery_delay()
            else:
                if job.extra_data.get("restartable_discovery"):
                    job.extra_data["discovery_token"] = str(uuid4())
                job.dispatch_after = datetime.now(UTC) + DISCOVERY_RECOVERY_DELAY
            job.save(update_fields=["dispatch_after", "extra_data"])
        job.update_state(models.JobState.RUNNING)
        return job


@shared_task(bind=True, default_retry_delay=10)
def start_post_job(self: CeleryTask, job_id, registration_token=None):
    disk_available = False
    if registration_token and models.Job.objects.filter(
        pk=job_id, state=models.JobState.PENDING,
        **{
            f"extra_data__{DEFERRED_REVIEWED_REGISTRATION}": True,
            f"extra_data__{REVIEWED_REGISTRATION_TOKEN}": registration_token,
        },
    ).exists():
        disk_available = retrieval_admission.reviewed_registration_disk_available(
            settings.REVIEWED_REGISTRATION_DISK_DEVICES,
        )
    job = claim_initial_retrieval(
        job_id, patch_job=True, registration_token=registration_token, disk_available=disk_available,
    )
    if job is HISTORICAL_PATCH_DEFERRED:
        # A successful Celery result would advance the blocked chain.
        raise Ignore()
    if job is False:
        return self.retry(max_retries=360)
    return job is not None


@shared_task(bind=True, default_retry_delay=10, soft_time_limit=600, time_limit=800)
def start_job(self, job_id):
    job = claim_initial_retrieval(job_id)
    if job is False:
        return self.retry(max_retries=360)
    feed = job.feed
    token = job.extra_data.get("discovery_token")
    try:
        if (
            feed.feed_type == models.FeedType.SEARCH_INDEX
            or job.extra_data["use_feed_url_only"]
        ):
            urls = [feed.url]
        elif job.extra_data.get("restartable_discovery") and "feed_urls" in job.extra_data:
            urls = [entry["link"] for entry in job.extra_data["feed_urls"]]
        else:
            urls = wayback_helpers.get_wayback_urls(
                feed.url, job.earliest_item_requested, job.latest_item_requested
            )
        if token:
            return {"urls": urls, "discovery_token": token}
        return urls
    except BaseException as e:
        if token and isinstance(e, SoftTimeLimitExceeded):
            defer_timed_out_discovery(job.id, token)
        job.update_state(models.JobState.FAILED)
        job.info = str(e)
        job.save(update_fields=["info"])
        return []


def get_discovery_job(job_id, token):
    job = models.Job.objects.select_for_update().get(pk=job_id)
    if (
        job.state != models.JobState.RUNNING
        or job.extra_data.get("discovery_token") != token
        or job.extra_data.get("fulltext_ready")
    ):
        raise Ignore()
    return job


def defer_timed_out_discovery(job_id, token):
    with transaction.atomic():
        job = get_discovery_job(job_id, token)
        # Fence this delivery and let the existing scheduler apply the retry limit.
        job.extra_data.pop("discovery_token")
        job.dispatch_after = datetime.now(UTC)
        job.save(update_fields=["extra_data", "dispatch_after"])
    raise Ignore() from None


def run_restartable_discovery(task, urls, job_id, token):
    with transaction.atomic():
        job = get_discovery_job(job_id, token)
        if "feed_urls" not in job.extra_data:
            job.extra_data["feed_urls"] = [
                dict(link=url, state="queued", posts_added=0) for url in urls
            ]
        job.dispatch_after = datetime.now(UTC) + DISCOVERY_RECOVERY_DELAY
        job.save(update_fields=["extra_data", "dispatch_after"])
        source_count = len(job.extra_data["feed_urls"])

    for index in range(source_count):
        # Article rows and source progress must commit together. A killed
        # worker therefore leaves either both or neither for the next scan.
        with transaction.atomic():
            job = get_discovery_job(job_id, token)
            entry = job.extra_data["feed_urls"][index]
            if entry["state"] in ("completed", "failed"):
                continue
            feed = job.feed
            if feed.feed_type == models.FeedType.SEARCH_INDEX:
                posts = retrieve_posts_from_serper(feed, job, entry["link"])
                parsed_feed, error = {}, None
            else:
                parsed_feed, posts, error = retrieve_posts_from_url(entry["link"], feed, job)
            models.FulltextJob.objects.bulk_create([
                models.FulltextJob(job_id=job_id, post_id=post.id, link=post.link)
                for post in posts
            ], batch_size=FULLTEXT_RECOVERY_BATCH_SIZE)
            entry.update(state="failed" if error else "completed", posts_added=len(posts))
            if error:
                entry["error"] = str(error)
            if parsed_feed:
                feed.set_description(parsed_feed["description"])
                feed.set_title(parsed_feed["title"])
                feed.save()
            job.save(update_fields=["extra_data"])

    with transaction.atomic():
        job = get_discovery_job(job_id, token)
        if source_count:
            feed = job.feed
            feed.freshness = job.run_datetime
            feed.save(update_fields=["freshness"])
        job.extra_data["fulltext_ready"] = True
        job.dispatch_after = datetime.now(UTC) + fulltext_recovery_delay()
        job.save(update_fields=["extra_data", "dispatch_after"])
        dispatch = resume_fulltext_retrieval.si(job_id).set(queue=job.extra_data.get("worker_queue"))
        dispatch.stamp(job_id=str(job_id))
    return task.replace(dispatch)


@shared_task(bind=True, soft_time_limit=DISCOVERY_SOFT_LIMIT, time_limit=DISCOVERY_HARD_LIMIT)
def retrieve_posts_from_links(self, urls, job_id):
    if isinstance(urls, dict):
        token = urls["discovery_token"]
        try:
            return run_restartable_discovery(self, urls["urls"], job_id, token)
        except SoftTimeLimitExceeded:
            defer_timed_out_discovery(job_id, token)
    job = models.Job.objects.get(pk=job_id)
    queue = job.extra_data.get("worker_queue")
    callback = collect_and_schedule_removal.si(job_id).set(queue=queue)
    if not urls:
        return self.replace(callback)
    if job.dispatch_after is not None:
        job.dispatch_after = datetime.now(UTC) + DISCOVERY_RECOVERY_DELAY
        job.save(update_fields=["dispatch_after"])
    feed = job.feed
    bounded_initial_index = job.extra_data.get("initial_index") and job.dispatch_after is not None
    chains = []
    parsed_feed = {}
    job.extra_data["feed_urls"] = [
        dict(link=url, state="queued", posts_added=0) for url in urls
    ]
    job.save(update_fields=["extra_data"])
    for index, url in enumerate(urls):
        if job.is_cancelled():
            break
        job.extra_data["feed_urls"][index]["state"] = "processing"
        job.save(update_fields=["extra_data"])
        error = None
        if feed.feed_type == models.FeedType.SEARCH_INDEX:
            posts = retrieve_posts_from_serper(feed, job, url)
        else:
            parsed_feed, posts, error = retrieve_posts_from_url(url, feed, job)
        feed_url_data = job.extra_data["feed_urls"][index]
        if error:
            logger.exception(error)
            feed_url_data.update(state="failed", error=str(error))
        else:
            feed_url_data.update(
                state="completed",
            )
        if not posts:
            logger.warning("no new post in `%s`", url)
            job.save(update_fields=["extra_data"])
            continue
        feed_url_data["posts_added"] = len(posts)
        job.save(update_fields=["extra_data"])
        if bounded_initial_index:
            models.FulltextJob.objects.bulk_create([
                models.FulltextJob(job_id=job_id, post_id=post.id, link=post.link)
                for post in posts
            ], batch_size=FULLTEXT_RECOVERY_BATCH_SIZE)
        else:
            full_text_chain = create_fulltexts_task_chain(job_id, posts, queue=queue)
            full_text_chain.stamp(job_id=str(job_id))
            chains.append(full_text_chain)

    if parsed_feed:
        feed.set_description(parsed_feed["description"])
        feed.set_title(parsed_feed["title"])
    feed.freshness = job.run_datetime

    feed.save()
    logger.info("====\n" * 5)
    if job.dispatch_after is not None:
        job.extra_data["fulltext_ready"] = True
        job.dispatch_after = datetime.now(UTC) + fulltext_recovery_delay()
        job.save(update_fields=["extra_data", "dispatch_after"])

    if bounded_initial_index:
        dispatch = resume_fulltext_retrieval.si(job_id).set(queue=queue)
        dispatch.stamp(job_id=str(job_id))
        return self.replace(dispatch)
    if chains:
        return self.replace(celery.chord(chains, callback))
    return self.replace(callback)


def create_fulltexts_task_chain(job_id, posts, queue=None):
    chain_tasks = []
    for post in posts:
        ftjob_entry = models.FulltextJob.objects.create(
            job_id=job_id,
            post_id=post.id,
            link=post.link,
        )
        task = retrieve_full_text.si(ftjob_entry.pk).set(queue=queue)
        task.stamp(job_id=str(job_id))
        chain_tasks.append(task)

    return celery.chain(chain_tasks)


def retrieve_posts_from_serper(feed: models.Feed, job: models.Job, url: str):
    start_time = job.earliest_item_requested
    if not start_time.tzinfo:
        start_time = start_time.replace(tzinfo=UTC)
    crawled_posts = fetch_posts_links_with_serper(
        url, from_time=start_time, to_time=job.run_datetime
    )
    posts = []
    for post_dict in crawled_posts.values():
        if post := add_post_to_db(feed, job, post_dict):
            posts.append(post)
    return posts


class JobCancelled(Exception):
    pass


@shared_task(bind=True)
@transaction.atomic
def collect_and_schedule_removal(sender, job_id):
    job = models.Job.objects.select_for_update().get(pk=job_id)
    if job.state == models.JobState.RUNNING and job.extra_data.get("fulltext_ready"):
        if job.fulltext_jobs.filter(status=models.FullTextState.RETRIEVING).exists():
            return
    remove_lock(job)
    if job.state == models.JobState.RUNNING:
        job.update_state(models.JobState.SUCCESS)


def remove_lock(job):
    removed = change_retrieval_lock(job)
    if removed and (settings.BACKFILL_QUEUE or settings.DRAINING_BACKFILL_QUEUES):
        transaction.on_commit(partial(wake_next_historical_patch, job.feed_id), robust=True)
    return removed


def wake_next_historical_patch(feed_id):
    queues = set(settings.DRAINING_BACKFILL_QUEUES)
    if settings.BACKFILL_QUEUE:
        queues.add(settings.BACKFILL_QUEUE)
    if not queues:
        return

    now = datetime.now(UTC)
    with transaction.atomic():
        job = (
            models.Job.objects.select_for_update(skip_locked=True)
            .filter(
                feed_id=feed_id,
                state=models.JobState.PENDING,
                dispatch_after__gt=now,
                extra_data__worker_queue__in=queues,
                extra_data__has_key="patch_post_ids",
            )
            .exclude(extra_data__has_key="patch_publish_after")
            .exclude(extra_data__has_key=REVIEWED_REGISTRATION_TOKEN)
            .order_by("dispatch_after", "pk")
            .first()
        )
        if job is not None:
            # Let the periodic scheduler claim and publish the pending job.
            job.dispatch_after = now
            job.save(update_fields=["dispatch_after"])


def change_retrieval_lock(job, *, timeout=None):
    key = get_lock_id(job.feed)
    owner = {"feed_id": str(job.feed_id), "job_id": str(job.id)}
    backend = caches["default"]
    change_lock = getattr(backend, "change_lock", None)
    if change_lock is not None:
        if timeout is None:
            return change_lock(key, owner)
        return change_lock(key, owner, timeout=timeout)
    if isinstance(backend, RedisCache):
        return change_redis_lock(backend, key, owner, timeout)
    # Local cache backends lack conditional operations.
    if backend.get(key) != owner:
        return False
    if timeout is None:
        return backend.delete(key)
    return backend.touch(key, timeout)


def change_redis_lock(backend, key, owner, timeout):
    key = backend.make_and_validate_key(key)
    client = backend._cache.get_client(key, write=True)
    with client.pipeline() as pipe:
        try:
            pipe.watch(key)
            raw = pipe.get(key)
            if raw is None or backend._cache._serializer.loads(raw) != owner:
                return False
            pipe.multi()
            if timeout is None:
                pipe.delete(key)
            else:
                pipe.expire(key, timeout)
            return bool(pipe.execute()[0])
        except redis.WatchError:
            return False


def retrieve_posts_from_url(url, db_feed: models.Feed, job: models.Job):
    back_off_seconds = settings.WAYBACK_SLEEP_SECONDS
    all_posts: list[models.Post] = []
    parsed_feed = {}
    requested_feed_url = url
    options = job.extra_data
    live_discovery = (
        options.get("use_feed_url_only") is True
        and not options.get("force_full_fetch")
        and not options.get("historical_backfill")
    )
    attempts = min(settings.REQUEST_RETRY_COUNT, 2) if live_discovery else settings.REQUEST_RETRY_COUNT
    for i in range(attempts):
        error = None
        if i != 0:
            time.sleep(back_off_seconds)
        try:
            if job.is_cancelled():
                raise JobCancelled("job was terminated by user")
            if live_discovery:
                # The outer loop owns retries so a live poll cannot multiply its attempts.
                data, content_type, url = h4f.fetch_page_with_retries(
                    url, retry_count=0, timeout=h4f.FEED_HTTP_TIMEOUT,
                )
            else:
                data, content_type, url = h4f.fetch_page_with_retries(url)
            parsed_feed = h4f.parse_feed_from_content(data, url)
            match parsed_feed["feed_type"]:
                case models.FeedType.ATOM:
                    posts = h4f.parse_posts_from_atom_feed(url, data)
                case models.FeedType.RSS:
                    posts = h4f.parse_posts_from_rss_feed(url, data)
                case _:
                    raise exceptions.UnknownFeedtypeException(
                        "unknown feed type `{}` at {}".format(
                            parsed_feed["feed_type"], url
                        )
                    )
            resolved_feed_url = None
            # Only a direct fetch can change the domain used for this poll.
            if requested_feed_url == db_feed.url and url != requested_feed_url:
                if models.Feed.objects.filter(url=url).exclude(pk=db_feed.pk).exists():
                    logger.info("Redirect destination %s is already tracked as another feed", url)
                else:
                    resolved_feed_url = url
            for post_dict in posts.values():
                post = add_post_to_db(
                    db_feed, job, post_dict, resolved_feed_url=resolved_feed_url
                )
                if not post:
                    continue
                all_posts.append(post)
            db_feed.save()
            logger.info(f"saved {len(all_posts)} posts for {url}")
            break
        except ConnectionError as e:
            logger.error(e, exc_info=True)
            error = e
            if (
                live_discovery
                and isinstance(e.__cause__, exceptions.HTTPFetchError)
                and e.__cause__.status_code in {401, 403, 404, 410}
            ):
                break
            logger.info(
                f"job with url {url} ran into an issue {e}, backing off for {back_off_seconds} seconds"
            )
            back_off_seconds *= 1.2
        except BaseException as e:
            if options.get("restartable_discovery") and isinstance(e, SoftTimeLimitExceeded):
                raise
            logger.error(e, exc_info=True)
            error = e
            break
    return parsed_feed, all_posts, error


_CERT_FR_ORIGINS = ("cert.cyber.gouv.fr", "www.cert.cyber.gouv.fr", "www.cert.ssi.gouv.fr")


def cert_fr_cti_aliases(feed_url: str, article_url: str) -> tuple[str, ...]:
    feed = urlparse(feed_url)
    if (
        feed.scheme != "https"
        or feed.netloc not in _CERT_FR_ORIGINS
        or feed.path.rstrip("/") != "/cti/feed"
    ):
        return ()
    article = urlparse(article_url)
    if (
        article.scheme != "https"
        or article.netloc not in _CERT_FR_ORIGINS
        or article.params
        or article.query
        or article.fragment
    ):
        return ()
    path = article.path.rstrip("/")
    if not re.fullmatch(r"/cti/CERTFR-\d{4}-CTI-\d{3}", path):
        return ()
    return tuple(f"https://{origin}{path}{suffix}" for origin in _CERT_FR_ORIGINS for suffix in ("/", ""))


def acsc_notice_aliases(feed_url: str, article_url: str) -> tuple[str, ...]:
    feed = urlparse(feed_url)
    article = urlparse(article_url)
    kind = {"/rss/alerts": "alert", "/rss/advisories": "advisory"}.get(feed.path.rstrip("/"))
    if (
        not kind
        or (feed.scheme, feed.netloc) != ("https", "www.cyber.gov.au")
        or (article.scheme, article.netloc) != ("https", "www.cyber.gov.au")
        or article.params
        or article.query
        or article.fragment
    ):
        return ()
    path = article.path.rstrip("/")
    prefix, _, slug = path.rpartition("/")
    prefixes = (f"/{kind}", "/about-us/view-all-content/alerts-and-advisories")
    if prefix not in prefixes or not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", slug):
        return ()
    return tuple(f"https://www.cyber.gov.au{prefix}/{slug}{suffix}" for prefix in prefixes for suffix in ("/", ""))


def sysdig_blog_aliases(feed_url: str, article_url: str) -> tuple[str, ...]:
    if feed_url != "https://www.sysdig.com/blog/rss.xml":
        return ()
    origins = ("www.sysdig.com", "webflow.sysdig.com", "sysdig.com")
    article = urlparse(article_url)
    if (
        article.scheme != "https"
        or article.netloc not in origins
        or article.params
        or article.query
        or article.fragment
        or not re.fullmatch(r"/blog/[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*/?", article.path)
    ):
        return ()
    path = article.path.rstrip("/")
    return tuple(f"https://{origin}{path}{suffix}" for origin in origins for suffix in ("", "/"))



def forever_security_blog_aliases(feed_url: str, article_url: str) -> tuple[str, ...]:
    if feed_url != "https://forever.security/rss.xml":
        return ()
    article = urlparse(article_url)
    if (
        (article.scheme, article.netloc) != ("https", "forever.security")
        or article.params
        or article.query
        or article.fragment
        or not re.fullmatch(r"/blog/[a-z0-9]+(?:-[a-z0-9]+)*/?", article.path)
    ):
        return ()
    canonical = f"https://forever.security{article.path.rstrip('/')}/"
    return canonical, canonical.removesuffix("/")


def add_post_to_db(
    db_feed: models.Feed,
    job: models.Job,
    post_dict: h4f.PostDict,
    *,
    resolved_feed_url: str | None = None,
):
    if job.should_skip_post(post_dict.link, resolved_feed_url=resolved_feed_url):
        models.FulltextJob.objects.create(
            job_id=job.id,
            status=models.FullTextState.SKIPPED,
            link=post_dict.link,
        )
        return None
    try:
        pubdate = models.Post._meta.get_field("pubdate").to_python(post_dict.pubdate)
        if pubdate is not None:
            if pubdate.tzinfo is None:
                pubdate = pubdate.replace(tzinfo=UTC)
            if pubdate > datetime.now(UTC):
                return None

        categories = post_dict.categories
        del post_dict.categories
        # Preserve the existing post ID when a known publisher changes its article URL.
        forever_aliases = forever_security_blog_aliases(db_feed.url, post_dict.link)
        aliases = (
            forever_aliases
            or cert_fr_cti_aliases(db_feed.url, post_dict.link)
            or acsc_notice_aliases(db_feed.url, post_dict.link)
            or sysdig_blog_aliases(db_feed.url, post_dict.link)
        )
        if aliases and models.Post.objects.filter(feed=db_feed, link__in=aliases).exists():
            return None
        # Use one unique database key when both variants arrive for a new article.
        link = forever_aliases[0] if forever_aliases else post_dict.link
        post, created = models.Post.objects.get_or_create(
            defaults={**post_dict.__dict__, "link": link}, feed=db_feed, link=link
        )
        if not created or post.deleted_manually:
            return None

        post.save()
        post.add_categories(categories)
        return post
    except Exception as e:
        logger.error(
            f"failed to add post to db. post_dict: {post_dict}, feed_id: {db_feed.id}, job_id: {job.id}",
            exc_info=True,
        )
        models.FulltextJob.objects.create(
            job_id=job.id,
            status=models.FullTextState.FAILED,
            error_str=f"add post to db failed: {e}",
            link=post_dict.link,
        )
        return None


@shared_task(
    bind=True,
    soft_time_limit=settings.FULLTEXT_FETCH_TIMEOUT_SECONDS,
    time_limit=settings.FULLTEXT_FETCH_TIMEOUT_SECONDS + 20,
)
def retrieve_full_text(self, ftjob_pk):
    fulltext_job = models.FulltextJob.objects.get(pk=ftjob_pk)
    tracked = fulltext_job.job.extra_data.get("fulltext_ready") is True
    task_id = self.request.id
    if tracked and not claim_fulltext(fulltext_job, task_id):
        return
    use_scrapfly_asp = fulltext_job.job.extra_data["use_scrapfly_asp"]
    should_save_post = False
    try:
        if fulltext_job.is_cancelled():
            raise JobCancelled()
        else:
            metadata = fulltext_job.job.extra_data
            expected_html = metadata.get("expected_html_digests", {})
            archive_timestamps = metadata.get("reviewed_archive_timestamps", {})
            digest = expected_html.get(str(fulltext_job.post_id)) if expected_html else None
            timestamp = archive_timestamps.get(str(fulltext_job.post_id)) if archive_timestamps else None
            if timestamp:
                if not digest:
                    raise ValueError("Reviewed archive snapshot has no expected HTML digest")
                article, content_type, image_url = h4f.get_reviewed_archive_text(fulltext_job.post.link, timestamp)
            else:
                link = fulltext_job.post.link
                reviewed = h4f.get_reviewed_syndicated_text(link) if digest is not None else None
                if reviewed is None and metadata.get("historical_backfill") is True:
                    reviewed = wordfence.fetch_historical_article(link)
                article, content_type, image_url = reviewed or h4f.get_full_text_with_preview(
                    link, use_scrapfly_asp=use_scrapfly_asp
                )
            if digest is not None and sha256(article.encode()).hexdigest() != digest:
                raise ValueError("Fetched HTML does not match the reviewed capture")
            fulltext_job.post.description = article
            fulltext_job.post.content_type = content_type
            fulltext_job.post.og_image_url = image_url
            fulltext_job.post.is_full_text = True
            fulltext_job.status = models.FullTextState.RETRIEVED
            fulltext_job.error_str = ""
            should_save_post = True
    except JobCancelled:
        fulltext_job.status = models.FullTextState.CANCELLED
        fulltext_job.error_str = "job cancelled while retrieving fulltext"
    except (SoftTimeLimitExceeded, TimeLimitExceeded) as e:
        fulltext_job.status = models.FullTextState.TIMED_OUT
        fulltext_job.error_str = f"task timed out: {str(e)}"
        logger.warning(f"Task retrieve_full_text for ftjob {ftjob_pk} timed out")
    except BaseException as e:
        fulltext_job.error_str = str(e)
        fulltext_job.status = models.FullTextState.FAILED

    if tracked:
        with transaction.atomic():
            job = models.Job.objects.select_for_update().get(pk=fulltext_job.job_id)
            if job.state != models.JobState.RUNNING or not models.FulltextJob.objects.filter(
                pk=ftjob_pk, worker_task_id=task_id, status=models.FullTextState.RETRIEVING
            ).exists():
                return
            fulltext_job.worker_task_id = None
            fulltext_job.worker_deadline = None
            save_fulltext(fulltext_job, should_save_post, transactional=True)
            job.dispatch_after = datetime.now(UTC) + fulltext_recovery_delay()
            job.save(update_fields=["dispatch_after"])
    else:
        save_fulltext(fulltext_job, should_save_post)


def claim_fulltext(fulltext_job, task_id):
    now = datetime.now(UTC)
    with transaction.atomic():
        job = models.Job.objects.select_for_update().get(pk=fulltext_job.job_id)
        if job.state != models.JobState.RUNNING:
            return False
        claimed = (
            models.FulltextJob.objects.filter(
                pk=fulltext_job.pk, status=models.FullTextState.RETRIEVING
            )
            .filter(Q(worker_deadline__isnull=True) | Q(worker_deadline__lte=now))
            .update(
                worker_task_id=task_id,
                worker_deadline=now + timedelta(seconds=settings.FULLTEXT_FETCH_TIMEOUT_SECONDS + 60),
            )
        )
        if claimed:
            if not (change_retrieval_lock(job, timeout=LOCK_EXPIRE) or queue_lock(job.feed, job)):
                job.info = "feed lock lost during article retrieval"
                job.save(update_fields=["info"])
                job.update_state(models.JobState.FAILED)
                return False
            job.dispatch_after = now + fulltext_recovery_delay()
            job.extra_data.pop("resume_after_worker_stop", None)
            job.save(update_fields=["dispatch_after", "extra_data"])
        return bool(claimed)


def save_fulltext(fulltext_job, should_save_post, *, transactional=False):
    try:
        if should_save_post:
            with transaction.atomic() if transactional else nullcontext():
                fulltext_job.post.save()
    except BaseException as e:
        fulltext_job.error_str = f"Error saving fulltext: {e}"
        fulltext_job.status = models.FullTextState.FAILED
        logger.error(e, exc_info=True)
    finally:
        fulltext_job.save()


from celery import signals


@signals.worker_ready.connect
def mark_old_jobs_as_failed(**kwargs):
    if not settings.CANCEL_JOBS_ON_WORKER_READY:
        return
    models.Job.objects.filter(
        state__in=[models.JobState.PENDING, models.JobState.RUNNING]
    ).update(
        state=models.JobState.CANCELLED,
        info="job cancelled automatically on server startup",
    )


@shared_task
def error_handler(request, exc: Exception, traceback, job_id):
    job = models.Job.objects.get(pk=job_id)
    job.update_state(models.JobState.FAILED)
    job.info = f"job failed: {exc}"
    job.save(update_fields=["info"])
    remove_lock(job)
    logger.error(
        "Job {3} with task_id {0} raised exception: {1!r}\n{2!r}".format(
            request.id, exc, traceback, job_id
        )
    )
