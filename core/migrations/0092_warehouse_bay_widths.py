from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0091_warehouse_catalog'),
    ]

    operations = [
        migrations.AddField(
            model_name='warehouserack',
            name='bay_widths_mm',
            field=models.JSONField(
                blank=True,
                default=list,
                help_text='Width of each column in mm, left to right. Empty means every column is the same.',
            ),
        ),
    ]
