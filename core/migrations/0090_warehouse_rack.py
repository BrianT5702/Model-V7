from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0089_wall_height_layers'),
    ]

    operations = [
        migrations.CreateModel(
            name='WarehouseRack',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(default='Rack', max_length=120)),
                ('rack_type', models.CharField(choices=[('asrs', 'ASRS'), ('custom', 'Custom')], default='asrs', max_length=20)),
                ('length_mm', models.FloatField(default=5200, help_text='Length along the aisle, in mm')),
                ('width_mm', models.FloatField(default=1100, help_text='Depth of the rack, in mm')),
                ('height_mm', models.FloatField(default=5650, help_text='Overall height, in mm')),
                ('bay_count', models.PositiveIntegerField(default=4)),
                ('level_count', models.PositiveIntegerField(default=6)),
                ('bay_width_mm', models.FloatField(default=1300)),
                ('level_pitch_mm', models.FloatField(default=900)),
                ('position_x', models.FloatField(default=0, help_text='Center X in project millimetres')),
                ('position_y', models.FloatField(default=0, help_text='Center Y in project millimetres')),
                ('rotation_deg', models.FloatField(default=0)),
                ('items', models.JSONField(blank=True, default=list, help_text='Materials on this rack: name, level, bay, quantity, unit.')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('project', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='warehouse_racks', to='core.project')),
                ('room', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='warehouse_racks', to='core.room')),
            ],
            options={
                'ordering': ['id'],
            },
        ),
    ]
