from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0099_planannotation_kind'),
    ]

    operations = [
        migrations.AddField(
            model_name='wall',
            name='is_existing',
            field=models.BooleanField(
                default=False,
                help_text='Existing wall. Drawn as a dashed line on the 2D plan.',
            ),
        ),
    ]
