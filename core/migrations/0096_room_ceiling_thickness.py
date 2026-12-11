from django.db import migrations, models


def copy_existing_ceiling_thickness(apps, schema_editor):
    """Keep thicknesses already stored on ceiling plans and merged zones."""
    Room = apps.get_model('core', 'Room')
    CeilingPlan = apps.get_model('core', 'CeilingPlan')
    CeilingZone = apps.get_model('core', 'CeilingZone')

    planned_room_ids = []
    for plan in CeilingPlan.objects.exclude(room_id=None).iterator():
        thickness = plan.ceiling_thickness
        if thickness and thickness > 0:
            planned_room_ids.append(plan.room_id)
            Room.objects.filter(pk=plan.room_id).update(ceiling_thickness=thickness)

    for zone in CeilingZone.objects.all().iterator():
        thickness = zone.ceiling_thickness
        if not thickness or thickness <= 0:
            continue
        zone.rooms.exclude(pk__in=planned_room_ids).update(ceiling_thickness=thickness)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0095_cantilever_rack'),
    ]

    operations = [
        migrations.AddField(
            model_name='room',
            name='ceiling_thickness',
            field=models.FloatField(
                default=150,
                help_text='Ceiling panel thickness in mm. Used for this room when a ceiling plan is generated.',
            ),
        ),
        migrations.RunPython(copy_existing_ceiling_thickness, migrations.RunPython.noop),
    ]
