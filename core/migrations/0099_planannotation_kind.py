from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0098_ceiling_face_aluminium'),
    ]

    operations = [
        migrations.AddField(
            model_name='planannotation',
            name='kind',
            field=models.CharField(
                choices=[('note', 'Note'), ('xmark', 'X mark')],
                default='note',
                help_text='note is a text box; xmark is a square with an X.',
                max_length=16,
            ),
        ),
    ]
