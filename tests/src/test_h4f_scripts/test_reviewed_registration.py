from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, patch

from celery.exceptions import Ignore
import pytest

from history4feed.app import models
from history4feed.h4fscripts import retrieval_admission, task_helper


@pytest.fixture
def registration_settings(settings):
    settings.HISTORY4FEED_SETTINGS = {
        **settings.HISTORY4FEED_SETTINGS,
        "BACKFILL_QUEUE": "reviewed-retrieval",
        "REVIEWED_REGISTRATION_READY_LIMIT": 2,
        "REVIEWED_REGISTRATION_DISK_DEVICES": ("8:16",),
    }


def pending(feed, **extra):
    return models.Job.objects.create(
        feed=feed,
        dispatch_after=datetime.now(UTC) - timedelta(seconds=1),
        extra_data={
            "worker_queue": "reviewed-retrieval",
            "patch_post_ids": [],
            task_helper.DEFERRED_REVIEWED_REGISTRATION: True,
            **extra,
        },
    )


@pytest.mark.django_db
def test_reviewed_registration_persists_without_immediate_broker_publish(
    feed_posts, registration_settings, django_capture_on_commit_callbacks,
):
    feed, posts = feed_posts
    with patch.object(task_helper, "publish_retrieval") as publish:
        with django_capture_on_commit_callbacks(execute=True):
            reviewed = task_helper.new_patch_posts_job(
                feed, [posts[0]], historical_backfill=True, defer_reviewed_registration=True,
            )
        publish.assert_not_called()
        assert reviewed.state == models.JobState.PENDING
        assert reviewed.dispatch_after <= datetime.now(UTC)
        assert reviewed.extra_data[task_helper.DEFERRED_REVIEWED_REGISTRATION] is True
        assert reviewed.extra_data["patch_post_ids"] == [str(posts[0].pk)]
        with django_capture_on_commit_callbacks(execute=True):
            ordinary = task_helper.new_patch_posts_job(feed, [posts[0]], historical_backfill=True)
        publish.assert_called_once_with(ordinary)


@pytest.mark.django_db
def test_broker_depth_and_reservations_bound_recovery_without_holding_ordinary_work(
    feeds, registration_settings, django_capture_on_commit_callbacks,
):
    first, second, third = feeds
    reviews = [pending(first), pending(second)]
    ordinary = models.Job.objects.create(
        feed=third, dispatch_after=datetime.now(UTC) - timedelta(seconds=1),
    )
    with (
        patch.object(retrieval_admission, "ready_queue_depth", side_effect=[None, 2, 1, 1, 0]),
        patch.object(task_helper, "publish_retrieval") as publish,
        django_capture_on_commit_callbacks(execute=True),
    ):
        for _ in range(5):
            task_helper.recover_pending_retrieval_jobs.run()
    published = [call.args[0] for call in publish.call_args_list]
    assert [row.pk for row in published] == [ordinary.pk, *(row.pk for row in reviews)]
    assert all(row.extra_data.get(task_helper.REVIEWED_REGISTRATION_TOKEN) for row in published[1:])
    assert models.FulltextJob.objects.count() == 0


@pytest.mark.django_db
def test_pressure_before_feed_lock_clears_only_the_current_assignment(
    feed, registration_settings,
):
    now = datetime.now(UTC)
    job = pending(feed, **{
        task_helper.REVIEWED_REGISTRATION_TOKEN: "current",
        "patch_publish_after": (now + timedelta(minutes=30)).isoformat(),
    })
    with (
        patch.object(retrieval_admission, "reviewed_registration_disk_available", return_value=False) as disk,
        patch.object(task_helper, "queue_lock") as lock,
    ):
        with pytest.raises(Ignore):
            task_helper.start_post_job.run(job.pk, "stale")
        job.refresh_from_db()
        assert job.extra_data[task_helper.REVIEWED_REGISTRATION_TOKEN] == "current"
        with pytest.raises(Ignore):
            task_helper.start_post_job.run(job.pk, "current")
        disk.assert_called_once_with(("8:16",))
        lock.assert_not_called()
    job.refresh_from_db()
    assert job.state == models.JobState.PENDING
    assert now < job.dispatch_after < now + timedelta(minutes=2)
    assert task_helper.REVIEWED_REGISTRATION_TOKEN not in job.extra_data
    assert "patch_publish_after" not in job.extra_data


@pytest.mark.django_db
def test_the_guarded_patch_requires_a_matching_worker_claim_and_feed_lease(
    feed_posts, registration_settings, django_capture_on_commit_callbacks,
):
    feed, posts = feed_posts
    job = pending(feed, **{
        "patch_post_ids": [str(posts[0].pk)],
        task_helper.REVIEWED_REGISTRATION_TOKEN: "current",
    })
    with (
        patch("celery.canvas._chain.apply_async") as publish,
        django_capture_on_commit_callbacks(execute=True),
    ):
        task_helper.create_celery_tasks_for_post_patch.run(job.pk, [str(posts[0].pk)], "stale")
        task_helper.create_celery_tasks_for_post_patch.run(job.pk, [str(posts[1].pk)], "current")
        assert models.FulltextJob.objects.filter(job=job).count() == 0
        task_helper.create_celery_tasks_for_post_patch.run(job.pk, [str(posts[0].pk)], "current")
        task_helper.create_celery_tasks_for_post_patch.run(job.pk, [str(posts[0].pk)], "current")
    publish.assert_called_once()
    assert list(models.FulltextJob.objects.filter(job=job).values_list("post_id", flat=True)) == [posts[0].pk]

    with patch.object(retrieval_admission, "reviewed_registration_disk_available", return_value=True):
        with patch.object(task_helper, "queue_lock", return_value=False):
            with pytest.raises(Ignore):
                task_helper.start_post_job.run(job.pk, "current")
        job.refresh_from_db()
        assert job.state == models.JobState.PENDING
        job.extra_data[task_helper.REVIEWED_REGISTRATION_TOKEN] = "recovered"
        job.save(update_fields=["extra_data"])
        with patch.object(task_helper, "queue_lock", return_value=True):
            assert task_helper.start_post_job.run(job.pk, "recovered") is True
    job.refresh_from_db()
    assert job.state == models.JobState.RUNNING
    assert job.extra_data["fulltext_ready"] is True


@pytest.mark.parametrize("after,expected", [(4249, True), (4250, False), (-1, False), (None, False)])
def test_disk_budget_is_fail_closed(monkeypatch, after, expected):
    def diskstats(ticks):
        return f"8 16 sdb 0 0 0 0 0 0 0 0 0 {ticks}\n"

    disk = Mock()
    disk.read_text.side_effect = [diskstats(0), diskstats(after) if after is not None else ""]
    events = iter((0, 5))
    monkeypatch.setattr(retrieval_admission, "DISKSTATS", disk)
    monkeypatch.setattr(retrieval_admission, "monotonic", lambda: next(events))
    monkeypatch.setattr(retrieval_admission, "sleep", lambda seconds: None)
    assert retrieval_admission.reviewed_registration_disk_available(("8:16",)) is expected
    assert retrieval_admission.reviewed_registration_disk_available(()) is False
    assert retrieval_admission.reviewed_registration_disk_available(("wrong",)) is False
