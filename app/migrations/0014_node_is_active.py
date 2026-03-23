from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('app', '0013_add_node_password_encrypted'),
    ]

    operations = [
        migrations.AddField(
            model_name='node',
            name='is_active',
            field=models.BooleanField(default=True, help_text='If False, node-to-node communication is disabled.'),
        ),
    ]
