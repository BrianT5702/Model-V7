from django.conf import settings
from django.db import models
from django.core.exceptions import ValidationError
from django.contrib.postgres.fields import ArrayField
from .role_utils import ROLE_CHOICES, ROLE_DRAFTER
from .wall_height_layers import refresh_wall_height_layers
from .constants import (
    WALL_APPLICATION_TYPES, ROOM_FLOOR_TYPES, ROOM_FLOOR_THICKNESS_CHOICES,
    DOOR_TYPES, DOOR_CONFIGURATIONS, DOOR_SIDES, DOOR_SWING_DIRECTIONS,
    DOOR_SLIDE_DIRECTIONS, WALL_JOINING_METHODS, FACE_MATERIALS,
    CEILING_JOINT_TYPES, DEFAULT_WALL_THICKNESS, DEFAULT_WALL_HEIGHT, DEFAULT_DOOR_SIDE,
    DEFAULT_DOOR_SWING_DIRECTION, DEFAULT_DOOR_SLIDE_DIRECTION,
    DEFAULT_DOOR_TYPE, DEFAULT_DOOR_CONFIGURATION, DEFAULT_ROOM_FLOOR_TYPE,
    DEFAULT_FACE_THICKNESS
)


class UserProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        related_name='profile',
        on_delete=models.CASCADE,
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_DRAFTER)

    class Meta:
        verbose_name = 'User profile'
        verbose_name_plural = 'User profiles'

    def __str__(self):
        return f'{self.user.username} ({self.get_role_display()})'


class ProjectFolder(models.Model):
    """Organizational folder for grouping projects on the list page."""
    name = models.CharField(max_length=255)
    parent = models.ForeignKey(
        'self',
        related_name='children',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['order', 'name', 'id']

    def __str__(self):
        return self.name


class Project(models.Model):
    name = models.CharField(max_length=255)
    width = models.FloatField(help_text="Width of the site in mm")
    length = models.FloatField(help_text="Length of the site in mm")
    height = models.FloatField(help_text="Height of the site in mm")
    wall_thickness = models.FloatField(default=DEFAULT_WALL_THICKNESS, help_text="Default wall thickness in mm")
    folder = models.ForeignKey(
        ProjectFolder,
        related_name='projects',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    list_order = models.PositiveIntegerField(
        default=0,
        help_text="Sort order within a folder (or uncategorized group).",
    )
    hidden_from_list = models.BooleanField(
        default=False,
        help_text="If True, this project is hidden on Home. Used for leftover version copies.",
    )
    baseline_snapshot = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text="Frozen original layout. Save version stores the current drawing, then reverts the live project to this snapshot.",
    )
    panel_optimization = models.JSONField(
        null=True,
        blank=True,
        default=None,
        help_text=(
            "Persisted best optimized wall panel result: "
            "{fingerprint, wallOrder, score}. Lets a reopened project "
            "reproduce the previously computed least-waste arrangement."
        ),
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='projects_created',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    last_edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='projects_last_edited',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    visible_to_salesmen = models.ManyToManyField(
        settings.AUTH_USER_MODEL,
        related_name='visible_projects',
        blank=True,
        help_text='Salesman accounts that can see this project. Admin and drafter always see all.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['list_order', '-updated_at', '-id']

    def __str__(self):
        return self.name


class ProjectVersion(models.Model):
    """Named snapshot of a project's layout. The live Project row stays current."""
    project = models.ForeignKey(
        Project,
        related_name='versions',
        on_delete=models.CASCADE,
    )
    number = models.PositiveIntegerField()
    label = models.CharField(max_length=255, blank=True, default='')
    snapshot = models.JSONField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='project_versions_created',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-number', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'number'],
                name='unique_project_version_number',
            ),
        ]

    def __str__(self):
        label = (self.label or '').strip()
        suffix = f' ({label})' if label else ''
        return f'{self.project.name} v{self.number}{suffix}'


class ProjectShareLink(models.Model):
    """Tokenized share link for one project, or for every project in a folder."""
    MODE_VIEW = 'view'
    MODE_EDIT = 'edit'
    MODE_CHOICES = (
        (MODE_VIEW, 'View only'),
        (MODE_EDIT, 'Editable'),
    )

    project = models.ForeignKey(
        Project,
        related_name='share_links',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    folder = models.ForeignKey(
        ProjectFolder,
        related_name='share_links',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    mode = models.CharField(max_length=10, choices=MODE_CHOICES, default=MODE_VIEW)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='project_share_links_created',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(project__isnull=False, folder__isnull=True)
                    | models.Q(project__isnull=True, folder__isnull=False)
                ),
                name='share_link_project_or_folder',
            ),
        ]

    @property
    def is_active(self):
        return self.revoked_at is None

    @property
    def kind(self):
        return 'folder' if self.folder_id else 'project'

    def __str__(self):
        target = f'folder:{self.folder_id}' if self.folder_id else f'project:{self.project_id}'
        return f'{target}:{self.mode}:{self.token[:8]}'


