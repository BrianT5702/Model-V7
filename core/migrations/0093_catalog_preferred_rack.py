from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0092_warehouse_bay_widths'),
    ]

    operations = [
        migrations.AddField(
            model_name='warehousecatalogitem',
            name='preferred_rack',
            field=models.ForeignKey(
                blank=True,
                help_text='Arrange puts this item on this rack first. Empty lets any rack in the room take it.',
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='preferred_items',
                to='core.warehouserack',
            ),
        ),
    ]
