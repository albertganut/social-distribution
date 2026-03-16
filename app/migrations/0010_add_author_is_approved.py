# Generated manually for admin-approval signup

from django.db import migrations, models


def set_existing_authors_approved(apps, schema_editor):
    Author = apps.get_model("app", "Author")
    Author.objects.all().update(is_approved=True)


class Migration(migrations.Migration):

    dependencies = [
        ("app", "0009_add_comment_parent"),
    ]

    operations = [
        migrations.AddField(
            model_name="author",
            name="is_approved",
            field=models.BooleanField(default=False, help_text="If False, user cannot use the node until an admin approves."),
        ),
        migrations.RunPython(set_existing_authors_approved, migrations.RunPython.noop),
    ]
