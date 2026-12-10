from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("history4feed", "0014_post_og_image_url"),
    ]

    operations = [
        migrations.AlterField(
            model_name="post",
            name="description",
            field=models.CharField(
                blank=True,
                help_text="found in the <item> element of feed output",
                max_length=8388608,
            ),
        ),
    ]