class ProjectComment(models.Model):
    """Customer feedback left by salesman on a project, optionally tied to walls."""
    STATUS_OPEN = 'open'
    STATUS_DONE = 'done'
    STATUS_CHOICES = (
        (STATUS_OPEN, 'Open'),
        (STATUS_DONE, 'Done'),
    )

    project = models.ForeignKey(
        Project,
        related_name='comments',
        on_delete=models.CASCADE,
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='project_comments',
        on_delete=models.CASCADE,
    )
    body = models.TextField()
    wall_ids = ArrayField(
        models.IntegerField(),
        default=list,
        blank=True,
        help_text='Wall IDs referenced by this comment.',
    )
    status = models.CharField(
        max_length=10,
        choices=STATUS_CHOICES,
        default=STATUS_OPEN,
    )
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='resolved_project_comments',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f'Comment on {self.project.name} by {self.author.username}'


class ProjectCommentReadStatus(models.Model):
    """Tracks when a user last viewed comments on a project (for unread badges)."""
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='comment_read_statuses',
        on_delete=models.CASCADE,
    )
    project = models.ForeignKey(
        Project,
        related_name='comment_read_statuses',
        on_delete=models.CASCADE,
    )
    last_read_at = models.DateTimeField()

    class Meta:
        unique_together = ('user', 'project')

    def __str__(self):
        return f'{self.user.username} read {self.project.name} at {self.last_read_at}'


