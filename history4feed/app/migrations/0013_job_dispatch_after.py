from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("history4feed", "0012_post_h4f_feed_pk")]

    operations = [
        migrations.AddField(
            model_name="job",
            name="dispatch_after",
            field=models.DateTimeField(db_index=True, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="fulltextjob",
            name="worker_task_id",
            field=models.CharField(max_length=255, editable=False, null=True),
        ),
        migrations.AddField(
            model_name="fulltextjob",
            name="worker_deadline",
            field=models.DateTimeField(editable=False, null=True),
        ),
    ]
