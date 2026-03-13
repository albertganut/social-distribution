# tentative for now, confirm with hazel/ta if its correct

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0003_githubsyncedevent'),
    ]

    operations = [
        migrations.AddField(
            model_name='author',
            name='github_activity_synced_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