class Storey(models.Model):
    """Represents a vertical level within a project."""
    project = models.ForeignKey(
        Project,
        related_name='storeys',
        on_delete=models.CASCADE,
        help_text="Project this storey belongs to."
    )
    name = models.CharField(max_length=100, help_text="Human-readable storey label.")
    elevation_mm = models.FloatField(
        help_text="Base elevation of the storey relative to project ground level in mm."
    )
    default_room_height_mm = models.FloatField(
        default=3000.0,
        help_text="Default room height for rooms created on this storey in mm."
    )
    order = models.PositiveIntegerField(
        default=0,
        help_text="Ordering index for storeys from lowest to highest."
    )
    slab_thickness_mm = models.FloatField(
        default=0.0,
        help_text="Optional structural thickness between this storey and the one above."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('project', 'name')
        ordering = ['order', 'elevation_mm', 'id']

    def __str__(self):
        return f"{self.project.name} · {self.name}"


class PlanAnnotation(models.Model):
    """Drafter markup on the wall plan: text box with optional arrow pointer."""
    project = models.ForeignKey(
        Project,
        related_name='plan_annotations',
        on_delete=models.CASCADE,
    )
    storey = models.ForeignKey(
        Storey,
        related_name='plan_annotations',
        on_delete=models.CASCADE,
        help_text='Storey this annotation belongs to.',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        related_name='plan_annotations',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    text = models.TextField(blank=True, default='')
    kind = models.CharField(
        max_length=16,
        choices=(
            ('note', 'Note'),
            ('xmark', 'X mark'),
        ),
        default='note',
        help_text='note is a text box; xmark is a square with an X.',
    )
    position_x = models.FloatField(help_text='Text box anchor X in model mm')
    position_y = models.FloatField(help_text='Text box anchor Y in model mm')
    box_width_mm = models.FloatField(
        null=True,
        blank=True,
        help_text='Text box width in model mm; null uses client default.',
    )
    box_height_mm = models.FloatField(
        null=True,
        blank=True,
        help_text='Text box height in model mm; null uses client default.',
    )
    arrow_target_x = models.FloatField(
        null=True,
        blank=True,
        help_text='Arrow tip X in model mm; null means no arrow.',
    )
    arrow_target_y = models.FloatField(
        null=True,
        blank=True,
        help_text='Arrow tip Y in model mm; null means no arrow.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        preview = (self.text or '').strip()[:40] or 'Annotation'
        return f'{preview} on {self.project.name}'


class Wall(models.Model):
    project = models.ForeignKey(Project, related_name="walls", on_delete=models.CASCADE)
    storey = models.ForeignKey(
        Storey,
        related_name='walls',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Storey this wall belongs to."
    )
    start_x = models.FloatField(help_text="X-coordinate of the wall's start point")
    start_y = models.FloatField(help_text="Y-coordinate of the wall's start point")
    end_x = models.FloatField(help_text="X-coordinate of the wall's end point")
    end_y = models.FloatField(help_text="Y-coordinate of the wall's end point")
    height = models.FloatField(default=DEFAULT_WALL_HEIGHT, help_text="Height of the wall in mm")
    thickness = models.FloatField(default=DEFAULT_WALL_THICKNESS, help_text="Wall thickness in mm")
    base_elevation_mm = models.FloatField(
        default=0.0,
        help_text="Base elevation of the wall relative to ground level in mm. Set automatically based on room base elevations, or 0 if not related to any room."
    )
    base_elevation_manual = models.BooleanField(
        default=False,
        help_text="If True, base_elevation_mm was manually set by the user and should not be automatically updated based on room relationships."
    )

    # Face finishes (materials and sheet thickness)
    inner_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Inner face material"
    )
    inner_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Inner face sheet thickness in mm"
    )
    outer_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Outer face material"
    )
    outer_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Outer face sheet thickness in mm"
    )
    application_type = models.CharField(
        max_length=50,
        choices=WALL_APPLICATION_TYPES,
        default='wall',
        help_text="Specify whether this is a wall or a partition."
    )
    is_existing = models.BooleanField(
        default=False,
        help_text="Existing wall. Drawn as a dashed line on the 2D plan."
    )
    is_default = models.BooleanField(default=True, help_text="True if the wall is a default boundary wall")
    tip_to_tip = models.BooleanField(
        default=False,
        help_text="True when the drawn length is tip to tip. Saved corners sit one thickness inside each end."
    )
    tip_length = models.FloatField(
        null=True,
        blank=True,
        help_text="Tip-to-tip length in mm, fixed when the wall is drawn. Later joins do not change this number."
    )
    has_concrete_base = models.BooleanField(default=False, help_text="Whether the wall has a concrete base")
    concrete_base_height = models.FloatField(null=True, blank=True, help_text="Height of the concrete base in mm")
    fill_gap_mode = models.BooleanField(default=False, help_text="Fill only the gap between rooms with different heights")
    gap_fill_height = models.FloatField(null=True, blank=True, help_text="Height of the wall when filling gap between rooms in mm")
    gap_base_position = models.FloatField(null=True, blank=True, help_text="Y position (height) where the gap-fill wall starts in mm")
    side_panel_length = models.FloatField(
        null=True,
        blank=True,
        help_text="Drafter-set length (mm) of one end panel. Empty uses the automatic split (half the remainder, or the whole remainder on one end)."
    )
    side_panel_end = models.CharField(
        max_length=10,
        choices=[('start', 'Start'), ('end', 'End')],
        default='start',
        help_text="Which wall end side_panel_length applies to. The other end is calculated."
    )
    ceiling_joint_type = models.CharField(
        max_length=20,
        choices=CEILING_JOINT_TYPES,
        null=True,
        blank=True,
        help_text="How the ceiling joins with this wall: AA11 (no cutting), Cut L (L-shaped cut), or Cut 45 (45-degree cut)"
    )
    ceiling_cut_l_horizontal_extension = models.FloatField(
        null=True,
        blank=True,
        help_text="Horizontal extension for Cut L joint type in mm (defaults based on wall thickness if not specified)"
    )
    height_layers = models.JSONField(
        default=list,
        blank=True,
        help_text="Heights in mm from the bottom (layer 1) upward. Empty means one layer equal to the wall height. The last value is the remainder."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def save(self, *args, **kwargs):
        try:
            self.height_layers = refresh_wall_height_layers(self.height, self.height_layers or [])
        except ValueError:
            pass
        super().save(*args, **kwargs)

    def __str__(self):
        return f"Wall {self.id} in Project {self.project.name}"

class Room(models.Model):
    project = models.ForeignKey(Project, related_name='rooms', on_delete=models.CASCADE)
    walls = models.ManyToManyField(Wall, related_name='rooms')
    room_name = models.CharField(max_length=100)
    storey = models.ForeignKey(
        Storey,
        related_name='rooms',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Storey this room resides in."
    )
    floor_type = models.CharField(
        max_length=50,
        choices=ROOM_FLOOR_TYPES,
        default=DEFAULT_ROOM_FLOOR_TYPE,
        help_text="Specify the type of floor for the room."
    )
    floor_thickness = models.IntegerField(
        choices=ROOM_FLOOR_THICKNESS_CHOICES,
        help_text="Floor thickness in mm (select from predefined values)."
    )
    floor_layers = models.IntegerField(
        default=1,
        help_text="Number of layers of floor slabs. Total thickness = floor_thickness × floor_layers"
    )
    temperature = models.DecimalField(
        max_digits=5, 
        decimal_places=2, 
        null=True, 
        blank=True, 
        help_text="Primary room temperature in °C (max when a range is set)."
    )
    temperature_min = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Minimum room temperature in °C when a range is specified.",
    )
    temperature_max = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Maximum room temperature in °C when a range is specified.",
    )
    height = models.FloatField(
        null=True, 
        blank=True, 
        help_text="Primary room height in mm (max when a range is set; used for wall/plan calculations)"
    )
    height_min = models.FloatField(
        null=True,
        blank=True,
        help_text="Minimum room height in mm when a range is specified",
    )
    height_max = models.FloatField(
        null=True,
        blank=True,
        help_text="Maximum room height in mm when a range is specified",
    )
    base_elevation_mm = models.FloatField(
        default=0.0,
        help_text="Base elevation of the room relative to ground level in mm. Positive = raised, Negative = sunken. Default is 0 (ground level)."
    )
    allow_variable_wall_heights = models.BooleanField(
        default=False,
        help_text="If True, allows walls in this room to have different heights (for sloped roofs). When enabled, room height updates will not automatically modify wall heights."
    )
    exclude_from_ceiling = models.BooleanField(
        default=False,
        help_text="If True, skip ceiling plan generation for this room (e.g. open void, double-height space)."
    )
    ceiling_thickness = models.FloatField(
        default=150,
        help_text="Ceiling panel thickness in mm. Used for this room when a ceiling plan is generated."
    )
    inner_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Ceiling inner face material used when this room's ceiling is generated."
    )
    inner_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Ceiling inner face sheet thickness in mm."
    )
    outer_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Ceiling outer face material used when this room's ceiling is generated."
    )
    outer_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Ceiling outer face sheet thickness in mm."
    )
    remarks = models.TextField(blank=True, null=True)
    
    room_points = ArrayField(
        base_field=models.JSONField(),
        default=list,
        blank=True,
        help_text="List of points {x, y} defining the room boundary"
    )
    
    label_position = models.JSONField(
        null=True,
        blank=True,
        help_text="Position {x, y} of the room label on the canvas"
    )

    class Meta:
        unique_together = ('project', 'room_name')

    def __str__(self):
        return f"{self.room_name} in Project {self.project.name}"

