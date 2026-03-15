# Generated manually for Like model

import django.utils.timezone
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0006_author_github_activity_synced_at'),
    ]

    operations = [
        migrations.CreateModel(
            name='Like',
            fields=[
                ('id', models.URLField(help_text='FQID of the like', max_length=500, primary_key=True, serialize=False)),
                ('author_id', models.UUIDField(blank=True, help_text='Local author UUID if like is from local author', null=True)),
                ('author_fqid', models.URLField(blank=True, help_text='FQID of author if remote', max_length=500, null=True)),
                ('author_object', models.JSONField(blank=True, help_text='Full author object for remote authors', null=True)),
                ('object', models.URLField(db_index=True, help_text='FQID of what was liked (entry or comment)', max_length=500)),
                ('published', models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
            ],
            options={
                'ordering': ['-published'],
            },
        ),
    ]
