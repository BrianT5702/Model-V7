from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0088_alter_door_door_type_sectional'),
    ]

    operations = [
        migrations.AddField(
            model_name='wall',
            name='height_layers',
            field=models.JSONField(
                blank=True,
                default=list,
                help_text='Heights in mm from the bottom (layer 1) upward. Empty means one layer equal to the wall height. The last value is the remainder.',
            ),
        ),
    ]