class CeilingZone(models.Model):
    """Grouping of multiple rooms that share a single continuous ceiling plan"""
    project = models.ForeignKey(Project, related_name='ceiling_zones', on_delete=models.CASCADE)
    rooms = models.ManyToManyField(Room, related_name='ceiling_zones')
    storey = models.ForeignKey(
        Storey,
        related_name='ceiling_zones',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Storey this ceiling zone belongs to."
    )
    ceiling_thickness = models.FloatField(default=150, help_text="Ceiling thickness used for this zone in mm")
    orientation_strategy = models.CharField(
        max_length=50,
        default='auto',
        help_text="Orientation strategy applied to the merged zone"
    )
    panel_width = models.FloatField(default=1150, help_text="Panel width used for this zone")
    panel_length = models.CharField(max_length=20, default='auto', help_text="Panel length setting for this zone")
    custom_panel_length = models.FloatField(null=True, blank=True, help_text="Custom panel length if not auto")
    support_type = models.CharField(max_length=20, default='nylon', help_text="Support system type used")
    support_config = models.JSONField(default=dict, help_text="Support configuration options used")
    outline_points = models.JSONField(default=list, help_text="Ordered list of points defining the merged zone boundary")
    total_area = models.FloatField(default=0.0, help_text="Total ceiling area covered by this zone")
    total_panels = models.IntegerField(default=0, help_text="Total panels used across the zone")
    full_panels = models.IntegerField(default=0, help_text="Number of full panels")
    cut_panels = models.IntegerField(default=0, help_text="Number of cut panels")
    waste_percentage = models.FloatField(default=0.0, help_text="Waste percentage for the zone")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        room_names = ', '.join(room.room_name for room in self.rooms.all()[:3])
        suffix = '...' if self.rooms.count() > 3 else ''
        return f"Ceiling Zone in {self.project.name} ({room_names}{suffix})"

    def update_statistics(self, panels_queryset=None):
        panels = panels_queryset if panels_queryset is not None else self.ceiling_panels.all()
        self.total_panels = panels.count()
        self.full_panels = panels.filter(is_cut_panel=False).count()
        self.cut_panels = panels.filter(is_cut_panel=True).count()

        total_panel_area = sum(panel.get_area() for panel in panels)
        self.total_area = total_panel_area

        combined_area = 0.0
        for room in self.rooms.all():
            if room.room_points and len(room.room_points) >= 3:
                combined_area += self._calculate_polygon_area(room.room_points)

        if combined_area > 0 and total_panel_area > 0:
            waste_area = max(0, total_panel_area - combined_area)
            self.waste_percentage = (waste_area / total_panel_area) * 100
        else:
            self.waste_percentage = 0.0

        self.save()

    @staticmethod
    def _calculate_polygon_area(points):
        area = 0.0
        n = len(points)
        for i in range(n):
            j = (i + 1) % n
            area += points[i]['x'] * points[j]['y']
            area -= points[j]['x'] * points[i]['y']
        return abs(area) / 2.0


from django.db import models
# Ensure Room and CeilingZone are imported or available

