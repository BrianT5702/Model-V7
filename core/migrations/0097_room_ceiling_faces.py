from django.db import migrations, models


def copy_existing_ceiling_faces(apps, schema_editor):
    """Keep face finishes already stored on generated ceiling panels."""
    Room = apps.get_model('core', 'Room')
    CeilingPanel = apps.get_model('core', 'CeilingPanel')

    for room in Room.objects.all().iterator():
        panel = CeilingPanel.objects.filter(room_id=room.id).first()
        if panel is None:
            continue
        Room.objects.filter(pk=room.id).update(
            inner_face_material=panel.inner_face_material or 'PPGI',
            inner_face_thickness=panel.inner_face_thickness or 0.5,
            outer_face_material=panel.outer_face_material or 'PPGI',
            outer_face_thickness=panel.outer_face_thickness or 0.5,
        )


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0096_room_ceiling_thickness'),
    ]

    operations = [
        migrations.AddField(
            model_name='room',
            name='inner_face_material',
            field=models.CharField(
                choices=[
                    ('PPGI', 'PPGI'),
                    ('S/Steel', 'S/Steel'),
                    ('Aluminium', 'Aluminium'),
                    ('PVC', 'PVC'),
                ],
                default='PPGI',
                help_text="Ceiling inner face material used when this room's ceiling is generated.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='room',
            name='inner_face_thickness',
            field=models.FloatField(
                default=0.5,
                help_text='Ceiling inner face sheet thickness in mm.',
            ),
        ),
        migrations.AddField(
            model_name='room',
            name='outer_face_material',
            field=models.CharField(
                choices=[
                    ('PPGI', 'PPGI'),
                    ('S/Steel', 'S/Steel'),
                    ('Aluminium', 'Aluminium'),
                    ('PVC', 'PVC'),
                ],
                default='PPGI',
                help_text="Ceiling outer face material used when this room's ceiling is generated.",
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='room',
            name='outer_face_thickness',
            field=models.FloatField(
                default=0.5,
                help_text='Ceiling outer face sheet thickness in mm.',
            ),
        ),
        migrations.RunPython(copy_existing_ceiling_faces, migrations.RunPython.noop),
    ]
