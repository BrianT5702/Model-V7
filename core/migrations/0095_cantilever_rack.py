from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0094_catalog_item_length'),
    ]

    operations = [
        migrations.AlterField(
            model_name='warehouserack',
            name='rack_type',
            field=models.CharField(
                choices=[
                    ('asrs', 'ASRS'),
                    ('custom', 'Custom'),
                    ('cantilever', 'Cantilever'),
                ],
                default='asrs',
                max_length=20,
            ),
        ),
    ]
