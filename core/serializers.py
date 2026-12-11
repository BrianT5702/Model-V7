from rest_framework import serializers
from .wall_height_layers import refresh_wall_height_layers
from .models import (
    Project,
    ProjectFolder,
    Storey,
    Wall,
    Room,
    CeilingPanel,
    CeilingPlan,
    FloorPanel,
    FloorPlan,
    Door,
    Window,
    WallWindow,
    Intersection,
    CeilingZone,
    WarehouseCatalogItem,
    WarehouseRack,
)


class StoreySerializer(serializers.ModelSerializer):
    class Meta:
        model = Storey
        fields = [
            'id',
            'project',
            'name',
            'elevation_mm',
            'default_room_height_mm',
            'order',
            'slab_thickness_mm',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['created_at', 'updated_at']


class WallWindowSerializer(serializers.ModelSerializer):
    class Meta:
        model = WallWindow
        fields = '__all__'

    def validate_width(self, value):
        """Validate that width is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Width must be greater than 0")
        return value

    def validate_height(self, value):
        """Validate that height is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Height must be greater than 0")
        return value

    def validate_position_x(self, value):
        """Validate that position_x is between 0 and 1"""
        if value < 0 or value > 1:
            raise serializers.ValidationError("Position X must be between 0 and 1")
        return value

    def validate_position_y(self, value):
        """Validate that position_y is between 0 and 1"""
        if value < 0 or value > 1:
            raise serializers.ValidationError("Position Y must be between 0 and 1")
        return value


class WallSerializer(serializers.ModelSerializer):
    rooms = serializers.PrimaryKeyRelatedField(many=True, read_only=True)
    windows = WallWindowSerializer(many=True, read_only=True)

    class Meta:
        model = Wall
        fields = [
            'id', 'project', 'storey',
            'start_x', 'start_y', 'end_x', 'end_y',
            'height', 'thickness', 'base_elevation_mm', 'base_elevation_manual', 'application_type',
            'is_existing',
            'inner_face_material', 'inner_face_thickness',
            'outer_face_material', 'outer_face_thickness',
            'is_default', 'tip_to_tip', 'tip_length', 'has_concrete_base', 'concrete_base_height',
            'fill_gap_mode', 'gap_fill_height', 'gap_base_position',
            'side_panel_length', 'side_panel_end',
            'ceiling_joint_type', 'ceiling_cut_l_horizontal_extension',
            'height_layers',
            'rooms', 'windows'
        ]

    def validate_height(self, value):
        """Validate that height is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Height must be greater than 0")
        return value

    def validate_thickness(self, value):
        """Validate that thickness is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Thickness must be greater than 0")
        return value

    def validate_inner_face_thickness(self, value):
        if value <= 0:
            raise serializers.ValidationError("Inner face thickness must be greater than 0")
        return value

    def validate_outer_face_thickness(self, value):
        if value <= 0:
            raise serializers.ValidationError("Outer face thickness must be greater than 0")
        return value

    def validate_side_panel_length(self, value):
        if value is not None and value <= 0:
            raise serializers.ValidationError("Side panel length must be greater than 0")
        return value

    def validate(self, attrs):
        height = attrs.get('height', getattr(self.instance, 'height', None) if self.instance else None)
        touches_layers = 'height_layers' in attrs or (
            self.instance is not None and 'height' in attrs and self.instance.height_layers
        )
        if touches_layers:
            raw = attrs['height_layers'] if 'height_layers' in attrs else self.instance.height_layers
            try:
                attrs['height_layers'] = refresh_wall_height_layers(height, raw or [])
            except ValueError as exc:
                raise serializers.ValidationError({'height_layers': str(exc)})
        return attrs

    def update(self, instance, validated_data):
        """Override update to apply AA11 wall height adjustment"""
        from .services import CeilingService
        
        # Update the instance
        instance = super().update(instance, validated_data)
        
        # Apply AA11 wall height adjustment if joint type is AA11
        if instance.ceiling_joint_type == 'AA11':
            # Get all rooms that contain this wall
            rooms = instance.rooms.all()
            for room in rooms:
                CeilingService.apply_aa11_wall_height_adjustment(instance, room)
        
        return instance
    
    def create(self, validated_data):
        """Override create to apply AA11 wall height adjustment"""
        from .services import CeilingService
        
        # Create the instance
        instance = super().create(validated_data)
        
        # Apply AA11 wall height adjustment if joint type is AA11
        if instance.ceiling_joint_type == 'AA11':
            # Get all rooms that contain this wall
            rooms = instance.rooms.all()
            for room in rooms:
                CeilingService.apply_aa11_wall_height_adjustment(instance, room)
        
        return instance


class CeilingPanelSerializer(serializers.ModelSerializer):
    # Custom read-only fields for convenience
    is_cut = serializers.BooleanField(source='is_cut_panel', read_only=True)
    room_id = serializers.IntegerField(source='room.id', read_only=True)
    zone_id = serializers.IntegerField(source='zone.id', read_only=True)
    
    # Zone relation
    zone = serializers.PrimaryKeyRelatedField(queryset=CeilingZone.objects.all(), allow_null=True, required=False)

    # --- NEW FIELD FOR L-SHAPE FIX ---
    # Maps the DB field 'shape_data' to 'shape_points' for the frontend
    shape_points = serializers.JSONField(source='shape_data', required=False, allow_null=True)

    class Meta:
        model = CeilingPanel
        fields = [
            'id', 
            'room', 
            'room_id', 
            'zone', 
            'zone_id', 
            'panel_id', 
            'start_x', 
            'start_y', 
            'end_x', 
            'end_y',
            'width', 
            'length', 
            'thickness',
            'material_type',
            'inner_face_material',
            'inner_face_thickness',
            'outer_face_material',
            'outer_face_thickness',
            'is_cut_panel', 
            'cut_notes', 
            'is_cut',
            'shape_points' # <--- Added this to expose the geometry
        ]

    def validate(self, attrs):
        room = attrs.get('room') or getattr(self.instance, 'room', None)
        zone = attrs.get('zone') or getattr(self.instance, 'zone', None)
        
        # Ensure it belongs to exactly one container (Room OR Zone)
        if not room and not zone:
            raise serializers.ValidationError('A ceiling panel must belong to a room or a zone.')
        if room and zone:
            raise serializers.ValidationError('A ceiling panel cannot belong to both a room and a zone.')
            
        return super().validate(attrs)

    def validate_width(self, value):
        """Validate that width is not greater than 1150mm"""
        if value > 1150:
            raise serializers.ValidationError("Panel width cannot exceed 1150mm")
        if value <= 0:
            raise serializers.ValidationError("Width must be greater than 0")
        return value

    def validate_length(self, value):
        """Validate that length is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Length must be greater than 0")
        return value

class FloorPanelSerializer(serializers.ModelSerializer):
    room_id = serializers.IntegerField(source='room.id', read_only=True)
    # Expose potential L-shape geometry like ceiling panels do
    shape_points = serializers.JSONField(source='shape_data', required=False, allow_null=True)
    
    class Meta:
        model = FloorPanel
        fields = '__all__'

class FloorPlanSerializer(serializers.ModelSerializer):
    floor_panels = FloorPanelSerializer(many=True, read_only=True, source='room.floor_panels')
    room_id = serializers.IntegerField(source='room.id', read_only=True)
    
    class Meta:
        model = FloorPlan
        fields = [
            'id', 'room', 'room_id', 'total_area', 'total_panels', 'full_panels', 
            'cut_panels', 'waste_percentage', 'generation_method', 
            'orientation_strategy', 'panel_width', 
            'panel_length', 'custom_panel_length', 
            'notes', 'floor_panels'
        ]
    
    def to_representation(self, instance):
        """Custom representation to include floor panels"""
        data = super().to_representation(instance)
        
        # Get the actual floor panels from the room
        if instance.room:
            panels = instance.room.floor_panels.all()
            data['floor_panels'] = FloorPanelSerializer(panels, many=True).data
        
        return data

class CeilingPlanSerializer(serializers.ModelSerializer):
    # Use the updated CeilingPanelSerializer
    # Default source is 'room.ceiling_panels' (for standard rooms)
    ceiling_panels = CeilingPanelSerializer(many=True, read_only=True, source='room.ceiling_panels')
    
    # Zone fields
    zone_id = serializers.IntegerField(source='zone.id', read_only=True)
    zone = serializers.PrimaryKeyRelatedField(queryset=CeilingZone.objects.all(), required=False, allow_null=True)
    
    class Meta:
        model = CeilingPlan
        fields = [
            'id', 
            'room', 
            'zone', 
            'zone_id', 
            'total_area', 
            'total_panels', 
            'full_panels', 
            'cut_panels', 
            'waste_percentage', 
            'generation_method', 
            'ceiling_thickness', 
            'orientation_strategy', 
            'panel_width', 
            'panel_length', 
            'custom_panel_length', 
            'support_type', 
            'support_config', 
            'notes', 
            'ceiling_panels'
        ]

    def to_representation(self, instance):
        """
        Custom logic: If this plan belongs to a Zone, fetch panels from the Zone relation
        instead of the Room relation.
        """
        data = super().to_representation(instance)
        if instance.zone:
            data['ceiling_panels'] = CeilingPanelSerializer(instance.zone.ceiling_panels.all(), many=True).data
        return data

class CeilingZoneSerializer(serializers.ModelSerializer):
    ceiling_plan = CeilingPlanSerializer(read_only=True)
    ceiling_panels = CeilingPanelSerializer(many=True, read_only=True)
    room_ids = serializers.PrimaryKeyRelatedField(source='rooms', many=True, queryset=Room.objects.all())

    class Meta:
        model = CeilingZone
        fields = [
            'id', 'project', 'room_ids', 'ceiling_thickness', 'orientation_strategy', 'panel_width',
            'panel_length', 'custom_panel_length', 'support_type', 'support_config', 'outline_points',
            'total_area', 'total_panels', 'full_panels', 'cut_panels', 'waste_percentage',
            'ceiling_plan', 'ceiling_panels', 'created_at', 'updated_at'
        ]

    def create(self, validated_data):
        rooms = validated_data.pop('rooms', [])
        zone = CeilingZone.objects.create(**validated_data)
        zone.rooms.set(rooms)
        return zone

    def update(self, instance, validated_data):
        rooms = validated_data.pop('rooms', None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if rooms is not None:
            instance.rooms.set(rooms)
        return instance


class WindowSerializer(serializers.ModelSerializer):
    class Meta:
        model = Window
        fields = '__all__'

    def validate_width(self, value):
        """Validate that width is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Width must be greater than 0")
        return value

    def validate_height(self, value):
        """Validate that height is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Height must be greater than 0")
        return value

    def validate_position_x(self, value):
        """Validate that position_x is between 0 and 1"""
        if value < 0 or value > 1:
            raise serializers.ValidationError("Position X must be between 0 and 1")
        return value

    def validate_position_y(self, value):
        """Validate that position_y is between 0 and 1"""
        if value < 0 or value > 1:
            raise serializers.ValidationError("Position Y must be between 0 and 1")
        return value


class WarehouseCatalogItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = WarehouseCatalogItem
        fields = '__all__'
        read_only_fields = ['created_at', 'updated_at']

    def validate_name(self, value):
        name = str(value or '').strip()
        if not name:
            raise serializers.ValidationError('Name is required')
        return name

    def validate_quantity(self, value):
        if value < 0:
            raise serializers.ValidationError('Quantity cannot be negative')
        return value

    def validate_stack_limit(self, value):
        if value < 1:
            raise serializers.ValidationError('Stack limit must be at least 1')
        return value

    def validate_length_mm(self, value):
        if value is None:
            return 0
        if value < 0:
            raise serializers.ValidationError('Length cannot be negative')
        return value

    def validate(self, attrs):
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        room = attrs.get('room') if 'room' in attrs else getattr(self.instance, 'room', None)
        if room is not None and project is not None and room.project_id != project.id:
            raise serializers.ValidationError({'room': 'That room is not in this project.'})
        rack = attrs.get('preferred_rack') if 'preferred_rack' in attrs else getattr(self.instance, 'preferred_rack', None)
        if rack is not None and project is not None and rack.project_id != project.id:
            raise serializers.ValidationError({'preferred_rack': 'That rack is not in this project.'})
        if rack is not None and room is not None and rack.room_id != room.id:
            raise serializers.ValidationError({'preferred_rack': 'Choose a rack in the same room.'})
        return attrs


class WarehouseRackSerializer(serializers.ModelSerializer):
    places = serializers.SerializerMethodField()

    class Meta:
        model = WarehouseRack
        fields = [field.name for field in WarehouseRack._meta.fields] + ['places']
        read_only_fields = ['created_at', 'updated_at', 'places']

    def get_places(self, rack):
        from .warehouse_arrange import rack_places
        return rack_places(rack)

    def validate_length_mm(self, value):
        if value <= 0:
            raise serializers.ValidationError('Length must be greater than 0')
        return value

    def validate_width_mm(self, value):
        if value <= 0:
            raise serializers.ValidationError('Width must be greater than 0')
        return value

    def validate_height_mm(self, value):
        if value <= 0:
            raise serializers.ValidationError('Height must be greater than 0')
        return value

    def validate_bay_count(self, value):
        if value < 1:
            raise serializers.ValidationError('A rack needs at least one bay')
        return value

    def validate_bay_widths_mm(self, value):
        if value in (None, ''):
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError('Column widths must be a list')
        cleaned = []
        for item in value:
            try:
                width = float(item)
            except (TypeError, ValueError):
                raise serializers.ValidationError('Each column width must be a number')
            if width <= 0:
                raise serializers.ValidationError('Each column width must be greater than 0')
            cleaned.append(width)
        return cleaned

    def validate_level_count(self, value):
        if value < 1:
            raise serializers.ValidationError('A rack needs at least one level')
        return value

    def validate_items(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError('Items must be a list')
        cleaned = []
        for item in value:
            if not isinstance(item, dict):
                continue
            name = str(item.get('name') or '').strip()
            if not name:
                continue
            try:
                level = int(item.get('level') or 1)
            except (TypeError, ValueError):
                level = 1
            try:
                bay = int(item.get('bay') or 1)
            except (TypeError, ValueError):
                bay = 1
            try:
                quantity = float(item.get('quantity') or 0)
            except (TypeError, ValueError):
                quantity = 0
            cleaned.append({
                'id': str(item.get('id') or ''),
                'name': name[:120],
                'level': max(1, level),
                'bay': max(1, bay),
                'quantity': quantity,
                'unit': str(item.get('unit') or 'pcs')[:20],
            })
        return cleaned

    def validate(self, attrs):
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        room = attrs.get('room') if 'room' in attrs else getattr(self.instance, 'room', None)
        if room is not None and project is not None and room.project_id != project.id:
            raise serializers.ValidationError({'room': 'That room is not in this project.'})
        widths = attrs.get('bay_widths_mm')
        if widths is None and self.instance is not None:
            widths = self.instance.bay_widths_mm or []
        if widths:
            attrs['bay_count'] = len(widths)
            attrs['length_mm'] = sum(widths)
            attrs['bay_width_mm'] = attrs['length_mm'] / len(widths)
            attrs['bay_widths_mm'] = widths
        return attrs


class DoorSerializer(serializers.ModelSerializer):
    windows = WindowSerializer(many=True, read_only=True)
    
    class Meta:
        model = Door
        fields = '__all__'

    def validate_width(self, value):
        """Validate that width is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Width must be greater than 0")
        return value

    def validate_height(self, value):
        """Validate that height is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Height must be greater than 0")
        return value

    def validate_thickness(self, value):
        """Validate that thickness is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Thickness must be greater than 0")
        return value


class IntersectionSerializer(serializers.ModelSerializer):
    class Meta:
        model = Intersection
        fields = ['id', 'project', 'wall_1', 'wall_2', 'joining_method', 'deduct_joining_thickness']


class RoomSerializer(serializers.ModelSerializer):
    walls = serializers.PrimaryKeyRelatedField(many=True, queryset=Wall.objects.all(), required=False)
    ceiling_plan = CeilingPlanSerializer(read_only=True)
    floor_plan = FloorPlanSerializer(read_only=True)
    # Include zone information and zone's ceiling plan for rooms in zones
    ceiling_zones = serializers.SerializerMethodField()
    zone_ceiling_plan = serializers.SerializerMethodField()

    class Meta:
        model = Room
        fields = '__all__'
    
    def get_ceiling_zones(self, obj):
        """Get zones this room belongs to"""
        zones = obj.ceiling_zones.all()
        return [{'id': zone.id, 'name': getattr(zone, 'name', f'Zone {zone.id}')} for zone in zones]
    
    def get_zone_ceiling_plan(self, obj):
        """Get ceiling plan from zone if room is in a zone"""
        zones = obj.ceiling_zones.all()
        # Cache per-request zone serialization to avoid repeating expensive
        # CeilingPlanSerializer(zone.ceiling_plan) work for every room in the same zone.
        zone_plan_cache = self.context.setdefault('_zone_ceiling_plan_cache', {})
        for zone in zones:
            if hasattr(zone, 'ceiling_plan') and zone.ceiling_plan:
                cached = zone_plan_cache.get(zone.id)
                if cached is not None:
                    return cached
                serialized = CeilingPlanSerializer(zone.ceiling_plan, context=self.context).data
                zone_plan_cache[zone.id] = serialized
                return serialized
        return None

    def validate(self, attrs):
        from .room_height_utils import normalize_room_height_fields
        from .room_temperature_utils import normalize_room_temperature_fields

        height_fields = {'height', 'height_min', 'height_max'}
        if height_fields.intersection(attrs):
            payload = {key: attrs.get(key) for key in height_fields if key in attrs}
            if 'height' not in payload and attrs.get('height_min') is not None and attrs.get('height_max') is not None:
                payload['height_min'] = attrs.get('height_min')
                payload['height_max'] = attrs.get('height_max')
            try:
                normalize_room_height_fields(payload)
            except ValueError as exc:
                raise serializers.ValidationError({'height': str(exc)}) from exc
            attrs['height'] = payload.get('height')
            attrs['height_min'] = payload.get('height_min')
            attrs['height_max'] = payload.get('height_max')

        temperature_fields = {'temperature', 'temperature_min', 'temperature_max'}
        if temperature_fields.intersection(attrs):
            payload = {key: attrs.get(key) for key in temperature_fields if key in attrs}
            if (
                'temperature' not in payload
                and attrs.get('temperature_min') is not None
                and attrs.get('temperature_max') is not None
            ):
                payload['temperature_min'] = attrs.get('temperature_min')
                payload['temperature_max'] = attrs.get('temperature_max')
            try:
                normalize_room_temperature_fields(payload)
            except ValueError as exc:
                raise serializers.ValidationError({'temperature': str(exc)}) from exc
            attrs['temperature'] = payload.get('temperature')
            attrs['temperature_min'] = payload.get('temperature_min')
            attrs['temperature_max'] = payload.get('temperature_max')
        return attrs

    def update(self, instance, validated_data):
        """Override update to handle partial updates properly"""
        # Handle the walls field separately since it's a ManyToManyField
        walls_data = validated_data.pop('walls', None)
        
        # Update all other fields
        for attr, value in validated_data.items():
            if attr == 'room_points':
                from .services import RoomService
                value = RoomService.normalize_room_points(value)
            setattr(instance, attr, value)
        
        instance.save()
        
        # Update walls if provided
        if walls_data is not None:
            instance.walls.set(walls_data)
        
        return instance


class RoomLayoutSerializer(serializers.ModelSerializer):
    """Room outline for opening a project. Omits ceiling/floor panel trees."""

    class Meta:
        model = Room
        fields = '__all__'


class ProjectFolderSerializer(serializers.ModelSerializer):
    project_count = serializers.SerializerMethodField()
    parent_name = serializers.CharField(source='parent.name', read_only=True, default=None)

    class Meta:
        model = ProjectFolder
        fields = [
            'id', 'name', 'parent', 'parent_name', 'order',
            'project_count', 'created_at', 'updated_at',
        ]
        read_only_fields = ['created_at', 'updated_at']

    def get_project_count(self, obj):
        request = self.context.get('request')
        queryset = obj.projects.filter(hidden_from_list=False)
        if request is not None:
            from .project_visibility import filter_project_queryset_for_request
            queryset = filter_project_queryset_for_request(request, queryset)
        return queryset.count()

    def _would_create_cycle(self, parent):
        if not self.instance or not parent:
            return False
        current = parent
        while current is not None:
            if current.pk == self.instance.pk:
                return True
            current = current.parent
        return False

    def validate_name(self, value):
        value = (value or '').strip()
        if not value:
            raise serializers.ValidationError('Folder name cannot be empty.')
        return value

    def validate(self, attrs):
        parent = attrs.get('parent', getattr(self.instance, 'parent', None))
        if 'parent' in attrs:
            parent = attrs['parent']
        name = attrs.get('name', getattr(self.instance, 'name', None))
        if not name:
            return attrs

        qs = ProjectFolder.objects.filter(name=name, parent=parent)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError({
                'name': 'A folder with this name already exists in this location.',
            })

        if self.instance and 'parent' in attrs and self._would_create_cycle(attrs['parent']):
            raise serializers.ValidationError({
                'parent': 'Cannot move a folder inside itself or one of its subfolders.',
            })

        return attrs


class ProjectSerializer(serializers.ModelSerializer):
    walls = WallSerializer(many=True, read_only=True)
    rooms = RoomSerializer(many=True, read_only=True)
    doors = DoorSerializer(many=True, read_only=True)
    intersections = IntersectionSerializer(many=True, read_only=True)
    storeys = StoreySerializer(many=True, read_only=True)
    calculated_height = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            'id', 'name', 'width', 'length', 'height', 'calculated_height', 'wall_thickness',
            'folder', 'list_order', 'panel_optimization',
            'storeys', 'walls', 'rooms', 'doors', 'intersections'
        ]

    def get_calculated_height(self, obj):
        """Calculate the maximum height from all rooms and storeys"""
        max_height = 0.0
        
        # Check all rooms
        for room in obj.rooms.all():
            storey = room.storey
            base_elevation = (
                room.base_elevation_mm if room.base_elevation_mm is not None
                else (storey.elevation_mm if storey else 0.0)
            )
            room_height = (
                room.height if room.height is not None
                else (storey.default_room_height_mm if storey else 0.0)
            )
            top = base_elevation + room_height
            if top > max_height:
                max_height = top
        
        # Check all storeys (for default heights even without rooms)
        for storey in obj.storeys.all():
            base_elevation = storey.elevation_mm or 0.0
            default_height = storey.default_room_height_mm or 0.0
            top = base_elevation + default_height
            if top > max_height:
                max_height = top
        
        # Fallback to the stored height if no rooms/storeys exist
        if max_height == 0.0:
            max_height = obj.height or 0.0
        
        return max_height

    def validate_name(self, value):
        """Validate that project name is unique"""
        # When updating, exclude the current instance from the uniqueness check
        project_qs = Project.objects.filter(name=value)
        if self.instance:
            project_qs = project_qs.exclude(pk=self.instance.pk)
        if project_qs.exists():
            raise serializers.ValidationError("A project with this name already exists.")
        return value

    def validate_width(self, value):
        """Validate that width is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Width must be greater than 0")
        return value

    def validate_length(self, value):
        """Validate that length is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Length must be greater than 0")
        return value

    def validate_height(self, value):
        """Validate that height is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Height must be greater than 0")
        return value

    def validate_wall_thickness(self, value):
        """Validate that wall_thickness is greater than 0"""
        if value <= 0:
            raise serializers.ValidationError("Wall thickness must be greater than 0")
        return value


class ProjectRetrieveSerializer(serializers.ModelSerializer):
    """
    Lightweight serializer for project detail (GET retrieve).
    Nested walls/rooms/doors/intersections are loaded via separate endpoints.
    """
    storeys = StoreySerializer(many=True, read_only=True)
    calculated_height = serializers.SerializerMethodField()
    unread_comment_count = serializers.SerializerMethodField()

    class Meta:
        model = Project
        fields = [
            'id',
            'name',
            'width',
            'length',
            'height',
            'calculated_height',
            'wall_thickness',
            'panel_optimization',
            'storeys',
            'created_at',
            'updated_at',
            'unread_comment_count',
        ]

    def get_unread_comment_count(self, obj):
        counts = self.context.get('unread_comment_counts', {})
        return counts.get(obj.id, 0)

    def get_calculated_height(self, obj):
        max_height = 0.0
        for room in obj.rooms.all():
            storey = room.storey
            base_elevation = (
                room.base_elevation_mm if room.base_elevation_mm is not None
                else (storey.elevation_mm if storey else 0.0)
            )
            room_height = (
                room.height if room.height is not None
                else (storey.default_room_height_mm if storey else 0.0)
            )
            top = base_elevation + room_height
            if top > max_height:
                max_height = top
        for storey in obj.storeys.all():
            base_elevation = storey.elevation_mm or 0.0
            default_height = storey.default_room_height_mm or 0.0
            top = base_elevation + default_height
            if top > max_height:
                max_height = top
        if max_height == 0.0:
            max_height = obj.height or 0.0
        return max_height


class ProjectCommentSerializer(serializers.ModelSerializer):
    author_username = serializers.CharField(source='author.username', read_only=True)
    resolved_by_username = serializers.CharField(source='resolved_by.username', read_only=True, default=None)

    class Meta:
        from .models import ProjectComment
        model = ProjectComment
        fields = [
            'id',
            'project',
            'author',
            'author_username',
            'body',
            'wall_ids',
            'status',
            'resolved_at',
            'resolved_by',
            'resolved_by_username',
            'created_at',
        ]
        read_only_fields = [
            'id',
            'project',
            'author',
            'author_username',
            'resolved_at',
            'resolved_by',
            'resolved_by_username',
            'created_at',
        ]


class PlanAnnotationSerializer(serializers.ModelSerializer):
    created_by_username = serializers.CharField(source='created_by.username', read_only=True, default=None)

    class Meta:
        from .models import PlanAnnotation
        model = PlanAnnotation
        fields = [
            'id',
            'project',
            'storey',
            'created_by',
            'created_by_username',
            'text',
            'kind',
            'position_x',
            'position_y',
            'box_width_mm',
            'box_height_mm',
            'arrow_target_x',
            'arrow_target_y',
            'created_at',
            'updated_at',
        ]
        read_only_fields = ['id', 'created_by', 'created_by_username', 'created_at', 'updated_at']

    def validate(self, attrs):
        project = attrs.get('project') or getattr(self.instance, 'project', None)
        storey = attrs.get('storey') or getattr(self.instance, 'storey', None)
        if project and storey and storey.project_id != project.id:
            raise serializers.ValidationError({'storey': 'Storey does not belong to this project.'})

        arrow_x = attrs.get('arrow_target_x', getattr(self.instance, 'arrow_target_x', None))
        arrow_y = attrs.get('arrow_target_y', getattr(self.instance, 'arrow_target_y', None))
        has_x = arrow_x is not None
        has_y = arrow_y is not None
        if has_x != has_y:
            raise serializers.ValidationError({
                'arrow_target_x': 'Both arrow target coordinates are required for an arrow.',
            })
        return attrs


class ProjectListSerializer(serializers.ModelSerializer):
    """
    Lightweight serializer for project list endpoint.
    Avoids nested walls/rooms/doors/intersections to keep payload small and fast.
    """
    calculated_height = serializers.FloatField(source='height', read_only=True)
    folder_name = serializers.CharField(source='folder.name', read_only=True, default=None)
    created_by_username = serializers.SerializerMethodField()
    last_edited_by_username = serializers.SerializerMethodField()
    unread_comment_count = serializers.SerializerMethodField()
    visible_to_salesman_ids = serializers.SerializerMethodField()
    visible_to_salesman_usernames = serializers.SerializerMethodField()

    def _viewer_users(self, obj):
        request = self.context.get('request')
        if not request:
            return []
        from .role_utils import user_can_edit
        if not user_can_edit(request.user):
            return []
        users = list(obj.visible_to_salesmen.all())
        users.sort(key=lambda user: user.username.lower())
        return users

    def get_created_by_username(self, obj):
        if getattr(obj, 'created_by_id', None) and obj.created_by:
            return obj.created_by.username
        return None

    def get_last_edited_by_username(self, obj):
        if getattr(obj, 'last_edited_by_id', None) and obj.last_edited_by:
            return obj.last_edited_by.username
        return None

    def get_unread_comment_count(self, obj):
        counts = self.context.get('unread_comment_counts', {})
        return counts.get(obj.id, 0)

    def get_visible_to_salesman_ids(self, obj):
        return [user.id for user in self._viewer_users(obj)]

    def get_visible_to_salesman_usernames(self, obj):
        return [user.username for user in self._viewer_users(obj)]

    class Meta:
        model = Project
        fields = [
            'id',
            'name',
            'width',
            'length',
            'height',
            'calculated_height',
            'wall_thickness',
            'folder',
            'folder_name',
            'list_order',
            'panel_optimization',
            'created_by_username',
            'last_edited_by_username',
            'created_at',
            'updated_at',
            'unread_comment_count',
            'visible_to_salesman_ids',
            'visible_to_salesman_usernames',
        ]