class CeilingPanel(models.Model):
    """Individual ceiling panel that covers a specific area of a room or merged zone"""
    room = models.ForeignKey('Room', related_name='ceiling_panels', on_delete=models.CASCADE, null=True, blank=True)
    zone = models.ForeignKey('CeilingZone', related_name='ceiling_panels', on_delete=models.CASCADE, null=True, blank=True)
    panel_id = models.CharField(max_length=50, help_text="Unique identifier for the panel")
    start_x = models.FloatField(help_text="X-coordinate of the panel's start point")
    start_y = models.FloatField(help_text="Y-coordinate of the panel's start point")
    end_x = models.FloatField(help_text="X-coordinate of the panel's end point")
    end_y = models.FloatField(help_text="Y-coordinate of the panel's end point")
    width = models.FloatField(help_text="Width of the panel in mm (max 1150mm)")
    length = models.FloatField(help_text="Length of the panel in mm")
    thickness = models.FloatField(default=20.0, help_text="Thickness of the ceiling panel in mm")
    # Overall material classification (kept for backward compatibility and high-level filtering)
    material_type = models.CharField(
        max_length=50,
        default='standard',
        choices=[
            ('standard', 'Standard Panel'),
            ('acoustic', 'Acoustic Panel'),
            ('fire_rated', 'Fire Rated Panel'),
            ('moisture_resistant', 'Moisture Resistant Panel')
        ]
    )
    # Face finishes (materials and sheet thickness) – mirror wall configuration
    inner_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Inner face material"
    )
    inner_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Inner face sheet thickness in mm"
    )
    outer_face_material = models.CharField(
        max_length=20,
        choices=FACE_MATERIALS,
        default='PPGI',
        help_text="Outer face material"
    )
    outer_face_thickness = models.FloatField(
        default=DEFAULT_FACE_THICKNESS,
        help_text="Outer face sheet thickness in mm"
    )
    is_cut_panel = models.BooleanField(default=False, help_text="Whether this panel was cut to fit")
    cut_notes = models.TextField(blank=True, null=True, help_text="Notes about any cuts made to the panel")
    
    # --- NEW FIELD FOR L-SHAPES ---
    shape_data = models.JSONField(
        null=True, 
        blank=True, 
        help_text="List of {x,y} points defining the exact polygon shape for non-rectangular panels"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = (
            ('room', 'panel_id'),
            ('zone', 'panel_id'),
        )

    def __str__(self):
        if self.room:
            target = self.room.room_name if hasattr(self.room, 'room_name') else f"Room {self.room.id}"
        elif self.zone:
            target = f"Zone {self.zone.id}"
        else:
            target = 'unassigned'
        return f"Ceiling Panel {self.panel_id} in {target}"

    def get_area(self):
        """Calculate the area of the panel in square mm"""
        return self.width * self.length

    def get_dimensions(self):
        """Get panel dimensions as a dictionary"""
        return {
            'width': self.width,
            'length': self.length,
            'thickness': self.thickness
        }
class CeilingPlan(models.Model):
    """Represents the complete ceiling plan for a room or merged zone"""
    room = models.OneToOneField(
        Room,
        related_name='ceiling_plan',
        on_delete=models.CASCADE,
        null=True,
        blank=True
    )
    zone = models.OneToOneField(
        CeilingZone,
        related_name='ceiling_plan',
        on_delete=models.CASCADE,
        null=True,
        blank=True
    )
    total_area = models.FloatField(help_text="Total ceiling area in square mm")
    total_panels = models.IntegerField(default=0, help_text="Total number of panels used")
    full_panels = models.IntegerField(default=0, help_text="Number of full panels used")
    cut_panels = models.IntegerField(default=0, help_text="Number of cut panels used")
    waste_percentage = models.FloatField(default=0.0, help_text="Percentage of material wasted")
    generation_method = models.CharField(
        max_length=50,
        default='automatic',
        choices=[
            ('automatic', 'Automatic Generation'),
            ('manual', 'Manual Placement'),
            ('hybrid', 'Hybrid (Auto + Manual)')
        ]
    )
    
    # CRITICAL: Generation parameters that MUST be saved for consistency and 3D generation
    ceiling_thickness = models.FloatField(
        default=150, 
        help_text="Ceiling thickness used for this plan (critical for 3D generation)"
    )
    orientation_strategy = models.CharField(
        max_length=50, 
        default='auto', 
        help_text="Orientation strategy used for panel layout"
    )
    panel_width = models.FloatField(
        default=1150, 
        help_text="Panel width used for this plan"
    )
    panel_length = models.CharField(
        max_length=20, 
        default='auto', 
        help_text="Panel length setting used for this plan"
    )
    custom_panel_length = models.FloatField(
        null=True, 
        blank=True, 
        help_text="Custom panel length if not auto"
    )
    
    # Support configuration
    support_type = models.CharField(
        max_length=20, 
        default='nylon', 
        help_text="Support system type used"
    )
    support_config = models.JSONField(
        default=dict, 
        help_text="Support configuration options used"
    )
    
    notes = models.TextField(blank=True, null=True, help_text="Additional notes about the ceiling plan")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        if self.room:
            return f"Ceiling Plan for {self.room.room_name}"
        if self.zone:
            return f"Ceiling Plan for zone in {self.zone.project.name}"
        return "Ceiling Plan"

    def update_statistics(self, leftover_tracker=None):
        """Update statistics based on current panels, accounting for leftover reuse"""
        panels = self._get_panels_queryset()
        self.total_panels = panels.count()
        self.full_panels = panels.filter(is_cut_panel=False).count()
        self.cut_panels = panels.filter(is_cut_panel=True).count()
        
        # Calculate total area
        total_panel_area = sum(panel.get_area() for panel in panels)
        self.total_area = total_panel_area
        
        # Calculate waste percentage per room (for individual room display)
        # Note: Project-wide waste is calculated at the service level using leftover area
        room_area = self.calculate_room_area()
        if room_area > 0 and total_panel_area > 0:
            waste_area = max(0, total_panel_area - room_area)
            self.waste_percentage = (waste_area / total_panel_area) * 100
        else:
            self.waste_percentage = 0.0
            
        # Log leftover statistics for information (doesn't change waste calculation)
        if leftover_tracker:
            import logging
            logger = logging.getLogger(__name__)
            stats = leftover_tracker.get_stats()
            logger.debug(f"Ceiling - Leftover stats: {stats['leftovers_created']} created, "
                       f"{stats['leftovers_reused']} reused, "
                       f"{stats['full_panels_saved']} panels saved")
        
        self.save()

        if self.zone:
            self.zone.update_statistics(panels)

    def calculate_room_area(self):
        """Calculate the actual room area from room points"""
        if self.zone:
            combined_area = 0.0
            for room in self.zone.rooms.all():
                if room.room_points and len(room.room_points) >= 3:
                    combined_area += CeilingZone._calculate_polygon_area(room.room_points)
            return combined_area

        if not self.room or not self.room.room_points:
            return 0.0
        
        # Simple polygon area calculation (shoelace formula)
        points = self.room.room_points
        n = len(points)
        area = 0.0
        
        for i in range(n):
            j = (i + 1) % n
            area += points[i]['x'] * points[j]['y']
            area -= points[j]['x'] * points[i]['y']
        
        return abs(area) / 2.0

    def _get_panels_queryset(self):
        if self.zone:
            return self.zone.ceiling_panels.all()
        if self.room:
            return self.room.ceiling_panels.all()
        return CeilingPanel.objects.none()

    def clean(self):
        if not self.room and not self.zone:
            raise ValidationError('CeilingPlan must be associated with a room or a zone.')
        if self.room and self.zone:
            raise ValidationError('CeilingPlan cannot be associated with both a room and a zone simultaneously.')

class FloorPanel(models.Model):
    """Individual floor panel that covers a specific area of a room (excluding walls)"""
    room = models.ForeignKey(Room, related_name='floor_panels', on_delete=models.CASCADE)
    panel_id = models.CharField(max_length=50, help_text="Unique identifier for the floor panel")
    start_x = models.FloatField(help_text="X-coordinate of the panel's start point")
    start_y = models.FloatField(help_text="Y-coordinate of the panel's start point")
    end_x = models.FloatField(help_text="X-coordinate of the panel's end point")
    end_y = models.FloatField(help_text="Y-coordinate of the panel's end point")
    width = models.FloatField(help_text="Width of the floor panel in mm")
    length = models.FloatField(help_text="Length of the floor panel in mm")
    thickness = models.FloatField(default=20.0, help_text="Thickness of the floor panel in mm")
    material_type = models.CharField(
        max_length=50,
        default='standard',
        choices=[
            ('standard', 'Standard Floor Panel'),
            ('waterproof', 'Waterproof Panel'),
            ('acoustic', 'Acoustic Panel'),
            ('heated', 'Heated Floor Panel'),
            ('insulated', 'Insulated Panel')
        ]
    )
    is_cut_panel = models.BooleanField(default=False, help_text="Whether this panel was cut to fit")
    cut_notes = models.TextField(blank=True, null=True, help_text="Notes about any cuts made to the panel")
    # Optional exact polygon for non-rectangular (e.g. L-shaped) panels
    shape_data = models.JSONField(
        null=True,
        blank=True,
        help_text="List of {x,y} points defining the exact polygon shape for non-rectangular floor panels"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('room', 'panel_id')

    def __str__(self):
        return f"Floor Panel {self.panel_id} in {self.room.room_name}"

    def get_area(self):
        """Calculate the area of the floor panel in square mm"""
        return self.width * self.length

    def get_dimensions(self):
        """Get panel dimensions as a dictionary"""
        return {
            'width': self.width,
            'length': self.length,
            'thickness': self.thickness
        }

class FloorPlan(models.Model):
    """Represents the complete floor plan for a room with automatic panel generation (excluding walls)"""
    room = models.OneToOneField(Room, related_name='floor_plan', on_delete=models.CASCADE)
    total_area = models.FloatField(default=0.0, help_text="Total floor area in square mm (excluding walls)")
    total_panels = models.IntegerField(default=0, help_text="Total number of floor panels used")
    full_panels = models.IntegerField(default=0, help_text="Number of full floor panels used")
    cut_panels = models.IntegerField(default=0, help_text="Number of cut floor panels used")
    waste_percentage = models.FloatField(default=0.0, help_text="Percentage of material wasted")
    generation_method = models.CharField(
        max_length=50,
        default='automatic',
        choices=[
            ('automatic', 'Automatic Generation'),
            ('manual', 'Manual Placement'),
            ('hybrid', 'Hybrid (Auto + Manual)')
        ]
    )
    
    # Generation parameters that MUST be saved for consistency and 3D generation
    orientation_strategy = models.CharField(
        max_length=50, 
        default='auto', 
        help_text="Orientation strategy used for floor panel layout"
    )
    panel_width = models.FloatField(
        default=1150, 
        help_text="Floor panel width used for this plan"
    )
    panel_length = models.CharField(
        max_length=20, 
        default='auto', 
        help_text="Floor panel length setting used for this plan"
    )
    custom_panel_length = models.FloatField(
        null=True, 
        blank=True, 
        help_text="Custom floor panel length if not auto"
    )
    
    notes = models.TextField(blank=True, null=True, help_text="Additional notes about the floor plan")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Floor Plan for {self.room.room_name}"

    def update_statistics(self, leftover_tracker=None):
        """Update statistics based on current floor panels
        Note: Project-wide waste is calculated at the service level using leftover area
        """
        panels = self.room.floor_panels.all()
        self.total_panels = panels.count()
        self.full_panels = panels.filter(is_cut_panel=False).count()
        self.cut_panels = panels.filter(is_cut_panel=True).count()
        
        # Calculate total area from panels
        if panels.exists():
            total_panel_area = sum(panel.get_area() for panel in panels)
            self.total_area = total_panel_area
        else:
            # If no panels, calculate from room area
            room_area = self.calculate_room_floor_area()
            self.total_area = room_area if room_area > 0 else 0.0
        
        # Calculate waste percentage per room (for individual room display)
        if self.total_area > 0:
            room_area = self.calculate_room_floor_area()
            if room_area > 0:
                waste_area = max(0, self.total_area - room_area)
                self.waste_percentage = (waste_area / self.total_area) * 100
            else:
                self.waste_percentage = 0.0
        else:
            self.waste_percentage = 0.0
        
        self.save()

    def calculate_room_floor_area(self):
        """Calculate the actual room floor area from room points (excluding walls)"""
        if not self.room.room_points:
            return 0.0
        
        # Get wall thickness from project
        wall_thickness = self.room.project.wall_thickness if self.room.project else 200
        
        # Calculate floor area by reducing room area by wall thickness
        # This gives us the area INSIDE the walls where floor panels can be placed
        points = self.room.room_points
        n = len(points)
        area = 0.0
        
        for i in range(n):
            j = (i + 1) % n
            area += points[i]['x'] * points[j]['y']
            area -= points[j]['x'] * points[i]['y']
        
        room_area = abs(area) / 2.0
        
        # Calculate perimeter to estimate wall area
        perimeter = 0.0
        for i in range(n):
            j = (i + 1) % n
            dx = points[j]['x'] - points[i]['x']
            dy = points[j]['y'] - points[i]['y']
            perimeter += (dx * dx + dy * dy) ** 0.5
        
        # Wall area = perimeter * wall_thickness
        wall_area = perimeter * wall_thickness
        
        # Floor area = room area - wall area
        floor_area = room_area - wall_area
        
        return max(0, floor_area)  # Ensure non-negative

class Door(models.Model):
    project = models.ForeignKey(Project, related_name='doors', on_delete=models.CASCADE)
    storey = models.ForeignKey(
        Storey,
        related_name='doors',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        help_text="Storey this door resides in."
    )
    door_type = models.CharField(
        max_length=50,
        choices=DOOR_TYPES,
        default=DEFAULT_DOOR_TYPE,
        help_text="Specify the type of door."
    )
    configuration = models.CharField(
        max_length=50,
        choices=DOOR_CONFIGURATIONS,
        default=DEFAULT_DOOR_CONFIGURATION,
        help_text="Specify the configuration of the door."
    )
    side = models.CharField(
        max_length=20,
        choices=DOOR_SIDES,
        default=DEFAULT_DOOR_SIDE,
        help_text="Specify if the door opens to the interior or exterior side."
    )
    swing_direction = models.CharField(
        max_length=20,
        choices=DOOR_SWING_DIRECTIONS,
        default=DEFAULT_DOOR_SWING_DIRECTION,
        null=True,
        blank=True,
        help_text="Swing direction for sweep doors."
    )
    slide_direction = models.CharField(
        max_length=20,
        choices=DOOR_SLIDE_DIRECTIONS,
        default=DEFAULT_DOOR_SLIDE_DIRECTION,
        null=True,
        blank=True,
        help_text="Sliding direction for slide doors."
    )
    width = models.FloatField(help_text="Width of the door in mm")
    height = models.FloatField(help_text="Height of the door in mm")
    thickness = models.FloatField(help_text="thickness of the Door Panel in mm")
    position_x = models.FloatField(help_text="X-coordinate of the door's position")
    position_y = models.FloatField(help_text="Y-coordinate of the door's position")
    orientation = models.CharField(
        max_length=50,
        choices=[('horizontal', 'Horizontal'), ('vertical', 'Vertical')],
        default='horizontal',
        help_text="Orientation of the door in the plan."
    )
    linked_wall = models.ForeignKey(Wall, related_name='doors', on_delete=models.CASCADE, null=True, blank=True)
    label_offset = models.JSONField(
        null=True,
        blank=True,
        help_text="Dragged door-mark offset from the door center, in door-local millimetres {x, y}.",
    )

    def __str__(self):
        return f"Door {self.id} ({self.door_type}, {self.configuration}) in Project {self.project.name}"

class Window(models.Model):
    """Window that can be placed on a door."""
    door = models.ForeignKey(Door, related_name='windows', on_delete=models.CASCADE, help_text="Door this window belongs to")
    position_x = models.FloatField(
        default=0.5,
        help_text="Horizontal position of window center relative to door width (0-1 ratio, 0.5 = center)"
    )
    position_y = models.FloatField(
        default=0.5,
        help_text="Vertical position of window center relative to door height (0-1 ratio, 0.5 = center)"
    )
    width = models.FloatField(help_text="Width of the window in mm")
    height = models.FloatField(help_text="Height of the window in mm")
    window_type = models.CharField(
        max_length=50,
        default='glass',
        choices=[
            ('glass', 'Glass'),
            ('panel', 'Panel'),
            ('louver', 'Louver'),
        ],
        help_text="Type of window"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position_y', 'position_x']

    def __str__(self):
        return f"Window {self.id} on Door {self.door.id} ({self.width}mm × {self.height}mm)"

class WallWindow(models.Model):
    """Window that can be placed on a wall."""
    wall = models.ForeignKey(Wall, related_name='windows', on_delete=models.CASCADE, help_text="Wall this window belongs to")
    position_x = models.FloatField(
        default=0.5,
        help_text="Position along wall length (0-1 ratio, 0 = start, 1 = end, 0.5 = center)"
    )
    position_y = models.FloatField(
        default=0.5,
        help_text="Vertical position relative to wall height (0-1 ratio, 0 = bottom, 1 = top, 0.5 = center)"
    )
    width = models.FloatField(help_text="Width of the window in mm")
    height = models.FloatField(help_text="Height of the window in mm")
    window_type = models.CharField(
        max_length=50,
        default='glass',
        choices=[
            ('glass', 'Glass'),
            ('panel', 'Panel'),
            ('louver', 'Louver'),
        ],
        help_text="Type of window"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['position_y', 'position_x']

    def __str__(self):
        return f"Window {self.id} on Wall {self.wall.id} ({self.width}mm × {self.height}mm)"

class Intersection(models.Model):
    project = models.ForeignKey(Project, on_delete=models.CASCADE, related_name='intersections')
    wall_1 = models.ForeignKey(Wall, on_delete=models.CASCADE, related_name='intersections_as_wall1')
    wall_2 = models.ForeignKey(Wall, on_delete=models.CASCADE, related_name='intersections_as_wall2')
    joining_method = models.CharField(max_length=20, choices=WALL_JOINING_METHODS)
    deduct_joining_thickness = models.BooleanField(
        default=False,
        help_text='When True and joining_method is butt_in, shorten wall_1 by the joining (wall_2) thickness.',
    )

    class Meta:
        unique_together = ('wall_1', 'wall_2')
        
    def __str__(self):
        return f"Intersection between Wall {self.wall_1.id} and Wall {self.wall_2.id} in Project {self.project.name}"


class WarehouseRack(models.Model):
    """A storage rack placed in a room. Items record what sits on each bay."""

    RACK_ASRS = 'asrs'
    RACK_CUSTOM = 'custom'
    RACK_CANTILEVER = 'cantilever'
    RACK_TYPES = [
        (RACK_ASRS, 'ASRS'),
        (RACK_CUSTOM, 'Custom'),
        (RACK_CANTILEVER, 'Cantilever'),
    ]

    project = models.ForeignKey(Project, related_name='warehouse_racks', on_delete=models.CASCADE)
    room = models.ForeignKey(
        Room,
        related_name='warehouse_racks',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    name = models.CharField(max_length=120, default='Rack')
    rack_type = models.CharField(max_length=20, choices=RACK_TYPES, default=RACK_ASRS)
    length_mm = models.FloatField(default=5200, help_text='Length along the aisle, in mm')
    width_mm = models.FloatField(default=1100, help_text='Depth of the rack, in mm')
    height_mm = models.FloatField(default=5650, help_text='Overall height, in mm')
    bay_count = models.PositiveIntegerField(default=4)
    level_count = models.PositiveIntegerField(default=6)
    bay_width_mm = models.FloatField(default=1300)
    bay_widths_mm = models.JSONField(
        default=list,
        blank=True,
        help_text='Width of each column in mm, left to right. Empty means every column is the same.',
    )
    level_pitch_mm = models.FloatField(default=900)
    position_x = models.FloatField(default=0, help_text='Center X in project millimetres')
    position_y = models.FloatField(default=0, help_text='Center Y in project millimetres')
    rotation_deg = models.FloatField(default=0)
    items = models.JSONField(
        default=list,
        blank=True,
        help_text='Materials on this rack: name, level, bay, quantity, unit.',
    )
    slot_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Max pieces stacked in one bay on one level. Empty uses each item stack limit.',
    )
    max_units = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text='Max pieces on this whole rack. Empty means no extra cap.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']

    def __str__(self):
        return f'{self.name} ({self.rack_type}) in Project {self.project_id}'


class WarehouseCatalogItem(models.Model):
    """Stock line that can be fetched from another system, then chosen for a room."""

    ACCESS_PERSON = 'person'
    ACCESS_FORKLIFT = 'forklift'
    ACCESS_CHOICES = [
        (ACCESS_PERSON, 'Person'),
        (ACCESS_FORKLIFT, 'Forklift'),
    ]

    project = models.ForeignKey(Project, related_name='warehouse_catalog', on_delete=models.CASCADE)
    room = models.ForeignKey(
        Room,
        related_name='warehouse_catalog',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text='Room selected to store this item. Empty means it is not placed yet.',
    )
    external_id = models.CharField(
        max_length=120,
        blank=True,
        default='',
        help_text='Id from the other stock system. Empty for lines typed here.',
    )
    source = models.CharField(max_length=40, blank=True, default='manual')
    sku = models.CharField(max_length=80, blank=True, default='')
    name = models.CharField(max_length=160)
    quantity = models.FloatField(default=0)
    length_mm = models.FloatField(
        default=0,
        help_text='Length of one piece in mm. 0 means it fits in a single column.',
    )
    unit = models.CharField(max_length=20, default='pcs')
    group_name = models.CharField(
        max_length=160,
        blank=True,
        default='',
        help_text='Lines with the same group stay together. Empty uses the item name.',
    )
    stack_limit = models.PositiveIntegerField(
        default=10,
        help_text='How many of this item may stack in one bay on one level.',
    )
    access = models.CharField(max_length=20, choices=ACCESS_CHOICES, default=ACCESS_PERSON)
    include = models.BooleanField(
        default=True,
        help_text='When true and a room is set, arrange may place this quantity.',
    )
    preferred_rack = models.ForeignKey(
        'WarehouseRack',
        related_name='preferred_items',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text='Arrange puts this item on this rack first. Empty lets any rack in the room take it.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['project', 'external_id'],
                condition=~models.Q(external_id=''),
                name='unique_catalog_external_id',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.quantity} {self.unit})'