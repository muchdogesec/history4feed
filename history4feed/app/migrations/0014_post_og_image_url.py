from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("history4feed", "0013_job_dispatch_after")]

    operations = [
        migrations.AddField(
            model_name="post",
            name="og_image_url",
            field=models.URLField(
                max_length=2048,
                null=True,
                blank=True,
                help_text="HTTPS Open Graph image URL declared by the post publisher.",
            ),
        ),
    ]
