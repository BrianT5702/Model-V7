from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0093_catalog_preferred_rack'),
    ]

    operations = [
        migrations.AddField(
            model_name='warehousecatalogitem',
            name='length_mm',
            field=models.FloatField(
                default=0,
                help_text='Length of one piece in mm. 0 means it fits in a single column.',
            ),
        ),
    ]
