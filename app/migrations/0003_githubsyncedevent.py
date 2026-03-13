# tentative for now, confirm with hazel/ta if its correct
# migration for github activity import: GitHubSyncedEvent model

import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0002_add_entryimage'),
    ]

    operations = [
        migrations.CreateModel(
            name='GitHubSyncedEvent',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('event_id', models.CharField(help_text='GitHub event id', max_length=64)),
                ('created_at', models.DateTimeField(default=timezone.now)),
                ('author', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='github_synced_events', to='app.author')),
            ],
            options={
                'unique_together': {('author', 'event_id')},
            },
        ),
    ]
