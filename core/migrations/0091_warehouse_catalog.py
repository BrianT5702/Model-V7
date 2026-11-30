from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0090_warehouse_rack'),
    ]

    operations = [
        migrations.AddField(
            model_name='warehouserack',
            name='max_units',
            field=models.PositiveIntegerField(blank=True, help_text='Max pieces on this whole rack. Empty means no extra cap.', null=True),
        ),
        migrations.AddField(
            model_name='warehouserack',
            name='slot_limit',
            field=models.PositiveIntegerField(blank=True, help_text='Max pieces stacked in one bay on one level. Empty uses each item stack limit.', null=True),
        ),
        migrations.CreateModel(
            name='WarehouseCatalogItem',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('external_id', models.CharField(blank=True, default='', help_text='Id from the other stock system. Empty for lines typed here.', max_length=120)),
                ('source', models.CharField(blank=True, default='manual', max_length=40)),
                ('sku', models.CharField(blank=True, default='', max_length=80)),
                ('name', models.CharField(max_length=160)),
                ('quantity', models.FloatField(default=0)),
                ('unit', models.CharField(default='pcs', max_length=20)),
                ('group_name', models.CharField(blank=True, default='', help_text='Lines with the same group stay together. Empty uses the item name.', max_length=160)),
                ('stack_limit', models.PositiveIntegerField(default=10, help_text='How many of this item may stack in one bay on one level.')),
                ('access', models.CharField(choices=[('person', 'Person'), ('forklift', 'Forklift')], default='person', max_length=20)),
                ('include', models.BooleanField(default=True, help_text='When true and a room is set, arrange may place this quantity.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='warehouse_catalog', to='core.project')),
                ('room', models.ForeignKey(blank=True, help_text='Room selected to store this item. Empty means it is not placed yet.', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='warehouse_catalog', to='core.room')),
            ],
            options={
                'ordering': ['name', 'id'],
            },
        ),
        migrations.AddConstraint(
            model_name='warehousecatalogitem',
            constraint=models.UniqueConstraint(
                condition=~models.Q(external_id=''),
                fields=('project', 'external_id'),
                name='unique_catalog_external_id',
            ),
        ),
    ]
