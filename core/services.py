from django.db import transaction
from django.db.models import Count
from .models import Storey, Wall, Room, Door
from django.utils import timezone
import logging
import time

try:
    from shapely.geometry import Polygon, Point, LineString
    from shapely.ops import unary_union
except ImportError:  # pragma: no cover - Shapely should be available via requirements
    Polygon = None
    Point = None
    LineString = None
    unary_union = None

logger = logging.getLogger(__name__)


DEFAULT_CEILING_FACE_MATERIAL = 'PPGI'
DEFAULT_CEILING_FACE_THICKNESS = 0.5


def _normalize_ceiling_panel_settings(panel_settings=None):
    """Normalize ceiling leftover identity fields (faces + sheet thicknesses)."""
    src = panel_settings or {}
    try:
        inner_thk = float(src.get('inner_face_thickness', DEFAULT_CEILING_FACE_THICKNESS))
    except (TypeError, ValueError):
        inner_thk = DEFAULT_CEILING_FACE_THICKNESS
    try:
        outer_thk = float(src.get('outer_face_thickness', DEFAULT_CEILING_FACE_THICKNESS))
    except (TypeError, ValueError):
        outer_thk = DEFAULT_CEILING_FACE_THICKNESS
    return {
        'inner_face_material': str(src.get('inner_face_material') or DEFAULT_CEILING_FACE_MATERIAL),
        'inner_face_thickness': inner_thk,
        'outer_face_material': str(src.get('outer_face_material') or DEFAULT_CEILING_FACE_MATERIAL),
        'outer_face_thickness': outer_thk,
    }


def _ceiling_face_thickness_eq(a, b, tol=0.001):
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def _ceiling_panel_settings_match(leftover, needed_settings):
    """True when leftover and needed share the same face materials/thicknesses."""
    if not needed_settings:
        return True
    needed = _normalize_ceiling_panel_settings(needed_settings)
    return (
        str(leftover.get('inner_face_material') or DEFAULT_CEILING_FACE_MATERIAL) == needed['inner_face_material']
        and str(leftover.get('outer_face_material') or DEFAULT_CEILING_FACE_MATERIAL) == needed['outer_face_material']
        and _ceiling_face_thickness_eq(
            leftover.get('inner_face_thickness', DEFAULT_CEILING_FACE_THICKNESS),
            needed['inner_face_thickness'],
        )
        and _ceiling_face_thickness_eq(
            leftover.get('outer_face_thickness', DEFAULT_CEILING_FACE_THICKNESS),
            needed['outer_face_thickness'],
        )
    )


def _iter_polygonal_parts(geom, min_area=100.0):
    """Yield Polygon parts from a Shapely intersection result.

    Grid cells that cross notches/voids in concave rooms often produce a
    MultiPolygon. Callers must emit one panel per part so smaller regions
    are not dropped when only the largest piece was kept previously.
    """
    if geom is None or geom.is_empty:
        return
    geom_type = getattr(geom, 'geom_type', None)
    if geom_type == 'Polygon':
        if geom.area > min_area:
            yield geom
        return
    if geom_type == 'MultiPolygon':
        for part in geom.geoms:
            if part.area > min_area:
                yield part
        return
    if geom_type == 'GeometryCollection':
        for sub in geom.geoms:
            yield from _iter_polygonal_parts(sub, min_area)


class LeftoverTracker:
    """
    Tracks leftover panels from cutting operations for reuse in ceiling and floor plans.
    Similar to the wall panel leftover tracking system.
    """
    def __init__(self, context='ACTUAL'):
        """
        Args:
            context: 'ACTUAL' for real generation, 'ANALYSIS' for strategy evaluation
        """
        self.leftovers = []  # Array to store leftover panels
        self.context = context  # Track whether this is for actual generation or just analysis
        self.stats = {
            'leftovers_created': 0,
            'leftovers_reused': 0,
            'full_panels_saved': 0,
            'total_leftover_area': 0.0
        }
    
    def add_leftover(self, length, thickness, width_remaining, panel_settings=None):
        """
        Add a leftover panel to the tracker.
        
        Args:
            length: Panel length in mm (e.g., 5000mm)
            thickness: Panel thickness in mm (e.g., 150mm)
            width_remaining: Remaining width after cut in mm (e.g., 550mm from 1150mm)
            panel_settings: Optional ceiling identity dict. When provided, leftovers
                may only be reused by panels with the same ceiling thickness (via
                `thickness`) and the same inner/outer face material + sheet thickness.
        """
        if width_remaining > 0:
            leftover = {
                'id': f"{int(time.time() * 1000)}_{len(self.leftovers)}",
                'length': length,
                'thickness': thickness,
                'width': width_remaining,
                'created_at': time.time(),
                'has_ceiling_settings': panel_settings is not None,
            }
            if panel_settings is not None:
                leftover.update(_normalize_ceiling_panel_settings(panel_settings))
            self.leftovers.append(leftover)
            self.stats['leftovers_created'] += 1
            self.stats['total_leftover_area'] += length * width_remaining
            
            # Log with context prefix
            prefix = f"[{self.context}]" if self.context != 'ACTUAL' else "[GENERATION]"
            face_info = ""
            if panel_settings is not None:
                s = _normalize_ceiling_panel_settings(panel_settings)
                face_info = (
                    f", faces: inner {s['inner_face_material']}/{s['inner_face_thickness']}mm, "
                    f"outer {s['outer_face_material']}/{s['outer_face_thickness']}mm"
                )
            logger.debug(
                f"{prefix} Leftover created: {width_remaining}mm × {length}mm "
                f"(thickness: {thickness}mm{face_info})"
            )
    
    def find_compatible_leftover(self, needed_width, needed_length, needed_thickness, panel_settings=None):
        """
        Find a compatible leftover panel that can be used.
        
        Args:
            needed_width: Required panel width in mm
            needed_length: Required panel length in mm
            needed_thickness: Required panel thickness in mm
            panel_settings: Optional ceiling face settings. When provided, leftover
                must match inner/outer face material and sheet thickness as well.
            
        Returns:
            Compatible leftover dict or None
        """
        for leftover in self.leftovers:
            # Check if leftover matches requirements
            # Allow leftover length >= needed length (we can cut longer panels to shorter length)
            if (leftover['length'] >= needed_length and 
                leftover['thickness'] == needed_thickness and 
                leftover['width'] >= needed_width):

                # Ceiling leftovers: require same face materials/thicknesses.
                if panel_settings is not None:
                    if not leftover.get('has_ceiling_settings'):
                        continue
                    if not _ceiling_panel_settings_match(leftover, panel_settings):
                        continue
                elif leftover.get('has_ceiling_settings'):
                    # Floor/legacy callers should not consume ceiling-tagged leftovers.
                    continue
                
                prefix = f"[{self.context}]" if self.context != 'ACTUAL' else "[GENERATION]"
                logger.debug(f"{prefix} Compatible leftover found: {leftover['width']}mm × {leftover['length']}mm "
                             f"(needed: {needed_width}mm × {needed_length}mm)")
                return leftover
        
        return None
    
    def use_leftover(self, leftover, width_used):
        """
        Use part of a leftover panel and update its remaining width.
        
        Args:
            leftover: The leftover dict to use
            width_used: Width being used from the leftover in mm
        """
        remaining_width = leftover['width'] - width_used
        
        prefix = f"[{self.context}]" if self.context != 'ACTUAL' else "[GENERATION]"
        logger.debug(f"{prefix} Using leftover {leftover['id']}: {width_used}mm from {leftover['width']}mm, "
                     f"remaining: {remaining_width}mm")
        
        if remaining_width > 0:
            # Update leftover width
            leftover['width'] = remaining_width
        else:
            # Leftover fully used, remove it
            self.leftovers.remove(leftover)
            prefix = f"[{self.context}]" if self.context != 'ACTUAL' else "[GENERATION]"
            logger.debug(f"{prefix} Leftover {leftover['id']} fully consumed")
        
        self.stats['leftovers_reused'] += 1
        self.stats['full_panels_saved'] += 1  # Each leftover use saves a full panel cut
    
    def cleanup_leftovers(self):
        """Remove leftovers with zero or negative width."""
        before_count = len(self.leftovers)
        self.leftovers = [lo for lo in self.leftovers if lo['width'] > 0]
        after_count = len(self.leftovers)
        
        if before_count != after_count:
            logger.debug(f"Cleaned up {before_count - after_count} exhausted leftovers")
    
    def get_stats(self):
        """Get statistics about leftover usage."""
        return {
            **self.stats,
            'current_leftovers_count': len(self.leftovers),
            'current_leftovers': self.leftovers.copy()
        }
    
    def reset(self):
        """Reset the tracker for a new calculation."""
        self.leftovers = []
        self.stats = {
            'leftovers_created': 0,
            'leftovers_reused': 0,
            'full_panels_saved': 0,
            'total_leftover_area': 0.0
        }


def normalize_wall_coordinates(start_x, start_y, end_x, end_y):
    """
    Normalize wall coordinates to ensure:
    - All coordinates are rounded to whole millimeters
    - Horizontal walls are created from left to right (start_x < end_x)
    - Vertical walls are created from top to bottom (start_y < end_y)
    """
    start_x = round(float(start_x))
    start_y = round(float(start_y))
    end_x = round(float(end_x))
    end_y = round(float(end_y))

    dx = end_x - start_x
    dy = end_y - start_y
    
    # Determine if wall is horizontal or vertical
    is_horizontal = abs(dy) < abs(dx)
    
    if is_horizontal:
        # For horizontal walls, ensure start_x < end_x (left to right)
        if start_x > end_x:
            return end_x, end_y, start_x, start_y
    else:
        # For vertical walls, ensure start_y < end_y (top to bottom)
        if start_y > end_y:
            return end_x, end_y, start_x, start_y
    
    # No change needed
    return start_x, start_y, end_x, end_y


def _side1_normal(start_x, start_y, end_x, end_y):
    """Right-hand normal of start→end. Matches the plan's side1Normal."""
    from math import hypot
    dx = float(end_x) - float(start_x)
    dy = float(end_y) - float(start_y)
    length = hypot(dx, dy) or 1.0
    return (-dy / length, dx / length)


def _placed_line_offset(wall):
    """World direction of the second line, or None when this wall has no placed side."""
    if getattr(wall, 'tip_to_tip', False):
        return None
    try:
        code = int(wall.tip_length)
    except (TypeError, ValueError):
        return None
    if code not in (-1, -2):
        return None
    nx, ny = _side1_normal(wall.start_x, wall.start_y, wall.end_x, wall.end_y)
    sign = 1 if code == -1 else -1
    return (nx * sign, ny * sign)


def _face_side_for_segment(start_x, start_y, end_x, end_y, offset):
    """Re-encode a world offset onto a segment that may have been reversed."""
    if offset is None:
        return None
    nx, ny = _side1_normal(start_x, start_y, end_x, end_y)
    dot = nx * offset[0] + ny * offset[1]
    return -1 if dot >= 0 else -2


class WallService:
    @staticmethod
    def update_wall_base_elevations(wall_ids=None):
        """Update base_elevation_mm for walls based on their room relationships.
        
        If wall_ids is provided, only update those walls.
        Otherwise, update all walls.
        
        For walls related to rooms: use the minimum base_elevation_mm of all rooms containing the wall.
        For walls not related to any room: use the wall's storey elevation_mm (or 0).
        """
        from .models import Wall, Room
        import logging
        
        logger = logging.getLogger(__name__)
        
        if wall_ids:
            walls = Wall.objects.filter(id__in=wall_ids).prefetch_related('rooms', 'storey')
        else:
            walls = Wall.objects.all().prefetch_related('rooms', 'storey')
        
        updated_count = 0
        for wall in walls:
            # Skip walls with manually set base elevation (user has higher priority)
            if wall.base_elevation_manual:
                logger.debug(f"Wall {wall.id}: skipping auto-update (base_elevation_manual=True)")
                continue
            
            # Get rooms on the same storey as this wall (never pull elevations from other levels)
            if wall.storey_id:
                rooms_containing_wall = wall.rooms.filter(storey_id=wall.storey_id)
            else:
                rooms_containing_wall = wall.rooms.filter(storey__isnull=True)
            
            if rooms_containing_wall.exists():
                # Use the minimum base elevation of all rooms containing this wall
                base_elevations = [
                    room.base_elevation_mm for room in rooms_containing_wall 
                    if room.base_elevation_mm is not None
                ]
                
                if base_elevations:
                    new_base_elevation = min(base_elevations)
                    if wall.base_elevation_mm != new_base_elevation:
                        wall.base_elevation_mm = new_base_elevation
                        wall.save(update_fields=['base_elevation_mm'])
                        updated_count += 1
                        logger.info(f"Wall {wall.id}: updated base_elevation_mm to {new_base_elevation}mm (from {len(rooms_containing_wall)} room(s))")
                else:
                    # No valid base elevations found, set to 0
                    if wall.base_elevation_mm != 0:
                        wall.base_elevation_mm = 0
                        wall.save(update_fields=['base_elevation_mm'])
                        updated_count += 1
            else:
                storey_elevation = 0.0
                if wall.storey_id and wall.storey is not None:
                    storey_elevation = wall.storey.elevation_mm if wall.storey.elevation_mm is not None else 0.0
                if wall.base_elevation_mm != storey_elevation:
                    wall.base_elevation_mm = storey_elevation
                    wall.save(update_fields=['base_elevation_mm'])
                    updated_count += 1
                    logger.info(f"Wall {wall.id}: not in any room, set base_elevation_mm to {storey_elevation}mm (storey elevation)")
        
        logger.info(f"Updated base_elevation_mm for {updated_count} wall(s)")
        return updated_count
    
    @staticmethod
    def create_default_walls(project, storey=None):
        """Create default boundary walls for a project."""
        width = project.width
        length = project.length
        height = project.height
        thickness = project.wall_thickness

        # Define wall coordinates and normalize them
        wall_coords = [
            (0, 0, width, 0),  # Bottom wall
            (width, 0, width, length),  # Right wall
            (width, length, 0, length),  # Top wall
            (0, length, 0, 0),  # Left wall
        ]
        
        walls = []
        for start_x, start_y, end_x, end_y in wall_coords:
            # Normalize coordinates
            norm_start_x, norm_start_y, norm_end_x, norm_end_y = normalize_wall_coordinates(start_x, start_y, end_x, end_y)
            walls.append({
                'project': project, 
                'storey': storey,
                'start_x': norm_start_x, 
                'start_y': norm_start_y, 
                'end_x': norm_end_x, 
                'end_y': norm_end_y, 
                'height': height, 
                'thickness': thickness,
                'base_elevation_mm': 0.0  # Default walls start at 0
            })

        created_walls = Wall.objects.bulk_create([Wall(**wall) for wall in walls])
        # Update base elevations for any walls that might be related to rooms
        wall_ids = [w.id for w in created_walls]
        WallService.update_wall_base_elevations(wall_ids)
        return created_walls

    @staticmethod
    def split_wall(wall_id, intersection_x, intersection_y):
        """Split a wall at a specific intersection point.
        
        All wall attributes are inherited by both split segments, including:
        - Basic properties (height, thickness, application_type)
        - Face materials and thicknesses (inner/outer face)
        - Base elevation settings
        - Concrete base settings
        - Gap fill settings
        - Ceiling joint settings
        """
        with transaction.atomic():
            wall = Wall.objects.get(pk=wall_id)
            placed_offset = _placed_line_offset(wall)
            
            # Normalize first segment
            norm_start_x1, norm_start_y1, norm_end_x1, norm_end_y1 = normalize_wall_coordinates(
                wall.start_x, wall.start_y, intersection_x, intersection_y
            )
            split_wall_1 = Wall.objects.create(
                project=wall.project,
                storey=wall.storey,
                start_x=norm_start_x1,
                start_y=norm_start_y1,
                end_x=norm_end_x1,
                end_y=norm_end_y1,
                height=wall.height,
                thickness=wall.thickness,
                application_type=wall.application_type,
                is_existing=wall.is_existing,
                # Face finishes
                inner_face_material=wall.inner_face_material,
                inner_face_thickness=wall.inner_face_thickness,
                outer_face_material=wall.outer_face_material,
                outer_face_thickness=wall.outer_face_thickness,
                # Base elevation
                base_elevation_mm=wall.base_elevation_mm,
                base_elevation_manual=wall.base_elevation_manual,
                # Concrete base
                has_concrete_base=wall.has_concrete_base,
                concrete_base_height=wall.concrete_base_height,
                # Gap fill settings
                fill_gap_mode=wall.fill_gap_mode,
                gap_fill_height=wall.gap_fill_height,
                gap_base_position=wall.gap_base_position,
                # Ceiling joint settings
                ceiling_joint_type=wall.ceiling_joint_type,
                ceiling_cut_l_horizontal_extension=wall.ceiling_cut_l_horizontal_extension,
                # Default wall flag (inherit from original)
                is_default=wall.is_default,
                tip_to_tip=wall.tip_to_tip,
                tip_length=(
                    _face_side_for_segment(
                        norm_start_x1, norm_start_y1, norm_end_x1, norm_end_y1, placed_offset
                    )
                    if placed_offset is not None
                    else wall.tip_length
                ),
            )
            
            # Normalize second segment
            norm_start_x2, norm_start_y2, norm_end_x2, norm_end_y2 = normalize_wall_coordinates(
                intersection_x, intersection_y, wall.end_x, wall.end_y
            )
            split_wall_2 = Wall.objects.create(
                project=wall.project,
                storey=wall.storey,
                start_x=norm_start_x2,
                start_y=norm_start_y2,
                end_x=norm_end_x2,
                end_y=norm_end_y2,
                height=wall.height,
                thickness=wall.thickness,
                application_type=wall.application_type,
                is_existing=wall.is_existing,
                # Face finishes
                inner_face_material=wall.inner_face_material,
                inner_face_thickness=wall.inner_face_thickness,
                outer_face_material=wall.outer_face_material,
                outer_face_thickness=wall.outer_face_thickness,
                # Base elevation
                base_elevation_mm=wall.base_elevation_mm,
                base_elevation_manual=wall.base_elevation_manual,
                # Concrete base
                has_concrete_base=wall.has_concrete_base,
                concrete_base_height=wall.concrete_base_height,
                # Gap fill settings
                fill_gap_mode=wall.fill_gap_mode,
                gap_fill_height=wall.gap_fill_height,
                gap_base_position=wall.gap_base_position,
                # Ceiling joint settings
                ceiling_joint_type=wall.ceiling_joint_type,
                ceiling_cut_l_horizontal_extension=wall.ceiling_cut_l_horizontal_extension,
                # Default wall flag (inherit from original)
                is_default=wall.is_default,
                tip_to_tip=wall.tip_to_tip,
                tip_length=(
                    _face_side_for_segment(
                        norm_start_x2, norm_start_y2, norm_end_x2, norm_end_y2, placed_offset
                    )
                    if placed_offset is not None
                    else wall.tip_length
                ),
            )

            wall.delete()
            return split_wall_1, split_wall_2

    @staticmethod
    def merge_walls(wall_1, wall_2):
        """Merge two walls if they share endpoints and have matching properties."""
        storey_1 = getattr(wall_1, 'storey_id', None)
        storey_2 = getattr(wall_2, 'storey_id', None)
        if storey_1 != storey_2:
            raise ValueError('Walls on different storeys cannot be merged.')

        if (
            wall_1.application_type != wall_2.application_type or
            wall_1.height != wall_2.height or
            wall_1.thickness != wall_2.thickness
        ):
            raise ValueError('Walls must have the same type, height, and thickness to merge.')
        if (
            getattr(wall_1, 'inner_face_material', None) != getattr(wall_2, 'inner_face_material', None) or
            getattr(wall_1, 'outer_face_material', None) != getattr(wall_2, 'outer_face_material', None) or
            getattr(wall_1, 'inner_face_thickness', None) != getattr(wall_2, 'inner_face_thickness', None) or
            getattr(wall_1, 'outer_face_thickness', None) != getattr(wall_2, 'outer_face_thickness', None)
        ):
            raise ValueError(
                'Walls must have the same inner/outer face material and face thickness to merge.'
            )
        if bool(wall_1.fill_gap_mode) != bool(wall_2.fill_gap_mode):
            raise ValueError(
                'Walls must have the same gap-fill setting to merge.'
            )
        if wall_1.fill_gap_mode and (
            wall_1.gap_fill_height != wall_2.gap_fill_height or
            wall_1.gap_base_position != wall_2.gap_base_position
        ):
            raise ValueError(
                'Walls must have the same gap-fill height and base position to merge.'
            )

        # Check if walls share an endpoint (mm tolerance — slant joins may be 1mm off)
        from math import hypot

        JOIN_TOL_MM = 2.0
        w1_pts = [(wall_1.start_x, wall_1.start_y), (wall_1.end_x, wall_1.end_y)]
        w2_pts = [(wall_2.start_x, wall_2.start_y), (wall_2.end_x, wall_2.end_y)]

        shared = None
        free_1 = None
        free_2 = None
        for i, p1 in enumerate(w1_pts):
            for j, p2 in enumerate(w2_pts):
                if hypot(p1[0] - p2[0], p1[1] - p2[1]) <= JOIN_TOL_MM:
                    shared = p1
                    free_1 = w1_pts[1 - i]
                    free_2 = w2_pts[1 - j]
                    break
            if shared is not None:
                break

        if shared is None or free_1 is None or free_2 is None:
            raise ValueError('Walls do not share endpoints')

        new_start_x, new_start_y = free_1
        new_end_x, new_end_y = free_2

        # Normalize the merged wall coordinates
        norm_start_x, norm_start_y, norm_end_x, norm_end_y = normalize_wall_coordinates(
            new_start_x, new_start_y, new_end_x, new_end_y
        )

        # Keep the second line on the side it was placed. Normalize can reverse
        # start→end, so the side code is written for the merged direction.
        placed_offset = _placed_line_offset(wall_1) or _placed_line_offset(wall_2)
        if placed_offset is not None:
            merged_tip_to_tip = False
            merged_tip_length = _face_side_for_segment(
                norm_start_x, norm_start_y, norm_end_x, norm_end_y, placed_offset
            )
        else:
            merged_tip_to_tip = bool(wall_1.tip_to_tip)
            merged_tip_length = wall_1.tip_length
        
        # Create the merged wall (properties match by validation above)
        merged_wall = Wall.objects.create(
            project=wall_1.project,
            storey=wall_1.storey,
            start_x=norm_start_x,
            start_y=norm_start_y,
            end_x=norm_end_x,
            end_y=norm_end_y,
            height=wall_1.height,
            thickness=wall_1.thickness,
            application_type=wall_1.application_type,
            inner_face_material=getattr(wall_1, 'inner_face_material', 'PPGI'),
            inner_face_thickness=getattr(wall_1, 'inner_face_thickness', 0.5),
            outer_face_material=getattr(wall_1, 'outer_face_material', 'PPGI'),
            outer_face_thickness=getattr(wall_1, 'outer_face_thickness', 0.5),
            base_elevation_mm=wall_1.base_elevation_mm,
            base_elevation_manual=wall_1.base_elevation_manual,
            has_concrete_base=wall_1.has_concrete_base,
            concrete_base_height=wall_1.concrete_base_height,
            fill_gap_mode=wall_1.fill_gap_mode,
            gap_fill_height=wall_1.gap_fill_height,
            gap_base_position=wall_1.gap_base_position,
            ceiling_joint_type=wall_1.ceiling_joint_type,
            ceiling_cut_l_horizontal_extension=wall_1.ceiling_cut_l_horizontal_extension,
            is_default=wall_1.is_default,
            tip_to_tip=merged_tip_to_tip,
            tip_length=merged_tip_length,
        )

        wall_1.delete()
        wall_2.delete()
        return merged_wall

    @staticmethod
    def _effective_ceiling_height(entity, default_height=3000.0):
        """Top elevation (mm) from base + height for a room or wall."""
        base = getattr(entity, 'base_elevation_mm', None) or 0.0
        height = getattr(entity, 'height_max', None)
        if height is None:
            height = getattr(entity, 'height', None)
        if height is None:
            height = default_height
        return float(base) + float(height)

    @staticmethod
    def _rooms_for_gap_fill(wall):
        if wall.storey_id:
            return list(wall.rooms.filter(storey_id=wall.storey_id))
        return list(wall.rooms.all())

    @staticmethod
    def _adjacent_walls_for_gap_fill(wall, tolerance=1.0):
        from math import hypot

        if not wall.storey_id:
            return []

        candidates = Wall.objects.filter(
            project_id=wall.project_id,
            storey_id=wall.storey_id,
        ).exclude(id=wall.id)

        wall_points = [(wall.start_x, wall.start_y), (wall.end_x, wall.end_y)]
        adjacent = []
        for other in candidates:
            other_points = [(other.start_x, other.start_y), (other.end_x, other.end_y)]
            for wall_point in wall_points:
                for other_point in other_points:
                    if hypot(wall_point[0] - other_point[0], wall_point[1] - other_point[1]) <= tolerance:
                        adjacent.append((other, wall_point))
                        break
                else:
                    continue
                break
        return adjacent

    @staticmethod
    def _side_of_wall(wall, junction_point, other_wall):
        """Return +1/-1 for which side of wall the other wall sits on."""
        dx = wall.end_x - wall.start_x
        dy = wall.end_y - wall.start_y
        other_mid_x = (other_wall.start_x + other_wall.end_x) / 2.0
        other_mid_y = (other_wall.start_y + other_wall.end_y) / 2.0
        px, py = junction_point
        cross = dx * (other_mid_y - py) - dy * (other_mid_x - px)
        return 1 if cross >= 0 else -1

    @staticmethod
    def _gap_fill_from_adjacent_walls(wall):
        adjacent = WallService._adjacent_walls_for_gap_fill(wall)
        if not adjacent:
            return None

        side_heights = {}
        for other, junction in adjacent:
            side = WallService._side_of_wall(wall, junction, other)
            ceiling = WallService._effective_ceiling_height(other, default_height=wall.height or 3000.0)
            side_heights.setdefault(side, []).append(ceiling)

        if len(side_heights) < 2:
            return None

        side_maxes = [max(heights) for heights in side_heights.values()]
        lower = min(side_maxes)
        higher = max(side_maxes)
        if lower == higher:
            return None

        return {
            'gap_fill_height': higher - lower,
            'gap_base_position': lower,
        }

    @staticmethod
    def _gap_fill_from_rooms(wall):
        rooms = WallService._rooms_for_gap_fill(wall)
        if len(rooms) < 2:
            return None

        ceilings = [WallService._effective_ceiling_height(room) for room in rooms]
        lower = min(ceilings)
        higher = max(ceilings)
        if lower == higher:
            return None

        return {
            'gap_fill_height': higher - lower,
            'gap_base_position': lower,
        }

    @staticmethod
    def set_gap_fill_mode(wall, enabled):
        """Set gap-fill mode for a wall between areas with different ceiling heights."""
        wall.fill_gap_mode = enabled

        if enabled:
            gap = WallService._gap_fill_from_rooms(wall)
            if gap is None:
                gap = WallService._gap_fill_from_adjacent_walls(wall)

            if gap is None:
                rooms = WallService._rooms_for_gap_fill(wall)
                if len(rooms) < 2:
                    raise ValueError(
                        'Cannot enable gap-fill: this wall is not linked to two rooms and no '
                        'height difference was detected from adjacent walls on each side.'
                    )
                raise ValueError(
                    'Cannot enable gap-fill: the rooms on both sides of this wall have the same ceiling height.'
                )

            wall.gap_fill_height = gap['gap_fill_height']
            wall.gap_base_position = gap['gap_base_position']
        else:
            wall.gap_fill_height = None
            wall.gap_base_position = None

        wall.save()
        return wall

class RoomService:
    @staticmethod
    def _points_are_equal(p1, p2, tolerance=0.01):
        if p1 is None or p2 is None:
            return False

        x1 = float(p1.get('x', p1[0] if isinstance(p1, (list, tuple)) and len(p1) > 0 else 0))
        y1 = float(p1.get('y', p1[1] if isinstance(p1, (list, tuple)) and len(p1) > 1 else 0))
        x2 = float(p2.get('x', p2[0] if isinstance(p2, (list, tuple)) and len(p2) > 0 else 0))
        y2 = float(p2.get('y', p2[1] if isinstance(p2, (list, tuple)) and len(p2) > 1 else 0))

        return abs(x1 - x2) <= tolerance and abs(y1 - y2) <= tolerance

    @staticmethod
    def _map_points_to_endpoints(original_points, endpoints):
        """Reorder endpoints to follow the original manual point order."""
        from math import sqrt

        if not original_points:
            return []

        if not endpoints:
            return [{'x': float(p['x']), 'y': float(p['y'])} for p in original_points]

        remaining_endpoints = list(endpoints)
        mapped_points = []

        def distance(point, endpoint):
            return sqrt((point['x'] - endpoint[0]) ** 2 + (point['y'] - endpoint[1]) ** 2)

        for orig_point in original_points:
            if remaining_endpoints:
                best_endpoint = min(remaining_endpoints, key=lambda ep: distance(orig_point, ep))
                mapped_points.append({'x': best_endpoint[0], 'y': best_endpoint[1]})
                remaining_endpoints.remove(best_endpoint)
            else:
                # No more unique endpoints to map - retain the original coordinate
                mapped_points.append({'x': orig_point['x'], 'y': orig_point['y']})

        # If there are any endpoints left unmatched (new corners), append them in a stable order
        if remaining_endpoints:
            from math import atan2

            # Compute centroid of originally mapped points to determine ordering
            if mapped_points:
                center_x = sum(p['x'] for p in mapped_points) / len(mapped_points)
                center_y = sum(p['y'] for p in mapped_points) / len(mapped_points)
            else:
                center_x = sum(ep[0] for ep in remaining_endpoints) / len(remaining_endpoints)
                center_y = sum(ep[1] for ep in remaining_endpoints) / len(remaining_endpoints)

            def angle_from_center(endpoint):
                return atan2(endpoint[1] - center_y, endpoint[0] - center_x)

            for endpoint in sorted(remaining_endpoints, key=angle_from_center):
                mapped_points.append({'x': endpoint[0], 'y': endpoint[1]})

        return mapped_points

    @staticmethod
    def normalize_room_points(room_points, tolerance=0.01):
        """Remove duplicate points (including repeated start/end) while preserving manual order."""
        if not isinstance(room_points, (list, tuple)):
            return []

        normalized = []

        for point in room_points:
            if isinstance(point, dict):
                if 'x' not in point or 'y' not in point:
                    continue
                current_point = {'x': float(point['x']), 'y': float(point['y'])}
            elif isinstance(point, (list, tuple)) and len(point) >= 2:
                current_point = {'x': float(point[0]), 'y': float(point[1])}
            else:
                continue

            if normalized and RoomService._points_are_equal(normalized[-1], current_point, tolerance):
                continue

            normalized.append(current_point)

        if len(normalized) > 1 and RoomService._points_are_equal(normalized[0], normalized[-1], tolerance):
            normalized.pop()

        return normalized

    @staticmethod
    def validate_room_points(room_points):
        """Validate that room points form a valid polygon."""
        normalized_points = RoomService.normalize_room_points(room_points)
        if not normalized_points or len(normalized_points) < 3:
            raise ValueError('At least 3 points are required to define a room polygon.')
        return True

    @staticmethod
    def _project_point_onto_wall(px, py, wall, along_pad=1.0):
        """Project (px,py) onto wall reference line if near the segment; else None."""
        from math import hypot
        x0, y0 = float(wall.start_x), float(wall.start_y)
        x1, y1 = float(wall.end_x), float(wall.end_y)
        dx, dy = x1 - x0, y1 - y0
        length = hypot(dx, dy)
        if length < 0.001:
            return None
        ux, uy = dx / length, dy / length
        along = (px - x0) * ux + (py - y0) * uy
        perp = abs((px - x0) * (-uy) + (py - y0) * ux)
        if along < -along_pad or along > length + along_pad:
            return None
        return {
            'along': along,
            'perp': perp,
            'length': length,
            'x': x0 + along * ux,
            'y': y0 + along * uy,
        }

    @staticmethod
    def _line_intersection_extended(a0, a1, b0, b1):
        """Infinite-line intersection of segments a and b, or None if parallel."""
        ax, ay = a1[0] - a0[0], a1[1] - a0[1]
        bx, by = b1[0] - b0[0], b1[1] - b0[1]
        denom = ax * by - ay * bx
        if abs(denom) < 1e-9:
            return None
        t = ((b0[0] - a0[0]) * by - (b0[1] - a0[1]) * bx) / denom
        return (a0[0] + t * ax, a0[1] + t * ay)

    @staticmethod
    def _extended_corner_for_inset_tip(wall, end_pt, candidate_walls):
        """
        If end_pt is a thickness-deducted butt-in tip inside a host wall, return the
        extended wall×host junction (host segment clamped). Matches frontend
        getExtendedPartitionCorner / findInsetHostForWallTip.
        """
        from math import hypot
        ex, ey = float(end_pt[0]), float(end_pt[1])
        best_host = None
        best_perp = float('inf')
        for host in candidate_walls:
            if not host or host.id == wall.id:
                continue
            x0, y0 = float(host.start_x), float(host.start_y)
            x1, y1 = float(host.end_x), float(host.end_y)
            dx, dy = x1 - x0, y1 - y0
            length = hypot(dx, dy)
            if length < 0.001:
                continue
            ux, uy = dx / length, dy / length
            relx, rely = ex - x0, ey - y0
            along = relx * ux + rely * uy
            perp = abs(relx * (-uy) + rely * ux)
            host_thk = float(host.thickness or 0)
            # Tip sits off centerline, inside the host thickness band.
            if along < -1 or along > length + 1 or perp <= 0.75 or perp > host_thk + 1:
                continue
            if perp < best_perp:
                best_perp = perp
                best_host = host
        if not best_host:
            return None
        raw = RoomService._line_intersection_extended(
            (float(wall.start_x), float(wall.start_y)),
            (float(wall.end_x), float(wall.end_y)),
            (float(best_host.start_x), float(best_host.start_y)),
            (float(best_host.end_x), float(best_host.end_y)),
        )
        if not raw:
            return None
        # Clamp onto host segment (same as frontend getExtendedPartitionCorner).
        hx0, hy0 = float(best_host.start_x), float(best_host.start_y)
        hx1, hy1 = float(best_host.end_x), float(best_host.end_y)
        hdx, hdy = hx1 - hx0, hy1 - hy0
        len_sq = hdx * hdx + hdy * hdy
        if len_sq < 1e-6:
            return raw
        t = ((raw[0] - hx0) * hdx + (raw[1] - hy0) * hdy) / len_sq
        t = max(0.0, min(1.0, t))
        return (hx0 + t * hdx, hy0 + t * hdy)

    @staticmethod
    def _collect_room_boundary_snap_targets(walls):
        """Wall endpoints plus extended host junctions for butt-in tips."""
        walls = list(walls)
        targets = set()
        for wall in walls:
            start = (float(wall.start_x), float(wall.start_y))
            end = (float(wall.end_x), float(wall.end_y))
            targets.add(start)
            targets.add(end)
            for tip in (start, end):
                extended = RoomService._extended_corner_for_inset_tip(wall, tip, walls)
                if extended:
                    targets.add((float(extended[0]), float(extended[1])))
        return list(targets)

    @staticmethod
    def recalculate_room_boundary_from_walls(room_id):
        """Recalculate room boundary points from the current walls.
        This ensures room_points stay aligned with wall positions while preserving
        the user's polygon order and vertex count (critical for L-shapes).

        Extended define-room corners (butt-in tips projected to host centerline)
        must be preserved — never pulled back onto shortened wall endpoints.
        """
        from .models import Room
        from math import sqrt
        
        logger.info(f"Recalculating room boundary for room {room_id}")
        
        try:
            room = Room.objects.get(id=room_id)
            walls = list(room.walls.all())
            
            if not walls:
                logger.warning(f"No walls found for room {room_id}")
                return False
            
            # Get the original room_points to preserve order
            original_points = RoomService.normalize_room_points(room.room_points if room.room_points else [])
            
            max_thickness = max((float(w.thickness or 0) for w in walls), default=0.0)
            # Endpoints + extended host junctions (define-room snap targets).
            current_endpoints = RoomService._collect_room_boundary_snap_targets(walls)
            # Allow snapping across shortened partition tips (≈ host thickness).
            snap_tol = max(max_thickness * 2.0 + 25.0, 250.0)
            # Vertices already on a wall reference line stay on that line (do not
            # jump to a nearby shortened tip within snap_tol).
            on_line_perp_tol = max(1.0, min(5.0, max_thickness * 0.05 + 1.0))

            def distance(p1, p2):
                return sqrt((p1[0] - p2[0]) ** 2 + (p1[1] - p2[1]) ** 2)

            def resolve_vertex(orig_coords):
                # 1) Prefer projecting onto a wall centerline the vertex already sits on.
                best_proj = None
                for wall in walls:
                    proj = RoomService._project_point_onto_wall(
                        orig_coords[0], orig_coords[1], wall, along_pad=1.0
                    )
                    if not proj or proj['perp'] > on_line_perp_tol:
                        continue
                    if best_proj is None or proj['perp'] < best_proj['perp']:
                        best_proj = proj
                if best_proj is not None:
                    return {'x': best_proj['x'], 'y': best_proj['y']}

                # 2) Otherwise snap to nearest endpoint / extended junction.
                if not current_endpoints:
                    return {'x': orig_coords[0], 'y': orig_coords[1]}
                closest = min(
                    current_endpoints,
                    key=lambda endpoint: distance(orig_coords, endpoint),
                )
                if distance(orig_coords, closest) <= snap_tol:
                    return {'x': closest[0], 'y': closest[1]}
                return {'x': orig_coords[0], 'y': orig_coords[1]}

            if original_points:
                # Preserve count + order. Never angle-sort or append leftover
                # endpoints — that creates diagonal / self-intersecting L outlines.
                room_points = [
                    resolve_vertex((float(p['x']), float(p['y'])))
                    for p in original_points
                ]
            elif current_endpoints:
                # No original points — last-resort convex-ish order by angle
                import math
                center_x = sum(p[0] for p in current_endpoints) / len(current_endpoints)
                center_y = sum(p[1] for p in current_endpoints) / len(current_endpoints)

                def angle_from_center(point):
                    return math.atan2(point[1] - center_y, point[0] - center_x)

                ordered = sorted(current_endpoints, key=angle_from_center)
                room_points = [{'x': x, 'y': y} for x, y in ordered]
            else:
                room_points = []
            
            # Update the room's room_points
            room.room_points = RoomService.normalize_room_points(room_points)
            room.save(update_fields=['room_points'])
            
            logger.info(f"Updated room {room_id} boundary with {len(room_points)} points (order preserved)")
            return True
            
        except Room.DoesNotExist:
            logger.error(f"Room {room_id} not found")
            return False
        except Exception as e:
            logger.error(f"Error recalculating room boundary: {str(e)}")
            return False

    @staticmethod
    def recalculate_all_room_boundaries(project_id):
        """Recalculate room boundaries for all rooms in a project.
        This is useful after bulk wall updates or when debugging room boundary issues."""
        from .models import Room
        import logging
        
        logger = logging.getLogger(__name__)
        logger.info(f"Recalculating room boundaries for all rooms in project {project_id}")
        
        try:
            rooms = Room.objects.filter(project_id=project_id)
            updated_count = 0
            
            for room in rooms:
                if RoomService.recalculate_room_boundary_from_walls(room.id):
                    updated_count += 1
            
            logger.info(f"Successfully updated {updated_count} out of {rooms.count()} rooms")
            return updated_count
            
        except Exception as e:
            logger.error(f"Error recalculating room boundaries for project {project_id}: {str(e)}")
            return 0

    @staticmethod
    def calculate_minimum_wall_height(wall_ids):
        """Calculate the minimum height among the given walls."""
        from .models import Wall
        import logging
        
        logger = logging.getLogger(__name__)
        logger.info(f"calculate_minimum_wall_height called with wall_ids: {wall_ids}")
        
        if not wall_ids:
            logger.warning("No wall_ids provided")
            return None
        
        # Convert wall_ids to integers to handle string IDs from frontend
        try:
            wall_ids = [int(wall_id) for wall_id in wall_ids]
            logger.info(f"Converted wall_ids to integers: {wall_ids}")
        except (ValueError, TypeError) as e:
            logger.error(f"Error converting wall_ids to integers: {e}")
            return None
            
        walls = Wall.objects.filter(id__in=wall_ids)
        logger.info(f"Found {walls.count()} walls")
        
        if not walls.exists():
            logger.warning("No walls found with provided IDs")
            return None
        
        min_height = min(wall.height for wall in walls)
        logger.info(f"Calculated minimum wall height: {min_height}")
        return min_height

    @staticmethod
    def update_wall_heights_for_room(wall_ids, new_height, room_storey_id=None):
        """Update the height of all walls in a room to match the room height.
        For shared walls (walls that belong to multiple rooms), the wall height
        will be set to the maximum height of all rooms that share the wall ON THE SAME STOREY.
        This prevents cross-level contamination when editing walls on different levels.
        
        Args:
            wall_ids: List of wall IDs to update
            new_height: New height value
            room_storey_id: Optional storey ID to filter rooms by (prevents cross-level updates)
        """
        from .models import Wall, Room
        import logging
        
        logger = logging.getLogger(__name__)
        logger.info(f"update_wall_heights_for_room called with wall_ids: {wall_ids}, new_height: {new_height}, room_storey_id: {room_storey_id}")
        
        if not wall_ids or new_height is None:
            logger.warning(f"Invalid parameters: wall_ids={wall_ids}, new_height={new_height}")
            return 0
            
        # Convert wall_ids to integers to handle string IDs from frontend
        try:
            wall_ids = [int(wall_id) for wall_id in wall_ids]
            logger.info(f"Converted wall_ids to integers: {wall_ids}")
        except (ValueError, TypeError) as e:
            logger.error(f"Error converting wall_ids to integers: {e}")
            return 0
            
        walls = Wall.objects.filter(id__in=wall_ids).prefetch_related('rooms')
        logger.info(f"Found {walls.count()} walls to update")
        
        updated_count = 0
        
        # Process each wall individually to handle shared walls
        for wall in walls:
            logger.info(f"Processing wall {wall.id}: current height = {wall.height}, storey_id = {wall.storey_id}")
            
            # Get rooms that contain this wall, filtered by storey to prevent cross-level contamination
            if wall.storey_id:
                # Only consider rooms on the same storey as the wall
                rooms_containing_wall = wall.rooms.filter(storey_id=wall.storey_id)
                logger.info(f"Wall {wall.id} (storey {wall.storey_id}) is shared by {rooms_containing_wall.count()} room(s) on the same storey")
            elif room_storey_id:
                # If wall has no storey but we have a room storey, use that
                rooms_containing_wall = wall.rooms.filter(storey_id=room_storey_id)
                logger.info(f"Wall {wall.id} (no storey) filtered by room storey {room_storey_id}: {rooms_containing_wall.count()} room(s)")
            else:
                # Fallback: only rooms with no storey (legacy data)
                rooms_containing_wall = wall.rooms.filter(storey__isnull=True)
                logger.info(f"Wall {wall.id} (no storey, no room_storey_id): {rooms_containing_wall.count()} room(s) with no storey")
            
            # Check if any room sharing this wall has allow_variable_wall_heights enabled
            # If so, skip updating this wall to preserve individual wall heights for sloped roofs
            has_variable_heights = any(room.allow_variable_wall_heights for room in rooms_containing_wall)
            if has_variable_heights:
                logger.info(f"Wall {wall.id}: Skipping height update because at least one room has allow_variable_wall_heights=True (for sloped roof)")
                continue
            
            # Collect heights from filtered rooms only
            room_heights = []
            for room in rooms_containing_wall:
                if room.height is not None:
                    room_heights.append(room.height)
                    logger.info(f"  Room {room.id} ({room.room_name}, storey {room.storey_id}): height = {room.height}")
            
            # If wall is not in any room on this storey, use the provided new_height
            if not room_heights:
                target_height = new_height
                logger.info(f"Wall {wall.id} is not in any room on this storey, using provided height: {target_height}")
            else:
                # Use the maximum height of all rooms sharing this wall ON THE SAME STOREY
                target_height = max(room_heights)
                logger.info(f"Wall {wall.id} is shared by {len(room_heights)} room(s) on the same storey, using max height: {target_height}")
            
            # Update the wall height
            wall.height = target_height
            wall.save()
            updated_count += 1
            logger.info(f"Wall {wall.id}: updated to height = {wall.height}")
        
        logger.info(f"Updated {updated_count} walls total")
        return updated_count

    @staticmethod
    def _parse_ceiling_thickness(value, fallback=150):
        try:
            thickness = float(value)
        except (TypeError, ValueError):
            thickness = float(fallback)
        if thickness <= 0:
            thickness = float(fallback)
        return thickness

    @staticmethod
    def _parse_face_thickness(value, fallback=0.5):
        try:
            thickness = float(value)
        except (TypeError, ValueError):
            thickness = float(fallback)
        if thickness <= 0:
            thickness = float(fallback)
        return thickness

    @staticmethod
    def create_room_with_height(room_data):
        """Create a room with automatic height calculation and wall height updates."""
        from .models import Room, Wall
        from .room_height_utils import normalize_room_height_fields
        from .room_temperature_utils import normalize_room_temperature_fields
        import logging
        
        logger = logging.getLogger(__name__)
        logger.info(f"create_room_with_height called with room_data: {room_data}")

        room_data = dict(room_data)
        if room_data.get('height') is not None or room_data.get('height_min') is not None:
            try:
                normalize_room_height_fields(room_data)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        if room_data.get('temperature') is not None or room_data.get('temperature_min') is not None:
            try:
                normalize_room_temperature_fields(room_data)
            except ValueError as exc:
                raise ValueError(str(exc)) from exc
        
        # Calculate minimum wall height if room height is not provided
        if not room_data.get('height') and room_data.get('walls'):
            min_height = RoomService.calculate_minimum_wall_height(room_data['walls'])
            logger.info(f"Calculated minimum wall height: {min_height}")
            if min_height:
                room_data['height'] = min_height
        
        # Create the room
        normalized_points = RoomService.normalize_room_points(room_data.get('room_points', []))

        project_id = room_data['project']
        storey_id = room_data.get('storey')
        storey = None

        if storey_id is not None:
            try:
                storey = Storey.objects.get(pk=storey_id, project_id=project_id)
            except Storey.DoesNotExist:
                raise ValueError('Selected storey not found for this project')
        else:
            storey = Storey.objects.filter(project_id=project_id).order_by('order', 'elevation_mm', 'id').first()
            if storey is None:
                storey = Storey.objects.create(
                    project_id=project_id,
                    name='Ground Floor',
                    elevation_mm=0.0,
                    default_room_height_mm=room_data.get('height') or 3000.0,
                    order=0,
                )

        base_elevation = room_data.get('base_elevation_mm')
        if storey is not None:
            storey_elevation = storey.elevation_mm if storey.elevation_mm is not None else 0.0
            if base_elevation is None:
                base_elevation = storey_elevation
            elif base_elevation == 0 and storey_elevation != 0:
                # Upper levels: treat forgotten/default 0 as storey elevation
                base_elevation = storey_elevation

        room = Room.objects.create(
            project_id=project_id,
            storey=storey,
            room_name=room_data['room_name'],
            floor_type=room_data.get('floor_type', 'None'),
            floor_thickness=room_data.get('floor_thickness'),
            temperature=room_data.get('temperature'),
            temperature_min=room_data.get('temperature_min'),
            temperature_max=room_data.get('temperature_max'),
            height=room_data.get('height'),
            height_min=room_data.get('height_min'),
            height_max=room_data.get('height_max'),
            base_elevation_mm=base_elevation if base_elevation is not None else 0.0,
            allow_variable_wall_heights=room_data.get('allow_variable_wall_heights', False),
            ceiling_thickness=RoomService._parse_ceiling_thickness(room_data.get('ceiling_thickness')),
            inner_face_material=room_data.get('inner_face_material') or 'PPGI',
            inner_face_thickness=RoomService._parse_face_thickness(room_data.get('inner_face_thickness')),
            outer_face_material=room_data.get('outer_face_material') or 'PPGI',
            outer_face_thickness=RoomService._parse_face_thickness(room_data.get('outer_face_thickness')),
            remarks=room_data.get('remarks', ''),
            room_points=normalized_points
        )
        
        logger.info(f"Created room with ID: {room.id}, height: {room.height}, allow_variable_wall_heights: {room.allow_variable_wall_heights}")
        
        # Add walls to room
        if room_data.get('walls'):
            logger.info(f"Adding {len(room_data['walls'])} walls to room")
            
            # Convert wall IDs to integers
            try:
                wall_ids = [int(wall_id) for wall_id in room_data['walls']]
                logger.info(f"Converted wall IDs: {wall_ids}")
            except (ValueError, TypeError) as e:
                logger.error(f"Error converting wall IDs: {e}")
                wall_ids = room_data['walls']
            
            walls = Wall.objects.filter(id__in=wall_ids)
            logger.info(f"Found {walls.count()} walls to add to room")
            
            # Add walls to room
            room.walls.set(walls)
            logger.info(f"Added walls to room {room.id}")
            
            walls_to_update = []
            
            if storey:
                for wall in walls:
                    if wall.storey_id is None:
                        wall.storey = storey
                        wall.save(update_fields=['storey'])
                        walls_to_update.append(wall.id)
                        logger.info(f"Assigned wall {wall.id} to storey {storey.id}")
                    elif wall.storey_id == storey.id:
                        walls_to_update.append(wall.id)
                    else:
                        logger.info(
                            "Reusing wall %s from storey %s with room %s on storey %s without reassignment",
                            wall.id,
                            wall.storey_id,
                            room.id,
                            storey.id,
                        )
            else:
                walls_to_update = [wall.id for wall in walls]
            
            # Only update wall heights if allow_variable_wall_heights is False
            # If True, walls can have different heights for sloped roofs
            if walls_to_update and room_data.get('height') and not room.allow_variable_wall_heights:
                # Pass the room's storey_id to prevent cross-level contamination
                room_storey_id = room.storey_id if room.storey_id else None
                updated_count = RoomService.update_wall_heights_for_room(walls_to_update, room_data['height'], room_storey_id=room_storey_id)
                logger.info(f"Updated {updated_count} walls for room {room.id}")
            elif room.allow_variable_wall_heights:
                logger.info(f"Skipping wall height update for room {room.id} because allow_variable_wall_heights=True (for sloped roof)")
            
            # Update wall base elevations based on room relationships
            from .services import WallService
            WallService.update_wall_base_elevations(walls_to_update)
            logger.info(f"Updated base elevations for walls in room {room.id}")
        
        return room

    @staticmethod
    def update_room_height(room_id, new_height):
        """Update room height and all associated wall heights."""
        from .models import Room
        import logging
        
        logger = logging.getLogger(__name__)
        logger.info(f"update_room_height called with room_id: {room_id}, new_height: {new_height}")
        
        try:
            room = Room.objects.get(id=room_id)
            logger.info(f"Found room: {room.room_name}, current height: {room.height}")
            
            room.height = new_height
            room.save()
            logger.info(f"Updated room height to: {room.height}")
            
            # Update all wall heights for this room
            # Pass the room's storey_id to prevent cross-level contamination
            wall_ids = list(room.walls.values_list('id', flat=True))
            room_storey_id = room.storey_id if room.storey_id else None
            logger.info(f"Found {len(wall_ids)} walls associated with room: {wall_ids}, room storey: {room_storey_id}")
            
            updated_count = RoomService.update_wall_heights_for_room(wall_ids, new_height, room_storey_id=room_storey_id)
            logger.info(f"Updated {updated_count} walls for room {room_id}")
            
            return room
        except Room.DoesNotExist:
            logger.error(f"Room with ID {room_id} not found")
            raise ValueError('Room not found')

class DoorService:
    @staticmethod
    def validate_door_placement(door_data):
        """Validate door placement and properties."""
        required_fields = ['project', 'width', 'height', 'thickness', 'position_x', 'position_y']
        for field in required_fields:
            if field not in door_data:
                raise ValueError(f'{field} is required for door placement')

        # Validate wall link if provided
        wall_id = door_data.get('linked_wall')
        if wall_id:
            try:
                wall = Wall.objects.get(pk=wall_id)
                # Validate that the wall belongs to the same project
                if str(wall.project.id) != str(door_data['project']):
                    raise ValueError('Linked wall must belong to the same project')
            except Wall.DoesNotExist:
                raise ValueError('Linked wall not found')

    @staticmethod
    def create_door(door_data):
        """Create a door with proper validation and wall linking."""
        DoorService.validate_door_placement(door_data)
        
        # Get the linked wall if provided
        linked_wall = None
        if door_data.get('linked_wall'):
            linked_wall = Wall.objects.get(pk=door_data['linked_wall'])
        
        # Create the door with all necessary data
        door = Door.objects.create(
            project_id=door_data['project'],
            door_type=door_data.get('door_type', 'swing'),
            configuration=door_data.get('configuration', 'single_sided'),
            side=door_data.get('side', 'interior'),
            swing_direction=door_data.get('swing_direction'),
            slide_direction=door_data.get('slide_direction'),
            width=door_data['width'],
            height=door_data['height'],
            thickness=door_data['thickness'],
            position_x=door_data['position_x'],
            position_y=door_data['position_y'],
            orientation=door_data.get('orientation', 'horizontal'),
            linked_wall=linked_wall
        )
        
        return door 

class FloorService:
    """Service class for floor plan generation and management"""
    
    @staticmethod
    def analyze_floor_orientation_strategies(project_id, panel_width=1150, panel_length='auto'):
        """Analyze different orientation strategies for floor panels (excluding walls) with room optimal"""
        import logging
        logger = logging.getLogger(__name__)
        
        try:
            from .models import Project, Room
            
            # Get project and rooms
            project = Project.objects.get(id=project_id)
            rooms = Room.objects.filter(project=project)
            
            if not rooms.exists():
                return {'error': 'No rooms found for this project'}
            
            # Filter to panel floors only (slab-only projects have no panel strategies; that's OK)
            panel_floor_rooms = [
                room for room in rooms 
                if room.room_points and len(room.room_points) >= 3 
                and hasattr(room, 'floor_type') and room.floor_type in ['panel', 'Panel']
            ]
            
            if not panel_floor_rooms:
                # No panel rooms (e.g. slab-only): return success with empty strategies so UI doesn't show an error
                return {
                    'strategies': [],
                    'recommended_strategy': 'horizontal',
                    'total_project_waste': 0,
                    'total_project_panels': 0
                }
            
            # Analyze per-room strategies (horizontal, vertical, best_orientation)
            strategies = []
            total_project_waste = 0
            total_project_panels = 0
            
            for room in panel_floor_rooms:
                # Calculate floor area (excluding walls)
                floor_area = FloorService._calculate_room_floor_area(room, project.wall_thickness)
                if floor_area <= 0:
                    continue
                
                # Analyze different orientations for this room
                room_strategies = FloorService._analyze_room_floor_orientations(
                    room, panel_width, panel_length
                )
                
                # Add room info to strategies
                for strategy in room_strategies:
                    strategy['room_id'] = room.id
                    strategy['room_name'] = room.room_name
                    strategy['floor_area'] = floor_area
                
                strategies.extend(room_strategies)
                
                # Accumulate project totals
                best_strategy = min(room_strategies, key=lambda x: x['total_waste_percentage'])
                total_project_waste += best_strategy['total_waste_percentage']
                total_project_panels += best_strategy['total_panels']
            
            # Add ROOM OPTIMAL strategy (global optimization across all panel floor rooms)
            if len(panel_floor_rooms) >= 2:
                logger.info(f"[TARGET] Evaluating Room Optimal strategy for {len(panel_floor_rooms)} panel floor rooms")
                
                # Prepare rooms_data for room optimal evaluation
                rooms_data = []
                for room in panel_floor_rooms:
                    bounding_box = FloorService._calculate_room_floor_bounding_box(room)
                    if not bounding_box:
                        continue
                    
                    floor_area = FloorService._calculate_room_floor_area(room, project.wall_thickness)
                    floor_thickness = float(room.floor_thickness) if hasattr(room, 'floor_thickness') and room.floor_thickness else 20.0
                    
                    rooms_data.append({
                        'id': room.id,
                        'name': room.room_name,
                        'area': floor_area,
                        'bounding_box': bounding_box,
                        'room_points': room.room_points,
                        'wall_thickness': project.wall_thickness,
                        'floor_thickness': floor_thickness,
                        'room': room,
                    })
                
                if len(rooms_data) >= 2:
                    # Evaluate room optimal strategy with global optimization
                    room_optimal_result = FloorService._evaluate_room_optimal_strategy(
                        rooms_data, panel_width, panel_length
                    )
                    
                    # Create a strategy entry for room optimal
                    strategies.append({
                        'strategy_name': 'room_optimal',
                        'orientation_type': 'room_optimal',
                        'total_panels': room_optimal_result['total_panels'],
                        'total_waste_percentage': room_optimal_result['leftover_waste_percentage'],
                        'room_results': room_optimal_result['room_results'],
                        'leftover_stats': {
                            'total_leftover_area': room_optimal_result['leftover_area']
                        },
                        'description': 'Global optimization across all rooms with leftover reuse'
                    })
                    
                    logger.info(f"[SUCCESS] Room Optimal strategy added: {room_optimal_result['leftover_waste_percentage']:.2f}% waste")
                else:
                    logger.info(f"[SKIP] Room Optimal not available: only {len(rooms_data)} valid room(s), need 2+")
            else:
                logger.info(f"[SKIP] Room Optimal not available: only {len(panel_floor_rooms)} panel floor room(s), need 2+")
            
            if not strategies:
                return {'error': 'No valid floor strategies found'}
            
            # Determine recommended strategy (lowest waste)
            recommended_strategy = min(strategies, key=lambda x: x['total_waste_percentage'])
            
            return {
                'strategies': strategies,
                'recommended_strategy': recommended_strategy['strategy_name'],
                'total_project_waste': total_project_waste / len(panel_floor_rooms) if panel_floor_rooms else 0,
                'total_project_panels': total_project_panels
            }
            
        except Project.DoesNotExist:
            return {'error': 'Project not found'}
        except Exception as e:
            logger.error(f"Error analyzing floor orientations: {str(e)}")
            return {'error': f'Error analyzing floor orientations: {str(e)}'}
    
    @staticmethod
    def _calculate_room_floor_area(room, wall_thickness):
        """Calculate floor area excluding walls.
        
        To avoid double‑shrinking floor area on shared walls between rooms,
        we apportion each wall's physical thickness across the panel rooms
        that share it, instead of simply using perimeter * wall_thickness
        per room.
        """
        if not room.room_points or len(room.room_points) < 3:
            return 0.0

        points = room.room_points
        n = len(points)

        # Calculate room area from polygon
        area = 0.0
        for i in range(n):
            j = (i + 1) % n
            area += points[i]['x'] * points[j]['y']
            area -= points[j]['x'] * points[i]['y']
        room_area = abs(area) / 2.0

        # Default fallback: perimeter * wall_thickness (previous behaviour)
        try:
            walls_qs = getattr(room, "walls", None)
        except Exception:
            walls_qs = None

        if not walls_qs or not hasattr(walls_qs, "exists") or not walls_qs.exists():
            perimeter = 0.0
            for i in range(n):
                j = (i + 1) % n
                dx = points[j]['x'] - points[i]['x']
                dy = points[j]['y'] - points[i]['y']
                perimeter += (dx * dx + dy * dy) ** 0.5
            wall_area = perimeter * wall_thickness
        else:
            # Shared‑wall aware wall area:
            # For each physical wall, assign the full physical thickness to
            # exactly one "owner" panel room (the one with the smallest ID),
            # so that shared walls are only shrunk on one side, not both.
            from math import hypot

            total_wall_area = 0.0
            for wall in walls_qs.all():
                length = hypot(wall.end_x - wall.start_x, wall.end_y - wall.start_y)
                physical_thickness = wall.thickness or wall_thickness or 0.0

                # Find how many *panel* rooms share this wall
                attached_rooms = list(wall.rooms.all())
                panel_rooms = [
                    r for r in attached_rooms
                    if getattr(r, "floor_type", None) in ("panel", "Panel")
                ]

                if not panel_rooms:
                    # No panel rooms: treat as external to this calculation
                    continue

                # Choose a single "owner" panel room deterministically
                owner_room = sorted(panel_rooms, key=lambda r: r.id)[0]
                if room is not owner_room:
                    # Non‑owner rooms do not lose floor area for this wall
                    continue

                total_wall_area += length * physical_thickness

            wall_area = total_wall_area

        floor_area = room_area - wall_area
        return max(0.0, floor_area)
    
    @staticmethod
    def _analyze_room_floor_orientations(room, panel_width, panel_length):
        """Analyze different orientations for a single room's floor"""
        strategies = []
        
        # Get room bounding box (excluding walls)
        bounding_box = FloorService._calculate_room_floor_bounding_box(room)
        if not bounding_box:
            return strategies
        
        # Strategy 1: All Horizontal (with leftover tracking for analysis)
        horizontal_tracker = LeftoverTracker(context='ANALYSIS-H')  # Mark as analysis
        floor_thickness = float(room.floor_thickness) if hasattr(room, 'floor_thickness') and room.floor_thickness else 20.0
        horizontal_panels = FloorService._generate_floor_panels(
            bounding_box, room.room_points, 'horizontal', panel_width, panel_length,
            room.project.wall_thickness, horizontal_tracker, floor_thickness, room=room
        )
        horizontal_waste = FloorService._calculate_floor_waste(horizontal_panels, room, room.project.wall_thickness, horizontal_tracker)
        horizontal_stats = horizontal_tracker.get_stats()
        
        strategies.append({
            'strategy_name': 'all_horizontal',
            'orientation_type': 'horizontal',
            'total_panels': len(horizontal_panels),
            'total_waste_percentage': horizontal_waste,
            'panels': horizontal_panels,
            'leftover_stats': horizontal_stats
        })
        
        # Strategy 2: All Vertical (with leftover tracking for analysis)
        vertical_tracker = LeftoverTracker(context='ANALYSIS-V')  # Mark as analysis
        vertical_panels = FloorService._generate_floor_panels(
            bounding_box, room.room_points, 'vertical', panel_width, panel_length,
            room.project.wall_thickness, vertical_tracker, floor_thickness, room=room
        )
        vertical_waste = FloorService._calculate_floor_waste(vertical_panels, room, room.project.wall_thickness, vertical_tracker)
        vertical_stats = vertical_tracker.get_stats()
        
        strategies.append({
            'strategy_name': 'all_vertical',
            'orientation_type': 'vertical',
            'total_panels': len(vertical_panels),
            'total_waste_percentage': vertical_waste,
            'panels': vertical_panels,
            'leftover_stats': vertical_stats
        })
        
        # Strategy 3: Best of both (renamed from mixed_optimal) with leftover tracking for analysis
        best_tracker = LeftoverTracker(context='ANALYSIS-BEST')  # Mark as analysis
        best_panels = FloorService._generate_best_orientation_floor_panels(
            bounding_box, room.room_points, panel_width, panel_length,
            room.project.wall_thickness, best_tracker, floor_thickness, room=room
        )
        best_waste = FloorService._calculate_floor_waste(best_panels, room, room.project.wall_thickness, best_tracker)
        best_stats = best_tracker.get_stats()
        
        strategies.append({
            'strategy_name': 'best_orientation',
            'orientation_type': 'best',
            'total_panels': len(best_panels),
            'total_waste_percentage': best_waste,
            'panels': best_panels,
            'leftover_stats': best_stats
        })
        
        return strategies
    
    @staticmethod
    def _calculate_room_floor_bounding_box(room):
        """Calculate bounding box for floor area (excluding walls)"""
        if not room.room_points or len(room.room_points) < 3:
            return None
        
        # Get wall thickness
        wall_thickness = room.project.wall_thickness if room.project else 200
        
        # Calculate inner bounding box by reducing room dimensions by wall thickness
        points = room.room_points
        min_x = min(p['x'] for p in points) + wall_thickness
        max_x = max(p['x'] for p in points) - wall_thickness
        min_y = min(p['y'] for p in points) + wall_thickness
        max_y = max(p['y'] for p in points) - wall_thickness
        
        # Ensure valid dimensions
        if min_x >= max_x or min_y >= max_y:
            return None
        
        bounding_box = {
            'min_x': min_x,
            'max_x': max_x,
            'min_y': min_y,
            'max_y': max_y,
            'width': max_x - min_x,
            'height': max_y - min_y
        }
        
        # Add room point count information
        bounding_box['point_count'] = len(room.room_points)
        
        return bounding_box
    
    @staticmethod
    def _generate_floor_panels(bounding_box, room_points, orientation, panel_width, panel_length, wall_thickness, leftover_tracker=None, floor_thickness=20.0, room=None):
        """
        Generate floor panels.
        Redirects to the robust shape-aware generator for all cases to ensure consistent handling of 
        walls, L-shapes, and irregularities using geometry intersection.
        """
        return FloorService._generate_shape_aware_floor_panels(
            bounding_box, room_points, orientation, panel_width, panel_length, 
            wall_thickness, leftover_tracker, floor_thickness, room=room
        )
    
    @staticmethod
    def _generate_standard_floor_panels(bounding_box, room_points, orientation, panel_width, panel_length, wall_thickness, leftover_tracker=None, floor_thickness=20.0):
        """Generate standard floor panels for rectangular rooms with leftover tracking"""
        panels = []
        MAX_PANEL_WIDTH = 1150  # Standard maximum panel width in mm
        # Use actual floor thickness from room, not hardcoded value
        PANEL_THICKNESS = floor_thickness
        
        if orientation == 'horizontal':
            # Generate horizontal panels with 1150mm width constraint
            # For horizontal: panels are placed horizontally, width constraint applies to room height
            panel_id = 1
            
            # Calculate panel length (room width for horizontal orientation)
            panel_length_actual = panel_length if panel_length != 'auto' else (bounding_box['max_x'] - bounding_box['min_x'])
            panel_length_actual = min(panel_length_actual, bounding_box['max_x'] - bounding_box['min_x'])
            
            # Use nested loops to fill the entire area (like ceiling plan)
            current_x = bounding_box['min_x']
            
            while current_x < bounding_box['max_x']:
                current_panel_width = min(panel_length_actual, bounding_box['max_x'] - current_x)
                current_y = bounding_box['min_y']
                
                # Create panels for this column
                while current_y < bounding_box['max_y']:
                    panel_height = min(panel_width, bounding_box['max_y'] - current_y)
                    
                    if panel_height > 0 and current_panel_width > 0:
                        # Check if this panel will be a cut panel (like ceiling plan logic)
                        is_cut = False
                        cut_notes = ""
                        from_leftover = False
                        
                        # LEFTOVER TRACKING: Check if we need a cut panel
                        if panel_height < MAX_PANEL_WIDTH:
                            # This panel needs to be cut
                            if leftover_tracker:
                                # Try to find a compatible leftover
                                compatible_leftover = leftover_tracker.find_compatible_leftover(
                                    needed_width=panel_height,
                                    needed_length=current_panel_width,
                                    needed_thickness=PANEL_THICKNESS
                                )
                                
                                if compatible_leftover:
                                    # Use the leftover
                                    leftover_tracker.use_leftover(compatible_leftover, panel_height)
                                    is_cut = True
                                    cut_notes = f"From leftover {compatible_leftover['id']}"
                                    from_leftover = True
                                else:
                                    # No leftover available, cut from full panel
                                    is_cut = True
                                    cut_notes = "Cut from full panel"
                                    
                                    # Create leftover from the cut
                                    leftover_width = MAX_PANEL_WIDTH - panel_height
                                    if leftover_width > 0:
                                        leftover_tracker.add_leftover(
                                            length=current_panel_width,
                                            thickness=PANEL_THICKNESS,
                                            width_remaining=leftover_width
                                        )
                            else:
                                # No tracker, just mark as cut
                                is_cut = True
                                cut_notes = "Non-standard size"
                        
                        # Additional cut checks
                        if (current_x + current_panel_width > bounding_box['max_x'] or 
                            current_y + panel_height > bounding_box['max_y']):
                            is_cut = True
                            if cut_notes:
                                cut_notes += ", Boundary extension"
                            else:
                                cut_notes = "Boundary extension"
                        
                        # Create panel
                        panel = {
                            'panel_id': f'FP_{panel_id:03d}',
                            'start_x': current_x,
                            'start_y': current_y,
                            'end_x': current_x + current_panel_width,
                            'end_y': current_y + panel_height,
                            'width': current_panel_width,
                            'length': panel_height,
                            'is_cut': is_cut,
                            'cut_notes': cut_notes,
                            'from_leftover': from_leftover
                        }
                        
                        panels.append(panel)
                        panel_id += 1
                    
                    current_y += panel_height
                
                current_x += panel_length_actual
                
        elif orientation == 'vertical':
            # Generate vertical panels with 1150mm width constraint
            # For vertical orientation: panels are placed vertically, width constraint applies to room width
            panel_id = 1
            
            # Calculate panel length (height for vertical orientation)
            panel_length_actual = panel_length if panel_length != 'auto' else (bounding_box['max_y'] - bounding_box['min_y'])
            panel_length_actual = min(panel_length_actual, bounding_box['max_y'] - bounding_box['min_y'])
            
            # Use nested loops to fill the entire area (like ceiling plan)
            current_y = bounding_box['min_y']
            
            while current_y < bounding_box['max_y']:
                current_panel_height = min(panel_length_actual, bounding_box['max_y'] - current_y)
                current_x = bounding_box['min_x']
                
                # Create panels for this row
                while current_x < bounding_box['max_x']:
                    panel_width_actual = min(panel_width, bounding_box['max_x'] - current_x)
                    
                    if panel_width_actual > 0 and current_panel_height > 0:
                        # Check if this panel will be a cut panel (like ceiling plan logic)
                        is_cut = False
                        cut_notes = ""
                        from_leftover = False
                        
                        # LEFTOVER TRACKING: Check if we need a cut panel
                        if panel_width_actual < MAX_PANEL_WIDTH:
                            # This panel needs to be cut
                            if leftover_tracker:
                                # Try to find a compatible leftover
                                compatible_leftover = leftover_tracker.find_compatible_leftover(
                                    needed_width=panel_width_actual,
                                    needed_length=current_panel_height,
                                    needed_thickness=PANEL_THICKNESS
                                )
                                
                                if compatible_leftover:
                                    # Use the leftover
                                    leftover_tracker.use_leftover(compatible_leftover, panel_width_actual)
                                    is_cut = True
                                    cut_notes = f"From leftover {compatible_leftover['id']}"
                                    from_leftover = True
                                else:
                                    # No leftover available, cut from full panel
                                    is_cut = True
                                    cut_notes = "Cut from full panel"
                                    
                                    # Create leftover from the cut
                                    leftover_width = MAX_PANEL_WIDTH - panel_width_actual
                                    if leftover_width > 0:
                                        leftover_tracker.add_leftover(
                                            length=current_panel_height,
                                            thickness=PANEL_THICKNESS,
                                            width_remaining=leftover_width
                                        )
                            else:
                                # No tracker, just mark as cut
                                is_cut = True
                                cut_notes = "Non-standard size"
                        
                        # Additional cut checks
                        if (current_x + panel_width_actual > bounding_box['max_x'] or 
                            current_y + current_panel_height > bounding_box['max_y']):
                            is_cut = True
                            if cut_notes:
                                cut_notes += ", Boundary extension"
                            else:
                                cut_notes = "Boundary extension"
                        
                        # Create panel
                        panel = {
                            'panel_id': f'FP_{panel_id:03d}',
                            'start_x': current_x,
                            'start_y': current_y,
                            'end_x': current_x + panel_width_actual,
                            'end_y': current_y + current_panel_height,
                            'width': panel_width_actual,
                            'length': current_panel_height,
                            'is_cut': is_cut,
                            'cut_notes': cut_notes,
                            'from_leftover': from_leftover
                        }
                        
                        panels.append(panel)
                        panel_id += 1
                    
                    current_x += panel_width_actual
                
                current_y += current_panel_height
        return panels
    
    @staticmethod
    def _build_floor_polygon_for_room(room, original_poly, default_wall_thickness):
        """Build a floor polygon for a room by subtracting wall thickness only on
        the room's interior side of each wall, taking shared panel rooms into
        account.
        
        Falls back to a uniform inset by default_wall_thickness if wall data
        or shapely helpers are not available.
        """
        try:
            from shapely.geometry import Polygon as ShapelyPolygon, Point
            from shapely.ops import unary_union as shapely_unary_union
        except Exception:
            inset = default_wall_thickness or 0.0
            return original_poly.buffer(-inset, join_style=2) if inset > 0 else original_poly

        walls_qs = getattr(room, "walls", None)
        if not walls_qs or not walls_qs.exists():
            inset = default_wall_thickness or 0.0
            return original_poly.buffer(-inset, join_style=2) if inset > 0 else original_poly

        from math import hypot

        wall_strips = []

        for wall in walls_qs.all():
            length = hypot(wall.end_x - wall.start_x, wall.end_y - wall.start_y)
            if length == 0:
                continue

            # Determine which attached rooms treat this as a panel floor wall
            attached_rooms = list(wall.rooms.all())
            panel_rooms = [
                r for r in attached_rooms
                if getattr(r, "floor_type", None) in ("panel", "Panel")
            ]
            if not panel_rooms or room not in panel_rooms:
                # No panel floors on this wall, or this room is not a panel room for it
                continue

            physical_thickness = wall.thickness or default_wall_thickness or 0.0
            if physical_thickness <= 0:
                continue

            # Assign the full thickness to a single deterministic owner room
            owner_room = sorted(panel_rooms, key=lambda r: r.id)[0]
            if room is not owner_room:
                # Non‑owner rooms see no shrink on this wall
                continue
            eff_thickness = physical_thickness

            dx = wall.end_x - wall.start_x
            dy = wall.end_y - wall.start_y
            tx = dx / length
            ty = dy / length
            nx = -ty
            ny = tx

            midx = (wall.start_x + wall.end_x) / 2.0
            midy = (wall.start_y + wall.end_y) / 2.0
            eps = eff_thickness * 0.5 if eff_thickness > 0 else max(default_wall_thickness or 1.0, 1.0)

            inside_point = Point(midx + nx * eps, midy + ny * eps)
            outside_point = Point(midx - nx * eps, midy - ny * eps)

            # If our "inside" guess is actually outside, flip the normal
            if not original_poly.contains(inside_point) and original_poly.contains(outside_point):
                nx, ny = -nx, -ny

            # Rectangle strip from wall centerline into the room by eff_thickness
            p1 = (wall.start_x, wall.start_y)
            p2 = (wall.end_x, wall.end_y)
            p3 = (wall.end_x + nx * eff_thickness, wall.end_y + ny * eff_thickness)
            p4 = (wall.start_x + nx * eff_thickness, wall.start_y + ny * eff_thickness)

            strip = ShapelyPolygon([p1, p2, p3, p4])
            strip = strip.intersection(original_poly)
            if not strip.is_empty and strip.area > 1.0:
                wall_strips.append(strip)

        if not wall_strips:
            inset = default_wall_thickness or 0.0
            return original_poly.buffer(-inset, join_style=2) if inset > 0 else original_poly

        union = shapely_unary_union(wall_strips)
        floor_poly = original_poly.difference(union)
        return floor_poly
    
    @staticmethod
    def _generate_shape_aware_floor_panels(bounding_box, room_points, orientation, panel_width, panel_length, wall_thickness, leftover_tracker=None, floor_thickness=20.0, room=None):
        try:
            panels = []
            clean_points = []
            for p in room_points:
                x_val = float(p.get('x', p.get(0, 0)))
                y_val = float(p.get('y', p.get(1, 0)))
                clean_points.append({'x': x_val, 'y': y_val})
            
            room_poly = None
            try:
                from shapely.geometry import Polygon, box
                from shapely.ops import orient
                original_poly = Polygon([(p['x'], p['y']) for p in clean_points]).buffer(0)
                original_poly = orient(original_poly, sign=1.0)
                if room is not None:
                    # Build a floor polygon that only removes wall thickness
                    # on the room's interior side of each wall, taking into
                    # account shared walls between multiple panel rooms.
                    room_poly = FloorService._build_floor_polygon_for_room(
                        room, original_poly, wall_thickness
                    )
                else:
                    # Fallback: uniform inset by wall thickness
                    room_poly = original_poly.buffer(-wall_thickness, join_style=2) if wall_thickness > 0 else original_poly
            except Exception as e:
                room_poly = None

            if orientation == 'horizontal':
                p_width = float(panel_length) if panel_length != 'auto' else bounding_box['width']
                p_height = panel_width 
            else:
                p_width = panel_width 
                p_height = float(panel_length) if panel_length != 'auto' else bounding_box['height']

            if room_poly:
                minx, miny, maxx, maxy = room_poly.bounds
            else:
                minx, miny, maxx, maxy = bounding_box['min_x'], bounding_box['min_y'], bounding_box['max_x'], bounding_box['max_y']
            
            panel_counter = 1
            curr_y = miny
            while curr_y < maxy - 1.0: 
                curr_x = minx
                while curr_x < maxx - 1.0:
                    p_end_x, p_end_y = curr_x + p_width, curr_y + p_height

                    if room_poly:
                        from shapely.geometry import box
                        # 1. TEMPORARY GRID BOX
                        grid_poly = box(curr_x, curr_y, p_end_x, p_end_y)
                        intersection = room_poly.intersection(grid_poly)

                        # Concave rooms can split one grid cell into several polygons;
                        # emit one floor panel per part (do not keep only the largest).
                        for part in _iter_polygonal_parts(intersection, min_area=500.0):
                            is_cut, from_leftover = False, False
                            cut_notes = ""
                            i_minx, i_miny, i_maxx, i_maxy = part.bounds

                            final_draw_width = i_maxx - i_minx
                            final_draw_length = i_maxy - i_miny
                            if final_draw_width < 5 or final_draw_length < 5:
                                continue

                            if orientation == 'vertical':
                                p_poly = box(curr_x, i_miny, p_end_x, i_maxy)
                                standard_dim = p_width
                                check_dim = final_draw_width
                            else:
                                p_poly = box(i_minx, curr_y, i_maxx, p_end_y)
                                standard_dim = p_height
                                check_dim = final_draw_length

                            rect_area = final_draw_width * final_draw_length
                            is_rectangular = rect_area > 0 and (part.area / rect_area) > 0.98
                            is_full_standard = check_dim >= (standard_dim - 2.0)

                            shape_points = []
                            if not is_rectangular:
                                is_cut = True
                                cut_notes = "Shape Fit (L-Cut)"
                                shape_points = [
                                    {'x': float(x), 'y': float(y)}
                                    for x, y in part.exterior.coords
                                ]
                            elif not is_full_standard:
                                is_cut = True
                                cut_notes = f"Standard Dim Cut ({int(check_dim)}mm)"

                            if leftover_tracker and is_cut:
                                waste_poly = p_poly.difference(part)
                                if not waste_poly.is_empty:
                                    waste_geoms = waste_poly.geoms if hasattr(waste_poly, 'geoms') else [waste_poly]
                                    for scrap in waste_geoms:
                                        if scrap.area > 5000.0:
                                            w_minx, w_miny, w_maxx, w_maxy = scrap.bounds
                                            scrap_w = w_maxx - w_minx if orientation == 'vertical' else w_maxy - w_miny
                                            scrap_l = w_maxy - w_miny if orientation == 'vertical' else w_maxx - w_minx

                                            if scrap_w > 50.0:
                                                leftover_tracker.add_leftover(scrap_l, floor_thickness, scrap_w)

                            panels.append({
                                'panel_id': f'FP_{panel_counter:03d}',
                                'start_x': i_minx, 'start_y': i_miny,
                                'width': final_draw_width, 'length': final_draw_length,
                                'is_cut': is_cut, 'cut_notes': cut_notes, 'from_leftover': from_leftover,
                                'end_x': i_maxx, 'end_y': i_maxy,
                                'shape_points': shape_points,
                            })
                            panel_counter += 1
                    curr_x += p_width
                curr_y += p_height
            return panels
        except Exception as e:
            return []
    
    @staticmethod
    def _analyze_floor_room_shape(room_points, bounding_box, orientation='horizontal'):
        """Analyze floor room shape to identify distinct rectangular regions (like ceiling plan does)"""
        try:
            if not room_points or len(room_points) < 3:
                return []
            
            # Convert room points to a more manageable format
            points = [(p['x'], p['y']) for p in room_points]
            
            # Detect if room is L-shaped by analyzing convexity and finding corners
            is_l_shaped = FloorService._detect_floor_l_shape(points)
            
            if is_l_shaped:
                # Split L-shaped room into rectangular regions with orientation optimization
                regions = FloorService._split_floor_l_shaped_room(points, bounding_box, orientation)
                return regions
            else:
                # Room is roughly rectangular - treat as single region
                regions = [{
                    'min_x': bounding_box['min_x'],
                    'max_x': bounding_box['max_x'],
                    'min_y': bounding_box['min_y'],
                    'max_y': bounding_box['max_y'],
                    'width': bounding_box['width'],
                    'height': bounding_box['height'],
                    'type': 'rectangular'
                }]
                return regions
                
        except Exception as e:
            return []
    
    @staticmethod
    def _detect_floor_l_shape(points):
        """Detect if a floor room has an L-shape by analyzing its geometry (like ceiling plan does)"""
        try:
            if len(points) < 4:
                return False
            
            # Calculate room dimensions
            x_coords = [p[0] for p in points]
            y_coords = [p[1] for p in points]
            
            min_x, max_x = min(x_coords), max(x_coords)
            min_y, max_y = min(y_coords), max(y_coords)
            
            room_width = max_x - min_x
            room_height = max_y - min_y
            
            # Calculate room area
            room_area = room_width * room_height
            
            # Calculate actual polygon area using shoelace formula
            actual_area = FloorService._calculate_floor_polygon_area(points)
            
            # If actual area is significantly less than bounding box area, it's likely L-shaped
            area_ratio = actual_area / room_area
            
            # L-shaped rooms typically have area ratio < 0.8
            return area_ratio < 0.8
            
        except Exception as e:
            return False
    
    @staticmethod
    def _calculate_floor_polygon_area(points):
        """Calculate floor polygon area using shoelace formula (like ceiling plan does)"""
        try:
            n = len(points)
            if n < 3:
                return 0
            
            area = 0
            for i in range(n):
                j = (i + 1) % n
                area += points[i][0] * points[j][1]
                area -= points[j][0] * points[i][1]
            
            return abs(area) / 2
            
        except Exception:
            return 0
    
    @staticmethod
    def _split_floor_l_shaped_room(points, bounding_box, orientation='horizontal'):
        """Split L-shaped floor room into rectangular regions optimized for given orientation (like ceiling plan does)"""
        try:
            
            # Convert points to find coordinates
            x_coords = [p[0] for p in points]
            y_coords = [p[1] for p in points]
            
            # Find the cutout coordinates (inner corner of L)
            cutout_x = None
            cutout_y = None
            
            # Find the inner corner by looking for a point that's not at the extremes
            for point in points:
                x, y = point
                if (x != min(x_coords) and x != max(x_coords) and 
                    y != min(y_coords) and y != max(y_coords)):
                    if cutout_x is None or (x > cutout_x and y > cutout_y):
                        cutout_x = x
                        cutout_y = y

            if not cutout_x or not cutout_y:
                return []
            
            # Choose split strategy based on orientation
            if orientation == 'vertical':
                # VERTICAL SPLIT: Split at x=cutout_x to maximize panel length (height)
                return FloorService._create_floor_vertical_split_regions(
                    x_coords, y_coords, cutout_x, cutout_y
                )
            else:
                # HORIZONTAL SPLIT: Split at y=cutout_y 
                return FloorService._create_floor_horizontal_split_regions(
                    x_coords, y_coords, cutout_x, cutout_y
                )
            
        except Exception as e:  
            return []
    
    @staticmethod
    def _create_floor_vertical_split_regions(x_coords, y_coords, cutout_x, cutout_y):
        """Create floor regions using VERTICAL split at x=cutout_x for maximum panel length (like ceiling plan does)"""
        try:
            regions = []
            
            # Region 1: Bottom-left area ONLY (below the cutout)
            region1 = {
                'min_x': min(x_coords),
                'max_x': cutout_x,
                'min_y': cutout_y,  # Start BELOW the cutout
                'max_y': max(y_coords),
                'width': cutout_x - min(x_coords),
                'height': max(y_coords) - cutout_y,  # Only the bottom part
                'type': 'bottom_left_vertical_arm'
            }
            regions.append(region1)
            
            # Region 2: Right side (the right arm of L-shape)
            region2 = {
                'min_x': cutout_x,
                'max_x': max(x_coords),
                'min_y': min(y_coords),
                'max_y': max(y_coords),
                'width': max(x_coords) - cutout_x,
                'height': max(y_coords) - min(y_coords),  # FULL height!
                'type': 'right_vertical_arm'
            }
            regions.append(region2)
            
            return regions
            
        except Exception as e:
            return []
    
    @staticmethod
    def _create_floor_horizontal_split_regions(x_coords, y_coords, cutout_x, cutout_y):
        """Create floor regions using HORIZONTAL split at y=cutout_y (like ceiling plan does)"""
        try:
            regions = []
            
            # Region 1: Top-right rectangle (only the right part, not covering the cutout area)
            region1 = {
                'min_x': cutout_x,  # Start from cutout_x, not min_x
                'max_x': max(x_coords),
                'min_y': min(y_coords),
                'max_y': cutout_y,
                'width': max(x_coords) - cutout_x,
                'height': cutout_y - min(y_coords),
                'type': 'top_right_arm'
            }
            regions.append(region1)
            # Region 2: Bottom horizontal strip (full width, below the cutout)
            region2 = {
                'min_x': min(x_coords),
                'max_x': max(x_coords),
                'min_y': cutout_y,
                'max_y': max(y_coords),
                'width': max(x_coords) - min(x_coords),
                'height': max(y_coords) - cutout_y,
                'type': 'bottom_arm'
            }
            regions.append(region2)
            return regions
            
        except Exception as e:
            return []
    
    @staticmethod
    def _generate_panels_for_floor_region(region, orientation, panel_width, start_panel_id, panel_length):
        """Generate panels for a specific floor region (like ceiling plan does)"""
        try:
            panel_id = start_panel_id
            
            # Create a bounding box for this region
            region_bounding_box = {
                'min_x': region['min_x'],
                'max_x': region['max_x'],
                'min_y': region['min_y'],
                'max_y': region['max_y'],
                'width': region['width'],
                'height': region['height']
            }
            
            # Generate panels for this region using the standard method
            region_panels = FloorService._generate_standard_floor_panels(
                region_bounding_box, [], orientation, panel_width, panel_length, 0
            )
            
            # Update panel IDs to be unique across all regions
            for panel in region_panels:
                panel['panel_id'] = f'FP_{panel_id:03d}'
                panel_id += 1
            
            return region_panels
            
        except Exception as e:
            return []
    
    @staticmethod
    def _calculate_panel_coverage(panel_corners, room_points, bounding_box):
        """Calculate what percentage of a panel is within the room using normalized coordinates
        This is the same method used by the ceiling plan for L-shaped room handling"""
        # This is a simplified calculation - in a real implementation,
        # you might want to use more sophisticated polygon intersection algorithms
        
        # For now, we'll use a simple approach: check if the panel center is in the room
        center_x = sum(corner['x'] for corner in panel_corners) / 4
        center_y = sum(corner['y'] for corner in panel_corners) / 4
        
        # Convert normalized coordinates back to absolute for room point checking
        abs_center_x = center_x + bounding_box['min_x']
        abs_center_y = center_y + bounding_box['min_y']
        
        if FloorService._is_point_in_polygon(abs_center_x, abs_center_y, room_points):
            return 1.0  # Full coverage
        else:
            # Check if any corner is in the room
            corners_in_room = sum(
                1 for corner in panel_corners 
                if FloorService._is_point_in_polygon(
                    corner['x'] + bounding_box['min_x'], 
                    corner['y'] + bounding_box['min_y'], 
                    room_points
                )
            )
            
            # For cut panels, be more lenient - if any corner is in the room, accept it
            if corners_in_room > 0:
                return max(0.5, corners_in_room / 4.0)  # Minimum 50% coverage for cut panels
            
            return corners_in_room / 4.0  # Partial coverage
    
    @staticmethod
    def _is_point_in_polygon(x, y, polygon_points):
        """Check if a point is inside a polygon using ray casting algorithm
        This is the same method used by the ceiling plan for L-shaped room handling"""
        n = len(polygon_points)
        inside = False
        
        p1x, p1y = polygon_points[0]['x'], polygon_points[0]['y']
        for i in range(n + 1):
            p2x, p2y = polygon_points[i % n]['x'], polygon_points[i % n]['y']
            if y > min(p1y, p2y):
                if y <= max(p1y, p2y):
                    if x <= max(p1x, p2x):
                        if p1y != p2y:
                            xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                        if p1x == p2x or x <= xinters:
                            inside = not inside
            p1x, p1y = p2x, p2y
        
        return inside
    
    @staticmethod
    def _generate_best_orientation_floor_panels(bounding_box, room_points, panel_width, panel_length, wall_thickness, leftover_tracker=None, floor_thickness=20.0, room=None):
        """Generate floor panels using the optimal orientation (best of horizontal or vertical) with proper leftover tracking"""
        # Create ANALYSIS trackers for evaluation (temporary)
        eval_tracker_h = LeftoverTracker(context='ANALYSIS-H-EVAL')
        eval_tracker_v = LeftoverTracker(context='ANALYSIS-V-EVAL')
        
        # Evaluate both orientations
        horizontal_panels = FloorService._generate_floor_panels(
            bounding_box, room_points, 'horizontal', panel_width, panel_length,
            wall_thickness, eval_tracker_h, floor_thickness, room=room
        )
        
        vertical_panels = FloorService._generate_floor_panels(
            bounding_box, room_points, 'vertical', panel_width, panel_length,
            wall_thickness, eval_tracker_v, floor_thickness, room=room
        )
        
        # Calculate waste properly with room area info
        room_area = bounding_box['width'] * bounding_box['height']
        room_info = {'area': room_area}
        horizontal_waste = FloorService._calculate_floor_waste(horizontal_panels, room_info, wall_thickness, eval_tracker_h)
        vertical_waste = FloorService._calculate_floor_waste(vertical_panels, room_info, wall_thickness, eval_tracker_v)
        
        # Choose best orientation
        best_orientation = 'horizontal' if horizontal_waste <= vertical_waste else 'vertical'
        
        # Regenerate with ACTUAL tracker if provided (preserves leftover continuity)
        if leftover_tracker:
            return FloorService._generate_floor_panels(
                bounding_box, room_points, best_orientation, panel_width, panel_length,
                wall_thickness, leftover_tracker, floor_thickness, room=room
            )
        
        # No tracker: return evaluation result
        return horizontal_panels if best_orientation == 'horizontal' else vertical_panels
    
    @staticmethod
    def _calculate_floor_waste(panels, room, wall_thickness, leftover_tracker=None):
        """Calculate waste percentage for floor panels using leftover area
        
        New formula: waste% = Leftover Area / Room Area × 100%
        This represents "what percentage of the room area is wasted material"
        """
        if not panels:
            return 100.0
        
        # Calculate floor area based on room type
        floor_area = 0
        if room and hasattr(room, 'room_points'):
            # Room is a model instance
            floor_area = FloorService._calculate_room_floor_area(room, wall_thickness)
        elif room and isinstance(room, dict) and 'area' in room:
            # Room is a dict with pre-calculated area
            floor_area = room['area']
        elif leftover_tracker:
            # Fallback: calculate from panel bounding box
            min_x = min(p['start_x'] for p in panels)
            max_x = max(p['start_x'] + p['length'] for p in panels)
            min_y = min(p['start_y'] for p in panels)  
            max_y = max(p['start_y'] + p['width'] for p in panels)
            floor_area = (max_x - min_x) * (max_y - min_y)
        
        if floor_area > 0 and leftover_tracker:
            # Get leftover area from tracker
            leftover_stats = leftover_tracker.get_stats()
            leftover_area = leftover_stats.get('total_leftover_area', 0)
            
            # Calculate waste percentage using leftover area
            waste_percentage = (leftover_area / floor_area) * 100
            
            return waste_percentage
        
        return 0.0
    
    @staticmethod
    def _generate_floor_panels_with_orientation(room_info, orientation, panel_width, panel_length, leftover_tracker, floor_thickness):
        """Helper function to generate floor panels with a specific orientation for a room_info dict"""
        return FloorService._generate_floor_panels(
            room_info['bounding_box'],
            room_info['room_points'],
            orientation,
            panel_width,
            panel_length,
            room_info['wall_thickness'],
            leftover_tracker,
            floor_thickness,
            room=room_info.get('room')
        )
    
    @staticmethod
    def _evaluate_floor_orientation_combination(rooms, orientation_combo, panel_width, panel_length, floor_thickness):
        """Evaluate a specific combination of room orientations for floor plans with SHARED leftover tracking
        
        Args:
            rooms: List of room_info dicts with id, name, area, bounding_box, room_points, wall_thickness
            orientation_combo: Tuple of orientations, one per room (e.g., ('horizontal', 'vertical', 'horizontal'))
            panel_width: Panel width in mm
            panel_length: Panel length setting
            floor_thickness: Floor thickness in mm
            
        Returns:
            Dict with total_leftover_area, total_panels, room_results
        """
        # Create a fresh leftover tracker for this combination
        combo_tracker = LeftoverTracker(context='COMBO-TEST-FLOOR')
        
        total_panels = 0
        total_waste_area = 0.0
        total_room_area = 0.0
        room_results = []
        
        # Process rooms in sequence with leftover tracking
        for i, room_info in enumerate(rooms):
            orientation = orientation_combo[i]
            room_area = room_info['area']
            total_room_area += room_area
            
            # Generate panels with this orientation and the combo tracker
            panels = FloorService._generate_floor_panels_with_orientation(
                room_info, orientation, panel_width, panel_length, combo_tracker, floor_thickness
            )
            
            waste_area = FloorService._calculate_room_floor_waste(panels, room_info, orientation)
            total_waste_area += waste_area
            total_panels += len(panels)
            
            panel_area = sum(p['width'] * p['length'] for p in panels)
            
            room_results.append({
                'room_id': room_info['id'],
                'room_name': room_info['name'],
                'orientation': orientation,
                'panels': len(panels),
                'waste_area': waste_area,
                'waste_percentage': (waste_area / panel_area * 100) if panel_area > 0 else 0,
                'area': room_area
            })
        
        # Get leftover stats
        leftover_stats = combo_tracker.get_stats()
        leftover_area = leftover_stats.get('total_leftover_area', 0)
        
        return {
            'total_leftover_area': leftover_area,
            'total_panels': total_panels,
            'total_waste_area': total_waste_area,
            'total_room_area': total_room_area,
            'room_results': room_results,
            'leftover_stats': leftover_stats
        }
    
    @staticmethod
    def _calculate_room_floor_waste(panels, room_info, orientation):
        """Calculate waste for a single room during combination evaluation"""
        if not panels:
            return 0.0
        
        # Simple waste calculation based on cut panels
        # More sophisticated calculation could be added
        room_area = room_info['area']
        panel_area = sum(p['width'] * p['length'] for p in panels)
        
        # Waste is the difference between panel material used and room area
        waste = max(0, panel_area - room_area)
        return waste
    
    @staticmethod
    def _evaluate_room_optimal_strategy(rooms_data, panel_width=1150, panel_length='auto'):
        """Evaluate room optimal strategy with GLOBAL optimization for floor plans
        
        This tests all possible orientation combinations (for ≤10 rooms) or uses greedy heuristic (for >10 rooms)
        to find the combination that minimizes waste across all rooms with leftover reuse.
        
        Args:
            rooms_data: List of room_info dicts
            panel_width: Panel width in mm
            panel_length: Panel length setting
            
        Returns:
            Dict with strategy results including optimal orientations per room
        """
        import logging
        logger = logging.getLogger(__name__)
        
        num_rooms = len(rooms_data)
        floor_thickness = rooms_data[0].get('floor_thickness', 20.0) if rooms_data else 20.0
        
        # For performance: use exhaustive search for <= 10 rooms, greedy heuristic for larger projects
        if num_rooms <= 10:
            logger.info(f"🌍 FLOOR GLOBAL OPTIMIZATION: Testing all {2**num_rooms} combinations for {num_rooms} rooms")
            
            best_combo = None
            best_leftover_area = float('inf')
            best_result = None
            
            # Generate all possible orientation combinations (2^n combinations)
            from itertools import product
            
            all_combos = list(product(['vertical', 'horizontal'], repeat=num_rooms))
            
            for i, orientation_combo in enumerate(all_combos):
                result = FloorService._evaluate_floor_orientation_combination(
                    rooms_data, orientation_combo, panel_width, panel_length, floor_thickness
                )
                
                leftover_area = result['total_leftover_area']
                
                # Track the best combination
                if leftover_area < best_leftover_area:
                    best_leftover_area = leftover_area
                    best_combo = orientation_combo
                    best_result = result
                    
                    combo_str = ', '.join([f"{rooms_data[j]['name']}:{o[0].upper()}" for j, o in enumerate(orientation_combo)])
                    logger.info(f"  [OK] New best found (combo {i+1}/{len(all_combos)}): {combo_str} > Waste: {leftover_area:,.0f} mm²")
            
            # Log the final best combination
            best_combo_str = ', '.join([f"{rooms_data[j]['name']}:{o[0].upper()}" for j, o in enumerate(best_combo)])
            waste_pct = (best_leftover_area / best_result['total_room_area'] * 100) if best_result['total_room_area'] > 0 else 0
            logger.info(f"🎯 FLOOR GLOBAL OPTIMAL FOUND: {best_combo_str} > Project Waste: {waste_pct:.2f}%")
            
            # Calculate waste percentage
            leftover_waste_percentage = (best_leftover_area / best_result['total_room_area'] * 100) if best_result['total_room_area'] > 0 else 0
            
            return {
                'total_panels': best_result['total_panels'],
                'total_waste_area': best_result['total_waste_area'],
                'total_room_area': best_result['total_room_area'],
                'room_results': best_result['room_results'],
                'leftover_area': best_leftover_area,
                'leftover_waste_percentage': leftover_waste_percentage,
                'best_combo': best_combo
            }
        
        else:
            # For large projects (>10 rooms), use greedy heuristic
            logger.info(f"⚡ FLOOR GREEDY HEURISTIC: Using smart greedy for {num_rooms} rooms (too many for exhaustive search)")
            
            total_panels = 0
            total_waste_area = 0.0
            total_room_area = 0.0
            room_results = []
            
            # Create leftover tracker
            strategy_tracker = LeftoverTracker(context='ANALYSIS-ROOM-OPT')
            
            for room_info in rooms_data:
                room_area = room_info['area']
                total_room_area += room_area
                
                # Test both orientations with leftover tracking
                vertical_panels = FloorService._generate_floor_panels_with_orientation(
                    room_info, 'vertical', panel_width, panel_length, strategy_tracker, floor_thickness
                )
                horizontal_panels = FloorService._generate_floor_panels_with_orientation(
                    room_info, 'horizontal', panel_width, panel_length, strategy_tracker, floor_thickness
                )
                
                vertical_waste = FloorService._calculate_room_floor_waste(vertical_panels, room_info, 'vertical')
                horizontal_waste = FloorService._calculate_room_floor_waste(horizontal_panels, room_info, 'horizontal')
                
                # Pick the orientation with less waste (greedy choice)
                if vertical_waste <= horizontal_waste:
                    best_orientation = 'vertical'
                    best_panels = vertical_panels
                    best_waste = vertical_waste
                else:
                    best_orientation = 'horizontal'
                    best_panels = horizontal_panels
                    best_waste = horizontal_waste
                
                total_waste_area += best_waste
                total_panels += len(best_panels)
                
                best_panel_area = sum(panel['width'] * panel['length'] for panel in best_panels)
                
                room_results.append({
                    'room_id': room_info['id'],
                    'room_name': room_info['name'],
                    'orientation': best_orientation,
                    'panels': len(best_panels),
                    'waste_area': best_waste,
                    'waste_percentage': (best_waste / best_panel_area * 100) if best_panel_area > 0 else 0,
                    'area': room_area
                })
            
            leftover_stats = strategy_tracker.get_stats()
            leftover_area = leftover_stats.get('total_leftover_area', 0)
            leftover_waste_percentage = (leftover_area / total_room_area * 100) if total_room_area > 0 else 0
            
            return {
                'total_panels': total_panels,
                'total_waste_area': total_waste_area,
                'total_room_area': total_room_area,
                'room_results': room_results,
                'leftover_area': leftover_area,
                'leftover_waste_percentage': leftover_waste_percentage
            }
    
    @staticmethod
    def generate_floor_plan(project_id, orientation_strategy='auto', panel_width=1150, panel_length='auto', 
                           custom_panel_length=None):
        """Generate floor plan with intelligent panel placement (excluding walls)"""
        try:
            from .models import Project, Room, FloorPlan, FloorPanel
            
            # Get project and rooms
            project = Project.objects.get(id=project_id)
            rooms = Room.objects.filter(project=project)
            
            if not rooms.exists():
                return {'error': 'No rooms found for this project'}
            
            # Drop stored floor panels for rooms that are not panel floors (e.g. user switched slab → no longer generate here, but old rows would still be returned)
            for room in rooms:
                if not hasattr(room, 'floor_type') or room.floor_type not in ['panel', 'Panel']:
                    FloorPanel.objects.filter(room=room).delete()
            
            # Get orientation analysis
            orientation_analysis = FloorService.analyze_floor_orientation_strategies(
                project_id, panel_width, panel_length
            )
            if 'error' in orientation_analysis:
               return {'error': orientation_analysis['error']}

            strategies = orientation_analysis.get('strategies') or []
            # Slab-only (no panel rooms): return success with no panels; slab counts are shown from room data
            if not strategies:
                return {
                    'floor_panels': [],
                    'floor_plans': [],
                    'summary': {
                        'total_panels': 0,
                        'average_waste_percentage': 0,
                        'project_waste_percentage': 0
                    },
                    'strategy_used': 'none',
                    'recommended_strategy': 'horizontal'
                }
            
            # Determine which strategy to use
            if orientation_strategy == 'auto':
                strategy_name = orientation_analysis['recommended_strategy']
            else:
                strategy_name = orientation_strategy
            
            # Find the selected strategy
            selected_strategy = None
            for strategy in strategies:
                if strategy['strategy_name'] == strategy_name:
                    selected_strategy = strategy
                    break
            
            # Handle room_optimal fallback if not available (e.g., only 1 panel floor room)
            if not selected_strategy and strategy_name == 'room_optimal':
                # Fall back to best_orientation or auto
                logger.warning(f"room_optimal not available (need 2+ panel floor rooms), using auto instead")
                strategy_name = orientation_analysis['recommended_strategy']
                for strategy in strategies:
                    if strategy['strategy_name'] == strategy_name:
                        selected_strategy = strategy
                        break
            
            if not selected_strategy:
                return {'error': f'Strategy {strategy_name} not found. Available strategies: {[s["strategy_name"] for s in strategies]}'}
            
            # Generate floor panels for all rooms with leftover tracking
            all_floor_panels = []
            created_plans = []
            project_leftover_tracker = LeftoverTracker(context='GENERATION')  # Mark as actual generation - shared across all rooms
            
            # Build orientation map for room_optimal strategy
            orientation_map = {}
            if selected_strategy['orientation_type'] == 'room_optimal' and 'room_results' in selected_strategy:
                # Extract orientation for each room from room_optimal results
                for room_result in selected_strategy['room_results']:
                    orientation_map[room_result['room_id']] = room_result['orientation']
            
            for room in rooms:
                if not room.room_points or len(room.room_points) < 3:
                    continue
                
                # Check floor type - only generate floor plans for panel floors
                if not hasattr(room, 'floor_type') or room.floor_type not in ['panel', 'Panel']:
                    continue
                
                
                # Get room's floor bounding box (excluding walls)
                bounding_box = FloorService._calculate_room_floor_bounding_box(room)
                if not bounding_box:
                    continue
                
                # Get floor thickness from room
                floor_thickness = float(room.floor_thickness) if hasattr(room, 'floor_thickness') and room.floor_thickness else 20.0
                
                # Determine orientation for this room
                if selected_strategy['orientation_type'] == 'horizontal':
                    orientation = 'horizontal'
                elif selected_strategy['orientation_type'] == 'vertical':
                    orientation = 'vertical'
                elif selected_strategy['orientation_type'] == 'room_optimal':
                    # Use the optimal orientation determined by global optimization
                    orientation = orientation_map.get(room.id, 'horizontal')
                elif selected_strategy['orientation_type'] == 'best':
                    # Use best_orientation method (old mixed_optimal)
                    room_panels = FloorService._generate_best_orientation_floor_panels(
                        bounding_box, room.room_points, panel_width, panel_length,
                        project.wall_thickness, project_leftover_tracker, floor_thickness, room=room
                    )
                    orientation = None  # Already generated
                else:
                    orientation = 'horizontal'  # Default fallback
                
                # Generate panels if not already generated
                if orientation:
                    room_panels = FloorService._generate_floor_panels(
                        bounding_box, room.room_points, orientation, panel_width, panel_length,
                        project.wall_thickness, project_leftover_tracker, floor_thickness, room=room
                    )
                    
                # Add room info to panels
                for panel in room_panels:
                    panel['room_id'] = room.id
                    panel['room_name'] = room.room_name
                
                all_floor_panels.extend(room_panels)
                
                # Create or update floor plan
                floor_plan, created = FloorPlan.objects.get_or_create(
                    room=room,
                    defaults={
                        'generation_method': 'automatic',
                        'orientation_strategy': strategy_name,
                        'panel_width': panel_width,
                        'panel_length': panel_length,
                        'custom_panel_length': custom_panel_length,
                    }
                )
                
                if not created:
                    # Update existing plan
                    floor_plan.orientation_strategy = strategy_name
                    floor_plan.panel_width = panel_width
                    floor_plan.panel_length = panel_length
                    floor_plan.custom_panel_length = custom_panel_length
                    floor_plan.save()
                
                # Clear existing floor panels and create new ones
                FloorPanel.objects.filter(room=room).delete()
                
                # Create floor panel objects
                created_panels = []
                for panel_data in room_panels:
                    # Validate panel data
                    if not all(key in panel_data for key in ['panel_id', 'start_x', 'start_y', 'end_x', 'end_y', 'width', 'length']):
                       continue
                    
                    try:
                        panel = FloorPanel.objects.create(
                            room=room,
                            panel_id=panel_data['panel_id'],
                            start_x=panel_data['start_x'],
                            start_y=panel_data['start_y'],
                            end_x=panel_data['end_x'],
                            end_y=panel_data['end_y'],
                            width=panel_data['width'],
                            length=panel_data['length'],
                            thickness=floor_thickness,  # Use actual floor thickness, not hardcoded!
                            material_type='standard',
                            is_cut_panel=panel_data.get('is_cut', False),
                            cut_notes=panel_data.get('cut_notes', ''),
                            shape_data=panel_data.get('shape_points')
                        )
                        created_panels.append(panel)
                    except Exception as e:
                        continue
                
                
                # Update statistics with leftover tracker
                try:
                    floor_plan.update_statistics(project_leftover_tracker)
                    
                    # Refresh the floor_plan object to get updated statistics
                    floor_plan.refresh_from_db()
                    
                    
                    # Ensure total_area is not null
                    if floor_plan.total_area is None:
                        floor_plan.total_area = 0.0
                        floor_plan.save()
                        
                except Exception as e:
                    # Set default values if statistics update fails
                    floor_plan.total_area = 0.0
                    floor_plan.total_panels = len(room_panels)
                    floor_plan.full_panels = len([p for p in room_panels if not p.get('is_cut', False)])
                    floor_plan.cut_panels = len([p for p in room_panels if p.get('is_cut', False)])
                    floor_plan.waste_percentage = 0.0
                    floor_plan.save()
                
                # Add to created plans
                created_plans.append({
                    'id': floor_plan.id,
                    'room_id': floor_plan.room.id,
                    'room_name': floor_plan.room.room_name,
                    'generation_method': floor_plan.generation_method,
                    'total_area': floor_plan.total_area,
                    'total_panels': floor_plan.total_panels,
                    'full_panels': floor_plan.full_panels,
                    'cut_panels': floor_plan.cut_panels,
                    'waste_percentage': floor_plan.waste_percentage,
                    'orientation_strategy': floor_plan.orientation_strategy,
                    'panel_width': floor_plan.panel_width,
                    'panel_length': floor_plan.panel_length,
                    'custom_panel_length': floor_plan.custom_panel_length,
                    'point_count': bounding_box.get('point_count', 0),  # Add point count
                    'created_at': floor_plan.created_at.isoformat() if floor_plan.created_at else None,
                    'updated_at': floor_plan.updated_at.isoformat() if floor_plan.updated_at else None
                })
                
            # Calculate project-wide waste percentage using leftover area
            # Formula: waste% = Leftover Area / Total Room Area × 100%
            leftover_stats = project_leftover_tracker.get_stats()
            leftover_area = leftover_stats.get('total_leftover_area', 0)
            
            # Calculate total room area for all rooms with floor panels
            total_room_area = 0
            for room in rooms:
                if room.room_points and len(room.room_points) >= 3:
                    # Check if room has panel floor
                    if hasattr(room, 'floor_type') and room.floor_type in ['panel', 'Panel']:
                        # Calculate room area using Shoelace formula
                        area = 0
                        for i in range(len(room.room_points)):
                            j = (i + 1) % len(room.room_points)
                            area += room.room_points[i]['x'] * room.room_points[j]['y']
                            area -= room.room_points[j]['x'] * room.room_points[i]['y']
                        room_area = abs(area) / 2
                        total_room_area += room_area
            
            if total_room_area > 0 and leftover_area > 0:
                project_waste_percentage = (leftover_area / total_room_area) * 100
                print(f"🎯 [PROJECT] Floor Plan Project-wide waste calculation:")
                print(f"🎯 [PROJECT] Total Room Area: {total_room_area:,.0f} mm²")
                print(f"🎯 [PROJECT] Total Leftover Area: {leftover_area:,.0f} mm²")
                print(f"🎯 [PROJECT] Project Waste Percentage: {project_waste_percentage:.1f}%")
            else:
                project_waste_percentage = 0.0
                print(f"⚠️ [PROJECT] Cannot calculate floor plan project waste: room_area={total_room_area}, leftover_area={leftover_area}")
            
            # Get all actual FloorPanel objects from the database
            from .serializers import FloorPanelSerializer
            
            # Collect all FloorPanel objects for the project
            actual_floor_panels = []
            for room in rooms:
                room_panels = FloorPanel.objects.filter(room=room)
                for panel in room_panels:
                    # Serialize each panel to get the proper format
                    panel_data = FloorPanelSerializer(panel).data
                    print(f"🔍 Panel {panel.panel_id}: {panel_data}")
                    actual_floor_panels.append(panel_data)
            
           
            return {
                'project_id': project_id,
                'strategy_used': strategy_name,
                'recommended_strategy': orientation_analysis.get('recommended_strategy', strategy_name),  # Include recommended strategy
                'strategy_details': selected_strategy,
                'floor_panels': actual_floor_panels,  # Return actual FloorPanel objects
                'floor_plans': created_plans,
                'leftover_stats': leftover_stats,  # Include leftover reuse statistics
                'summary': {
                    'total_panels': len(actual_floor_panels),
                    'total_rooms': len(created_plans),
                    'average_waste_percentage': sum(p['waste_percentage'] for p in created_plans) / len(created_plans) if created_plans else 0,
                    'project_waste_percentage': project_waste_percentage,  # Add project-wide waste percentage
                    'recommended_strategy': orientation_analysis.get('recommended_strategy', strategy_name),  # Add to summary too
                    'leftovers_created': leftover_stats['leftovers_created'],
                    'leftovers_reused': leftover_stats['leftovers_reused'],
                    'full_panels_saved': leftover_stats['full_panels_saved']
                }
            }
            
        except Project.DoesNotExist:
            return {'error': 'Project not found'}
        except Exception as e:
            return {'error': f'Floor plan generation failed: {str(e)}'}

class CeilingService:
    """Service for managing ceiling plans and automatic panel generation with height-based grouping"""
    
    # Panel dimensions - now configurable via user input
    DEFAULT_PANEL_WIDTH = 1150  # Default panel width in mm
    DEFAULT_PANEL_LENGTH = 6000  # Default panel length in mm (user may switch to auto/custom)
    DEFAULT_WALL_THICKNESS = 150  # Default wall thickness in mm

    @staticmethod
    def _resolve_ceiling_panel_settings(room=None, room_config=None):
        """Resolve inner/outer face settings used for leftover identity matching.

        The room definition is the source of truth. A generate request or an
        older panel is only used when the room has no face settings.
        """
        from .models import CeilingPanel

        if room is not None and getattr(room, 'inner_face_material', None) and getattr(room, 'outer_face_material', None):
            return _normalize_ceiling_panel_settings({
                'inner_face_material': room.inner_face_material,
                'inner_face_thickness': room.inner_face_thickness,
                'outer_face_material': room.outer_face_material,
                'outer_face_thickness': room.outer_face_thickness,
            })

        inner_mat = None
        inner_thk = None
        outer_mat = None
        outer_thk = None

        if room_config:
            inner_mat = room_config.get('inner_face_material')
            inner_thk = room_config.get('inner_face_thickness')
            outer_mat = room_config.get('outer_face_material')
            outer_thk = room_config.get('outer_face_thickness')

        if room is not None and (
            inner_mat is None or outer_mat is None or inner_thk is None or outer_thk is None
        ):
            existing_panel = CeilingPanel.objects.filter(room=room).first()
            if existing_panel:
                if inner_mat is None:
                    inner_mat = getattr(existing_panel, 'inner_face_material', None)
                if inner_thk is None:
                    inner_thk = getattr(existing_panel, 'inner_face_thickness', None)
                if outer_mat is None:
                    outer_mat = getattr(existing_panel, 'outer_face_material', None)
                if outer_thk is None:
                    outer_thk = getattr(existing_panel, 'outer_face_thickness', None)

        if room is not None:
            if inner_mat is None:
                inner_mat = getattr(room, 'inner_face_material', None)
            if inner_thk is None:
                inner_thk = getattr(room, 'inner_face_thickness', None)
            if outer_mat is None:
                outer_mat = getattr(room, 'outer_face_material', None)
            if outer_thk is None:
                outer_thk = getattr(room, 'outer_face_thickness', None)

        return _normalize_ceiling_panel_settings({
            'inner_face_material': inner_mat,
            'inner_face_thickness': inner_thk,
            'outer_face_material': outer_mat,
            'outer_face_thickness': outer_thk,
        })
    
    @staticmethod
    def get_cut_l_default_horizontal_extension(wall_thickness):
        """Get default horizontal extension for Cut L joint based on wall thickness
        
        Args:
            wall_thickness: Wall thickness in mm
            
        Returns:
            Default horizontal extension in mm
        """
        if wall_thickness >= 200:
            return 125.0
        elif wall_thickness >= 150:
            return 100.0
        elif wall_thickness >= 125:
            return 75.0
        elif wall_thickness >= 100:
            return 75.0
        elif wall_thickness >= 75:
            return 50.0
        else:
            # For walls thinner than 75mm, use 50mm as default
            return 50.0
    
    @staticmethod
    def get_cut_l_horizontal_extension(wall):
        """Get horizontal extension for Cut L joint for a wall
        
        Returns the custom value if set, otherwise calculates default based on wall thickness.
        
        Args:
            wall: Wall model instance
            
        Returns:
            Horizontal extension in mm
        """
        if wall.ceiling_cut_l_horizontal_extension is not None:
            return wall.ceiling_cut_l_horizontal_extension
        return CeilingService.get_cut_l_default_horizontal_extension(wall.thickness)

    @staticmethod
    def get_cut_l_offset_distance(wall):
        """Return effective inward offset distance for Cut L in mm.

        Legacy behavior: use configured horizontal extension directly as cut depth.
        """
        horizontal_extension = CeilingService.get_cut_l_horizontal_extension(wall)
        return max(0.0, float(horizontal_extension))
    
    @staticmethod
    def calculate_ceiling_area_reduction_for_room(room, ceiling_thickness):
        """Calculate total ceiling area reduction for a room due to Cut L joints
        
        Args:
            room: Room model instance
            ceiling_thickness: Ceiling thickness in mm
            
        Returns:
            Total area reduction in square mm
        """
        total_reduction = 0.0
        
        # Get all walls for this room
        walls = room.walls.all()
        
        for wall in walls:
            # Only calculate reduction for Cut L joints
            if wall.ceiling_joint_type == 'cut_l':
                # Get horizontal extension (custom or default)
                horizontal_extension = CeilingService.get_cut_l_horizontal_extension(wall)
                
                # Calculate wall length
                wall_length = ((wall.end_x - wall.start_x) ** 2 + (wall.end_y - wall.start_y) ** 2) ** 0.5
                
                # Calculate reduction: cut_depth × wall_length
                cut_depth = CeilingService.get_cut_l_offset_distance(wall)
                reduction = cut_depth * wall_length
                total_reduction += reduction
                
                logger.debug(f"Wall {wall.id}: Cut L reduction = {cut_depth} × {wall_length} = {reduction}mm²")
        
        return total_reduction
    
    @staticmethod
    def calculate_cut_l_wall_offsets(room):
        """Calculate the offset for each wall with Cut L joints
        
        Returns a dict mapping wall_id to offset value (effective cut depth)
        Only includes walls with Cut L joints.
        
        Args:
            room: Room model instance
            
        Returns:
            Dict of {wall_id: offset_mm}
        """
        offsets = {}
        walls = room.walls.all()
        
        for wall in walls:
            if wall.ceiling_joint_type == 'cut_l':
                horizontal_extension = CeilingService.get_cut_l_horizontal_extension(wall)
                offset = CeilingService.get_cut_l_offset_distance(wall)
                offsets[wall.id] = offset
                logger.debug(f"Wall {wall.id}: Cut L offset = {horizontal_extension}mm")
        
        return offsets
    
    @staticmethod
    def adjust_bounding_box_for_cut_l(bounding_box, room, room_points, tolerance=1.0):
        """
        Fixed: Uses max/min logic to prevent double-counting offsets when multiple walls 
        touch the same boundary.
        """
        # Get wall offsets for Cut L joints
        wall_offsets = CeilingService.calculate_cut_l_wall_offsets(room)
        
        if not wall_offsets:
            return bounding_box.copy()
        
        walls = room.walls.all()
        
        # Initialize with copy
        adjusted_box = bounding_box.copy()
        
        for wall in walls:
            if wall.id not in wall_offsets:
                continue
            
            offset = wall_offsets[wall.id]
            
            # --- LEFT BOUNDARY (min_x) ---
            # Use MAX to ensure we push the boundary inward, but don't double-add
            if abs(wall.start_x - bounding_box['min_x']) < tolerance and abs(wall.end_x - bounding_box['min_x']) < tolerance:
                adjusted_box['min_x'] = max(adjusted_box['min_x'], bounding_box['min_x'] + offset)
            
            # --- RIGHT BOUNDARY (max_x) ---
            # Use MIN to ensure we pull the boundary inward
            elif abs(wall.start_x - bounding_box['max_x']) < tolerance and abs(wall.end_x - bounding_box['max_x']) < tolerance:
                adjusted_box['max_x'] = min(adjusted_box['max_x'], bounding_box['max_x'] - offset)
            
            # Y-side mapping for plan view:
            # Keep top/bottom aligned with the 2D ceiling plan's visual orientation.
            elif abs(wall.start_y - bounding_box['min_y']) < tolerance and abs(wall.end_y - bounding_box['min_y']) < tolerance:
                adjusted_box['max_y'] = min(adjusted_box['max_y'], bounding_box['max_y'] - offset)
            
            elif abs(wall.start_y - bounding_box['max_y']) < tolerance and abs(wall.end_y - bounding_box['max_y']) < tolerance:
                adjusted_box['min_y'] = max(adjusted_box['min_y'], bounding_box['min_y'] + offset)
            
            # --- SPANNING / TOUCHING WALLS ---
            else:
                # Check Start Point
                if abs(wall.start_x - bounding_box['min_x']) < tolerance:
                    adjusted_box['min_x'] = max(adjusted_box['min_x'], bounding_box['min_x'] + offset)
                elif abs(wall.start_x - bounding_box['max_x']) < tolerance:
                    adjusted_box['max_x'] = min(adjusted_box['max_x'], bounding_box['max_x'] - offset)
                elif abs(wall.start_y - bounding_box['min_y']) < tolerance:
                    adjusted_box['max_y'] = min(adjusted_box['max_y'], bounding_box['max_y'] - offset)
                elif abs(wall.start_y - bounding_box['max_y']) < tolerance:
                    adjusted_box['min_y'] = max(adjusted_box['min_y'], bounding_box['min_y'] + offset)
                
                # Check End Point
                if abs(wall.end_x - bounding_box['min_x']) < tolerance:
                    adjusted_box['min_x'] = max(adjusted_box['min_x'], bounding_box['min_x'] + offset)
                elif abs(wall.end_x - bounding_box['max_x']) < tolerance:
                    adjusted_box['max_x'] = min(adjusted_box['max_x'], bounding_box['max_x'] - offset)
                elif abs(wall.end_y - bounding_box['min_y']) < tolerance:
                    adjusted_box['max_y'] = min(adjusted_box['max_y'], bounding_box['max_y'] - offset)
                elif abs(wall.end_y - bounding_box['max_y']) < tolerance:
                    adjusted_box['min_y'] = max(adjusted_box['min_y'], bounding_box['min_y'] + offset)
        
        # Recalculate dimensions
        adjusted_box['width'] = adjusted_box['max_x'] - adjusted_box['min_x']
        adjusted_box['height'] = adjusted_box['max_y'] - adjusted_box['min_y']
        
        return adjusted_box
    
    @staticmethod
    def adjust_room_points_for_cut_l_offset(room_points, room, adjusted_bounding_box, original_bounding_box, tolerance=1.0):
        """Adjust room_points to match the adjusted bounding box for Cut L offsets
        
        This adjusts points that lie on boundaries to match the adjusted bounding box.
        For rectangular rooms, this directly offsets boundary points.
        
        Args:
            room_points: Original room boundary points
            room: Room model instance
            adjusted_bounding_box: Bounding box after Cut L adjustments
            original_bounding_box: Original bounding box
            tolerance: Tolerance for determining if a point is on a boundary
            
        Returns:
            Adjusted room_points that match the adjusted bounding box
        """
        # Check if bounding box was actually adjusted
        if (abs(adjusted_bounding_box['min_x'] - original_bounding_box['min_x']) < 0.1 and
            abs(adjusted_bounding_box['max_x'] - original_bounding_box['max_x']) < 0.1 and
            abs(adjusted_bounding_box['min_y'] - original_bounding_box['min_y']) < 0.1 and
            abs(adjusted_bounding_box['max_y'] - original_bounding_box['max_y']) < 0.1):
            # No adjustment, return original points
            return room_points
        
        # Calculate boundary offsets
        offset_min_x = adjusted_bounding_box['min_x'] - original_bounding_box['min_x']
        offset_max_x = adjusted_bounding_box['max_x'] - original_bounding_box['max_x']
        offset_min_y = adjusted_bounding_box['min_y'] - original_bounding_box['min_y']
        offset_max_y = adjusted_bounding_box['max_y'] - original_bounding_box['max_y']
        
        # Adjust each point based on which boundary it's on
        adjusted_points = []
        for point in room_points:
            # Convert to dict if needed
            if not isinstance(point, dict):
                if hasattr(point, 'x'):
                    p = {'x': point.x, 'y': point.y}
                else:
                    p = {'x': point[0], 'y': point[1]}
            else:
                p = point.copy()
            
            adjusted_x = p['x']
            adjusted_y = p['y']
            
            # Adjust x coordinate if on left or right boundary
            if abs(p['x'] - original_bounding_box['min_x']) < tolerance:
                adjusted_x = adjusted_bounding_box['min_x']
            elif abs(p['x'] - original_bounding_box['max_x']) < tolerance:
                adjusted_x = adjusted_bounding_box['max_x']
            
            # Adjust y coordinate if on bottom or top boundary
            if abs(p['y'] - original_bounding_box['min_y']) < tolerance:
                adjusted_y = adjusted_bounding_box['min_y']
            elif abs(p['y'] - original_bounding_box['max_y']) < tolerance:
                adjusted_y = adjusted_bounding_box['max_y']
            
            adjusted_points.append({'x': adjusted_x, 'y': adjusted_y})
        
        logger.debug(f"Adjusted {len(adjusted_points)} room points for Cut L offsets "
                    f"(offsets: x=[{offset_min_x:.1f}, {offset_max_x:.1f}], y=[{offset_min_y:.1f}, {offset_max_y:.1f}])")
        return adjusted_points
    
    @staticmethod
    def adjust_room_points_for_cut_l(room_points, room, ceiling_thickness):
        """Adjust room_points to account for Cut L ceiling area reduction
        
        This creates a slightly smaller effective ceiling area by offsetting walls inward.
        Note: This is a simplified approach - for complex shapes, the reduction is applied
        proportionally rather than geometrically modifying each point.
        
        Args:
            room_points: List of room boundary points
            room: Room model instance
            ceiling_thickness: Ceiling thickness in mm
            
        Returns:
            Adjusted room_points (or original if no Cut L joints)
        """
        # Calculate total reduction
        total_reduction = CeilingService.calculate_ceiling_area_reduction_for_room(room, ceiling_thickness)
        
        if total_reduction <= 0:
            return room_points
        
        # Calculate original room area
        original_area = CeilingService._calculate_room_area(room_points)
        
        if original_area <= 0:
            return room_points
        
        # Calculate reduction factor (how much to shrink the area)
        # We'll apply this by slightly offsetting points inward
        # For simplicity, we'll use a uniform offset based on perimeter
        # More accurate would be to offset each wall segment inward, but that's complex
        
        # Calculate perimeter to estimate average offset needed
        perimeter = 0.0
        n = len(room_points)
        for i in range(n):
            j = (i + 1) % n
            dx = room_points[j]['x'] - room_points[i]['x']
            dy = room_points[j]['y'] - room_points[i]['y']
            perimeter += (dx ** 2 + dy ** 2) ** 0.5
        
        if perimeter <= 0:
            return room_points
        
        # Estimate average offset needed (simplified calculation)
        # Area reduction ≈ perimeter × average_offset
        # So: average_offset ≈ area_reduction / perimeter
        average_offset = total_reduction / perimeter
        
        # For now, return original points - the area reduction will be applied
        # during panel generation by using a reduced effective area
        # This is safer than modifying geometry which could cause issues
        return room_points
    
    @staticmethod
    def apply_aa11_wall_height_adjustment(wall, room):
        """Apply AA11 wall height adjustment: wall_height = room_height - ceiling_thickness
        
        Args:
            wall: Wall model instance
            room: Room model instance (must have height set)
            
        Returns:
            True if adjustment was made, False otherwise
        """
        if wall.ceiling_joint_type != 'AA11':
            return False
        
        if not room.height or room.height <= 0:
            return False
        
        # Get ceiling thickness from room or use default
        ceiling_thickness = float(room.ceiling_thickness) if hasattr(room, 'ceiling_thickness') and room.ceiling_thickness else 150.0
        
        # Calculate new wall height
        new_height = room.height - ceiling_thickness
        
        if new_height <= 0:
            logger.warning(f"Cannot adjust wall {wall.id} height: room height {room.height}mm - ceiling thickness {ceiling_thickness}mm = {new_height}mm (must be > 0)")
            return False
        
        # Only update if different
        if abs(wall.height - new_height) > 0.1:  # Allow small floating point differences
            logger.debug(f"Adjusting wall {wall.id} height for AA11: {wall.height}mm -> {new_height}mm (room height {room.height}mm - ceiling {ceiling_thickness}mm)")
            wall.height = new_height
            wall.save()
            return True
        
        return False
    
    @staticmethod
    def auto_lower_internal_walls_for_merged_zone(zone, ceiling_thickness):
        """Automatically lower internal/shared walls in a merged zone by ceiling thickness
        
        Internal walls (walls shared by 2+ rooms in the zone) are always AA11
        and must be lowered by ceiling thickness.
        
        Args:
            zone: CeilingZone model instance
            ceiling_thickness: Ceiling thickness in mm
            
        Returns:
            Number of walls adjusted
        """
        from .models import Wall
        from django.db.models import Count
        
        # Get all rooms in the zone
        zone_rooms = list(zone.rooms.all())
        zone_room_ids = {room.id for room in zone_rooms}
        
        if len(zone_room_ids) < 2:
            return 0  # Not a merged zone
        
        # Find internal walls (walls shared by 2+ rooms in this zone)
        internal_walls = (Wall.objects
                         .filter(rooms__in=zone_rooms)
                         .annotate(shared_count=Count('rooms'))
                         .filter(shared_count__gte=2)
                         .distinct())
        
        adjusted_count = 0
        for wall in internal_walls:
            # Check if wall is only shared by rooms in this zone (internal wall)
            wall_room_ids = {room.id for room in wall.rooms.all()}
            if wall_room_ids.issubset(zone_room_ids):
                # This is an internal wall - lower it by ceiling thickness
                new_height = wall.height - ceiling_thickness
                
                if new_height <= 0:
                    logger.warning(f"Cannot lower internal wall {wall.id}: height {wall.height}mm - ceiling {ceiling_thickness}mm = {new_height}mm (must be > 0)")
                    continue
                
                if abs(wall.height - new_height) > 0.1:
                    logger.info(f"Lowering internal wall {wall.id} for merged zone: {wall.height}mm -> {new_height}mm")
                    wall.height = new_height
                    wall.save()
                    adjusted_count += 1
        
        return adjusted_count
    
    @staticmethod
    def generate_ceiling_plan(room_id):
        """Automatically generate a complete ceiling plan for a room
        
        Args:
            room_id: ID of the room
        """
        from .models import Room, CeilingPlan, CeilingPanel
        import logging
        
        logger = logging.getLogger(__name__)
        logger.debug(f"Generating ceiling plan for room {room_id}")
        
        try:
            room = Room.objects.get(id=room_id)
            logger.debug(f"Found room: {room.room_name}")

            if getattr(room, 'exclude_from_ceiling', False):
                raise ValueError(f'Room "{room.room_name}" is marked as not requiring a ceiling.')
            
            # Ensure room boundary points are up-to-date with current wall positions
            from .services import RoomService
            RoomService.recalculate_room_boundary_from_walls(room_id)
            
            # Refresh room data to get updated room_points
            room.refresh_from_db()
            
            # Also refresh from database to ensure we have the latest data
            room = Room.objects.get(id=room_id)
            
            # Check if room has valid points
            if not room.room_points or len(room.room_points) < 3:
                raise ValueError('Room must have at least 3 boundary points')
            
            # Calculate room bounding box
            bounding_box = CeilingService._calculate_room_bounding_box(room.room_points)
            logger.debug(f"Room bounding box: {bounding_box}")
            
            # Create leftover tracker for this ceiling plan
            ceiling_leftover_tracker = LeftoverTracker(context='GENERATION')
            ceiling_thickness = float(room.ceiling_thickness) if hasattr(room, 'ceiling_thickness') and room.ceiling_thickness else 20.0
            
            # Generate optimal panel layout with leftover tracking
            # Note: _generate_panel_layout calls _generate_shape_aware_panels internally
            panels = CeilingService._generate_panel_layout(bounding_box, room.room_points, 1150, 'auto', ceiling_leftover_tracker, ceiling_thickness)
            logger.debug(f"Generated {len(panels)} panels")
            
            # Calculate total area from room points
            total_area = CeilingService._calculate_room_area(room.room_points)
            
            # Determine orientation strategy
            orientation_strategy = 'auto'
            if panels:
                first_panel = panels[0]
                if first_panel.get('width', 0) > first_panel.get('length', 0):
                    orientation_strategy = 'all_horizontal'
                else:
                    orientation_strategy = 'all_vertical'
            
            # Create or update ceiling plan
            ceiling_plan, created = CeilingPlan.objects.get_or_create(
                room=room,
                defaults={
                    'generation_method': 'automatic',
                    'total_area': total_area,
                    'total_panels': len(panels),
                    'full_panels': len([p for p in panels if not p['is_cut']]),
                    'cut_panels': len([p for p in panels if p['is_cut']]),
                    'ceiling_thickness': ceiling_thickness,
                    'orientation_strategy': orientation_strategy,
                    'panel_width': 1150,
                    'panel_length': 'auto'
                }
            )
            
            if not created:
                ceiling_plan.generation_method = 'automatic'
                ceiling_plan.total_panels = len(panels)
                ceiling_plan.full_panels = len([p for p in panels if not p['is_cut']])
                ceiling_plan.cut_panels = len([p for p in panels if p['is_cut']])
                ceiling_plan.ceiling_thickness = ceiling_thickness
                ceiling_plan.orientation_strategy = orientation_strategy
                ceiling_plan.panel_width = 1150
                ceiling_plan.panel_length = 'auto'
                ceiling_plan.save()
            
            # Clear existing panels and create new ones
            CeilingPanel.objects.filter(room=room).delete()
            
            # Create panel objects
            created_panels = []
            for p_data in panels:
                # Ensure we are accessing the dict keys correctly
                panel = CeilingPanel.objects.create(
                    room=room,
                    panel_id=p_data.get('panel_id', f"CP_{room.id}_{len(created_panels)+1:03d}"),
                    start_x=p_data['start_x'],
                    start_y=p_data['start_y'],
                    end_x=p_data['end_x'],
                    end_y=p_data['end_y'],
                    width=p_data['width'],
                    length=p_data['length'],
                    thickness=ceiling_thickness,
                    is_cut_panel=p_data.get('is_cut', False),
                    cut_notes=p_data.get('cut_notes', ''),
                    shape_data=p_data.get('shape_points', []) # Save to model field
                )
                created_panels.append(panel)
            
            # Update ceiling plan statistics with leftover tracker
            ceiling_plan.update_statistics(ceiling_leftover_tracker)
            logger.info(f"Created ceiling plan for room {room_id} with {len(created_panels)} panels")
            
            return ceiling_plan
            
        except Room.DoesNotExist:
            logger.error(f"Room {room_id} not found")
            return None
        except Exception as e:
            logger.error(f"Error generating ceiling plan: {str(e)}")
            return None
            
        except Room.DoesNotExist:
            logger.error(f"Room with ID {room_id} not found")
            raise ValueError('Room not found')
        except Exception as e:
            logger.error(f"Error generating ceiling plan: {str(e)}")
            raise e
    
    @staticmethod
    def create_ceiling_zone(project_id, room_ids, generation_settings):
        """Create a merged ceiling zone across multiple rooms with shared configuration"""
        from .models import Project, Room, CeilingZone, CeilingPanel, CeilingPlan, Wall

        if not Polygon or not unary_union:
            raise ValueError('Shapely is required to merge ceiling zones but is not available on the server.')

        if not room_ids or len(room_ids) < 2:
            raise ValueError('Select at least two rooms to create a merged ceiling zone.')

        try:
            project = Project.objects.get(id=project_id)
        except Project.DoesNotExist:
            raise ValueError('Project not found')

        rooms = list(Room.objects.filter(project_id=project_id, id__in=room_ids))
        if len(rooms) != len(set(room_ids)):
            raise ValueError('One or more rooms are invalid or do not belong to the project.')

        if CeilingZone.objects.filter(rooms__in=rooms).exists():
            raise ValueError('One or more selected rooms already belong to an existing ceiling zone. Unmerge them first.')

        # Ensure all rooms have valid geometry and consistent height
        shared_top_elevation = None
        room_heights = []
        room_polygons = []
        for room in rooms:
            if getattr(room, 'exclude_from_ceiling', False):
                raise ValueError(f'Room "{room.room_name}" is marked as not requiring a ceiling and cannot be merged.')
            points = room.room_points or []
            if len(points) < 3:
                raise ValueError(f'Room "{room.room_name}" does not have a valid boundary and cannot be merged.')

            polygon = Polygon([(point['x'], point['y']) for point in points])
            if not polygon.is_valid:
                polygon = polygon.buffer(0)
            room_polygons.append(polygon)

            current_height = room.height or project.height
            if current_height is None:
                raise ValueError(f'Room "{room.room_name}" does not have a height defined.')
            base_elevation = room.base_elevation_mm or 0
            current_top = base_elevation + current_height
            if shared_top_elevation is None:
                shared_top_elevation = current_top
            elif abs(shared_top_elevation - current_top) > 0.1:
                raise ValueError('All selected rooms must share the same top elevation to merge.')

            room_heights.append(current_height)

        room_thicknesses = []
        for room in rooms:
            try:
                thickness = float(getattr(room, 'ceiling_thickness', 0) or 0)
            except (TypeError, ValueError):
                thickness = 0
            if thickness > 0:
                room_thicknesses.append(thickness)
        unique_thicknesses = {round(value, 3) for value in room_thicknesses}
        if len(unique_thicknesses) > 1:
            raise ValueError(
                'Selected rooms must use the same ceiling thickness. Set it on each room before merging.'
            )
        if len(unique_thicknesses) == 1:
            ceiling_thickness = room_thicknesses[0]
        else:
            ceiling_thickness = float(generation_settings.get('ceiling_thickness', 150))
        orientation_strategy = generation_settings.get('orientation_strategy', 'auto')
        panel_width = float(generation_settings.get('panel_width', CeilingService.DEFAULT_PANEL_WIDTH))
        panel_length = generation_settings.get('panel_length', CeilingService.DEFAULT_PANEL_LENGTH)
        custom_panel_length = generation_settings.get('custom_panel_length')
        support_type = generation_settings.get('support_type', 'nylon')
        support_config = generation_settings.get('support_config', {})

        effective_room_height = min(room_heights) if room_heights else None
        if effective_room_height is None:
            raise ValueError('Failed to determine room heights for the selected rooms.')

        clearance_limit = effective_room_height - ceiling_thickness
        if clearance_limit <= 0:
            raise ValueError('Ceiling thickness is greater than or equal to room height; cannot merge rooms.')

        # Validate interior shared walls meet clearance (room height - ceiling thickness).
        # Only walls that sit UNDER the merged ceiling need this — perimeter walls that
        # form the outer outline of the selection (e.g. a long back wall shared by several
        # adjacent rooms) are not "between" rooms and must not block the merge.
        shared_walls = (Wall.objects
                        .filter(rooms__in=rooms)
                        .annotate(shared_count=Count('rooms'))
                        .filter(shared_count__gte=2)
                        .distinct())

        merged_for_clearance = unary_union(room_polygons)
        merged_boundary = getattr(merged_for_clearance, 'boundary', None)

        for wall in shared_walls:
            if not wall.height or wall.height <= clearance_limit:
                continue
            # Skip walls that lie on/near the merged outline (perimeter), not under the span.
            if merged_boundary is not None and LineString is not None:
                try:
                    wall_line = LineString([
                        (float(wall.start_x), float(wall.start_y)),
                        (float(wall.end_x), float(wall.end_y)),
                    ])
                except Exception:
                    wall_line = None
                edge_tol = max(80.0, (float(wall.thickness) or 0.0) + 20.0)
                if wall_line is not None and merged_boundary.distance(wall_line) <= edge_tol:
                    continue
            raise ValueError(
                f'Wall {wall.id} between selected rooms exceeds the clearance limit '
                f'({wall.height}mm > {clearance_limit}mm).'
            )

        # Ensure selected rooms form a contiguous area
        if not CeilingService._rooms_form_contiguous_area(rooms):
            raise ValueError('Selected rooms must form a contiguous area to merge the ceiling.')

        merged_polygon = unary_union(room_polygons)
        if merged_polygon.geom_type != 'Polygon':
            raise ValueError('Selected rooms must result in a single continuous polygon. Please review the selection.')

        outline_points = CeilingService._polygon_to_point_list(merged_polygon)
        bounding_box = CeilingService._calculate_polygon_bounds(merged_polygon)
        zone_area = float(merged_polygon.area)

        # Determine orientation strategy
        panels_result = CeilingService._generate_zone_panels(
            outline_points,
            bounding_box,
            orientation_strategy,
            panel_width,
            panel_length,
            custom_panel_length,
            ceiling_thickness
        )

        panels = panels_result['panels']
        orientation_used = panels_result['strategy_name']
        orientation_raw = panels_result['orientation']
        leftover_stats = panels_result['leftover_stats']
        waste_area = panels_result['waste_area']
        waste_percentage = (waste_area / panels_result['total_panel_area'] * 100) if panels_result['total_panel_area'] > 0 else 0.0

        # Clear previous per-room ceiling data
        CeilingPanel.objects.filter(room__in=rooms).delete()
        CeilingPlan.objects.filter(room__in=rooms).delete()

        # Create zone and associated plan
        zone = CeilingZone.objects.create(
            project=project,
            ceiling_thickness=ceiling_thickness,
            orientation_strategy=orientation_used,
            panel_width=panel_width,
            panel_length=panel_length,
            custom_panel_length=custom_panel_length,
            support_type=support_type,
            support_config=support_config,
            outline_points=outline_points,
            total_area=zone_area,
            total_panels=len(panels),
            full_panels=len([p for p in panels if not p.get('is_cut')]),
            cut_panels=len([p for p in panels if p.get('is_cut')]),
            waste_percentage=waste_percentage,
        )
        zone.rooms.set(rooms)
        
        # Auto-lower internal walls for merged zone (internal walls are always AA11)
        adjusted_walls = CeilingService.auto_lower_internal_walls_for_merged_zone(zone, ceiling_thickness)
        if adjusted_walls > 0:
            logger.info(f"Auto-lowered {adjusted_walls} internal wall(s) for merged zone {zone.id}")

        zone_plan = CeilingPlan.objects.create(
            zone=zone,
            generation_method='zone_merge',
            total_area=zone_area,
            total_panels=len(panels),
            full_panels=len([p for p in panels if not p.get('is_cut')]),
            cut_panels=len([p for p in panels if p.get('is_cut')]),
            waste_percentage=waste_percentage,
            ceiling_thickness=ceiling_thickness,
            orientation_strategy=orientation_used,
            panel_width=panel_width,
            panel_length=panel_length,
            custom_panel_length=custom_panel_length,
            support_type=support_type,
            support_config=support_config,
            notes=generation_settings.get('notes')
        )

        created_panels = []
        for index, panel_data in enumerate(panels, start=1):
            panel = CeilingPanel.objects.create(
                zone=zone,
                panel_id=panel_data.get('panel_id', f"CZ_{zone.id}_{index:03d}"),
                start_x=panel_data['start_x'],
                start_y=panel_data['start_y'],
                end_x=panel_data['end_x'],
                end_y=panel_data['end_y'],
                width=panel_data['width'],
                length=panel_data['length'],
                thickness=ceiling_thickness,
                material_type='standard',
                is_cut_panel=panel_data.get('is_cut', False),
                cut_notes=panel_data.get('cut_notes', ''),
                shape_data=panel_data.get('shape_points', [])  # Preserve L-shape geometry
            )
            created_panels.append(panel)

        zone.update_statistics()
        zone_plan.update_statistics()

        return {
            'zone': zone,
            'plan': zone_plan,
            'panels': created_panels,
            'leftover_stats': leftover_stats,
            'waste_percentage': waste_percentage,
            'orientation_used': orientation_used,
            'orientation_raw': orientation_raw
        }

    @staticmethod
    def delete_ceiling_zone(zone_id, regenerate_room_plans=False):
        from .models import CeilingZone, CeilingPanel, CeilingPlan

        try:
            zone = CeilingZone.objects.get(id=zone_id)
        except CeilingZone.DoesNotExist:
            raise ValueError('Ceiling zone not found')

        rooms = list(zone.rooms.all())

        CeilingPanel.objects.filter(zone=zone).delete()
        CeilingPlan.objects.filter(zone=zone).delete()
        zone.delete()

        if regenerate_room_plans:
            for room in rooms:
                if getattr(room, 'exclude_from_ceiling', False):
                    continue
                try:
                    CeilingService.generate_ceiling_plan(room.id)
                except Exception:
                    logger.warning('Failed to regenerate ceiling plan for room %s after zone deletion', room.id)

        return {'rooms': [room.id for room in rooms]}

    @staticmethod
    def regenerate_existing_ceiling_zone(zone, generation_settings):
        from .models import CeilingPanel, CeilingPlan
        from .serializers import CeilingZoneSerializer, CeilingPanelSerializer

        if not Polygon or not unary_union:
            raise ValueError('Shapely is required to generate ceiling zones but is not available on the server.')

        outline_points = zone.outline_points or []
        polygon = None

        if len(outline_points) >= 3:
            polygon = Polygon([(point['x'], point['y']) for point in outline_points])
            if not polygon.is_valid:
                polygon = polygon.buffer(0)

        if polygon is None or polygon.is_empty or len(outline_points) < 3:
            rooms = list(zone.rooms.all())
            if not rooms:
                raise ValueError('Ceiling zone does not have any rooms assigned.')

            room_polygons = []
            for room in rooms:
                room_points = room.room_points or []
                if len(room_points) < 3:
                    raise ValueError(f'Room "{room.room_name}" in this zone does not have a valid boundary.')
                room_polygon = Polygon([(point['x'], point['y']) for point in room_points])
                if not room_polygon.is_valid:
                    room_polygon = room_polygon.buffer(0)
                if room_polygon.is_empty:
                    raise ValueError(f'Failed to rebuild geometry for room "{room.room_name}".')
                room_polygons.append(room_polygon)

            merged_polygon = unary_union(room_polygons)
            if merged_polygon.is_empty:
                raise ValueError('Unable to rebuild a valid outline for this ceiling zone.')

            if merged_polygon.geom_type == 'MultiPolygon':
                merged_polygon = max(list(merged_polygon.geoms), key=lambda geom: geom.area, default=None)
                if merged_polygon is None or merged_polygon.is_empty:
                    raise ValueError('Ceiling zone rooms result in a non-contiguous outline. Please review the zone.')

            if merged_polygon.geom_type != 'Polygon':
                raise ValueError('Ceiling zone rooms do not produce a single polygon outline. Please review the zone.')

            polygon = merged_polygon if merged_polygon.is_valid else merged_polygon.buffer(0)
            if polygon.is_empty:
                raise ValueError('Unable to rebuild a valid outline for this ceiling zone.')

            outline_points = CeilingService._polygon_to_point_list(polygon)
            if len(outline_points) < 3:
                raise ValueError('Rebuilt ceiling zone outline is invalid. Please review the zone geometry.')

            zone.outline_points = outline_points
            zone.save(update_fields=['outline_points'])

        bounding_box = CeilingService._calculate_polygon_bounds(polygon)

        if generation_settings.get('prefer_room_ceiling_thickness'):
            shared_thickness = CeilingService._shared_zone_room_ceiling_thickness(zone)
            if shared_thickness:
                ceiling_thickness = shared_thickness
            else:
                ceiling_thickness = float(zone.ceiling_thickness or generation_settings.get('ceiling_thickness') or 150)
        else:
            ceiling_thickness = float(generation_settings.get('ceiling_thickness', zone.ceiling_thickness or 150))
        orientation_strategy = generation_settings.get('orientation_strategy', zone.orientation_strategy or 'auto')
        panel_width = float(generation_settings.get('panel_width', zone.panel_width or CeilingService.DEFAULT_PANEL_WIDTH))
        panel_length = generation_settings.get('panel_length', zone.panel_length or CeilingService.DEFAULT_PANEL_LENGTH)
        custom_panel_length = generation_settings.get('custom_panel_length', zone.custom_panel_length)
        support_type = generation_settings.get('support_type', zone.support_type or 'nylon')
        support_config = generation_settings.get('support_config', zone.support_config or {}) or {}

        panels_result = CeilingService._generate_zone_panels(
            outline_points,
            bounding_box,
            orientation_strategy,
            panel_width,
            panel_length,
            custom_panel_length,
            ceiling_thickness
        )

        panels = panels_result['panels']
        orientation_used = panels_result['strategy_name']
        leftover_stats = panels_result['leftover_stats']
        waste_area = panels_result['waste_area']
        total_panel_area = panels_result['total_panel_area']
        waste_percentage = (waste_area / total_panel_area * 100) if total_panel_area > 0 else 0.0

        CeilingPanel.objects.filter(zone=zone).delete()

        created_panels = []
        for index, panel_data in enumerate(panels, start=1):
            panel = CeilingPanel.objects.create(
                zone=zone,
                panel_id=panel_data.get('panel_id', f"CZ_{zone.id}_{index:03d}"),
                start_x=panel_data['start_x'],
                start_y=panel_data['start_y'],
                end_x=panel_data['end_x'],
                end_y=panel_data['end_y'],
                width=panel_data['width'],
                length=panel_data['length'],
                thickness=ceiling_thickness,
                material_type='standard',
                is_cut_panel=panel_data.get('is_cut', False),
                cut_notes=panel_data.get('cut_notes', ''),
                shape_data=panel_data.get('shape_points', [])  # Preserve L-shape geometry
            )
            created_panels.append(panel)

        zone.ceiling_thickness = ceiling_thickness
        zone.orientation_strategy = orientation_used
        zone.panel_width = panel_width
        zone.panel_length = panel_length
        zone.custom_panel_length = custom_panel_length
        zone.support_type = support_type
        zone.support_config = support_config
        zone.total_panels = len(panels)
        zone.full_panels = len([p for p in panels if not p.get('is_cut')])
        zone.cut_panels = len([p for p in panels if p.get('is_cut')])
        zone.waste_percentage = waste_percentage
        zone.save()

        panels_queryset = zone.ceiling_panels.all()
        zone.update_statistics(panels_queryset)

        zone_plan = getattr(zone, 'ceiling_plan', None)
        if zone_plan is None:
            zone_plan = CeilingPlan.objects.create(zone=zone)

        zone_plan.generation_method = 'zone_merge'
        zone_plan.total_area = zone.total_area
        zone_plan.total_panels = zone.total_panels
        zone_plan.full_panels = zone.full_panels
        zone_plan.cut_panels = zone.cut_panels
        zone_plan.waste_percentage = zone.waste_percentage
        zone_plan.ceiling_thickness = ceiling_thickness
        zone_plan.orientation_strategy = orientation_used
        zone_plan.panel_width = panel_width
        zone_plan.panel_length = panel_length
        zone_plan.custom_panel_length = custom_panel_length
        zone_plan.support_type = support_type
        zone_plan.support_config = support_config
        zone_plan.save()
        zone_plan.update_statistics()

        serialized_zone = CeilingZoneSerializer(zone).data
        serialized_panels = CeilingPanelSerializer(zone.ceiling_panels.all(), many=True).data

        return {
            'zone_id': zone.id,
            'orientation_used': orientation_used,
            'total_panels': zone.total_panels,
            'waste_percentage': zone.waste_percentage,
            'leftover_stats': leftover_stats,
            'zone': serialized_zone,
            'panels': serialized_panels
        }

    @staticmethod
    def _rooms_form_contiguous_area(rooms):
        if not rooms:
            return False

        room_infos = []
        for room in rooms:
            points = room.room_points or []
            if len(points) < 3:
                return False
            room_infos.append({
                'id': room.id,
                'points': points,
                'center': CeilingService._calculate_room_center(points),
                'bounding_box': CeilingService._calculate_room_bounding_box(points)
            })

        visited = set()
        queue = [room_infos[0]]
        visited.add(room_infos[0]['id'])

        while queue:
            current = queue.pop(0)
            for other in room_infos:
                if other['id'] in visited:
                    continue
                if CeilingService._rooms_are_geometrically_connected(current, other):
                    visited.add(other['id'])
                    queue.append(other)

        return len(visited) == len(room_infos)

    @staticmethod
    def _polygon_to_point_list(polygon):
        coords = list(polygon.exterior.coords)
        if len(coords) > 1 and coords[0] == coords[-1]:
            coords = coords[:-1]
        return [{'x': float(x), 'y': float(y)} for x, y in coords]

    @staticmethod
    def _calculate_polygon_bounds(polygon):
        min_x, min_y, max_x, max_y = polygon.bounds
        return {
            'min_x': float(min_x),
            'max_x': float(max_x),
            'min_y': float(min_y),
            'max_y': float(max_y),
            'width': float(max_x - min_x),
            'height': float(max_y - min_y)
        }

    @staticmethod
    def _generate_zone_panels(outline_points, bounding_box, orientation_strategy, panel_width, panel_length, custom_panel_length, ceiling_thickness):
        zone_area = CeilingService._calculate_room_area(outline_points)

        if panel_length not in (None, 'auto', 'custom'):
            effective_panel_length = float(panel_length)
        elif panel_length == 'custom' and custom_panel_length:
            effective_panel_length = float(custom_panel_length)
        elif custom_panel_length:
            effective_panel_length = float(custom_panel_length)
        else:
            effective_panel_length = 'auto'

        strategy = orientation_strategy or 'auto'
        orientations_to_try = []
        if strategy in ('all_vertical', 'vertical'):
            orientations_to_try = ['vertical']
        elif strategy in ('all_horizontal', 'horizontal'):
            orientations_to_try = ['horizontal']
        elif strategy == 'auto':
            orientations_to_try = ['vertical', 'horizontal']
        else:
            orientations_to_try = ['vertical', 'horizontal']

        best_result = None

        for orientation in orientations_to_try:
            tracker = LeftoverTracker(context=f'ZONE-{orientation.upper()}')
            # Use shape-aware generation directly to ensure L-shapes are handled correctly
            # Calculate zone-specific bounding box from outline_points to ensure accuracy
            zone_bounding_box = CeilingService._calculate_room_bounding_box(outline_points)
            panels = CeilingService._generate_shape_aware_panels(
                zone_bounding_box,
                outline_points,
                orientation,
                panel_width,
                effective_panel_length,
                tracker,
                ceiling_thickness
            )

            total_panel_area = sum(panel['width'] * panel['length'] for panel in panels)
            waste_area = max(0.0, total_panel_area - zone_area)

            result = {
                'orientation': orientation,
                'strategy_name': f'all_{orientation}' if orientation in ('vertical', 'horizontal') else orientation,
                'panels': panels,
                'leftover_stats': tracker.get_stats(),
                'waste_area': waste_area,
                'total_panel_area': total_panel_area
            }

            if best_result is None or waste_area < best_result['waste_area']:
                best_result = result

        if best_result is None:
            raise ValueError('Unable to generate panels for the selected rooms. Please review the geometry.')

        return best_result

    @staticmethod
    def _calculate_room_area(room_points):
        """Calculate the area of a room from its points using shoelace formula"""
        try:
            if not room_points or len(room_points) < 3:
                return 0.0
            
            # Validate that all points have x and y coordinates
            for point in room_points:
                if not isinstance(point, dict) or 'x' not in point or 'y' not in point:
                    return 0.0
                if not isinstance(point['x'], (int, float)) or not isinstance(point['y'], (int, float)):
                    return 0.0
            
            n = len(room_points)
            area = 0.0
            
            for i in range(n):
                j = (i + 1) % n
                area += room_points[i]['x'] * room_points[j]['y']
                area -= room_points[j]['x'] * room_points[i]['y']
            
            return abs(area) / 2.0
        except Exception as e:
            return 0.0
    
    @staticmethod
    def _calculate_room_bounding_box(room_points):
        """Calculate the bounding box of a room from its points"""
        if not room_points:
            return None
        
        x_coords = [point['x'] for point in room_points]
        y_coords = [point['y'] for point in room_points]
        
        return {
            'min_x': min(x_coords),
            'max_y': max(y_coords),
            'max_x': max(x_coords),
            'min_y': min(y_coords),
            'width': max(x_coords) - min(x_coords),
            'height': max(y_coords) - min(y_coords)
        }
    
    @staticmethod
    def _generate_panel_layout(bounding_box, room_points, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0):
        # 1. Call the V11 Generator
        # Note: Added cut_l_offset parameter support
        raw_panels = CeilingService._generate_shape_aware_panels(
            bounding_box, room_points, 'vertical', panel_width, panel_length, leftover_tracker, ceiling_thickness
        )
        
        # 2. Map the data while preserving shape_points
        panels = []
        for p in raw_panels:
            panels.append({
                'panel_id': p.get('panel_id'),
                'start_x': p.get('start_x'),
                'start_y': p.get('start_y'),
                'end_x': p.get('end_x'),
                'end_y': p.get('end_y'),
                'width': p.get('width'),
                'length': p.get('length'),
                'is_cut': p.get('is_cut', False),
                'cut_notes': p.get('cut_notes', ''),
                'shape_points': p.get('shape_points', []) # <--- PRESERVE THIS
            })
        return panels
    
    @staticmethod
    def _calculate_panel_coverage(panel_corners, room_points, bounding_box):
        """Calculate what percentage of a panel is within the room using normalized coordinates"""
        # This is a simplified calculation - in a real implementation,
        # you might want to use more sophisticated polygon intersection algorithms
        
        # For now, we'll use a simple approach: check if the panel center is in the room
        center_x = sum(corner['x'] for corner in panel_corners) / 4
        center_y = sum(corner['y'] for corner in panel_corners) / 4
        
        # Convert normalized coordinates back to absolute for room point checking
        abs_center_x = center_x + bounding_box['min_x']
        abs_center_y = center_y + bounding_box['min_y']
        
        if CeilingService._is_point_in_polygon(abs_center_x, abs_center_y, room_points):
            return 1.0  # Full coverage
        else:
            # Check if any corner is in the room
            corners_in_room = sum(
                1 for corner in panel_corners 
                if CeilingService._is_point_in_polygon(
                    corner['x'] + bounding_box['min_x'], 
                    corner['y'] + bounding_box['min_y'], 
                    room_points
                )
            )
            
            # For cut panels, be more lenient - if any corner is in the room, accept it
            if corners_in_room > 0:
                return max(0.5, corners_in_room / 4.0)  # Minimum 50% coverage for cut panels
            
            return corners_in_room / 4.0  # Partial coverage
    
    @staticmethod
    def _is_point_in_polygon(x, y, polygon_points):
        """Ray casting algorithm to check if point is in polygon"""
        n = len(polygon_points)
        inside = False
        p1x, p1y = polygon_points[0]['x'], polygon_points[0]['y']
        for i in range(n + 1):
            p2x, p2y = polygon_points[i % n]['x'], polygon_points[i % n]['y']
            if y > min(p1y, p2y):
                if y <= max(p1y, p2y):
                    if x <= max(p1x, p2x):
                        if p1y != p2y:
                            xinters = (y - p1y) * (p2x - p1x) / (p2y - p1y) + p1x
                        if p1x == p2x or x <= xinters:
                            inside = not inside
            p1x, p1y = p2x, p2y
        return inside
    
    @staticmethod
    def regenerate_ceiling_plan(room_id):
        """Regenerate ceiling plan for a room (useful when room dimensions change)"""
        return CeilingService.generate_ceiling_plan(room_id)
    
    @staticmethod
    def get_ceiling_statistics(room_id):
        """Get ceiling statistics for a room"""
        from .models import CeilingPlan
        
        try:
            ceiling_plan = CeilingPlan.objects.get(room_id=room_id)
            ceiling_plan.update_statistics()
            return {
                'total_panels': ceiling_plan.total_panels,
                'full_panels': ceiling_plan.full_panels,
                'cut_panels': ceiling_plan.cut_panels,
                'total_area': ceiling_plan.total_area,
                'waste_percentage': ceiling_plan.waste_percentage
            }
        except CeilingPlan.DoesNotExist:
            return None

    @staticmethod
    def _get_exclude_from_ceiling_room_ids(project_id):
        from .models import Room
        return set(
            Room.objects.filter(project_id=project_id, exclude_from_ceiling=True).values_list('id', flat=True)
        )

    @staticmethod
    def _combined_ceiling_exclude_ids(project_id, exclude_room_ids=None):
        combined = CeilingService._get_exclude_from_ceiling_room_ids(project_id)
        if exclude_room_ids:
            combined |= {int(rid) for rid in exclude_room_ids}
        return combined

    @staticmethod
    def clear_room_ceiling_data(room_id):
        from .models import CeilingPlan, CeilingPanel
        CeilingPanel.objects.filter(room_id=room_id).delete()
        CeilingPlan.objects.filter(room_id=room_id).delete()

    @staticmethod
    def clear_excluded_rooms_ceiling_data(project_id):
        for room_id in CeilingService._get_exclude_from_ceiling_room_ids(project_id):
            CeilingService.clear_room_ceiling_data(room_id)

    @staticmethod
    def analyze_project_heights(project_id, exclude_room_ids=None):
        """Enhanced project-level height analysis for intelligent ceiling planning
        
        Returns comprehensive analysis including:
        - Height grouping with detailed room information
        - Room adjacency analysis for potential merging
        - Ceiling level recommendations
        - Area calculations and room characteristics
        """
        from .models import Project, Room
        
        try:
            project = Project.objects.get(id=project_id)
            exclude_set = CeilingService._combined_ceiling_exclude_ids(project_id, exclude_room_ids)
            rooms = Room.objects.filter(project=project)
            if exclude_set:
                rooms = rooms.exclude(id__in=exclude_set)
            
            if not rooms.exists():
                return {'error': 'No rooms found in project'}
            
            # Enhanced height analysis with detailed room information
            height_groups = {}
            total_project_area = 0.0
            valid_rooms_count = 0
            
            for room in rooms:
                # Get room height (room-specific or project default)
                room_height = room.height or project.height
                
                # Validate room has proper geometry
                if not room.room_points or len(room.room_points) < 3:
                    continue  # Skip invalid rooms
                
                # Calculate room area
                room_area = CeilingService._calculate_room_area(room.room_points)
                if room_area <= 0:
                    continue  # Skip rooms with invalid area
                
                # Initialize height group if needed
                if room_height not in height_groups:
                    height_groups[room_height] = {
                        'rooms': [],
                        'total_area': 0.0,
                        'room_count': 0,
                        'bounding_box': None,
                        'connected_rooms': [],
                        'can_merge': False
                    }
                
                # Add room to height group
                room_info = {
                    'id': room.id,
                    'name': room.room_name,
                    'points': room.room_points,
                    'area': room_area,
                    'center': CeilingService._calculate_room_center(room.room_points),
                    'bounding_box': CeilingService._calculate_room_bounding_box(room.room_points),
                    'panel_settings': CeilingService._resolve_ceiling_panel_settings(room=room),
                    'ceiling_thickness': CeilingService._room_ceiling_thickness(room),
                }
                
                height_groups[room_height]['rooms'].append(room_info)
                height_groups[room_height]['total_area'] += room_area
                height_groups[room_height]['room_count'] += 1
                total_project_area += room_area
                valid_rooms_count += 1
            
            # Analyze each height group for potential merging and optimization
            for height, group_data in height_groups.items():
                # Calculate group bounding box
                all_group_points = []
                for room_info in group_data['rooms']:
                    all_group_points.extend(room_info['points'])
                
                group_data['bounding_box'] = CeilingService._calculate_project_bounding_box(all_group_points)
                
                # Analyze room connectivity within this height group
                group_data['connected_rooms'] = CeilingService._find_connected_rooms_enhanced(
                    group_data['rooms']
                )
                
                # Determine if rooms in this height group can be merged for ceiling planning
                group_data['can_merge'] = CeilingService._can_merge_rooms_for_ceiling(
                    group_data['rooms'], group_data['bounding_box']
                )
                
                # Calculate potential optimization metrics
                group_data['optimization_metrics'] = CeilingService._calculate_group_optimization_metrics(
                    group_data['rooms'], group_data['bounding_box']
                )
            
            # Determine overall project strategy
            all_same_height = len(height_groups) == 1
            recommended_strategy = CeilingService._determine_recommended_strategy(height_groups)
            
            return {
                'project_id': project_id,
                'project_name': project.name,
                'total_rooms': valid_rooms_count,
                'total_project_area': total_project_area,
                'height_groups': height_groups,
                'all_same_height': all_same_height,
                'recommended_strategy': recommended_strategy,
                'analysis_timestamp': timezone.now().isoformat(),
                'summary': {
                    'height_levels': len(height_groups),
                    'largest_height_group': max(height_groups.values(), key=lambda x: x['room_count'])['room_count'] if height_groups else 0,
                    'mergeable_groups': sum(1 for group in height_groups.values() if group['can_merge']),
                    'total_mergeable_area': sum(group['total_area'] for group in height_groups.values() if group['can_merge'])
                }
            }
            
        except Project.DoesNotExist:
            return {'error': 'Project not found'}
        except Exception as e:
            return {'error': f'Height analysis failed: {str(e)}'}

    @staticmethod
    def _calculate_room_center(room_points):
        """Calculate the center point of a room from its boundary points"""
        if not room_points or len(room_points) < 3:
            return None
        
        try:
            center_x = sum(point['x'] for point in room_points) / len(room_points)
            center_y = sum(point['y'] for point in room_points) / len(room_points)
            return {'x': center_x, 'y': center_y}
        except Exception:
            return None

    @staticmethod
    def _find_connected_rooms_enhanced(rooms):
        """Enhanced room connectivity analysis for ceiling planning optimization"""
        connected_groups = []
        processed_rooms = set()
        
        for room_info in rooms:
            if room_info['id'] in processed_rooms:
                continue
            
            # Start new connected group
            current_group = [room_info]
            processed_rooms.add(room_info['id'])
            
            # Find rooms that are geometrically connected or very close
            for other_room in rooms:
                if other_room['id'] not in processed_rooms:
                    if CeilingService._rooms_are_geometrically_connected(room_info, other_room):
                        current_group.append(other_room)
                        processed_rooms.add(other_room['id'])
            
            connected_groups.append(current_group)
        
        return connected_groups

    @staticmethod
    def _rooms_are_geometrically_connected(room1, room2):
        """Check if two rooms are geometrically connected for ceiling planning purposes"""
        try:
            # Check if rooms share boundaries or are very close
            # This is more sophisticated than the previous simple distance check
            
            # Calculate distance between room centers
            center1 = room1['center']
            center2 = room2['center']
            
            if not center1 or not center2:
                return False
            
            distance = ((center2['x'] - center1['x']) ** 2 + (center2['y'] - center1['y']) ** 2) ** 0.5
            
            # Check if rooms are close enough to consider merging
            # Threshold based on typical wall thickness and construction standards
            proximity_threshold = 500  # 500mm - typical wall thickness + small gap
            
            if distance <= proximity_threshold:
                return True
            
            # Additional check: see if rooms share any boundary points
            # This would indicate they're actually connected
            if CeilingService._rooms_share_boundaries(room1, room2):
                return True
            
            return False
            
        except Exception as e:
            return False

    @staticmethod
    def _rooms_share_boundaries(room1, room2):
        """Check if two rooms share boundary points (indicating they're connected)"""
        try:
            # This is a simplified check - in reality you'd analyze wall connections
            # For now, we'll check if rooms have points that are very close together
            
            tolerance = 100  # 100mm tolerance for "same" point
            
            for point1 in room1['points']:
                for point2 in room2['points']:
                    distance = ((point2['x'] - point1['x']) ** 2 + (point2['y'] - point1['y']) ** 2) ** 0.5
                    if distance <= tolerance:
                        return True
            
            return False
            
        except Exception:
            return False

    @staticmethod
    def _can_merge_rooms_for_ceiling(rooms, group_bounding_box):
        """Determine if rooms in a height group can be merged for ceiling planning"""
        if len(rooms) <= 1:
            return False
        
        # Check if rooms are close enough and have compatible shapes for merging
        total_area = sum(room['area'] for room in rooms)
        merged_bounding_area = group_bounding_box['width'] * group_bounding_box['height']
        
        # If merged area is close to sum of individual areas, merging makes sense
        area_efficiency = total_area / merged_bounding_area if merged_bounding_area > 0 else 0
        
        # Consider rooms mergeable if area efficiency is above threshold
        return area_efficiency > 0.7  # 70% efficiency threshold

    @staticmethod
    def _calculate_group_optimization_metrics(rooms, bounding_box):
        """Calculate optimization metrics for a height group"""
        try:
            total_room_area = sum(room['area'] for room in rooms)
            bounding_area = bounding_box['width'] * bounding_box['height']
            
            # Area efficiency
            area_efficiency = total_room_area / bounding_area if bounding_area > 0 else 0
            
            # Shape complexity (perimeter to area ratio)
            total_perimeter = sum(CeilingService._calculate_room_perimeter(room['points']) for room in rooms)
            shape_complexity = total_perimeter / total_room_area if total_room_area > 0 else 0
            
            # Panel optimization potential
            # Rooms with regular shapes (low complexity) are easier to optimize
            optimization_potential = max(0, 1 - (shape_complexity / 100))  # Normalize to 0-1
            
            return {
                'area_efficiency': area_efficiency,
                'shape_complexity': shape_complexity,
                'optimization_potential': optimization_potential,
                'total_room_area': total_room_area,
                'bounding_area': bounding_area
            }
            
        except Exception as e:
            return {
                'area_efficiency': 0,
                'shape_complexity': 0,
                'optimization_potential': 0,
                'total_room_area': 0,
                'bounding_area': 0
            }

    @staticmethod
    def _calculate_room_perimeter(room_points):
        """Calculate the perimeter of a room from its boundary points"""
        if not room_points or len(room_points) < 3:
            return 0
        
        try:
            perimeter = 0
            for i in range(len(room_points)):
                j = (i + 1) % len(room_points)
                dx = room_points[j]['x'] - room_points[i]['x']
                dy = room_points[j]['y'] - room_points[i]['y']
                perimeter += (dx ** 2 + dy ** 2) ** 0.5
            
            return perimeter
            
        except Exception:
            return 0

    @staticmethod
    def _determine_recommended_strategy(height_groups):
        """Determine the recommended ceiling planning strategy based on height analysis"""
        if not height_groups:
            return 'unknown'
        
        if len(height_groups) == 1:
            # Single height level - check if merging is beneficial
            group = list(height_groups.values())[0]
            if group['can_merge'] and group['room_count'] > 1:
                return 'unified_merged'
            else:
                return 'unified_separate'
        else:
            # Multiple height levels
            mergeable_groups = sum(1 for group in height_groups.values() if group['can_merge'])
            if mergeable_groups > 0:
                return 'height_grouped_with_merging'
            else:
                return 'height_grouped_separate'

    @staticmethod
    def analyze_orientation_strategies(project_id, panel_width=1150, panel_length='auto', ceiling_thickness=150, exclude_room_ids=None):
        """Stage 2: Analyze different panel orientation strategies to find the least waste
        
        Evaluates:
        1. All rooms same orientation (vertical)
        2. All rooms same orientation (horizontal) 
        3. Each room independent orientation
        4. Whole project merged (if same height)
        
        Returns the strategy with least waste marked as 'recommended'
        """
        try:
            # Get height analysis first
            height_analysis = CeilingService.analyze_project_heights(project_id, exclude_room_ids=exclude_room_ids)
            if 'error' in height_analysis:
                return {'error': height_analysis['error']}
            
            strategies = []

            # Draw each room twice (vertical and horizontal). Strategy comparisons
            # replay leftover accounting on that geometry instead of intersecting
            # the room polygon again for every orientation combination.
            layout_cache = CeilingService._build_orientation_layout_cache(
                height_analysis, panel_width, panel_length
            )
            
            # Strategy 1: All rooms vertical orientation
            vertical_strategy = CeilingService._evaluate_strategy(
                height_analysis, 'vertical', 'all_vertical', panel_width, panel_length, layout_cache
            )
            strategies.append(vertical_strategy)
            
            # Strategy 2: All rooms horizontal orientation
            horizontal_strategy = CeilingService._evaluate_strategy(
                height_analysis, 'horizontal', 'all_horizontal', panel_width, panel_length, layout_cache
            )
            strategies.append(horizontal_strategy)
            
            # Strategy 3: Each room independent orientation (optimal per room)
            independent_strategy = CeilingService._evaluate_strategy(
                height_analysis, 'independent', 'room_optimal', panel_width, panel_length, layout_cache
            )
            strategies.append(independent_strategy)
            
            # Strategy 4: Project merged - DISABLED per user request
            # if height_analysis['all_same_height']:
            #     merged_strategy = CeilingService._evaluate_strategy(
            #         height_analysis, 'merged', 'project_merged', panel_width, panel_length
            #     )
            #     strategies.append(merged_strategy)
            
            # Find the strategy with least waste
            strategies.sort(key=lambda x: x['total_waste_percentage'])
            best_strategy = strategies[0]
            best_strategy['is_recommended'] = True
            
            # Mark all others as not recommended
            for strategy in strategies[1:]:
                strategy['is_recommended'] = False
            
            return {
                'project_id': project_id,
                'strategies': strategies,
                'recommended_strategy': best_strategy['strategy_name'],
                'total_waste_savings': best_strategy['total_waste_percentage'] - strategies[-1]['total_waste_percentage'],
                'analysis_timestamp': timezone.now().isoformat(),
                'summary': {
                    'total_strategies': len(strategies),
                    'best_waste_percentage': best_strategy['total_waste_percentage'],
                    'worst_waste_percentage': strategies[-1]['total_waste_percentage'],
                    'average_waste_percentage': sum(s['total_waste_percentage'] for s in strategies) / len(strategies)
                }
            }
            
        except Exception as e:
            return {'error': f'Orientation analysis failed: {str(e)}'}

    @staticmethod
    def _evaluate_strategy(height_analysis, orientation_type, strategy_name, panel_width=1150, panel_length='auto', layout_cache=None):
        """Evaluate a specific orientation strategy and calculate waste metrics"""
        try:
            total_panels = 0
            total_waste_area = 0.0
            total_room_area = 0.0
            room_results = []
            
            if orientation_type == 'merged':
                # Evaluate merged project approach
                result = CeilingService._evaluate_merged_strategy(
                    height_analysis, panel_width, panel_length
                )
                return {
                    'strategy_name': strategy_name,
                    'orientation_type': orientation_type,
                    'total_panels': result['total_panels'],
                    'total_waste_percentage': result['waste_percentage'],
                    'total_waste_area': result['waste_area'],
                    'total_room_area': result['total_room_area'],  # Ensure this field is included
                    'room_results': result['room_results'],
                    'merge_benefits': result['merge_benefits']
                }
            
            # Evaluate per-room or per-height-group strategies
            total_leftover_area = 0.0
            for height, group_data in height_analysis['height_groups'].items():
                if orientation_type == 'independent':
                    # Each room gets its optimal orientation
                    group_result = CeilingService._evaluate_group_independent_orientation(
                        group_data, panel_width, panel_length, layout_cache=layout_cache
                    )
                else:
                    # All rooms use the same orientation
                    group_result = CeilingService._evaluate_group_fixed_orientation(
                        group_data, orientation_type, panel_width, panel_length, layout_cache=layout_cache
                    )
                
                total_panels += group_result['total_panels']
                total_waste_area += group_result['total_waste_area']
                total_room_area += group_result['total_room_area']
                total_leftover_area += group_result.get('leftover_area', 0)
                room_results.extend(group_result['room_results'])
            
            # Calculate overall waste percentage using leftover area (new method)
            # Formula: waste% = Leftover Area / Total Room Area × 100%
            total_waste_percentage = (total_leftover_area / total_room_area * 100) if total_room_area > 0 else 0
            
            return {
                'strategy_name': strategy_name,
                'orientation_type': orientation_type,
                'total_panels': total_panels,
                'total_waste_percentage': total_waste_percentage,
                'total_waste_area': total_waste_area,
                'total_leftover_area': total_leftover_area,
                'total_room_area': total_room_area,
                'room_results': room_results,
                'height_groups_analyzed': len(height_analysis['height_groups'])
            }
            
        except Exception as e:
            return {
                'strategy_name': strategy_name,
                'orientation_type': orientation_type,
                'total_panels': 0,
                'total_waste_percentage': 100.0,  # High waste indicates error
                'total_waste_area': 0.0,
                'total_room_area': 0.0,
                'room_results': [],
                'error': str(e)
            }

    @staticmethod
    def _room_ceiling_thickness(room, fallback=150):
        """Thickness defined on the room, in mm. Falls back only when the room has none."""
        raw = getattr(room, 'ceiling_thickness', None)
        try:
            thickness = float(raw)
        except (TypeError, ValueError):
            thickness = 0.0
        if thickness > 0:
            return thickness
        try:
            fallback_value = float(fallback)
        except (TypeError, ValueError):
            fallback_value = 150.0
        return fallback_value if fallback_value > 0 else 150.0

    @staticmethod
    def _room_info_ceiling_thickness(room_info, fallback=150):
        raw = (room_info or {}).get('ceiling_thickness', fallback)
        try:
            thickness = float(raw)
        except (TypeError, ValueError):
            thickness = 0.0
        if thickness > 0:
            return thickness
        try:
            fallback_value = float(fallback)
        except (TypeError, ValueError):
            fallback_value = 150.0
        return fallback_value if fallback_value > 0 else 150.0

    @staticmethod
    def _shared_zone_room_ceiling_thickness(zone):
        """Thickness when every room in a merged zone was defined with the same value."""
        values = []
        for room in zone.rooms.all():
            try:
                thickness = float(getattr(room, 'ceiling_thickness', 0) or 0)
            except (TypeError, ValueError):
                continue
            if thickness > 0:
                values.append(thickness)
        if not values:
            return None
        if len({round(value, 3) for value in values}) == 1:
            return values[0]
        return None

    @staticmethod
    def _analysis_group_thickness(group_data):
        rooms = group_data.get('rooms') or []
        if not rooms:
            return 150.0
        return CeilingService._room_info_ceiling_thickness(rooms[0], 150)

    @staticmethod
    def _build_orientation_layout_cache(height_analysis, panel_width, panel_length):
        """Panel geometry and leftover steps for each room, once per orientation."""
        cache = {}
        for group_data in height_analysis.get('height_groups', {}).values():
            for room_info in group_data.get('rooms') or []:
                ceiling_thickness = CeilingService._room_info_ceiling_thickness(room_info)
                for orientation in ('vertical', 'horizontal'):
                    steps = []
                    panels = CeilingService._generate_panels_with_orientation(
                        room_info,
                        orientation,
                        panel_width,
                        panel_length,
                        None,
                        ceiling_thickness,
                        stock_steps=steps,
                    )
                    cache[(room_info['id'], orientation)] = (panels, steps)
        return cache

    @staticmethod
    def _replay_stock_steps(leftover_tracker, stock_steps):
        """Apply cached cut/leftover decisions to a tracker. Geometry is not rebuilt."""
        if leftover_tracker is None or not stock_steps:
            return
        for step in stock_steps:
            settings = step.get('panel_settings')
            if step['needs_width_cut']:
                compatible_leftover = leftover_tracker.find_compatible_leftover(
                    needed_width=step['stock_width_used'],
                    needed_length=step['stock_length'],
                    needed_thickness=step['thickness'],
                    panel_settings=settings,
                )
                if compatible_leftover:
                    leftover_tracker.use_leftover(compatible_leftover, step['stock_width_used'])
                else:
                    leftover_width = step['max_stock_width'] - step['stock_width_used']
                    if leftover_width > 5.0:
                        leftover_tracker.add_leftover(
                            length=step['stock_length'],
                            thickness=step['thickness'],
                            width_remaining=leftover_width,
                            panel_settings=settings,
                        )
            else:
                for length, thickness, width in step.get('scraps') or []:
                    leftover_tracker.add_leftover(
                        length,
                        thickness,
                        width,
                        panel_settings=settings,
                    )

    @staticmethod
    def _panels_for_analysis(room_info, orientation, panel_width, panel_length, ceiling_thickness, layout_cache, leftover_tracker=None):
        """Return cached panels, replaying leftovers when a tracker is supplied."""
        cached = None if layout_cache is None else layout_cache.get((room_info['id'], orientation))
        if cached is not None:
            panels, steps = cached
            CeilingService._replay_stock_steps(leftover_tracker, steps)
            return panels
        return CeilingService._generate_panels_with_orientation(
            room_info, orientation, panel_width, panel_length, leftover_tracker, ceiling_thickness
        )

    @staticmethod
    def _evaluate_group_fixed_orientation(group_data, orientation, panel_width=1150, panel_length='auto', layout_cache=None):
        """Evaluate a height group with fixed orientation for all rooms with leftover tracking"""
        total_panels = 0
        total_waste_area = 0.0
        total_room_area = 0.0
        room_results = []
        
        # Create leftover tracker for this strategy evaluation
        strategy_tracker = LeftoverTracker(context=f'ANALYSIS-{orientation[0].upper()}')
        
        for room_info in group_data['rooms']:
            # Calculate room area
            room_area = room_info['area']
            total_room_area += room_area
            ceiling_thickness = CeilingService._room_info_ceiling_thickness(room_info)
            
            # Generate panels with fixed orientation and leftover tracking
            panels = CeilingService._panels_for_analysis(
                room_info, orientation, panel_width, panel_length, ceiling_thickness,
                layout_cache, strategy_tracker,
            )
            
            # Calculate waste for this room
            room_waste = CeilingService._calculate_room_waste(panels, room_info, orientation)
            total_waste_area += room_waste
            total_panels += len(panels)
            
            # Calculate total panel area for this room for percentage calculation
            room_panel_area = sum(panel['width'] * panel['length'] for panel in panels)
            
            room_results.append({
                'room_id': room_info['id'],
                'room_name': room_info['name'],
                'orientation': orientation,
                'panels': len(panels),
                'waste_area': room_waste,
                'waste_percentage': (room_waste / room_panel_area * 100) if room_panel_area > 0 else 0,  # New formula
                'area': room_area
            })
        
        # Get leftover stats for this strategy
        leftover_stats = strategy_tracker.get_stats()
        leftover_area = leftover_stats.get('total_leftover_area', 0)
        
        # Calculate waste percentage using leftover area (new method)
        # Formula: waste% = Leftover Area / Total Room Area × 100%
        leftover_waste_percentage = (leftover_area / total_room_area * 100) if total_room_area > 0 else 0
        
        return {
            'total_panels': total_panels,
            'total_waste_area': total_waste_area,
            'total_room_area': total_room_area,
            'room_results': room_results,
            'leftover_area': leftover_area,
            'leftover_waste_percentage': leftover_waste_percentage
        }

    @staticmethod
    def _evaluate_orientation_combination(rooms, orientation_combo, panel_width, panel_length, ceiling_thickness, layout_cache=None):
        """Evaluate a specific combination of orientations with leftover tracking
        
        Args:
            rooms: List of room_info dicts
            orientation_combo: List of orientations ('vertical' or 'horizontal') for each room
            panel_width: Panel width in mm
            panel_length: Panel length setting
            ceiling_thickness: Ceiling thickness in mm
            
        Returns:
            Dict with total_leftover_area, total_panels, room_results
        """
        # Create a fresh leftover tracker for this combination
        combo_tracker = LeftoverTracker(context='COMBO-TEST')
        
        total_panels = 0
        total_waste_area = 0.0
        total_room_area = 0.0
        room_results = []
        
        # Process rooms in sequence with leftover tracking
        for i, room_info in enumerate(rooms):
            orientation = orientation_combo[i]
            room_area = room_info['area']
            total_room_area += room_area
            room_thickness = CeilingService._room_info_ceiling_thickness(room_info, ceiling_thickness)
            
            panels = CeilingService._panels_for_analysis(
                room_info, orientation, panel_width, panel_length, room_thickness,
                layout_cache, combo_tracker,
            )
            
            waste_area = CeilingService._calculate_room_waste(panels, room_info, orientation)
            total_waste_area += waste_area
            total_panels += len(panels)
            
            panel_area = sum(p['width'] * p['length'] for p in panels)
            
            room_results.append({
                'room_id': room_info['id'],
                'room_name': room_info['name'],
                'orientation': orientation,
                'panels': len(panels),
                'waste_area': waste_area,
                'waste_percentage': (waste_area / panel_area * 100) if panel_area > 0 else 0,
                'area': room_area
            })
        
        # Get leftover stats
        leftover_stats = combo_tracker.get_stats()
        leftover_area = leftover_stats.get('total_leftover_area', 0)
        
        return {
            'total_leftover_area': leftover_area,
            'total_panels': total_panels,
            'total_waste_area': total_waste_area,
            'total_room_area': total_room_area,
            'room_results': room_results,
            'leftover_stats': leftover_stats
        }
    
    @staticmethod
    def _evaluate_group_independent_orientation(group_data, panel_width=1150, panel_length='auto', layout_cache=None):
        """Evaluate a height group with GLOBAL optimization - finds the best combination of orientations
        that minimizes project-wide waste by considering leftover reuse across rooms"""
        
        rooms = group_data['rooms']
        ceiling_thickness = CeilingService._analysis_group_thickness(group_data)
        
        num_rooms = len(rooms)
        
        # 2^n leftover replays. A 10-room group is 1024 passes over every panel and
        # blows past the client timeout on large rooms, so only small groups are exhaustive.
        if num_rooms <= 6:
            logger.debug(f"GLOBAL OPTIMIZATION: Testing all {2**num_rooms} combinations for {num_rooms} rooms")
            
            best_combo = None
            best_leftover_area = float('inf')
            best_result = None
            
            # Generate all possible orientation combinations (2^n combinations)
            from itertools import product
            
            all_combos = list(product(['vertical', 'horizontal'], repeat=num_rooms))
            
            for i, orientation_combo in enumerate(all_combos):
                result = CeilingService._evaluate_orientation_combination(
                    rooms, orientation_combo, panel_width, panel_length, ceiling_thickness,
                    layout_cache=layout_cache,
                )
                
                leftover_area = result['total_leftover_area']
                
                # Track the best combination
                if leftover_area < best_leftover_area:
                    best_leftover_area = leftover_area
                    best_combo = orientation_combo
                    best_result = result
                    
                    combo_str = ', '.join([f"{rooms[j]['name']}:{o[0].upper()}" for j, o in enumerate(orientation_combo)])
                    logger.debug(f"  New best found (combo {i+1}/{len(all_combos)}): {combo_str} > Waste: {leftover_area:,.0f} mm²")
            
            # Log the final best combination
            best_combo_str = ', '.join([f"{rooms[j]['name']}:{o[0].upper()}" for j, o in enumerate(best_combo)])
            waste_pct = (best_leftover_area / best_result['total_room_area'] * 100) if best_result['total_room_area'] > 0 else 0
            logger.debug(f"GLOBAL OPTIMAL FOUND: {best_combo_str} > Project Waste: {waste_pct:.2f}%")
            
            # Calculate waste percentage
            leftover_waste_percentage = (best_leftover_area / best_result['total_room_area'] * 100) if best_result['total_room_area'] > 0 else 0
            
            return {
                'total_panels': best_result['total_panels'],
                'total_waste_area': best_result['total_waste_area'],
                'total_room_area': best_result['total_room_area'],
                'room_results': best_result['room_results'],
                'leftover_area': best_leftover_area,
                'leftover_waste_percentage': leftover_waste_percentage
            }
        
        else:
            # Larger groups: pick each room's lower-waste orientation instead of 2^n search.
            logger.debug(f"⚡ GREEDY HEURISTIC: Using smart greedy for {num_rooms} rooms (too many for exhaustive search)")
            
            total_panels = 0
            total_waste_area = 0.0
            total_room_area = 0.0
            room_results = []
            
            # Create leftover tracker
            strategy_tracker = LeftoverTracker(context='ANALYSIS-IND')
            
            for room_info in rooms:
                room_area = room_info['area']
                total_room_area += room_area
                room_thickness = CeilingService._room_info_ceiling_thickness(room_info, ceiling_thickness)
                
                # Compare geometry only, then bank leftovers for the orientation we keep.
                vertical_panels = CeilingService._panels_for_analysis(
                    room_info, 'vertical', panel_width, panel_length, room_thickness,
                    layout_cache, None,
                )
                horizontal_panels = CeilingService._panels_for_analysis(
                    room_info, 'horizontal', panel_width, panel_length, room_thickness,
                    layout_cache, None,
                )
                
                vertical_waste = CeilingService._calculate_room_waste(vertical_panels, room_info, 'vertical')
                horizontal_waste = CeilingService._calculate_room_waste(horizontal_panels, room_info, 'horizontal')
                
                # Pick the orientation with less waste (greedy choice)
                if vertical_waste <= horizontal_waste:
                    best_orientation = 'vertical'
                    best_panels = vertical_panels
                    best_waste = vertical_waste
                else:
                    best_orientation = 'horizontal'
                    best_panels = horizontal_panels
                    best_waste = horizontal_waste

                if layout_cache is not None:
                    chosen_steps = layout_cache[(room_info['id'], best_orientation)][1]
                    CeilingService._replay_stock_steps(strategy_tracker, chosen_steps)
                else:
                    CeilingService._generate_panels_with_orientation(
                        room_info, best_orientation, panel_width, panel_length,
                        strategy_tracker, room_thickness,
                    )
                
                total_waste_area += best_waste
                total_panels += len(best_panels)
                
                best_panel_area = sum(panel['width'] * panel['length'] for panel in best_panels)
                
                room_results.append({
                    'room_id': room_info['id'],
                    'room_name': room_info['name'],
                    'orientation': best_orientation,
                    'panels': len(best_panels),
                    'waste_area': best_waste,
                    'waste_percentage': (best_waste / best_panel_area * 100) if best_panel_area > 0 else 0,
                    'area': room_area,
                    'alternatives': {
                        'vertical': {'panels': len(vertical_panels), 'waste': vertical_waste},
                        'horizontal': {'panels': len(horizontal_panels), 'waste': horizontal_waste}
                    }
                })
            
            leftover_stats = strategy_tracker.get_stats()
            leftover_area = leftover_stats.get('total_leftover_area', 0)
            leftover_waste_percentage = (leftover_area / total_room_area * 100) if total_room_area > 0 else 0
            
            return {
                'total_panels': total_panels,
                'total_waste_area': total_waste_area,
                'total_room_area': total_room_area,
                'room_results': room_results,
                'leftover_area': leftover_area,
                'leftover_waste_percentage': leftover_waste_percentage
            }

    @staticmethod
    def _evaluate_merged_strategy(height_analysis, panel_width=1150, panel_length='auto'):
        """Evaluate the merged project strategy (treating all rooms as one ceiling)"""
        try:
            # Get all rooms from the single height group
            height_group = list(height_analysis['height_groups'].values())[0]
            
            # Calculate merged bounding box
            all_points = []
            total_room_area = 0.0
            for room_info in height_group['rooms']:
                all_points.extend(room_info['points'])
                total_room_area += room_info['area']
            
            merged_bounding_box = CeilingService._calculate_project_bounding_box(all_points)
            
            # Generate panels for the merged area
            merged_panels = CeilingService._generate_panels_for_merged_area(
                merged_bounding_box, all_points
            )
            
            # Calculate waste for merged approach
            merged_waste = CeilingService._calculate_merged_waste(
                merged_panels, height_group['rooms'], merged_bounding_box
            )
            
            # Calculate merge benefits
            merge_benefits = CeilingService._calculate_merge_benefits(
                height_group['rooms'], merged_bounding_box, merged_panels
            )
            
            return {
                'total_panels': len(merged_panels),
                'waste_percentage': (merged_waste / total_room_area * 100) if total_room_area > 0 else 0,
                'waste_area': merged_waste,
                'total_room_area': total_room_area,  # Add this missing field
                'room_results': [{
                    'room_id': room_info['id'],
                    'room_name': room_info['name'],
                    'orientation': 'merged',
                    'panels': len([p for p in merged_panels if CeilingService._panel_covers_room(p, room_info)]),
                    'waste_area': 0,  # Individual waste not applicable in merged approach
                    'waste_percentage': 0,
                    'area': room_info['area']
                } for room_info in height_group['rooms']],
                'merge_benefits': merge_benefits
            }
            
        except Exception as e:
            return {
                'total_panels': 0,
                'waste_percentage': 100.0,
                'waste_area': 0.0,
                'total_room_area': 0.0,  # Add this missing field
                'room_results': [],
                'merge_benefits': {'error': str(e)}
            }

    @staticmethod
    def _generate_panels_with_orientation(room_info, orientation, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0, stock_steps=None):
        """Generate panels for a room with specific orientation with leftover tracking.

        stock_steps, when a list, receives one leftover-accounting record per placed
        piece so a later pass can replay the tracker without rebuilding geometry.
        """
        try:
            bounding_box = room_info['bounding_box']
            panel_settings = room_info.get('panel_settings')
            if panel_settings is None:
                panel_settings = _normalize_ceiling_panel_settings({
                    'inner_face_material': room_info.get('inner_face_material'),
                    'inner_face_thickness': room_info.get('inner_face_thickness'),
                    'outer_face_material': room_info.get('outer_face_material'),
                    'outer_face_thickness': room_info.get('outer_face_thickness'),
                })
            
            if orientation == 'vertical':
                # Vertical orientation: panels run up and down (vertical strips)
                return CeilingService._generate_horizontal_panels(
                    bounding_box, room_info['points'], panel_width, panel_length,
                    leftover_tracker, ceiling_thickness, panel_settings=panel_settings,
                    stock_steps=stock_steps,
                )
            else:
                # Horizontal orientation: panels run left to right (horizontal strips)
                return CeilingService._generate_vertical_panels(
                    bounding_box, room_info['points'], panel_width, panel_length,
                    leftover_tracker, ceiling_thickness, panel_settings=panel_settings,
                    stock_steps=stock_steps,
                )
                
        except Exception as e:
            return []

    @staticmethod
    def _generate_vertical_panels(bounding_box, room_points, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0, panel_settings=None, stock_steps=None):
        """Generate panels that run left to right (horizontal strips) - used for horizontal orientation with leftover tracking"""
        panels = []
        max_panel_width = panel_width  # Use user-specified panel width
        
        # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
        room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
        
        room_width = room_bounding_box['width']
        # room_height = room_bounding_box['height']  # Unused variable
        
        # Calculate panel width based on user's choice
        if panel_length == 'auto':
            # Use full room width when auto (equivalent to panel_length_option = 1)
            panel_width = room_width  # Full width
        else:
            # Use user's custom panel length
            panel_width = float(panel_length)
        
        # Use advanced L-shaped room aware algorithm with room-specific bounding box
        panels = CeilingService._generate_shape_aware_panels(
            room_bounding_box, room_points, 'horizontal', max_panel_width, panel_length,
            leftover_tracker, ceiling_thickness, panel_settings=panel_settings,
            stock_steps=stock_steps,
        )
        
        return panels

    @staticmethod
    def _generate_horizontal_panels(bounding_box, room_points, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0, panel_settings=None, stock_steps=None):
        """Generate panels that run up and down (vertical strips) - used for vertical orientation with leftover tracking"""
        panels = []
        max_panel_width = panel_width  # Use user-specified panel width
        
        # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
        room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
        
        # Use advanced L-shaped room aware algorithm with room-specific bounding box
        panels = CeilingService._generate_shape_aware_panels(
            room_bounding_box, room_points, 'vertical', max_panel_width, panel_length,
            leftover_tracker, ceiling_thickness, panel_settings=panel_settings,
            stock_steps=stock_steps,
        )
        
        return panels

    @staticmethod
    def _generate_shape_aware_panels(bounding_box, room_points, orientation, max_panel_width, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0, cut_l_offset=0.0, panel_settings=None, stock_steps=None):
        """
        Final Generator v11 (Exact Shape Transmission):
        - Calculates the intersection (L-Shape or Rect) including the cut_l gap.
        - Extracts the EXACT polygon vertices from Shapely.
        - Returns 'shape_points' which will be saved to the database.
        - Leftover reuse requires matching ceiling thickness + face materials/thicknesses
          when panel_settings is provided.
        """
        try:
            panels = []
            import math
            normalized_panel_settings = (
                _normalize_ceiling_panel_settings(panel_settings) if panel_settings is not None else None
            )
            # 1. CLEAN DATA
            clean_points = []
            for p in room_points:
                x_val = float(p.get('x', p.get(0, 0)))
                y_val = float(p.get('y', p.get(1, 0)))
                clean_points.append({'x': x_val, 'y': y_val})
            
            # 2. ROBUST GEOMETRY (Void Expansion)
            room_poly = None
            try:
                from shapely.geometry import Polygon, box
                from shapely.ops import orient
                
                # Base polygon from room points
                original_poly = Polygon([(p['x'], p['y']) for p in clean_points]).buffer(0)
                original_poly = orient(original_poly, sign=1.0) 
                
                # Apply the gap (shrink) logic here in backend
                # This physically removes the 50mm (or offset) from the calculation area
                if cut_l_offset > 0:
                    outer_shrunk = original_poly.buffer(-cut_l_offset, join_style=2)
                    room_box = box(bounding_box['min_x'], bounding_box['min_y'], 
                                   bounding_box['max_x'], bounding_box['max_y'])
                    void_poly = room_box.difference(original_poly)
                    
                    if not void_poly.is_empty:
                        expanded_void = void_poly.buffer(cut_l_offset, join_style=2)
                        room_poly = outer_shrunk.difference(expanded_void)
                    else:
                        room_poly = outer_shrunk
                else:
                    room_poly = original_poly

            except Exception as e:
                logger.warning(f"Shapely init failed: {e}")
                room_poly = None

            # 3. DIMENSIONS SETUP
            if orientation == 'horizontal':
                p_width = float(panel_length) if panel_length != 'auto' else bounding_box['width']
                p_height = max_panel_width 
            else:
                p_width = max_panel_width 
                p_height = float(panel_length) if panel_length != 'auto' else bounding_box['height']

            is_single_span_x = (orientation == 'horizontal' and p_width > (bounding_box['width'] * 0.9))
            is_single_span_y = (orientation == 'vertical' and p_height > (bounding_box['height'] * 0.9))

            # Adjust grid start points to respect the gap
            start_x = bounding_box['min_x'] + cut_l_offset
            limit_x = start_x + 0.1 if is_single_span_x else (bounding_box['max_x'] - cut_l_offset)
            start_y = bounding_box['min_y'] + cut_l_offset
            limit_y = start_y + 0.1 if is_single_span_y else (bounding_box['max_y'] - cut_l_offset)

            # 4. GENERATE LOOP
            panel_counter = 1
            curr_y = start_y
            
            while curr_y < limit_y:
                curr_x = start_x
                while curr_x < limit_x:
                    
                    this_p_width = p_width
                    this_p_height = p_height
                    
                    p_start_x = curr_x
                    p_start_y = curr_y
                    p_end_x = curr_x + this_p_width
                    p_end_y = curr_y + this_p_height
                    
                    # Ensure we don't calculate beyond room bounds
                    if not is_single_span_x and p_end_x > bounding_box['max_x']:
                        p_end_x = bounding_box['max_x']
                        this_p_width = p_end_x - p_start_x
                    if not is_single_span_y and p_end_y > bounding_box['max_y']:
                        p_end_y = bounding_box['max_y']
                        this_p_height = p_end_y - p_start_y

                    if this_p_width < 5 or this_p_height < 5:
                        curr_x += p_width
                        continue

                    # --- INTERSECTION CALCULATION ---
                    # One grid cell may intersect a concave room as several polygons
                    # (e.g. a full-width strip split by a notch). Emit one panel per part.
                    polygon_parts = []
                    
                    if room_poly:
                        try:
                            p_poly = box(p_start_x, p_start_y, p_end_x, p_end_y)
                            intersection = room_poly.intersection(p_poly)
                            polygon_parts = list(_iter_polygonal_parts(intersection, min_area=100.0))
                        except Exception as e:
                            logger.debug(f"Intersection error: {e}")
                            polygon_parts = []
                    
                    for part in polygon_parts:
                        minx, miny, maxx, maxy = part.bounds
                        geo_width_x = maxx - minx
                        geo_height_y = maxy - miny
                        if geo_width_x < 5 or geo_height_y < 5:
                            continue

                        final_start_x = minx
                        final_start_y = miny
                        final_draw_width = geo_width_x
                        final_draw_length = geo_height_y
                        shape_points = []
                        is_cut = False
                        cut_notes = ""
                        from_leftover = False

                        rect_area = geo_width_x * geo_height_y
                        is_rectangular = rect_area > 0 and (part.area / rect_area) > 0.99

                        # Stock panel axes (same convention as _generate_panels_for_region):
                        # - "width" = dimension cut from the 1150mm stock edge
                        # - "length" = run along the panel
                        if orientation == 'horizontal':
                            stock_width_used = geo_height_y
                            stock_length = geo_width_x
                            is_full_standard = geo_height_y >= (p_height - 5.0)
                            check_dim = geo_height_y
                        else:
                            stock_width_used = geo_width_x
                            stock_length = geo_height_y
                            is_full_standard = geo_width_x >= (p_width - 5.0)
                            check_dim = geo_width_x

                        if not is_rectangular:
                            is_cut = True
                            cut_notes = "Shape Fit (L-Cut)"
                            shape_points = [{'x': x, 'y': y} for x, y in part.exterior.coords]
                        elif not is_full_standard:
                            is_cut = True
                            cut_notes = f"Standard Dim Cut ({int(check_dim)}mm)"

                        # Leftover reuse-first (matches region-based ceiling rules):
                        # 1) If this piece needs a width cut from a standard panel, try leftovers.
                        # 2) If none fit, cut a new full panel and bank the remaining strip.
                        # 3) For full-size L-cuts only, bank geometric scrap pieces as leftovers.
                        max_stock_width = float(max_panel_width)
                        needs_width_cut = stock_width_used < (max_stock_width - 5.0)
                        scrap_pieces = []
                        record_stock = leftover_tracker is not None or stock_steps is not None

                        if record_stock and (not needs_width_cut) and (not is_rectangular):
                            # Full-width L-cut from a new stock panel: keep usable geometric scraps.
                            # Scraps depend only on the piece shape, so they can be replayed later.
                            try:
                                if orientation == 'horizontal':
                                    raw_panel = box(minx, miny, minx + geo_width_x, miny + p_height)
                                else:
                                    raw_panel = box(minx, miny, minx + p_width, miny + geo_height_y)
                                waste_poly = raw_panel.difference(part)
                                if not waste_poly.is_empty:
                                    geoms = waste_poly.geoms if hasattr(waste_poly, 'geoms') else [waste_poly]
                                    for waste_piece in geoms:
                                        if waste_piece.area > 5000.0:
                                            wm_minx, wm_miny, wm_maxx, wm_maxy = waste_piece.bounds
                                            w_val = (wm_maxy - wm_miny) if orientation == 'horizontal' else (wm_maxx - wm_minx)
                                            l_val = (wm_maxx - wm_minx) if orientation == 'horizontal' else (wm_maxy - wm_miny)
                                            if w_val > 50.0 and l_val > 50.0:
                                                scrap_pieces.append((l_val, ceiling_thickness, w_val))
                            except Exception:
                                scrap_pieces = []

                        if leftover_tracker and needs_width_cut:
                            compatible_leftover = leftover_tracker.find_compatible_leftover(
                                needed_width=stock_width_used,
                                needed_length=stock_length,
                                needed_thickness=ceiling_thickness,
                                panel_settings=normalized_panel_settings,
                            )
                            if compatible_leftover:
                                leftover_tracker.use_leftover(compatible_leftover, stock_width_used)
                                from_leftover = True
                                is_cut = True
                                leftover_note = f"From leftover {compatible_leftover['id']}"
                                cut_notes = f"{leftover_note}; {cut_notes}" if cut_notes else leftover_note
                            else:
                                leftover_width = max_stock_width - stock_width_used
                                if leftover_width > 5.0:
                                    leftover_tracker.add_leftover(
                                        length=stock_length,
                                        thickness=ceiling_thickness,
                                        width_remaining=leftover_width,
                                        panel_settings=normalized_panel_settings,
                                    )
                                is_cut = True
                                if cut_notes:
                                    cut_notes = f"Cut from full panel; {cut_notes}"
                                else:
                                    cut_notes = "Cut from full panel"
                        elif leftover_tracker and scrap_pieces:
                            for l_val, scrap_thickness, w_val in scrap_pieces:
                                leftover_tracker.add_leftover(
                                    l_val,
                                    scrap_thickness,
                                    w_val,
                                    panel_settings=normalized_panel_settings,
                                )

                        if stock_steps is not None:
                            stock_steps.append({
                                'needs_width_cut': needs_width_cut,
                                'stock_width_used': stock_width_used,
                                'stock_length': stock_length,
                                'thickness': ceiling_thickness,
                                'max_stock_width': max_stock_width,
                                'panel_settings': normalized_panel_settings,
                                'scraps': scrap_pieces,
                            })

                        panel_data = {
                            'panel_id': f"CP_RAW_{panel_counter:03d}",
                            'start_x': final_start_x,
                            'start_y': final_start_y,
                            'width': final_draw_width,
                            'length': final_draw_length,
                            'thickness': ceiling_thickness,
                            'is_cut': is_cut,
                            'cut_notes': cut_notes,
                            'from_leftover': from_leftover,
                            'area': final_draw_width * final_draw_length,
                            'shape_points': shape_points,
                        }
                        if normalized_panel_settings is not None:
                            panel_data.update(normalized_panel_settings)
                        panel_data['end_x'] = panel_data['start_x'] + panel_data['width']
                        panel_data['end_y'] = panel_data['start_y'] + panel_data['length']

                        panels.append(panel_data)
                        panel_counter += 1
                        
                    curr_x += p_width
                curr_y += p_height

            return panels

        except Exception as e:
            logger.error(f"Critical error in ceiling shape generation: {e}")
            return []

    @staticmethod
    def _optimize_panels_dense_fallback(panels, room_points):
        """
        Fallback Method: Checks a 5x5 grid of dots inside each panel.
        If ANY dot is inside the room, we keep the panel.
        This allows panels that bridge a corner (L-shape) to be detected even without advanced math.
        """
        optimized_panels = []
        for panel in panels:
            hits = 0
            total_checks = 0
            
            # Check a 5x5 grid of points inside the panel
            step_x = panel['width'] / 5
            step_y = panel['length'] / 5
            
            is_touching = False
            
            for i in range(6): 
                for j in range(6):
                    test_x = panel['start_x'] + (i * step_x)
                    test_y = panel['start_y'] + (j * step_y)
                    
                    # Use existing point-in-polygon check
                    if CeilingService._is_point_in_polygon(test_x, test_y, room_points):
                        hits += 1
                        is_touching = True
                    total_checks += 1
            
            if is_touching:
                coverage = hits / total_checks
                # If partial coverage, it's a cut panel
                if coverage < 0.95:
                    panel['is_cut'] = True
                    panel['cut_notes'] = f"L-Cut (Dense Scan {int(coverage*100)}%)"
                optimized_panels.append(panel)
                
        return optimized_panels

    @staticmethod
    def _analyze_room_shape(room_points, bounding_box, orientation='horizontal'):
        """Analyze room shape to identify distinct rectangular regions (handles rectangular, L, U, H, and general orthogonal concave shapes)
        
        Strategy:
        - If polygon is axis-aligned (orthogonal), decompose into a set of non-overlapping rectangles via horizontal scanline partitioning,
          then greedily merge vertically adjacent rectangles to reduce count.
        - If decomposition fails or polygon is non-orthogonal, fall back to simple bounding-box region.
        """
        try:
            if not room_points or len(room_points) < 3:
                return []
            
            # Convert to tuples
            points = [(float(p['x']), float(p['y'])) for p in room_points]
            # Ensure closed polygon for calculations
            if points[0] != points[-1]:
                points = points + [points[0]]

            if CeilingService._is_axis_aligned(points):
                rects = CeilingService._decompose_orthogonal_polygon_to_rectangles(points)
                if rects:
                    return [{
                        'min_x': r['min_x'],
                        'max_x': r['max_x'],
                        'min_y': r['min_y'],
                        'max_y': r['max_y'],
                        'width': r['max_x'] - r['min_x'],
                        'height': r['max_y'] - r['min_y'],
                        'type': 'rectangular_subregion'
                    } for r in rects]

            # Fallback: single region based on bounding box
            return [{
                'min_x': bounding_box['min_x'],
                'max_x': bounding_box['max_x'],
                'min_y': bounding_box['min_y'],
                'max_y': bounding_box['max_y'],
                'width': bounding_box['width'],
                'height': bounding_box['height'],
                'type': 'rectangular_fallback'
            }]
                
        except Exception as e:
            logger.error(f"Error analyzing room shape: {str(e)}")
            return []

    @staticmethod
    def _is_axis_aligned(points):
        """Return True if every edge of polygon is horizontal or vertical."""
        try:
            if not points or len(points) < 4:
                return False
            for i in range(len(points) - 1):
                x1, y1 = points[i]
                x2, y2 = points[i + 1]
                if not (x1 == x2 or y1 == y2):
                    return False
            return True
        except Exception:
            return False

    @staticmethod
    def _decompose_orthogonal_polygon_to_rectangles(points):
        """Decompose an orthogonal simple polygon (axis-aligned edges) into rectangles.
        
        Method: horizontal scanline between unique sorted Ys.
        - For each horizontal band [y_i, y_{i+1}], compute x-intervals where the polygon interior exists at the band midpoint.
        - Create band rectangles for each [x_left, x_right] across the band.
        - Merge vertically adjacent rectangles with identical x-intervals to reduce count.
        """
        try:
            # Prepare unique sorted y-coordinates
            ys = sorted(set(y for _, y in points))
            if len(ys) < 2:
                return []

            # Helper: find x-intersections of polygon edges with a horizontal line at y0
            def x_intersections(y0):
                xs = []
                for i in range(len(points) - 1):
                    (x1, y1) = points[i]
                    (x2, y2) = points[i + 1]
                    # Consider edges that cross y0 (exclude horizontal edges)
                    if y1 == y2:
                        continue
                    ymin = min(y1, y2)
                    ymax = max(y1, y2)
                    # Include lower bound, exclude upper bound to avoid double counting at vertices
                    if y0 >= ymin and y0 < ymax:
                        # Since edges are vertical or horizontal, here it's vertical (x constant)
                        # But keep general interpolation for safety
                        if x1 == x2:
                            xs.append(x1)
                        else:
                            # Should not happen for orthogonal polygons, but handle robustly
                            t = (y0 - y1) / (y2 - y1)
                            xs.append(x1 + t * (x2 - x1))
                xs.sort()
                return xs

            # Build initial band rectangles
            band_rects = []  # list of dicts with min_x,max_x,min_y,max_y
            for yi in range(len(ys) - 1):
                y_bottom = ys[yi]
                y_top = ys[yi + 1]
                if y_top == y_bottom:
                    continue
                y_mid = (y_bottom + y_top) / 2.0
                xs = x_intersections(y_mid)
                # Pair xs into inside intervals [x0,x1], [x2,x3], ...
                for j in range(0, len(xs), 2):
                    if j + 1 >= len(xs):
                        break
                    x_left = float(xs[j])
                    x_right = float(xs[j + 1])
                    if x_right <= x_left:
                        continue
                    band_rects.append({
                        'min_x': x_left,
                        'max_x': x_right,
                        'min_y': y_bottom,
                        'max_y': y_top
                    })

            if not band_rects:
                return []

            # Merge vertically adjacent rectangles with identical x-intervals
            # Index rectangles by (min_x, max_x), and attempt to merge contiguous y-bands
            from collections import defaultdict
            buckets = defaultdict(list)
            for r in band_rects:
                key = (round(r['min_x'], 6), round(r['max_x'], 6))
                buckets[key].append(r)

            merged_rects = []
            for key, rects in buckets.items():
                # Sort by min_y to merge vertically
                rects.sort(key=lambda r: (r['min_y'], r['max_y']))
                current = None
                for r in rects:
                    if current is None:
                        current = dict(r)
                        continue
                    if abs(r['min_y'] - current['max_y']) < 1e-6:
                        # Adjacent vertically, merge
                        current['max_y'] = r['max_y']
                    else:
                        merged_rects.append(current)
                        current = dict(r)
                if current is not None:
                    merged_rects.append(current)

            # Optional: small-area noise filter (not expected with clean integer coords)
            final_rects = []
            for r in merged_rects:
                w = r['max_x'] - r['min_x']
                h = r['max_y'] - r['min_y']
                if w > 0 and h > 0:
                    final_rects.append(r)

            return final_rects
        except Exception:
            return []

    @staticmethod
    def _detect_l_shape(points):
        """Detect if a room has an L-shape by analyzing its geometry"""
        try:
            if len(points) < 4:
                return False
            
            # Calculate room dimensions
            x_coords = [p[0] for p in points]
            y_coords = [p[1] for p in points]
            
            min_x, max_x = min(x_coords), max(x_coords)
            min_y, max_y = min(y_coords), max(y_coords)
            
            room_width = max_x - min_x
            room_height = max_y - min_y
            
            # Calculate room area
            room_area = room_width * room_height
            
            # Calculate actual polygon area using shoelace formula
            actual_area = CeilingService._calculate_polygon_area(points)
            
            # If actual area is significantly less than bounding box area, it's likely L-shaped
            area_ratio = actual_area / room_area
            
            # L-shaped rooms typically have area ratio < 0.8
            return area_ratio < 0.8
            
        except Exception as e:
            return False

    @staticmethod
    def _calculate_polygon_area(points):
        """Calculate polygon area using shoelace formula"""
        try:
            n = len(points)
            if n < 3:
                return 0
            
            area = 0
            for i in range(n):
                j = (i + 1) % n
                area += points[i][0] * points[j][1]
                area -= points[j][0] * points[i][1]
            
            return abs(area) / 2
            
        except Exception:
            return 0

    @staticmethod
    def _split_l_shaped_room(points, bounding_box, orientation='horizontal'):
        """Split L-shaped room into rectangular regions optimized for given orientation"""
        try:
            
            # Convert points to find coordinates
            x_coords = [p[0] for p in points]
            y_coords = [p[1] for p in points]
            
            # Find the cutout coordinates (inner corner of L)
            cutout_x = None
            cutout_y = None
            
            # Find the inner corner by looking for a point that's not at the extremes
            for point in points:
                x, y = point
                if (x != min(x_coords) and x != max(x_coords) and 
                    y != min(y_coords) and y != max(y_coords)):
                    if cutout_x is None or (x > cutout_x and y > cutout_y):
                        cutout_x = x
                        cutout_y = y
            
            
            if not cutout_x or not cutout_y:
                return []
            
            # Choose split strategy based on orientation
            if orientation == 'vertical':
                # VERTICAL SPLIT: Split at x=cutout_x to maximize panel length (height)
                return CeilingService._create_vertical_split_regions(
                    x_coords, y_coords, cutout_x, cutout_y
                )
            else:
                # HORIZONTAL SPLIT: Split at y=cutout_y (current approach)
                return CeilingService._create_horizontal_split_regions(
                    x_coords, y_coords, cutout_x, cutout_y
                )
            
        except Exception as e:
            return []

    @staticmethod
    def _create_vertical_split_regions(x_coords, y_coords, cutout_x, cutout_y):
        """Create regions using VERTICAL split at x=cutout_x for maximum panel length"""
        try:
            regions = []
            
            # Region 1: Bottom-left area ONLY (below Room 144)
            # From x=0 to x=cutout_x, from y=cutout_y to y=max (NOT full height!)
            region1 = {
                'min_x': min(x_coords),
                'max_x': cutout_x,
                'min_y': cutout_y,  # Start BELOW Room 144
                'max_y': max(y_coords),
                'width': cutout_x - min(x_coords),
                'height': max(y_coords) - cutout_y,  # Only the bottom part
                'type': 'bottom_left_vertical_arm'
            }
            regions.append(region1)
            
            # Region 2: Right side (the right arm of L-shape)
            # From x=cutout_x to x=max, full height - THIS GETS 10000mm LENGTH!
            region2 = {
                'min_x': cutout_x,
                'max_x': max(x_coords),
                'min_y': min(y_coords),
                'max_y': max(y_coords),
                'width': max(x_coords) - cutout_x,
                'height': max(y_coords) - min(y_coords),  # FULL 10000mm!
                'type': 'right_vertical_arm'
            }
            regions.append(region2)
            
            return regions
            
        except Exception as e:
            return []

    @staticmethod
    def _create_horizontal_split_regions(x_coords, y_coords, cutout_x, cutout_y):
        """Create regions using HORIZONTAL split at y=cutout_y (current approach)"""
        try:
            regions = []
            
            # Region 1: Top-right rectangle (only the right part, not covering Room 144)
            region1 = {
                'min_x': cutout_x,  # Start from cutout_x (8036), not min_x (0)
                'max_x': max(x_coords),
                'min_y': min(y_coords),
                'max_y': cutout_y,
                'width': max(x_coords) - cutout_x,
                'height': cutout_y - min(y_coords),
                'type': 'top_right_arm'
            }
            regions.append(region1)
            
            # Region 2: Bottom horizontal strip (full width, below Room 144)
            region2 = {
                'min_x': min(x_coords),
                'max_x': max(x_coords),
                'min_y': cutout_y,
                'max_y': max(y_coords),
                'width': max(x_coords) - min(x_coords),
                'height': max(y_coords) - cutout_y,
                'type': 'bottom_arm'
            }
            regions.append(region2)
            
            return regions
            
        except Exception as e:
            return []

    @staticmethod
    def _find_l_shape_corner(points):
        """Find the main corner point of an L-shaped room"""
        try:
            if len(points) < 4:
                return None
            
            # Find the point that creates the largest angle (likely the L corner)
            max_angle = 0
            corner_point = None
            
            for i in range(len(points)):
                prev_i = (i - 1) % len(points)
                next_i = (i + 1) % len(points)
                
                # Calculate angle at this point
                angle = CeilingService._calculate_angle(
                    points[prev_i], points[i], points[next_i]
                )
                
                if angle > max_angle:
                    max_angle = angle
                    corner_point = {'x': points[i][0], 'y': points[i][1]}
            
            return corner_point
            
        except Exception as e:
            return None

    @staticmethod
    def _calculate_angle(p1, p2, p3):
        """Calculate angle at point p2 between lines p1-p2 and p2-p3"""
        try:
            import math
            
            # Vector 1: p1 to p2
            v1x = p1[0] - p2[0]
            v1y = p1[1] - p2[1]
            
            # Vector 2: p3 to p2
            v2x = p3[0] - p2[0]
            v2y = p3[1] - p2[1]
            
            # Calculate dot product
            dot_product = v1x * v2x + v1y * v2y
            
            # Calculate magnitudes
            mag1 = math.sqrt(v1x * v1x + v1y * v1y)
            mag2 = math.sqrt(v2x * v2x + v2y * v2y)
            
            if mag1 == 0 or mag2 == 0:
                return 0
            
            # Calculate angle
            cos_angle = dot_product / (mag1 * mag2)
            cos_angle = max(-1, min(1, cos_angle))  # Clamp to valid range
            
            angle = math.acos(cos_angle)
            return math.degrees(angle)
            
        except Exception:
            return 0

    @staticmethod
    def _generate_panels_for_region(region, orientation, max_panel_width, start_panel_id, panel_length='auto', leftover_tracker=None, ceiling_thickness=20.0, panel_settings=None):
        """Generate panels for a specific rectangular region with leftover tracking"""
        try:
            panels = []
            panel_id = start_panel_id
            MAX_PANEL_WIDTH = 1150  # Standard maximum panel width
            PANEL_THICKNESS = ceiling_thickness  # Use actual ceiling thickness
            normalized_panel_settings = (
                _normalize_ceiling_panel_settings(panel_settings) if panel_settings is not None else None
            )
            if orientation == 'horizontal':
                # Panels run left to right (horizontal strips)
                if panel_length == 'auto':
                    # Use full region width when auto (equivalent to panel_length_option = 1)
                    panel_width = region['width']
                else:
                    panel_width = float(panel_length)
                    
                current_x = region['min_x']
                
                while current_x < region['max_x']:
                    current_panel_width = min(panel_width, region['max_x'] - current_x)
                    current_y = region['min_y']
                    
                    # Create panels for this column
                    while current_y < region['max_y']:
                        panel_height = min(max_panel_width, region['max_y'] - current_y)
                        
                        if panel_height > 0 and current_panel_width > 0:
                            # Check if this panel will be a cut panel (extends beyond room boundaries)
                            is_cut = False
                            cut_notes = ""
                            from_leftover = False
                            
                            # LEFTOVER TRACKING: Check if we need a cut panel
                            if panel_height < MAX_PANEL_WIDTH:
                                # This panel needs to be cut
                                if leftover_tracker:
                                    # Try to find a compatible leftover
                                    compatible_leftover = leftover_tracker.find_compatible_leftover(
                                        needed_width=panel_height,
                                        needed_length=current_panel_width,
                                        needed_thickness=PANEL_THICKNESS,
                                        panel_settings=normalized_panel_settings,
                                    )
                                    
                                    if compatible_leftover:
                                        # Use the leftover
                                        leftover_tracker.use_leftover(compatible_leftover, panel_height)
                                        is_cut = True
                                        cut_notes = f"From leftover {compatible_leftover['id']}"
                                        from_leftover = True
                                    else:
                                        # No leftover available, cut from full panel
                                        is_cut = True
                                        cut_notes = "Cut from full panel"
                                        
                                        # Create leftover from the cut
                                        leftover_width = MAX_PANEL_WIDTH - panel_height
                                        if leftover_width > 0:
                                            leftover_tracker.add_leftover(
                                                length=current_panel_width,
                                                thickness=PANEL_THICKNESS,
                                                width_remaining=leftover_width,
                                                panel_settings=normalized_panel_settings,
                                            )
                                else:
                                    # No tracker, just mark as cut
                                    if panel_height < max_panel_width:
                                        is_cut = True
                                        cut_notes = "Non-standard size"
                            
                            # Additional cut checks
                            if (current_x + current_panel_width > region['max_x'] or 
                                current_y + panel_height > region['max_y']):
                                is_cut = True
                                if cut_notes and cut_notes != "Non-standard size":
                                    cut_notes += ", Boundary extension"
                                else:
                                    cut_notes = "Boundary extension"
                            
                            panels.append({
                                'start_x': current_x,
                                'start_y': current_y,
                                'end_x': current_x + current_panel_width,
                                'end_y': current_y + panel_height,
                                'width': current_panel_width,
                                'length': panel_height,
                                'is_cut': is_cut,
                                'cut_notes': cut_notes,
                                'panel_id': f"CP_H_{panel_id:03d}",
                                'coverage': 1.0,
                                'area': current_panel_width * panel_height,
                                'region_type': region['type']
                            })
                            panel_id += 1
                        
                        current_y += panel_height
                    
                    current_x += panel_width
                    
            else:  # vertical orientation
                # Panels run up and down (vertical strips)
                if panel_length == 'auto':
                    # Use full region height when auto (equivalent to panel_length_option = 1)
                    panel_height = region['height']
                else:
                    panel_height = float(panel_length)
                    
                current_y = region['min_y']
                
                while current_y < region['max_y']:
                    current_panel_height = min(panel_height, region['max_y'] - current_y)
                    current_x = region['min_x']
                    
                    # Create panels for this row
                    while current_x < region['max_x']:
                        panel_width = min(max_panel_width, region['max_x'] - current_x)
                        
                        if panel_width > 0 and current_panel_height > 0:
                            # Check if this panel will be a cut panel (extends beyond room boundaries)
                            is_cut = False
                            cut_notes = ""
                            from_leftover = False
                            
                            # LEFTOVER TRACKING: Check if we need a cut panel
                            if panel_width < MAX_PANEL_WIDTH:
                                # This panel needs to be cut
                                if leftover_tracker:
                                    # Try to find a compatible leftover
                                    compatible_leftover = leftover_tracker.find_compatible_leftover(
                                        needed_width=panel_width,
                                        needed_length=current_panel_height,
                                        needed_thickness=PANEL_THICKNESS,
                                        panel_settings=normalized_panel_settings,
                                    )
                                    
                                    if compatible_leftover:
                                        # Use the leftover
                                        leftover_tracker.use_leftover(compatible_leftover, panel_width)
                                        is_cut = True
                                        cut_notes = f"From leftover {compatible_leftover['id']}"
                                        from_leftover = True
                                    else:
                                        # No leftover available, cut from full panel
                                        is_cut = True
                                        cut_notes = "Cut from full panel"
                                        
                                        # Create leftover from the cut
                                        leftover_width = MAX_PANEL_WIDTH - panel_width
                                        if leftover_width > 0:
                                            leftover_tracker.add_leftover(
                                                length=current_panel_height,
                                                thickness=PANEL_THICKNESS,
                                                width_remaining=leftover_width,
                                                panel_settings=normalized_panel_settings,
                                            )
                                else:
                                    # No tracker, just mark as cut
                                    if panel_width < max_panel_width:
                                        is_cut = True
                                        cut_notes = "Non-standard size"
                            
                            # Additional cut checks
                            if (current_x + panel_width > region['max_x'] or 
                                current_y + current_panel_height > region['max_y']):
                                is_cut = True
                                if cut_notes and cut_notes != "Non-standard size":
                                    cut_notes += ", Boundary extension"
                                else:
                                    cut_notes = "Boundary extension"
                            
                            panels.append({
                                'start_x': current_x,
                                'start_y': current_y,
                                'end_x': current_x + panel_width,
                                'end_y': current_y + current_panel_height,
                                'width': panel_width,
                                'length': current_panel_height,
                                'is_cut': is_cut,
                                'cut_notes': cut_notes,
                                'panel_id': f"CP_V_{panel_id:03d}",
                                'coverage': 1.0,
                                'area': panel_width * current_panel_height,
                                'region_type': region['type']
                            })
                            panel_id += 1
                        
                        current_x += panel_width
                    
                    current_y += panel_height
            
            # Panel width optimization removed as requested - return panels as-is
            return panels
            
        except Exception as e:
            return []

    @staticmethod
    def _optimize_panels_for_room_shape(panels, room_points, bounding_box):
        """Optimize panel placement to ensure they fit within the actual room boundaries"""
        try:
            optimized_panels = []
            
            for panel in panels:
                # Check if panel is fully within room boundaries
                panel_coverage = CeilingService._calculate_enhanced_panel_coverage(
                    panel['start_x'], panel['start_y'], 
                    panel['width'], panel['length'], room_points
                )
                
                if panel_coverage > 0.5:  # Only keep panels with >50% coverage
                    # Adjust panel dimensions to fit within room
                    adjusted_panel = CeilingService._adjust_panel_to_room_boundaries(
                        panel, room_points
                    )
                    
                    if adjusted_panel:
                        optimized_panels.append(adjusted_panel)
            
            return optimized_panels
            
        except Exception as e:
            return panels

    @staticmethod
    def _adjust_panel_to_room_boundaries(panel, room_points):
        """Adjust panel dimensions to fit within room boundaries"""
        try:
            # This is a simplified adjustment - in a full implementation,
            # you would use more sophisticated clipping algorithms
            
            # For now, we'll just check if the panel is mostly within the room
            panel_coverage = CeilingService._calculate_enhanced_panel_coverage(
                panel['start_x'], panel['start_y'], 
                panel['width'], panel['length'], room_points
            )
            
            if panel_coverage > 0.8:
                # Panel is mostly within room - keep as is
                return panel
            elif panel_coverage > 0.3:
                # Panel is partially within room - mark as cut
                panel['is_cut'] = True
                panel['cut_notes'] = f"Shape adjusted - {panel_coverage:.1%} coverage"
                return panel
            else:
                # Panel is mostly outside room - discard
                return None
                
        except Exception as e:
            return panel

    @staticmethod
    def _generate_simple_panels_fallback(bounding_box, room_points, orientation, max_panel_width, panel_length='auto'):
        """Fallback to simple panel generation if shape-aware approach fails"""
        try:
            # This is the original simple approach as a fallback
            if orientation == 'horizontal':
                return CeilingService._generate_simple_horizontal_panels(
                    bounding_box, room_points, max_panel_width, panel_length
                )
            else:
                return CeilingService._generate_simple_vertical_panels(
                    bounding_box, room_points, max_panel_width, panel_length
                )
        except Exception as e:
            return []

    @staticmethod
    def _generate_simple_horizontal_panels(bounding_box, room_points, max_panel_width, panel_length='auto'):
        """Simple horizontal panel generation as fallback"""
        try:
            panels = []
            panel_id = 1
            
            # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
            room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
            room_width = room_bounding_box['width']
            
            # Calculate panel width based on user's choice
            if panel_length == 'auto':
                # Use full room width when auto (equivalent to panel_length_option = 1)
                panel_width = room_width
            else:
                # Use user's custom panel length
                panel_width = float(panel_length)
                
            # Simple grid-based approach using room-specific bounding box
            current_x = room_bounding_box['min_x']
            while current_x < room_bounding_box['max_x']:
                current_panel_width = min(panel_width, room_bounding_box['max_x'] - current_x)
                current_y = room_bounding_box['min_y']
                
                while current_y < room_bounding_box['max_y']:
                    panel_height = min(max_panel_width, room_bounding_box['max_y'] - current_y)
                    
                    if panel_height > 0 and current_panel_width > 0:
                        # Check if this panel will be a cut panel
                        is_cut = False
                        if (current_x + current_panel_width > room_bounding_box['max_x'] or 
                            current_y + panel_height > room_bounding_box['max_y']):
                            is_cut = True
                        
                        panels.append({
                            'start_x': current_x,
                            'start_y': current_y,
                            'end_x': current_x + current_panel_width,
                            'end_y': current_y + panel_height,
                            'width': current_panel_width,
                            'length': panel_height,
                            'is_cut': is_cut,
                            'panel_id': f"CP_H_{panel_id:03d}",
                            'coverage': 1.0,
                            'area': current_panel_width * panel_height
                        })
                        panel_id += 1
                    
                    current_y += panel_height
                
                current_x += panel_width
            
            # Panel width optimization removed as requested - return panels as-is
            return panels
            
        except Exception as e:
            return []

    @staticmethod
    def _generate_simple_vertical_panels(bounding_box, room_points, max_panel_width, panel_length='auto'):
        """Simple vertical panel generation as fallback"""
        try:
            panels = []
            panel_id = 1
            
            # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
            room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
            room_height = room_bounding_box['height']
            
            # Calculate panel height based on user's choice
            if panel_length == 'auto':
                # Use full room height when auto (equivalent to panel_length_option = 1)
                panel_height = room_height
            else:
                # Use user's custom panel length
                panel_height = float(panel_length)
                
            # Simple grid-based approach using room-specific bounding box
            current_y = room_bounding_box['min_y']
            while current_y < room_bounding_box['max_y']:
                current_panel_height = min(panel_height, room_bounding_box['max_y'] - current_y)
                current_x = room_bounding_box['min_x']
                
                while current_x < room_bounding_box['max_x']:
                    panel_width = min(max_panel_width, room_bounding_box['max_x'] - current_x)
                    
                    if panel_width > 0 and current_panel_height > 0:
                        # Check if this panel will be a cut panel
                        is_cut = False
                        if (current_x + panel_width > room_bounding_box['max_x'] or 
                            current_y + current_panel_height > room_bounding_box['max_y']):
                            is_cut = True
                        
                        panels.append({
                            'start_x': current_x,
                            'start_y': current_y,
                            'end_x': current_x + panel_width,
                            'end_y': current_y + current_panel_height,
                            'width': panel_width,
                            'length': current_panel_height,
                            'is_cut': is_cut,
                            'panel_id': f"CP_V_{panel_id:03d}",
                            'coverage': 1.0,
                            'area': panel_width * current_panel_height
                        })
                        panel_id += 1
                    
                    current_x += panel_width
                
                current_y += current_panel_height
            
            # Panel width optimization removed as requested - return panels as-is
            return panels
            
        except Exception as e:
            return []

    @staticmethod
    def _calculate_merged_waste(merged_panels, rooms, merged_bounding_box):
        """Calculate the total waste area for the merged project approach"""
        total_waste_area = 0.0
        for room_info in rooms:
            room_waste_area = 0.0
            for panel in merged_panels:
                if CeilingService._panel_covers_room(panel, room_info):
                    room_waste_area += panel['width'] * panel['length']
            total_waste_area += room_waste_area
        return total_waste_area

    @staticmethod
    def _calculate_merge_benefits(rooms, merged_bounding_box, merged_panels):
        """Calculate benefits of merging rooms for ceiling planning"""
        total_individual_waste = 0.0
        for room_info in rooms:
            room_waste_area = 0.0
            for panel in merged_panels:
                if CeilingService._panel_covers_room(panel, room_info):
                    room_waste_area += panel['width'] * panel['length']
            total_individual_waste += room_waste_area
        
        # Calculate the total area of the merged bounding box
        merged_total_area = merged_bounding_box['width'] * merged_bounding_box['height']
        
        # Calculate the total area of all individual rooms
        total_individual_rooms_area = sum(room_info['area'] for room_info in rooms)
        
        # Calculate the total waste percentage if each room were planned separately
        total_waste_percentage_if_separate = (total_individual_waste / total_individual_rooms_area * 100) if total_individual_rooms_area > 0 else 0
        
        # Calculate the total waste percentage if the entire project were planned as one ceiling
        total_waste_percentage_if_merged = (total_individual_waste / merged_total_area * 100) if merged_total_area > 0 else 0
        
        # Calculate the waste savings percentage
        waste_savings_percentage = total_waste_percentage_if_separate - total_waste_percentage_if_merged
        
        return {
            'total_individual_waste': total_individual_waste,
            'total_individual_rooms_area': total_individual_rooms_area,
            'merged_total_area': merged_total_area,
            'waste_savings_percentage': waste_savings_percentage
        }

    @staticmethod
    def _panel_covers_room(panel, room_info):
        """Check if a panel covers a specific room's area"""
        
        # Calculate panel center
        panel_center_x = (panel['start_x'] + panel['end_x']) / 2
        panel_center_y = (panel['start_y'] + panel['end_y']) / 2
        
        # Check if panel center is within room's bounding box
        if panel_center_x >= room_info['bounding_box']['min_x'] and \
           panel_center_x <= room_info['bounding_box']['max_x'] and \
           panel_center_y >= room_info['bounding_box']['min_y'] and \
           panel_center_y <= room_info['bounding_box']['max_y']:
            return True
        return False

    @staticmethod
    def _calculate_room_waste(panels, room_info, orientation, leftover_tracker=None):
        """Calculate waste AREA for a room with given panels and orientation
        
        Returns the waste area in mm². Callers should calculate percentage using:
        waste% = (waste_area / total_panel_area) × 100%
        
        Note: Leftover reuse reduces the number of full panels needed,
        which is reflected in the panel count.
        """
        try:
            if not panels:
                return 0.0
            
            # Calculate total panel area
            total_panel_area = sum(panel['width'] * panel['length'] for panel in panels)
            
            # Calculate room area
            room_area = room_info['area']
            
            # Calculate waste area (NOT percentage)
            waste_area = max(0, total_panel_area - room_area)
            
            return waste_area
            
        except Exception as e:
            return 0.0

    @staticmethod
    def _generate_panels_for_merged_area(bounding_box, all_points):
        """Generate panels for a merged project area"""
        try:
            # For merged approach, we'll use horizontal orientation as default
            # This can be enhanced later to test both orientations
            return CeilingService._generate_horizontal_panels(bounding_box, all_points, 1150, 'auto')
            
        except Exception as e:
            return []

    @staticmethod
    def _calculate_merged_waste(merged_panels, rooms, merged_bounding_box):
        """Calculate the total waste area for the merged project approach"""
        try:
            # total_waste_area = 0.0  # Unused variable
            total_room_area = sum(room_info['area'] for room_info in rooms)
            
            # Calculate total panel area
            total_panel_area = sum(panel['width'] * panel['length'] for panel in merged_panels)
            
            # Waste is the difference between panel area and room area
            waste_area = max(0, total_panel_area - total_room_area)
            
            return waste_area
            
        except Exception as e:
            return 0.0

    @staticmethod
    def _calculate_merge_benefits(rooms, merged_bounding_box, merged_panels):
        """Calculate benefits of merging rooms for ceiling planning"""
        try:
            # Calculate the total area of the merged bounding box
            merged_total_area = merged_bounding_box['width'] * merged_bounding_box['height']
            
            # Calculate the total area of all individual rooms
            total_individual_rooms_area = sum(room_info['area'] for room_info in rooms)
            
            # Calculate potential waste reduction
            potential_waste_reduction = merged_total_area - total_individual_rooms_area
            
            # Calculate efficiency improvement
            efficiency_improvement = (total_individual_rooms_area / merged_total_area * 100) if merged_total_area > 0 else 0
            
            return {
                'merged_total_area': merged_total_area,
                'total_individual_rooms_area': total_individual_rooms_area,
                'potential_waste_reduction': potential_waste_reduction,
                'efficiency_improvement': efficiency_improvement,
                'merge_advantage': potential_waste_reduction > 0
            }
            
        except Exception as e:
            return {
                'merged_total_area': 0,
                'total_individual_rooms_area': 0,
                'potential_waste_reduction': 0,
                'efficiency_improvement': 0,
                'merge_advantage': False,
                'error': str(e)
            }

    @staticmethod
    def generate_project_ceiling_plan(project_id):
        """Generate ceiling plans for an entire project using height-based grouping"""
        from .models import Project
        
        try:
            project = Project.objects.get(id=project_id)
            height_analysis = CeilingService.analyze_project_heights(project_id)
            
            if 'error' in height_analysis:
                raise ValueError(height_analysis['error'])
            
            generated_plans = []
            
            if height_analysis['all_same_height']:
                # All rooms have same height - generate unified project ceiling plan
                unified_plan = CeilingService._generate_unified_project_ceiling_plan(
                    project, height_analysis['height_groups']
                )
                generated_plans.append(unified_plan)
            else:
                # Different heights - generate separate plans for each height group
                for height, group_data in height_analysis['height_groups'].items():
                    group_plan = CeilingService._generate_height_group_ceiling_plan(
                        project, height, group_data
                    )
                    generated_plans.append(group_plan)
            
            return {
                'project_id': project_id,
                'project_name': project.name,
                'generated_plans': generated_plans,
                'total_plans': len(generated_plans),
                'approach_used': height_analysis['recommended_strategy']
            }
            
        except Project.DoesNotExist:
            raise ValueError('Project not found')
        except Exception as e:
            raise e

    @staticmethod
    def _find_connected_rooms(rooms):
        """Find rooms that are connected (share walls or are adjacent)"""
        # This is a simplified implementation
        # In a real scenario, you might want to analyze wall connections
        connected_groups = []
        processed_rooms = set()
        
        for room in rooms:
            if room.id in processed_rooms:
                continue
                
            # Start a new connected group
            current_group = [{'id': room.id, 'name': room.room_name}]
            processed_rooms.add(room.id)
            
            # Find rooms that might be connected (simplified logic)
            # This could be enhanced with actual wall connection analysis
            for other_room in rooms:
                if other_room.id not in processed_rooms:
                    # Simple proximity check (rooms within certain distance)
                    if CeilingService._rooms_are_adjacent(room, other_room):
                        current_group.append({'id': other_room.id, 'name': other_room.room_name})
                        processed_rooms.add(other_room.id)
            
            connected_groups.append(current_group)
        
        return connected_groups

    @staticmethod
    def _rooms_are_adjacent(room1, room2):
        """Check if two rooms are adjacent (simplified implementation)"""
        try:
            # This is a simplified check - in reality you'd analyze wall connections
            # For now, we'll assume rooms are adjacent if they're in the same project
            # and have similar coordinates
            if not room1.room_points or not room2.room_points:
                return False
            
            # Validate room points
            if not isinstance(room1.room_points, list) or not isinstance(room2.room_points, list):
                return False
            
            # Check if points have valid structure
            for point in room1.room_points + room2.room_points:
                if not isinstance(point, dict) or 'x' not in point or 'y' not in point:
                    return False
                if not isinstance(point['x'], (int, float)) or not isinstance(point['y'], (int, float)):
                    return False
            
            # Calculate room centers
            center1_x = sum(p['x'] for p in room1.room_points) / len(room1.room_points)
            center1_y = sum(p['y'] for p in room1.room_points) / len(room1.room_points)
            center2_x = sum(p['x'] for p in room2.room_points) / len(room2.room_points)
            center2_y = sum(p['y'] for p in room2.room_points) / len(room2.room_points)
            
            # Calculate distance between centers
            distance = ((center2_x - center1_x) ** 2 + (center2_y - center1_y) ** 2) ** 0.5
            
            # Consider rooms adjacent if they're within reasonable distance
            # This is a simplified approach - real implementation would check wall connections
            return distance < 1000  # 1 meter threshold
        except Exception as e:
            # Log the error and return False to prevent crashes
            return False

    @staticmethod
    def _generate_unified_project_ceiling_plan(project, height_groups):
        """Generate a unified ceiling plan for the entire project when all rooms have same height"""
        from .models import CeilingPlan, CeilingPanel
        
        # Get all rooms from the height group
        all_rooms = []
        for height, group_data in height_groups.items():
            all_rooms.extend(group_data['rooms'])
        
        # Calculate project bounding box
        all_points = []
        for room_data in all_rooms:
            all_points.extend(room_data['points'])
        
        project_bounding_box = CeilingService._calculate_project_bounding_box(all_points)
        
        # Generate panels for the entire project area
        panels = CeilingService._generate_panel_layout(
            project_bounding_box, all_points, 1150, 'auto'
        )
        
        # Create ceiling plans for each room
        created_plans = []
        for room_data in all_rooms:
            room = Room.objects.get(id=room_data['id'])
            
            # Filter panels that belong to this room
            room_panels = CeilingService._filter_panels_for_room(panels, room_data['points'])
            
            # Create or update ceiling plan for this room
            ceiling_plan, created = CeilingPlan.objects.get_or_create(
                room=room,
                defaults={
                    'generation_method': 'unified_project',
                    'total_area': CeilingService._calculate_room_area(room_data['points']),
                    'total_panels': len(room_panels),
                    'full_panels': len([p for p in room_panels if not p['is_cut']]),
                    'cut_panels': len([p for p in room_panels if p['is_cut']])
                }
            )
            
            if not created:
                ceiling_plan.generation_method = 'unified_project'
                ceiling_plan.total_panels = len(room_panels)
                ceiling_plan.full_panels = len([p for p in room_panels if not p['is_cut']])
                ceiling_plan.cut_panels = len([p for p in room_panels if p['is_cut']])
                ceiling_plan.save()
            
            # Clear existing panels and create new ones
            CeilingPanel.objects.filter(room=room).delete()
            
            # Create panel objects for this room
            for panel_data in room_panels:
                CeilingPanel.objects.create(
                    room=room,
                    panel_id=panel_data['panel_id'],
                    start_x=panel_data['start_x'],
                    start_y=panel_data['start_y'],
                    end_x=panel_data['end_x'],
                    end_y=panel_data['end_y'],
                    width=panel_data['width'],
                    length=panel_data['length'],
                    thickness=20.0,
                    material_type='standard',
                    is_cut_panel=panel_data['is_cut'],
                    cut_notes=panel_data.get('cut_notes', ''),
                )
            
            ceiling_plan.update_statistics()
            created_plans.append(ceiling_plan)
        
        return {
            'type': 'unified_project',
            'height': list(height_groups.keys())[0],
            'rooms_covered': len(all_rooms),
            'total_panels': sum(len(CeilingService._filter_panels_for_room(panels, r['points'])) for r in all_rooms),
            'ceiling_plans': created_plans
        }

    @staticmethod
    def _generate_height_group_ceiling_plan(project, height, group_data):
        """Generate ceiling plan for a specific height group"""
        # Generate ceiling plans for each room in the height group
        created_plans = []
        
        for room_data in group_data['rooms']:
            room = Room.objects.get(id=room_data['id'])
            
            # Generate ceiling plan for this individual room
            ceiling_plan = CeilingService.generate_ceiling_plan(room.id)
            created_plans.append(ceiling_plan)
        
        return {
            'type': 'height_group',
            'height': height,
            'rooms_covered': len(group_data['rooms']),
            'total_panels': sum(cp.total_panels for cp in created_plans),
            'ceiling_plans': created_plans
        }

    @staticmethod
    def _calculate_project_bounding_box(all_points):
        """Calculate bounding box for all points across multiple rooms"""
        if not all_points:
            return None
        
        x_coords = [point['x'] for point in all_points]
        y_coords = [point['y'] for point in all_points]
        
        return {
            'min_x': min(x_coords),
            'max_y': max(y_coords),
            'max_x': max(x_coords),
            'min_y': min(y_coords),
            'width': max(x_coords) - min(x_coords),
            'height': max(y_coords) - min(y_coords)
        }

    @staticmethod
    def _filter_panels_for_room(project_panels, room_points):
        """Filter panels that belong to a specific room from project-wide panels"""
        room_panels = []
        
        for panel in project_panels:
            panel_coverage = CeilingService._calculate_panel_coverage([
                {'x': panel['start_x'], 'y': panel['start_y']},
                {'x': panel['end_x'], 'y': panel['start_y']},
                {'x': panel['end_x'], 'y': panel['end_y']},
                {'x': panel['start_x'], 'y': panel['end_y']}
            ], room_points)
            
            if panel_coverage > 0.1:  # Panel has significant coverage in this room
                room_panels.append(panel)
        
        return room_panels 

    @staticmethod
    def _calculate_merge_benefits(rooms, merged_bounding_box, merged_panels):
        """Calculate benefits of merging rooms for ceiling planning"""
        try:
            # Calculate the total area of the merged bounding box
            merged_total_area = merged_bounding_box['width'] * merged_bounding_box['height']
            
            # Calculate the total area of all individual rooms
            total_individual_rooms_area = sum(room_info['area'] for room_info in rooms)
            
            # Calculate potential waste reduction
            potential_waste_reduction = merged_total_area - total_individual_rooms_area
            
            # Calculate efficiency improvement
            efficiency_improvement = (total_individual_rooms_area / merged_total_area * 100) if merged_total_area > 0 else 0
            
            return {
                'merged_total_area': merged_total_area,
                'total_individual_rooms_area': total_individual_rooms_area,
                'potential_waste_reduction': potential_waste_reduction,
                'efficiency_improvement': efficiency_improvement,
                'merge_advantage': potential_waste_reduction > 0
            }
            
        except Exception as e:
            return {
                'merged_total_area': 0,
                'total_individual_rooms_area': 0,
                'potential_waste_reduction': 0,
                'efficiency_improvement': 0,
                'merge_advantage': False,
                'error': str(e)
            }

    @staticmethod
    def _analyze_single_room_orientation_strategies(room, panel_width=1150, panel_length='auto', ceiling_thickness=150):
        """Analyze orientation strategies for a single room"""
        try:
            if not room.room_points or len(room.room_points) < 3:
                return {'error': 'Invalid room geometry'}
            
            strategies = []
            room_info = {
                'id': room.id,
                'name': room.room_name,
                'area': CeilingService._calculate_room_area(room.room_points),
                'room_points': room.room_points
            }
            
            # Calculate room bounding box
            xs = [p['x'] if isinstance(p, dict) else p.x for p in room.room_points]
            ys = [p['y'] if isinstance(p, dict) else p.y for p in room.room_points]
            min_x, max_x = min(xs), max(xs)
            min_y, max_y = min(ys), max(ys)
            room_width = max_x - min_x
            room_height = max_y - min_y
            
            # Generate vertical panels for this room
            vertical_panels = CeilingService._generate_shape_aware_panels(
                [room_info], panel_width, panel_length, 'vertical'
            )
            vertical_count = len([p for p in vertical_panels if p.get('room_id') == room.id])
            
            # Generate horizontal panels for this room
            horizontal_panels = CeilingService._generate_shape_aware_panels(
                [room_info], panel_width, panel_length, 'horizontal'
            )
            horizontal_count = len([p for p in horizontal_panels if p.get('room_id') == room.id])
            
            # Add strategies
            strategies.append({
                'strategy_name': 'all_vertical',
                'orientation_type': 'vertical',
                'total_panels': vertical_count,
                'room_width': room_width,
                'room_height': room_height
            })
            
            strategies.append({
                'strategy_name': 'all_horizontal',
                'orientation_type': 'horizontal',
                'total_panels': horizontal_count,
                'room_width': room_width,
                'room_height': room_height
            })
            
            # Recommend based on panel count (fewer panels = less waste typically)
            recommended = 'all_vertical' if vertical_count <= horizontal_count else 'all_horizontal'
            
            return {
                'room_id': room.id,
                'room_name': room.room_name,
                'strategies': strategies,
                'recommended_strategy': recommended
            }
            
        except Exception as e:
            return {'error': f'Failed to analyze room orientation: {str(e)}'}
    
    @staticmethod
    def _generate_panels_for_single_room(room, orientation_strategy, panel_width, panel_length, leftover_tracker=None, ceiling_thickness=150, panel_settings=None):
        """Generate panels for a single room with specified orientation, with optional leftover tracking and reuse."""
        try:
            resolved_panel_settings = panel_settings
            if resolved_panel_settings is None:
                resolved_panel_settings = CeilingService._resolve_ceiling_panel_settings(room=room)
            # Ensure we have valid room_points; if missing/invalid, try to recalculate from walls once
            room_points = getattr(room, 'room_points', None)

            if not room_points or not isinstance(room_points, (list, tuple)) or len(room_points) < 3:
                try:
                    # Lazy import to avoid circular dependencies
                    from .services import RoomService  # type: ignore
                    logger.debug(f"Room {room.id} has invalid room_points; attempting boundary recalculation from walls")
                    if RoomService.recalculate_room_boundary_from_walls(room.id):
                        # Refresh room instance to get updated room_points
                        room.refresh_from_db()
                        room_points = getattr(room, 'room_points', None)
                except Exception as e:
                    logger.error(f"Failed to recalculate room boundary for room {getattr(room, 'id', 'unknown')}: {e}")

            # If still invalid after recalculation, abort gracefully
            if not room_points or not isinstance(room_points, (list, tuple)) or len(room_points) < 3:
                logger.warning(f"Room {getattr(room, 'id', 'unknown')} has no valid room_points even after recalculation; skipping panel generation")
                return []

            # Ensure room_points is a list of dicts
            if isinstance(room_points, list) and len(room_points) > 0:
                # Convert to list of dicts if needed
                if not isinstance(room_points[0], dict):
                    room_points = [
                        {'x': p.x, 'y': p.y} if hasattr(p, 'x') else {'x': p[0], 'y': p[1]}
                        for p in room_points
                    ]
            else:
                logger.warning(f"Room {getattr(room, 'id', 'unknown')} room_points structure is invalid; skipping panel generation")
                return []
            
            # Calculate bounding box for this room
            xs = [p['x'] for p in room_points]
            ys = [p['y'] for p in room_points]
            bounding_box = {
                'min_x': min(xs),
                'max_x': max(xs),
                'min_y': min(ys),
                'max_y': max(ys),
                'width': max(xs) - min(xs),
                'height': max(ys) - min(ys)
            }
            
            # Determine orientation type
            logger.debug(f"Processing room {room.id} ({room.room_name}) with orientation_strategy: {orientation_strategy}")
            
            # Normalize orientation_strategy to handle both 'vertical'/'all_vertical' and 'horizontal'/'all_horizontal'
            strategy_lower = str(orientation_strategy).lower() if orientation_strategy else 'auto'
            
            if strategy_lower in ('all_vertical', 'vertical'):
                orientation_type = 'vertical'
                logger.debug(f"  → Set to VERTICAL (from strategy: {orientation_strategy})")
            elif strategy_lower in ('all_horizontal', 'horizontal'):
                orientation_type = 'horizontal'
                logger.debug(f"  → Set to HORIZONTAL (from strategy: {orientation_strategy})")
            elif strategy_lower == 'auto':
                # Analyze and pick best
                analysis = CeilingService._analyze_single_room_orientation_strategies(
                    room, panel_width, panel_length, 150
                )
                orientation_type = 'vertical' if analysis.get('recommended_strategy') == 'all_vertical' else 'horizontal'
                logger.debug(f"  → AUTO chose {orientation_type.upper()}")
            else:
                orientation_type = 'vertical'  # Default
                logger.warning(f"  → DEFAULTED to VERTICAL (unknown strategy: {orientation_strategy})")
            
            # Calculate Cut L area reduction for this room (for logging)
            cut_l_reduction = CeilingService.calculate_ceiling_area_reduction_for_room(room, ceiling_thickness)
            if cut_l_reduction > 0:
                logger.debug(f"  Room {room.id}: Cut L area reduction = {cut_l_reduction:.2f}mm²")
            
            # Apply per-wall/per-side Cut L adjustment before generation.
            # Using one scalar cut_l_offset shrinks all sides equally, which is incorrect
            # when only one wall is configured as Cut L.
            adjusted_bounding_box = CeilingService.adjust_bounding_box_for_cut_l(
                bounding_box, room, room_points
            )
            adjusted_room_points = CeilingService.adjust_room_points_for_cut_l_offset(
                room_points, room, adjusted_bounding_box, bounding_box
            )
            logger.debug(
                f"  Generating panels: {adjusted_bounding_box['width']}x{adjusted_bounding_box['height']}mm, "
                f"{len(adjusted_room_points)} points, {orientation_type}, cut_l_offset=0.0 (per-side applied)"
            )

            panels = CeilingService._generate_shape_aware_panels(
                adjusted_bounding_box, adjusted_room_points, orientation_type, panel_width, panel_length,
                leftover_tracker, ceiling_thickness, cut_l_offset=0.0,
                panel_settings=resolved_panel_settings,
            )
            
            logger.debug(f"  Generated {len(panels)} raw panels")
            
            # Log leftover usage if tracker is provided
            if leftover_tracker:
                stats = leftover_tracker.get_stats()
                logger.debug(f"  Leftover stats after room {room.id}: {stats['leftovers_created']} created, {stats['leftovers_reused']} reused")
            
            # Assign room_id to all panels
            for panel in panels:
                panel['room_id'] = room.id
                panel['room_name'] = room.room_name
                panel.update(resolved_panel_settings)
            
            logger.debug(f"Successfully generated {len(panels)} panels for room {room.id} ({room.room_name}) with {orientation_type} orientation")
            
            return panels
            
        except Exception as e:
            logger.error(f"Error generating panels for room {room.id}: {str(e)}")
            logger.error(f"  room_points type: {type(room.room_points)}")
            logger.error(f"  room_points value: {room.room_points}")
            import traceback
            logger.error(traceback.format_exc())
            return []
    
    @staticmethod
    def _effective_saved_panel_length(panel_length, custom_panel_length):
        """Panel length value the generator understands.

        Saved plans store either 'auto', a numeric length, or 'custom' plus custom_panel_length.
        """
        if panel_length in (None, '', 'auto'):
            return 'auto'
        if str(panel_length) == 'custom':
            if custom_panel_length:
                return float(custom_panel_length)
            return 'auto'
        return panel_length

    @staticmethod
    def _ceiling_settings_for_untargeted_room(existing_plan, defaults, room=None):
        """Settings for a room that is not the one being edited.

        A room that already has a ceiling plan keeps that plan. Thickness always
        comes from the room definition when the room has one.
        """
        room_thickness = (
            CeilingService._room_ceiling_thickness(room, defaults.get('ceiling_thickness', 150))
            if room is not None
            else defaults.get('ceiling_thickness', 150)
        )
        if existing_plan is None:
            panel_length = defaults.get('panel_length', 'auto')
            custom_panel_length = defaults.get('custom_panel_length')
            return {
                'ceiling_thickness': room_thickness,
                'panel_width': defaults.get('panel_width', CeilingService.DEFAULT_PANEL_WIDTH),
                'panel_length': panel_length,
                'custom_panel_length': custom_panel_length,
                'orientation_strategy': defaults.get('orientation_strategy', 'auto'),
                'support_type': defaults.get('support_type') or 'nylon',
                'support_config': defaults.get('support_config') or {},
                'effective_panel_length': CeilingService._effective_saved_panel_length(
                    panel_length, custom_panel_length
                ),
            }

        panel_length = existing_plan.panel_length or defaults.get('panel_length', 'auto')
        custom_panel_length = existing_plan.custom_panel_length
        support_config = existing_plan.support_config
        if not isinstance(support_config, dict):
            support_config = defaults.get('support_config') or {}
        else:
            support_config = dict(support_config)

        return {
            'ceiling_thickness': room_thickness,
            'panel_width': (
                existing_plan.panel_width
                if existing_plan.panel_width is not None
                else defaults.get('panel_width', CeilingService.DEFAULT_PANEL_WIDTH)
            ),
            'panel_length': panel_length,
            'custom_panel_length': custom_panel_length,
            'orientation_strategy': existing_plan.orientation_strategy or defaults.get('orientation_strategy', 'auto'),
            'support_type': existing_plan.support_type or defaults.get('support_type') or 'nylon',
            'support_config': support_config,
            'effective_panel_length': CeilingService._effective_saved_panel_length(
                panel_length, custom_panel_length
            ),
        }

    @staticmethod
    def _generate_panels_with_room_specific_orientation(project_id, global_panel_width, global_panel_length, 
                                                          global_ceiling_thickness, global_orientation_strategy, room_specific_config):
        """Generate panels for all rooms, with each room using its own orientation, with leftover tracking and reuse"""
        try:
            from .models import Room
            
            # Create leftover tracker for cross-room leftover reuse
            leftover_tracker = LeftoverTracker(context='GENERATION')
            logger.debug("ROOM-SPECIFIC GENERATION STARTING - Created project leftover tracker")
            
            all_panels = []
            rooms = Room.objects.filter(
                project_id=project_id, exclude_from_ceiling=False
            ).select_related('ceiling_plan')
            rooms_count = rooms.count()
            logger.debug(f"Found {rooms_count} rooms in project {project_id}")
            
            if rooms_count == 0:
                logger.error(f"No rooms found for project {project_id}!")
                return [], leftover_tracker
            
            # Get the room ID that has custom configuration
            custom_room_id = room_specific_config.get('room_id')
            
            if custom_room_id is None:
                logger.error("room_specific_config missing 'room_id'!")
                return [], leftover_tracker
            
            # Verify target room exists in queryset
            target_room_exists = rooms.filter(id=custom_room_id).exists()
            logger.debug(f"Target room {custom_room_id} exists in project: {target_room_exists}")
            if not target_room_exists:
                logger.error(f"Target room {custom_room_id} not found in project {project_id}!")
                # Try to get the room directly to see if it exists
                try:
                    target_room = Room.objects.get(id=custom_room_id, project_id=project_id)
                    logger.debug(f"Room {custom_room_id} exists but was filtered out of queryset!")
                except Room.DoesNotExist:
                    logger.error(f"Room {custom_room_id} does not exist in database!")
                    return [], leftover_tracker
                except Exception as e:
                    logger.error(f"Error checking room {custom_room_id}: {e}")
                    return [], leftover_tracker
            
            custom_orientation = room_specific_config.get('orientation_strategy', global_orientation_strategy)
            
            rooms_list = list(rooms)  # Convert to list to ensure we can iterate
            logger.debug(f"Generating ceiling panels for {len(rooms_list)} rooms (room-specific mode)")
            logger.debug(f"  Custom room ID: {custom_room_id}")
            logger.debug(f"  Custom orientation from config: {custom_orientation}")
            logger.debug(f"  Global orientation: {global_orientation_strategy}")
            
            if len(rooms_list) == 0:
                logger.error(f"❌ No rooms found for project {project_id}!")
                return [], leftover_tracker
            
            # Extract room-specific parameters from config
            custom_panel_width = room_specific_config.get('panel_width', global_panel_width) if room_specific_config else global_panel_width
            custom_panel_length = room_specific_config.get('panel_length', global_panel_length) if room_specific_config else global_panel_length
            custom_custom_panel_length = room_specific_config.get('custom_panel_length', None) if room_specific_config else None
            custom_ceiling_thickness = room_specific_config.get('ceiling_thickness', global_ceiling_thickness) if room_specific_config else global_ceiling_thickness
            
            logger.debug(f"Room-specific config values: panel_width={custom_panel_width}, panel_length={custom_panel_length}, ceiling_thickness={custom_ceiling_thickness}")
            
            rooms_processed = 0
            for room in rooms_list:
                rooms_processed += 1
                # Determine orientation for this room
                room_id_str = str(room.id)
                custom_room_id_str = str(custom_room_id) if custom_room_id else None
                
                logger.debug(f"Processing room {room.id} (name: {room.room_name}), comparing with custom_room_id: {custom_room_id} (str: {custom_room_id_str})")
                
                if room_id_str == custom_room_id_str or int(room.id) == int(custom_room_id):
                    # This is the room being updated - use custom orientation and room-specific parameters
                    logger.debug(f"  [MATCH] Room {room.id} matches target room {custom_room_id}")
                    # Normalize orientation: convert 'vertical'/'horizontal' to 'all_vertical'/'all_horizontal'
                    if custom_orientation:
                        orientation_lower = str(custom_orientation).lower()
                        if orientation_lower == 'vertical':
                            room_orientation = 'all_vertical'
                        elif orientation_lower == 'horizontal':
                            room_orientation = 'all_horizontal'
                        else:
                            room_orientation = custom_orientation
                    else:
                        room_orientation = custom_orientation
                    
                    # Use room-specific parameters for this room.
                    # Thickness is the value saved on the room, not the ceiling-tab setting.
                    room_panel_width = custom_panel_width
                    room_panel_length = custom_panel_length
                    room_custom_panel_length = custom_custom_panel_length
                    room_ceiling_thickness = CeilingService._room_ceiling_thickness(room, custom_ceiling_thickness)
                    room_panel_settings = CeilingService._resolve_ceiling_panel_settings(
                        room=room, room_config=room_specific_config
                    )
                    
                    logger.debug(f"  Room {room.id} ({room.room_name}): Using CUSTOM config - orientation={room_orientation}, width={room_panel_width}, length={room_panel_length}, thickness={room_ceiling_thickness}")
                else:
                    # Not the room being edited. Keep its saved thickness, panel size,
                    # and orientation. Global values apply only if this room has no plan yet.
                    existing_plan = getattr(room, 'ceiling_plan', None)
                    saved = CeilingService._ceiling_settings_for_untargeted_room(
                        existing_plan,
                        {
                            'ceiling_thickness': global_ceiling_thickness,
                            'panel_width': global_panel_width,
                            'panel_length': global_panel_length,
                            'custom_panel_length': None,
                            'orientation_strategy': global_orientation_strategy,
                        },
                        room=room,
                    )
                    room_orientation = saved['orientation_strategy']
                    room_panel_width = saved['panel_width']
                    room_panel_length = saved['effective_panel_length']
                    room_custom_panel_length = saved['custom_panel_length']
                    room_ceiling_thickness = saved['ceiling_thickness']
                    room_panel_settings = CeilingService._resolve_ceiling_panel_settings(room=room)
                    logger.debug(
                        f"  Room {room.id} ({room.room_name}): Keeping saved config - "
                        f"orientation={room_orientation}, width={room_panel_width}, "
                        f"length={room_panel_length}, thickness={room_ceiling_thickness}"
                    )
                
                # Generate panels for this room with its specific orientation and parameters (with leftover tracking)
                logger.debug(f"  Generating panels for room {room.id} with: orientation={room_orientation}, width={room_panel_width}, length={room_panel_length}, thickness={room_ceiling_thickness}, faces={room_panel_settings}")
                
                # Check room_points before generation
                room_points = getattr(room, 'room_points', None)
                if room_points:
                    logger.debug(f"  Room {room.id} has {len(room_points)} room_points")
                else:
                    logger.warning(f"  Room {room.id} has NO room_points!")
                
                room_panels = CeilingService._generate_panels_for_single_room(
                    room, room_orientation, room_panel_width, room_panel_length, 
                    leftover_tracker, room_ceiling_thickness, panel_settings=room_panel_settings
                )
                
                logger.debug(f"  > Generated {len(room_panels)} panels for room {room.id}")
                
                # Verify room_id assignment
                if room_panels:
                    sample_panel = room_panels[0]
                    assigned_room_id = sample_panel.get('room_id')
                    logger.debug(f"  Sample panel room_id: {assigned_room_id} (expected: {room.id}, match: {assigned_room_id == room.id})")
                else:
                    logger.warning(f"  ⚠️ No panels generated for room {room.id}!")
                
                # Add to all panels
                all_panels.extend(room_panels)
            
            logger.info(f"Ceiling generation complete: {len(all_panels)} panels across {rooms_processed} rooms")
            
            if len(all_panels) == 0:
                logger.error(f"⚠️ WARNING: No panels were generated for any room in project {project_id}!")
                logger.error(f"  Processed {rooms_count} rooms")
                logger.error(f"  Target room ID: {custom_room_id}")
                # Try to get more info about why panels weren't generated
                for room in rooms[:5]:  # Check first 5 rooms
                    room_points = getattr(room, 'room_points', None)
                    logger.error(f"  Room {room.id} ({room.room_name}): room_points={len(room_points) if room_points else 0}")
            
            # Log leftover statistics
            leftover_stats = leftover_tracker.get_stats()
            logger.debug(f"ROOM-SPECIFIC GENERATION COMPLETE - Leftover stats: {leftover_stats}")
            
            return all_panels, leftover_tracker
            
        except Exception as e:
            logger.error(f"❌ EXCEPTION in _generate_panels_with_room_specific_orientation: {str(e)}")
            import traceback
            logger.error(traceback.format_exc())
            # Return empty list but log the error clearly
            return [], LeftoverTracker(context='GENERATION')
    
    @staticmethod
    def generate_enhanced_ceiling_plan(project_id, orientation_strategy='auto', panel_width=1150, panel_length=None, 
                                      ceiling_thickness=150, custom_panel_length=None, support_type='nylon', support_config=None, room_specific_config=None):
        """Stage 3: Generate enhanced ceiling plan with intelligent panel placement
        
        Features:
        - Handles irregular/complex shapes correctly
        - Distinguishes between waste and reusable cut panels
        - Optimizes panel placement for minimal waste
        - Supports different orientation strategies
        """
        try:
            from .models import CeilingZone, Room

            if panel_length is None:
                panel_length = CeilingService.DEFAULT_PANEL_LENGTH

            zones = list(CeilingZone.objects.filter(project_id=project_id).prefetch_related('rooms', 'ceiling_plan', 'ceiling_panels'))
            zone_room_ids = {room.id for zone in zones for room in zone.rooms.all()}
            zone_room_ids_str = {str(rid) for rid in zone_room_ids}
            no_ceiling_room_ids = CeilingService._get_exclude_from_ceiling_room_ids(project_id)
            combined_exclude_ids = zone_room_ids | no_ceiling_room_ids

            remaining_rooms_qs = Room.objects.filter(project_id=project_id, exclude_from_ceiling=False)
            if zone_room_ids:
                remaining_rooms_qs = remaining_rooms_qs.exclude(id__in=zone_room_ids)
            rooms_exist = remaining_rooms_qs.exists()

            if room_specific_config and room_specific_config.get('room_id'):
                target_room_id = int(room_specific_config.get('room_id'))
                if target_room_id in no_ceiling_room_ids:
                    return {'error': 'This room is marked as not requiring a ceiling.'}
                if str(room_specific_config.get('room_id')) in zone_room_ids_str:
                    return {'error': 'Selected room is part of a merged ceiling zone. Update the zone instead.'}

                logger.debug(f"Room-specific ceiling configuration detected for room {room_specific_config.get('room_id')}")
                logger.debug(f"Config: {room_specific_config}")
                
                # Room-specific generation: generate each room with its own orientation (with leftover tracking)
                logger.debug(f"Calling _generate_panels_with_room_specific_orientation for project {project_id}, room {room_specific_config.get('room_id')}")
                enhanced_panels, project_leftover_tracker = CeilingService._generate_panels_with_room_specific_orientation(
                    project_id, panel_width, panel_length, ceiling_thickness,
                    orientation_strategy, room_specific_config
                )
                
                logger.debug(f"Received {len(enhanced_panels)} panels from _generate_panels_with_room_specific_orientation")
                
                # Get leftover stats from tracker
                leftover_stats = project_leftover_tracker.get_stats()
                logger.debug(f"ROOM-SPECIFIC GENERATION - Leftover stats: {leftover_stats}")
                target_room_id = room_specific_config.get('room_id')
                if target_room_id is not None:
                    # Normalize target_room_id to ensure consistent comparison
                    target_room_id_normalized = int(target_room_id) if target_room_id else None
                    logger.debug(f"Checking for panels for target room ID: {target_room_id} (normalized: {target_room_id_normalized})")
                    logger.debug(f"Total panels generated: {len(enhanced_panels)}")
                    
                    # Log all unique room_ids in generated panels for debugging
                    unique_room_ids = set()
                    for panel in enhanced_panels:
                        room_id = panel.get('room_id')
                        if room_id is not None:
                            unique_room_ids.add(str(room_id))
                    logger.debug(f"Unique room IDs in generated panels: {sorted(unique_room_ids)}")
                    
                    # Check if panels were generated for the target room
                    generated_for_target_room = False
                    matching_panels = []
                    for panel in enhanced_panels:
                        panel_room_id = panel.get('room_id')
                        if panel_room_id is not None:
                            # Try both string and integer comparison
                            if (str(panel_room_id) == str(target_room_id) or 
                                str(panel_room_id) == str(target_room_id_normalized) or
                                int(panel_room_id) == int(target_room_id) or
                                int(panel_room_id) == target_room_id_normalized):
                                generated_for_target_room = True
                                matching_panels.append(panel)
                    
                    logger.debug(f"Found {len(matching_panels)} panels matching target room ID {target_room_id}")
                    
                    if not generated_for_target_room:
                        # Provide more detailed error message
                        error_msg = (
                            f'Failed to regenerate ceiling plan for room {target_room_id} because no panels '
                            f'could be generated. Generated {len(enhanced_panels)} panels total for rooms: {sorted(unique_room_ids)}. '
                            f'Please verify the room geometry and try again.'
                        )
                        logger.error(error_msg)
                        return {'error': error_msg}
                
                # Use a dummy strategy for metadata
                orientation_analysis = CeilingService.analyze_orientation_strategies(
                    project_id, panel_width, panel_length, ceiling_thickness
                )
                if 'error' in orientation_analysis:
                    return {'error': orientation_analysis['error']}
                selected_strategy = orientation_analysis['strategies'][0] if orientation_analysis['strategies'] else {}
                strategy_name = 'mixed'
            elif rooms_exist:
                # Original logic: single orientation for all rooms
                # Get orientation analysis first
                orientation_analysis = CeilingService.analyze_orientation_strategies(
                    project_id,
                    panel_width,
                    panel_length,
                    ceiling_thickness,
                    exclude_room_ids=combined_exclude_ids if combined_exclude_ids else None
                )
                if 'error' in orientation_analysis:
                    return {'error': orientation_analysis['error']}
                
                if orientation_strategy in ('vertical', 'horizontal'):
                    orientation_strategy = f'all_{orientation_strategy}'

                # Determine which strategy to use
                if orientation_strategy == 'auto':
                    # Use the recommended strategy
                    strategy_name = orientation_analysis['recommended_strategy']
                else:
                    # Use the specified strategy
                    strategy_name = orientation_strategy
                    
                # Find the selected strategy
                selected_strategy = None
                for strategy in orientation_analysis['strategies']:
                    if strategy['strategy_name'] == strategy_name:
                        selected_strategy = strategy
                        break
                
                if not selected_strategy:
                    return {'error': f'Strategy {strategy_name} not found'}
                
                # Generate enhanced panels based on the selected strategy with leftover tracking
                enhanced_panels, leftover_stats = CeilingService._generate_enhanced_panels_for_strategy(
                    selected_strategy, project_id, panel_width, panel_length, ceiling_thickness
                )
            else:
                orientation_analysis = {
                    'strategies': [],
                    'recommended_strategy': 'zones_only'
                }
                strategy_name = 'zones_only' if orientation_strategy == 'auto' else orientation_strategy
                selected_strategy = {
                    'strategy_name': strategy_name,
                    'orientation_type': 'zones_only',
                    'room_results': [],
                    'total_leftover_area': 0,
                    'total_room_area': 0
                }
                enhanced_panels = []
                leftover_stats = {
                    'leftovers_created': 0,
                    'leftovers_reused': 0,
                    'full_panels_saved': 0,
                    'total_leftover_area': 0
                }
            
            if enhanced_panels:
                waste_analysis = CeilingService._analyze_enhanced_waste(enhanced_panels, selected_strategy)
                total_room_area = selected_strategy.get('total_room_area', 0)
                leftover_area = leftover_stats.get('total_leftover_area', 0)
                if total_room_area > 0 and leftover_area > 0:
                    project_waste_percentage = (leftover_area / total_room_area) * 100
                else:
                    project_waste_percentage = 0.0
            else:
                waste_analysis = {
                    'total_waste_percentage': 0.0,
                    'actual_waste_percentage': 0.0,
                    'reusable_cut_panels': 0,
                    'efficiency_improvement': 0.0
                }
                project_waste_percentage = 0.0
            
            # Create or update ceiling plans with ALL generation parameters
            ceiling_plans = CeilingService._create_enhanced_ceiling_plans(
                enhanced_panels, project_id, selected_strategy, ceiling_thickness,
                panel_width, panel_length, custom_panel_length, orientation_strategy,
                support_type, support_config, room_specific_config, leftover_stats,
                excluded_room_ids=combined_exclude_ids if combined_exclude_ids else None
            )

            CeilingService.clear_excluded_rooms_ceiling_data(project_id)

            zone_plans = []
            zone_leftover_totals = {
                'leftovers_created': 0,
                'leftovers_reused': 0,
                'full_panels_saved': 0,
                'total_leftover_area': 0
            }
            if zones and room_specific_config and room_specific_config.get('room_id') is not None:
                # Editing one room must not rebuild merged zones with the global form.
                from .serializers import CeilingZoneSerializer, CeilingPanelSerializer
                for zone in zones:
                    serialized_panels = CeilingPanelSerializer(zone.ceiling_panels.all(), many=True).data
                    zone_plans.append({
                        'zone_id': zone.id,
                        'orientation_used': zone.orientation_strategy,
                        'total_panels': zone.total_panels,
                        'waste_percentage': zone.waste_percentage,
                        'leftover_stats': {
                            'leftovers_created': 0,
                            'leftovers_reused': 0,
                            'full_panels_saved': 0,
                            'total_leftover_area': 0,
                        },
                        'zone': CeilingZoneSerializer(zone).data,
                        'panels': serialized_panels,
                    })
            elif zones:
                generation_settings = {
                    'prefer_room_ceiling_thickness': True,
                    'orientation_strategy': orientation_strategy,
                    'panel_width': panel_width,
                    'panel_length': panel_length,
                    'custom_panel_length': custom_panel_length,
                    'support_type': support_type,
                    'support_config': support_config
                }
                for zone in zones:
                    zone_result = CeilingService.regenerate_existing_ceiling_zone(zone, generation_settings)
                    stats = zone_result.get('leftover_stats') or {}
                    zone_leftover_totals['leftovers_created'] += stats.get('leftovers_created', 0)
                    zone_leftover_totals['leftovers_reused'] += stats.get('leftovers_reused', 0)
                    zone_leftover_totals['full_panels_saved'] += stats.get('full_panels_saved', 0)
                    zone_leftover_totals['total_leftover_area'] += stats.get('total_leftover_area', 0)
                    zone_plans.append(zone_result)

            combined_panels = list(enhanced_panels)
            for zp in zone_plans:
                combined_panels.extend(zp.get('panels', []))

            logger.info(
                "Ceiling plan generated for project %s: %s panels, strategy=%s",
                project_id,
                len(combined_panels),
                strategy_name,
            )

            return {
                'project_id': project_id,
                'strategy_used': strategy_name,
                'recommended_strategy': orientation_analysis.get('recommended_strategy', strategy_name),  # Always include system recommendation
                'strategy_details': selected_strategy,
                'enhanced_panels': combined_panels,
                'leftover_stats': leftover_stats,  # Include leftover statistics
                'waste_analysis': waste_analysis,
                'ceiling_plans': ceiling_plans,
                'zone_plans': zone_plans,
                'summary': {
                    'total_panels': len(enhanced_panels) + sum(z.get('total_panels', 0) for z in zone_plans),
                    'total_waste_percentage': waste_analysis['total_waste_percentage'],
                    'project_waste_percentage': project_waste_percentage,  # Add project-wide waste percentage
                    'recommended_strategy': orientation_analysis.get('recommended_strategy', strategy_name),  # Add to summary too
                    'reusable_cut_panels': waste_analysis['reusable_cut_panels'],
                    'actual_waste_percentage': waste_analysis['actual_waste_percentage'],
                    'efficiency_improvement': waste_analysis['efficiency_improvement'],
                    'leftovers_created': leftover_stats.get('leftovers_created', 0) + zone_leftover_totals['leftovers_created'],
                    'leftovers_reused': leftover_stats.get('leftovers_reused', 0) + zone_leftover_totals['leftovers_reused'],
                    'full_panels_saved': leftover_stats.get('full_panels_saved', 0) + zone_leftover_totals['full_panels_saved']
                }
            }
            
        except Exception as e:
            logger.exception('Enhanced ceiling plan generation failed')
            return {'error': f'Enhanced ceiling plan generation failed: {str(e)}'}

    @staticmethod
    def _generate_enhanced_panels_for_strategy(strategy, project_id, panel_width=1150, panel_length='auto', ceiling_thickness=20):
        """Generate enhanced panels for the selected strategy with better shape handling and leftover tracking"""
        try:
            enhanced_panels = []
            
            # Create project-wide leftover tracker for actual generation
            project_leftover_tracker = LeftoverTracker(context='GENERATION')
            logger.debug("ACTUAL CEILING GENERATION STARTING - Created project leftover tracker")
            
            if strategy['orientation_type'] == 'merged':
                # Generate panels for merged approach with leftover tracking
                enhanced_panels = CeilingService._generate_enhanced_merged_panels(
                    project_id, panel_width, panel_length, project_leftover_tracker, ceiling_thickness
                )
            else:
                # Generate panels for individual rooms with leftover tracking
                enhanced_panels = CeilingService._generate_enhanced_room_panels(
                    strategy, panel_width, panel_length, project_leftover_tracker, ceiling_thickness
                )
            
            # Apply advanced optimization
            enhanced_panels = CeilingService._optimize_panel_placement(enhanced_panels)
            
            # Get leftover statistics
            leftover_stats = project_leftover_tracker.get_stats()
            logger.debug(f"CEILING GENERATION COMPLETE - Leftover stats: {leftover_stats}")
            
            return enhanced_panels, leftover_stats
            
        except Exception as e:
            return [], {}

    @staticmethod
    def _generate_enhanced_merged_panels(project_id, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20):
        """Generate enhanced panels for merged project approach with leftover tracking"""
        try:
            # Get height analysis
            height_analysis = CeilingService.analyze_project_heights(project_id)
            if 'error' in height_analysis:
                return []
            
            # Get all rooms from the single height group
            height_group = list(height_analysis['height_groups'].values())[0]
            
            # FIXED: Generate panels for each room individually instead of using project-wide bounding box
            all_panels = []
            
            for i, room_info in enumerate(height_group['rooms']):
                # Use room-specific bounding box instead of project-wide
                room_bounding_box = CeilingService._calculate_room_bounding_box(room_info['points'])
                room_points = room_info['points']
                
                # Get room object to apply Cut L adjustments
                from .models import Room
                room_ceiling_thickness = ceiling_thickness
                try:
                    room = Room.objects.get(id=room_info['id'])
                    room_ceiling_thickness = CeilingService._room_ceiling_thickness(room, ceiling_thickness)
                    
                    # Apply Cut L bounding box adjustments if room has Cut L joints
                    adjusted_bounding_box = CeilingService.adjust_bounding_box_for_cut_l(
                        room_bounding_box, room, room_points
                    )
                    
                    # Adjust room_points to match
                    adjusted_room_points = CeilingService.adjust_room_points_for_cut_l_offset(
                        room_points, room, adjusted_bounding_box, room_bounding_box
                    )
                    
                    # Use adjusted values
                    room_bounding_box = adjusted_bounding_box
                    room_points = adjusted_room_points
                    
                    cut_l_reduction = CeilingService.calculate_ceiling_area_reduction_for_room(room, room_ceiling_thickness)
                    if cut_l_reduction > 0:
                        logger.debug(f"  Room {room_info['id']}: Applied Cut L adjustments (reduction: {cut_l_reduction:.2f}mm²)")
                except Room.DoesNotExist:
                    logger.warning(f"  Room {room_info['id']} not found in database")
                
                # Generate panels for this specific room using its own bounding box with leftover tracking
                room_panels = CeilingService._generate_advanced_panels(
                    room_bounding_box, room_points, 'horizontal', panel_width, panel_length, leftover_tracker, room_ceiling_thickness
                )
                # Add room identifier to panels
                for panel in room_panels:
                    panel['room_id'] = room_info['id']
                    panel['room_name'] = room_info['name']
                
                all_panels.extend(room_panels)
            
            return all_panels
            
        except Exception as e:
            return []

    @staticmethod
    def _generate_enhanced_room_panels(strategy, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20):
        """
        Smart Orchestrator:
        - Calculates Cut-L offsets (Gaps).
        - Handles 'Auto' by trying both orientations and picking the one with less material usage.
        - Calls the V9 Generator.
        """
        try:
            import logging
            logger = logging.getLogger(__name__)
            all_panels = []
            
            logger.debug(f"Processing {len(strategy.get('room_results', []))} rooms for ceiling generation")
            
            for room_result in strategy.get('room_results', []):
                room_id = room_result.get('room_id')
                
                # 1. Get Room Info & Geometry
                room_info = CeilingService._get_room_info_by_id(room_id)
                if not room_info: continue
                
                from .models import Room
                try:
                    room = Room.objects.get(id=room_id)
                except Room.DoesNotExist: continue

                room_ceiling_thickness = CeilingService._room_ceiling_thickness(room, ceiling_thickness)
                
                bounding_box = room_info['bounding_box']
                room_points = room_info['points']
                
                # 2. Apply per-wall/per-side Cut L adjustment.
                # Do not use a single scalar offset here; it incorrectly shrinks every side.
                adjusted_bounding_box = CeilingService.adjust_bounding_box_for_cut_l(
                    bounding_box, room, room_points
                )
                adjusted_room_points = CeilingService.adjust_room_points_for_cut_l_offset(
                    room_points, room, adjusted_bounding_box, bounding_box
                )

                # 3. Determine Orientation (Smart Auto)
                req_orientation = room_result.get('orientation', 'auto')
                
                # Map complex strategy names to simple ones
                if req_orientation == 'all_vertical': req_orientation = 'vertical'
                elif req_orientation == 'all_horizontal': req_orientation = 'horizontal'
                
                final_orientation = 'vertical' # Default
                
                if req_orientation == 'auto':
                    # Trial 1: Vertical
                    v_panels = CeilingService._generate_shape_aware_panels(
                        adjusted_bounding_box, adjusted_room_points, 'vertical', panel_width, panel_length,
                        leftover_tracker=None, ceiling_thickness=room_ceiling_thickness, cut_l_offset=0.0
                    )
                    v_usage = sum(p['width'] * p['length'] for p in v_panels)
                    
                    # Trial 2: Horizontal
                    h_panels = CeilingService._generate_shape_aware_panels(
                        adjusted_bounding_box, adjusted_room_points, 'horizontal', panel_width, panel_length,
                        leftover_tracker=None, ceiling_thickness=room_ceiling_thickness, cut_l_offset=0.0
                    )
                    h_usage = sum(p['width'] * p['length'] for p in h_panels)
                    
                    # Pick Winner (Least Material Used)
                    if h_usage < v_usage:
                        final_orientation = 'horizontal'
                        logger.debug(f"  Room {room_id}: Auto selected HORIZONTAL (Usage: {int(h_usage)} < {int(v_usage)})")
                    else:
                        final_orientation = 'vertical'
                        logger.debug(f"  Room {room_id}: Auto selected VERTICAL (Usage: {int(v_usage)} <= {int(h_usage)})")
                else:
                    final_orientation = req_orientation

                # 4. Final Generation
                room_panel_settings = CeilingService._resolve_ceiling_panel_settings(room=room)
                panels = CeilingService._generate_shape_aware_panels(
                    adjusted_bounding_box,
                    adjusted_room_points,
                    final_orientation, 
                    panel_width, 
                    panel_length, 
                    leftover_tracker, 
                    room_ceiling_thickness, 
                    cut_l_offset=0.0,
                    panel_settings=room_panel_settings,
                )
                
                # Add Metadata
                for panel in panels:
                    panel['room_id'] = room_id
                    panel['room_name'] = room_result.get('room_name', f'Room {room_id}')
                    panel.update(room_panel_settings)
                
                all_panels.extend(panels)
            
            return all_panels
            
        except Exception as e:
            logger.error(f"Error in ceiling generation orchestrator: {e}")
            return []

    @staticmethod
    def _generate_advanced_panels(bounding_box, room_points, orientation, panel_width=1150, panel_length='auto', leftover_tracker=None, ceiling_thickness=20):
        """Generate advanced panels with better irregular shape handling and leftover tracking"""
        try:
            if orientation == 'vertical':
                # Vertical orientation: panels run up and down (vertical strips)
                return CeilingService._generate_horizontal_panels(
                    bounding_box, room_points, panel_width, panel_length, leftover_tracker, ceiling_thickness
                )
            elif orientation == 'horizontal':
                # Horizontal orientation: panels run left to right (horizontal strips)
                return CeilingService._generate_vertical_panels(
                    bounding_box, room_points, panel_width, panel_length, leftover_tracker, ceiling_thickness
                )
            elif orientation == 'merged':
                # For merged approach, use horizontal orientation as default
                return CeilingService._generate_vertical_panels(
                    bounding_box, room_points, panel_width, panel_length, leftover_tracker, ceiling_thickness
                )
            else:
                return []
                
        except Exception as e:
            return []

    @staticmethod
    def _generate_enhanced_vertical_panels(bounding_box, room_points, panel_width=1150, panel_length='auto'):
        """Generate enhanced panels that run left to right (horizontal strips) - used for horizontal orientation"""
        panels = []
        max_panel_width = panel_width  # Use user-specified panel width
        
        # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
        room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
        
        room_width = room_bounding_box['width']
        room_height = room_bounding_box['height']
        
        # Calculate panel width based on user's choice
        if panel_length == 'auto':
            # Use full room width when auto (equivalent to panel_length_option = 1)
            panel_width = room_width
        else:
            # Use user's custom panel length
            panel_width = float(panel_length)
        
        # Use advanced L-shaped room aware algorithm with room-specific bounding box
        panels = CeilingService._generate_shape_aware_panels(
            room_bounding_box, room_points, 'horizontal', max_panel_width, panel_length
        )
        
        # Panel width optimization removed as requested - return panels as-is
        return panels

    @staticmethod
    def _generate_enhanced_horizontal_panels(bounding_box, room_points, panel_width=1150, panel_length='auto'):
        """Generate enhanced panels that run up and down (vertical strips) - used for vertical orientation"""
        panels = []
        max_panel_width = panel_width  # Use user-specified panel width
        
        # FIXED: Calculate room-specific bounding box instead of using the passed bounding_box
        room_bounding_box = CeilingService._calculate_room_bounding_box(room_points)
        
        room_width = room_bounding_box['width']
        room_height = room_bounding_box['height']
        
        # Calculate panel height based on user's choice
        if panel_length == 'auto':
            # Use full room height when auto (equivalent to panel_length_option = 1)
            panel_height = room_height
        else:
            # Use user's custom panel length
            panel_height = float(panel_length)
        
        # Use advanced L-shaped room aware algorithm with room-specific bounding box
        panels = CeilingService._generate_shape_aware_panels(
            room_bounding_box, room_points, 'vertical', max_panel_width, panel_length
        )
        
        # Panel width optimization removed as requested - return panels as-is
        return panels

    @staticmethod
    def _calculate_enhanced_panel_coverage(start_x, start_y, width, height, room_points):
        """Calculate enhanced panel coverage within room boundaries"""
        try:
            # Create panel corners
            panel_corners = [
                {'x': start_x, 'y': start_y},
                {'x': start_x + width, 'y': start_y},
                {'x': start_x + width, 'y': start_y + height},
                {'x': start_x, 'y': start_y + height}
            ]
            
            # Calculate panel center
            center_x = start_x + width / 2
            center_y = start_y + height / 2
            
            # Check if panel center is within room
            if CeilingService._is_point_in_polygon(center_x, center_y, room_points):
                return 1.0  # Full coverage
            
            # Check corner coverage
            corners_in_room = 0
            for corner in panel_corners:
                if CeilingService._is_point_in_polygon(corner['x'], corner['y'], room_points):
                    corners_in_room += 1
            
            # Calculate coverage based on corners
            if corners_in_room == 0:
                return 0.0  # No coverage
            elif corners_in_room == 4:
                return 1.0  # Full coverage
            else:
                # Partial coverage - estimate based on corners
                return corners_in_room / 4.0
                
        except Exception as e:
            return 0.0

    @staticmethod
    def _optimize_panel_placement(panels):
        """Optimize panel placement to minimize waste and maximize efficiency"""
        try:
            if not panels:
                return panels
            
            # Sort panels by area (largest first) to prioritize larger panels
            panels.sort(key=lambda x: x.get('area', 0), reverse=True)
            
            # Mark panels that can potentially be reused
            for panel in panels:
                if panel.get('is_cut', False):
                    # Check if this cut panel could be reused elsewhere
                    panel['potentially_reusable'] = CeilingService._is_panel_reusable(panel, panels)
                else:
                    panel['potentially_reusable'] = False
            
            return panels
            
        except Exception as e:
            return panels

    @staticmethod
    def _is_panel_reusable(panel, all_panels):
        """Check if a cut panel could potentially be reused"""
        try:
            # This is a simplified check - in reality you'd analyze if the cut piece
            # could fit in other areas of the ceiling plan
            
            panel_area = panel.get('area', 0)
            if panel_area < 100000:  # Less than 0.1 m² - likely not reusable
                return False
            
            # Check if there are other areas where this panel could fit
            # For now, we'll assume panels larger than 0.1 m² are potentially reusable
            return panel_area >= 100000
            
        except Exception:
            return False

    @staticmethod
    def _analyze_enhanced_waste(enhanced_panels, strategy):
        """Analyze waste with distinction between actual waste and reusable cut panels
        
        New formula: waste% = (Total Panel Area - Room Area) / Total Panel Area × 100%
        This represents "what percentage of the panels purchased is wasted"
        """
        try:
            total_panel_area = sum(panel.get('area', 0) for panel in enhanced_panels)
            total_room_area = strategy.get('total_room_area', 0)
            
            if total_panel_area == 0:
                return {
                    'total_waste_area': 0,
                    'total_waste_percentage': 0,
                    'actual_waste_area': 0,
                    'actual_waste_percentage': 0,
                    'reusable_cut_panels': 0,
                    'reusable_cut_area': 0,
                    'efficiency_improvement': 0
                }
            
            # Calculate total waste area
            total_waste_area = max(0, total_panel_area - total_room_area)
            
            # Identify reusable cut panels
            reusable_cut_panels = []
            actual_waste_area = 0
            
            for panel in enhanced_panels:
                if panel.get('is_cut', False):
                    if panel.get('potentially_reusable', False):
                        reusable_cut_panels.append(panel)
                    else:
                        actual_waste_area += panel.get('area', 0)
            
            # Calculate waste percentages using new formula: (waste / total_panels) × 100
            total_waste_percentage = (total_waste_area / total_panel_area * 100)
            actual_waste_percentage = (actual_waste_area / total_panel_area * 100)
            
            # Calculate efficiency improvement
            efficiency_improvement = max(0, total_waste_percentage - actual_waste_percentage)
            
            return {
                'total_waste_area': total_waste_area,
                'total_waste_percentage': total_waste_percentage,
                'actual_waste_area': actual_waste_area,
                'actual_waste_percentage': actual_waste_percentage,
                'reusable_cut_panels': len(reusable_cut_panels),
                'reusable_cut_area': sum(p.get('area', 0) for p in reusable_cut_panels),
                'efficiency_improvement': efficiency_improvement
            }
            
        except Exception as e:
            return {
                'total_waste_area': 0,
                'total_waste_percentage': 0,
                'actual_waste_area': 0,
                'actual_waste_percentage': 0,
                'reusable_cut_panels': 0,
                'reusable_cut_area': 0,
                'efficiency_improvement': 0
            }

    @staticmethod
    def _create_enhanced_ceiling_plans(enhanced_panels, project_id, strategy, ceiling_thickness=150, 
                                      panel_width=1150, panel_length='auto', custom_panel_length=None,
                                      orientation_strategy='auto', support_type='nylon', support_config=None, room_specific_config=None, leftover_stats=None, excluded_room_ids=None):
        """Create or update ceiling plans with enhanced panel information and generation parameters"""
        try:
            from .models import CeilingPlan, CeilingPanel, Room
            
            # Group panels by room
            room_panels = {}
            for panel in enhanced_panels:
                room_id = panel.get('room_id')
                if room_id not in room_panels:
                    room_panels[room_id] = []
                room_panels[room_id].append(panel)
            
            created_plans = []
            
            excluded_set = {int(rid) for rid in excluded_room_ids} if excluded_room_ids else set()

            for room_id, panels in room_panels.items():
                if room_id is None or room_id in excluded_set:
                    continue
                try:
                    room = Room.objects.get(id=room_id)
                    
                    # Calculate room area
                    room_area = CeilingService._calculate_room_area(room.room_points)
                    
                    # Ensure room_area is valid (not None and >= 0)
                    if room_area is None or room_area < 0:
                        logger.warning(f"Invalid room_area ({room_area}) for room {room_id}, using 0.0")
                        room_area = 0.0
                    
                    # The edited room uses the submitted config. Every other room keeps the
                    # plan already saved for it. A project-wide generation still applies the
                    # global parameters to every room.
                    is_room_specific_run = bool(room_specific_config and room_specific_config.get('room_id') is not None)
                    is_target_room = is_room_specific_run and str(room_id) == str(room_specific_config.get('room_id'))
                    existing_plan = CeilingPlan.objects.filter(room=room).first()

                    if is_target_room:
                        room_ceiling_thickness = CeilingService._room_ceiling_thickness(
                            room, room_specific_config.get('ceiling_thickness', ceiling_thickness)
                        )
                        room_panel_width = room_specific_config.get('panel_width', panel_width)
                        room_panel_length = room_specific_config.get('panel_length', panel_length)
                        room_custom_panel_length = room_specific_config.get('custom_panel_length', custom_panel_length)
                        room_orientation_strategy = room_specific_config.get('orientation_strategy', orientation_strategy)
                        room_support_type = room_specific_config.get('support_type', support_type)
                        room_support_config = room_specific_config.get('support_config', support_config)
                    elif is_room_specific_run:
                        saved = CeilingService._ceiling_settings_for_untargeted_room(
                            existing_plan,
                            {
                                'ceiling_thickness': ceiling_thickness,
                                'panel_width': panel_width,
                                'panel_length': panel_length,
                                'custom_panel_length': custom_panel_length,
                                'orientation_strategy': orientation_strategy,
                                'support_type': support_type,
                                'support_config': support_config,
                            },
                            room=room,
                        )
                        room_ceiling_thickness = saved['ceiling_thickness']
                        room_panel_width = saved['panel_width']
                        room_panel_length = saved['panel_length']
                        room_custom_panel_length = saved['custom_panel_length']
                        room_orientation_strategy = saved['orientation_strategy']
                        room_support_type = saved['support_type']
                        room_support_config = saved['support_config']
                    else:
                        room_ceiling_thickness = CeilingService._room_ceiling_thickness(room, ceiling_thickness)
                        room_panel_width = panel_width
                        room_panel_length = panel_length
                        room_custom_panel_length = custom_panel_length
                        room_orientation_strategy = orientation_strategy
                        room_support_type = support_type
                        room_support_config = support_config

                    # Face finishes are defined on the room.
                    room_faces = CeilingService._resolve_ceiling_panel_settings(room=room)
                    room_inner_face_material = room_faces['inner_face_material']
                    room_inner_face_thickness = room_faces['inner_face_thickness']
                    room_outer_face_material = room_faces['outer_face_material']
                    room_outer_face_thickness = room_faces['outer_face_thickness']
                    
                    # Prepare support configuration
                    if room_support_config is None:
                        room_support_config = {}
                    
                    # Create or update ceiling plan with ALL generation parameters
                    ceiling_plan, created = CeilingPlan.objects.get_or_create(
                        room=room,
                        defaults={
                            'generation_method': 'enhanced_automatic',
                            'total_area': room_area,
                            'total_panels': len(panels),
                            'full_panels': len([p for p in panels if not p.get('is_cut', False)]),
                            'cut_panels': len([p for p in panels if p.get('is_cut', False)]),
                            # CRITICAL: Save all generation parameters (room-specific or global)
                            'ceiling_thickness': room_ceiling_thickness,
                            # Normalize orientation_strategy: convert 'vertical'/'horizontal' to 'all_vertical'/'all_horizontal' for consistency
                            'orientation_strategy': 'all_vertical' if str(room_orientation_strategy).lower() == 'vertical' else ('all_horizontal' if str(room_orientation_strategy).lower() == 'horizontal' else room_orientation_strategy),
                            'panel_width': room_panel_width,
                            'panel_length': room_panel_length,
                            'custom_panel_length': room_custom_panel_length,
                            'support_type': room_support_type,
                            'support_config': room_support_config
                        }
                    )
                    
                    if not created:
                        # Update existing plan with new parameters (room-specific or global)
                        ceiling_plan.generation_method = 'enhanced_automatic'
                        ceiling_plan.total_panels = len(panels)
                        ceiling_plan.full_panels = len([p for p in panels if not p.get('is_cut', False)])
                        ceiling_plan.cut_panels = len([p for p in panels if p.get('is_cut', False)])
                        # CRITICAL: Update generation parameters (room-specific or global)
                        ceiling_plan.ceiling_thickness = room_ceiling_thickness
                        # Normalize orientation_strategy: convert 'vertical'/'horizontal' to 'all_vertical'/'all_horizontal' for consistency
                        normalized_orientation = room_orientation_strategy
                        if normalized_orientation:
                            strategy_lower = str(normalized_orientation).lower()
                            if strategy_lower == 'vertical':
                                normalized_orientation = 'all_vertical'
                            elif strategy_lower == 'horizontal':
                                normalized_orientation = 'all_horizontal'
                        ceiling_plan.orientation_strategy = normalized_orientation
                        ceiling_plan.panel_width = room_panel_width
                        ceiling_plan.panel_length = room_panel_length
                        ceiling_plan.custom_panel_length = room_custom_panel_length
                        ceiling_plan.support_type = room_support_type
                        ceiling_plan.support_config = room_support_config
                        ceiling_plan.save()
                        logger.debug(f"  Updated ceiling plan {ceiling_plan.id} with orientation_strategy: {normalized_orientation}")
                    
                    # Clear existing panels and create new ones
                    CeilingPanel.objects.filter(room=room).delete()
                    
                    # Create enhanced panel objects
                    for panel_data in panels:
                        CeilingPanel.objects.create(
                            room=room,
                            panel_id=panel_data['panel_id'],
                            start_x=panel_data['start_x'],
                            start_y=panel_data['start_y'],
                            end_x=panel_data['end_x'],
                            end_y=panel_data['end_y'],
                            width=panel_data['width'],
                            length=panel_data['length'],
                            thickness=room_ceiling_thickness,
                            inner_face_material=room_inner_face_material,
                            inner_face_thickness=room_inner_face_thickness,
                            outer_face_material=room_outer_face_material,
                            outer_face_thickness=room_outer_face_thickness,
                            is_cut_panel=panel_data.get('is_cut', False),
                            shape_data=panel_data.get('shape_points', []) # Ensure this is here!
                        )
                    
                    # Create a dummy leftover tracker for individual room calculations
                    # The project-wide waste calculation is done at the service level
                    ceiling_plan.update_statistics()
                    
                    # Apply Cut L area reduction to total_area
                    cut_l_reduction = CeilingService.calculate_ceiling_area_reduction_for_room(room, room_ceiling_thickness)
                    if cut_l_reduction > 0:
                        # Adjust total_area to reflect the effective ceiling area after Cut L reduction
                        # The panels are generated in the full area, but the effective ceiling area is reduced
                        original_total_area = ceiling_plan.total_area
                        ceiling_plan.total_area = max(0, original_total_area - cut_l_reduction)
                        ceiling_plan.save()
                        logger.debug(f"  Room {room.id}: Applied Cut L reduction of {cut_l_reduction:.2f}mm² to total_area ({original_total_area:.2f} -> {ceiling_plan.total_area:.2f}mm²)")
                    
                    # Convert to serializable dictionary with ALL parameters
                    plan_dict = {
                        'id': ceiling_plan.id,
                        'room_id': ceiling_plan.room.id,
                        'room_name': ceiling_plan.room.room_name,
                        'generation_method': ceiling_plan.generation_method,
                        'total_area': ceiling_plan.total_area,
                        'total_panels': ceiling_plan.total_panels,
                        'full_panels': ceiling_plan.full_panels,
                        'cut_panels': ceiling_plan.cut_panels,
                        'waste_percentage': ceiling_plan.waste_percentage,
                        # CRITICAL: Include all generation parameters in response
                        'ceiling_thickness': ceiling_plan.ceiling_thickness,
                        'orientation_strategy': ceiling_plan.orientation_strategy,
                        'panel_width': ceiling_plan.panel_width,
                        'panel_length': ceiling_plan.panel_length,
                        'custom_panel_length': ceiling_plan.custom_panel_length,
                        'support_type': ceiling_plan.support_type,
                        'support_config': ceiling_plan.support_config,
                        'created_at': ceiling_plan.created_at.isoformat() if ceiling_plan.created_at else None,
                        'updated_at': ceiling_plan.updated_at.isoformat() if ceiling_plan.updated_at else None
                    }
                    
                    created_plans.append(plan_dict)
                    
                except Room.DoesNotExist:
                    logger.error(f"Room {room_id} not found when creating ceiling plan")
                    continue
                except Exception as e:
                    logger.exception(f"Error creating ceiling plan for room {room_id}: {str(e)}")
                    # If ceiling plan creation fails, we should not create panels either
                    # Delete any panels that might have been created before the error
                    try:
                        CeilingPanel.objects.filter(room_id=room_id).delete()
                        logger.warning(f"Deleted panels for room {room_id} due to ceiling plan creation failure")
                    except Exception as delete_error:
                        logger.error(f"Error deleting panels for room {room_id}: {str(delete_error)}")
                    continue
            
            return created_plans
            
        except Exception as e:
            return []

    @staticmethod
    def _get_room_info_by_id(room_id):
        """Get room info from height analysis by room ID"""
        try:
            # This is a simplified implementation - in a real scenario you'd cache the height analysis
            # For now, we'll get the room directly from the database
            from .models import Room
            
            room = Room.objects.get(id=room_id)
            if not room.room_points or len(room.room_points) < 3:
                return None
            
            # Calculate room info
            room_area = CeilingService._calculate_room_area(room.room_points)
            bounding_box = CeilingService._calculate_room_bounding_box(room.room_points)
            center = CeilingService._calculate_room_center(room.room_points)
            
            return {
                'id': room.id,
                'name': room.room_name,
                'points': room.room_points,
                'area': room_area,
                'center': center,
                'bounding_box': bounding_box,
                'panel_settings': CeilingService._resolve_ceiling_panel_settings(room=room),
            }
            
        except Room.DoesNotExist:
            return None
        except Exception as e:
            return None

    @staticmethod
    def generate_project_ceiling_report(project_id, include_detailed_analysis=True):
        """Stage 5: Generate comprehensive project-level ceiling plan report
        
        Features:
        - All rooms with their panels and orientations
        - Which orientation is recommended vs chosen
        - Summary data: panels used, waste percentage, orientation decisions
        - Detailed analysis of each room's ceiling plan
        """
        try:
            # Get comprehensive project analysis
            height_analysis = CeilingService.analyze_project_heights(project_id)
            if 'error' in height_analysis:
                return {'error': height_analysis['error']}
            
            orientation_analysis = CeilingService.analyze_orientation_strategies(project_id, 1)
            if 'error' in orientation_analysis:
                return {'error': orientation_analysis['error']}
            
            # Generate enhanced ceiling plan with recommended strategy
            enhanced_plan = CeilingService.generate_enhanced_ceiling_plan(
                project_id, 1, 'auto'
            )
            if 'error' in enhanced_plan:
                return {'error': enhanced_plan['error']}
            
            # Compile comprehensive report
            report = CeilingService._compile_project_report(
                project_id, height_analysis, orientation_analysis, enhanced_plan, include_detailed_analysis
            )
            
            return report
            
        except Exception as e:
            return {'error': f'Project ceiling report generation failed: {str(e)}'}

    @staticmethod
    def _compile_project_report(project_id, height_analysis, orientation_analysis, enhanced_plan, include_detailed_analysis):
        """Compile comprehensive project ceiling report"""
        try:
            from .models import Project, Room, CeilingPlan, CeilingPanel
            
            project = Project.objects.get(id=project_id)
            
            # Get all rooms and their ceiling plans
            rooms = Room.objects.filter(project=project)
            room_reports = []
            
            total_project_panels = 0
            total_project_waste = 0.0
            total_project_area = 0.0
            
            for room in rooms:
                try:
                    # Get room ceiling plan
                    ceiling_plan = CeilingPlan.objects.filter(room=room).first()
                    ceiling_panels = CeilingPanel.objects.filter(room=room) if ceiling_plan else []
                    
                    # Calculate room statistics
                    room_area = CeilingService._calculate_room_area(room.room_points)
                    total_project_area += room_area
                    
                    room_panels_count = len(ceiling_panels)
                    total_project_panels += room_panels_count
                    
                    # Calculate room waste
                    room_waste_area = 0.0
                    if ceiling_panels:
                        total_panel_area = sum(panel.width * panel.length for panel in ceiling_panels)
                        room_waste_area = max(0, total_panel_area - room_area)
                        total_project_waste += room_waste_area
                    
                    # Get room orientation from enhanced plan
                    room_orientation = 'unknown'
                    room_waste_percentage = 0.0
                    if enhanced_plan and 'enhanced_panels' in enhanced_plan:
                        room_panels = [p for p in enhanced_plan['enhanced_panels'] if p.get('room_id') == room.id]
                        if room_panels:
                            room_orientation = room_panels[0].get('orientation', 'unknown')
                            # Calculate waste percentage for this room using new formula
                            room_total_panel_area = sum(p.get('area', 0) for p in room_panels)
                            room_waste_percentage = ((room_total_panel_area - room_area) / room_total_panel_area * 100) if room_total_panel_area > 0 else 0
                    
                    # Determine if this orientation is recommended
                    is_recommended_orientation = False
                    if orientation_analysis and 'recommended_strategy' in orientation_analysis:
                        recommended_strategy = orientation_analysis['recommended_strategy']
                        for strategy in orientation_analysis['strategies']:
                            if strategy['strategy_name'] == recommended_strategy:
                                for room_result in strategy['room_results']:
                                    if room_result['room_id'] == room.id:
                                        is_recommended_orientation = (room_result['orientation'] == room_orientation)
                                        break
                                break
                    
                    room_report = {
                        'room_id': room.id,
                        'room_name': room.room_name,
                        'room_height': room.height,
                        'room_area': room_area,
                        'ceiling_plan_exists': ceiling_plan is not None,
                        'total_panels': room_panels_count,
                        'full_panels': len([p for p in ceiling_panels if not p.is_cut_panel]),
                        'cut_panels': len([p for p in ceiling_panels if p.is_cut_panel]),
                        'orientation': room_orientation,
                        'is_recommended_orientation': is_recommended_orientation,
                        'waste_area': room_waste_area,
                        'waste_percentage': room_waste_percentage,
                        'panels': []
                    }
                    
                    # Add detailed panel information if requested
                    if include_detailed_analysis and ceiling_panels:
                        for panel in ceiling_panels:
                            panel_info = {
                                'panel_id': panel.panel_id,
                                'start_x': panel.start_x,
                                'start_y': panel.start_y,
                                'end_x': panel.end_x,
                                'end_y': panel.end_y,
                                'width': panel.width,
                                'length': panel.length,
                                'is_cut': panel.is_cut_panel,
                                'cut_notes': panel.cut_notes,
                                'area': panel.width * panel.length
                            }
                            room_report['panels'].append(panel_info)
                    
                    room_reports.append(room_report)
                    
                except Exception as e:
                    logger.error(f"Error processing room {room.id}: {str(e)}")
                    continue
            
            # Calculate project-level statistics
            total_waste_percentage = (total_project_waste / total_project_area * 100) if total_project_area > 0 else 0
            
            # Determine overall project strategy
            project_strategy = enhanced_plan.get('strategy_used', 'unknown')
            recommended_strategy = orientation_analysis.get('recommended_strategy', 'unknown')
            strategy_match = project_strategy == recommended_strategy
            
            # Compile final report
            report = {
                'project_id': project_id,
                'project_name': project.name,
                'report_timestamp': timezone.now().isoformat(),
                'summary': {
                    'total_rooms': len(rooms),
                    'total_panels': total_project_panels,
                    'total_area': total_project_area,
                    'total_waste_area': total_project_waste,
                    'total_waste_percentage': total_waste_percentage,
                    'project_strategy': project_strategy,
                    'recommended_strategy': recommended_strategy,
                    'strategy_match': strategy_match,
                    'efficiency_score': max(0, 100 - total_waste_percentage)
                },
                'height_analysis': {
                    'height_levels': height_analysis.get('summary', {}).get('height_levels', 0),
                    'all_same_height': height_analysis.get('all_same_height', False),
                    'recommended_strategy': height_analysis.get('recommended_strategy', 'unknown')
                },
                'orientation_analysis': {
                    'total_strategies': orientation_analysis.get('summary', {}).get('total_strategies', 0),
                    'best_waste_percentage': orientation_analysis.get('summary', {}).get('best_waste_percentage', 0),
                    'worst_waste_percentage': orientation_analysis.get('summary', {}).get('worst_waste_percentage', 0),
                    'waste_savings': orientation_analysis.get('total_waste_savings', 0)
                },
                'room_reports': room_reports,
                'recommendations': CeilingService._generate_project_recommendations(
                    height_analysis, orientation_analysis, enhanced_plan, room_reports
                )
            }
            
            return report
            
        except Exception as e:
            return {'error': f'Report compilation failed: {str(e)}'}

    @staticmethod
    def _generate_project_recommendations(height_analysis, orientation_analysis, enhanced_plan, room_reports):
        """Generate actionable recommendations for the project"""
        try:
            recommendations = []
            
            # Height-based recommendations
            if height_analysis.get('all_same_height', False):
                recommendations.append({
                    'type': 'height_optimization',
                    'priority': 'high',
                    'title': 'Unified Ceiling Planning',
                    'description': 'All rooms have the same height. Consider using unified ceiling planning to reduce waste and improve efficiency.',
                    'action': 'Use project_merged strategy for optimal results'
                })
            else:
                recommendations.append({
                    'type': 'height_optimization',
                    'priority': 'medium',
                    'title': 'Height-Grouped Planning',
                    'description': 'Rooms have different heights. Group rooms by height for optimal ceiling planning.',
                    'action': 'Use height_grouped strategy for different height levels'
                })
            
            # Orientation recommendations
            if orientation_analysis:
                best_strategy = orientation_analysis.get('recommended_strategy', 'unknown')
                current_strategy = enhanced_plan.get('strategy_used', 'unknown')
                
                if best_strategy != current_strategy:
                    recommendations.append({
                        'type': 'orientation_optimization',
                        'priority': 'high',
                        'title': 'Strategy Mismatch',
                        'description': f'Current strategy ({current_strategy}) differs from recommended strategy ({best_strategy}).',
                        'action': f'Switch to {best_strategy} strategy for better waste reduction'
                    })
                
                waste_savings = orientation_analysis.get('total_waste_savings', 0)
                if waste_savings > 0:
                    recommendations.append({
                        'type': 'waste_reduction',
                        'priority': 'medium',
                        'title': 'Waste Reduction Opportunity',
                        'description': f'Potential waste savings of {waste_savings:.2f}% by using recommended strategy.',
                        'action': 'Implement recommended orientation strategy'
                    })
            
            # Room-specific recommendations
            rooms_with_high_waste = [r for r in room_reports if r.get('waste_percentage', 0) > 5.0]
            if rooms_with_high_waste:
                recommendations.append({
                    'type': 'room_optimization',
                    'priority': 'medium',
                    'title': 'High Waste Rooms',
                    'description': f'{len(rooms_with_high_waste)} rooms have waste above 5%.',
                    'action': 'Review panel layout for these rooms',
                    'affected_rooms': [r['room_name'] for r in rooms_with_high_waste]
                })
            
            # Panel optimization recommendations
            total_cut_panels = sum(r.get('cut_panels', 0) for r in room_reports)
            if total_cut_panels > 0:
                recommendations.append({
                    'type': 'panel_optimization',
                    'priority': 'low',
                    'title': 'Cut Panel Optimization',
                    'description': f'{total_cut_panels} cut panels detected. Some may be reusable.',
                    'action': 'Review cut panels for potential reuse across rooms'
                })
            
            return recommendations
            
        except Exception as e:
            return []

    @staticmethod
    def export_ceiling_report_to_csv(project_id, report_data=None):
        """Export ceiling report to CSV format"""
        try:
            import csv
            from io import StringIO
            
            if not report_data:
                report_data = CeilingService.generate_project_ceiling_report(project_id)
            
            if 'error' in report_data:
                return {'error': report_data['error']}
            
            # Create CSV content
            output = StringIO()
            writer = csv.writer(output)
            
            # Write header
            writer.writerow(['Project Ceiling Report'])
            writer.writerow(['Project:', report_data['project_name']])
            writer.writerow(['Generated:', report_data['report_timestamp']])
            writer.writerow([])
            
            # Write summary
            summary = report_data['summary']
            writer.writerow(['SUMMARY'])
            writer.writerow(['Total Rooms', 'Total Panels', 'Total Area (mm²)', 'Waste %', 'Efficiency Score'])
            writer.writerow([
                summary['total_rooms'],
                summary['total_panels'],
                summary['total_area'],
                f"{summary['total_waste_percentage']:.2f}%",
                f"{summary['efficiency_score']:.1f}"
            ])
            writer.writerow([])
            
            # Write room details
            writer.writerow(['ROOM DETAILS'])
            writer.writerow([
                'Room Name', 'Height (mm)', 'Area (mm²)', 'Panels', 'Orientation', 
                'Recommended', 'Waste %', 'Waste Area (mm²)'
            ])
            
            for room in report_data['room_reports']:
                writer.writerow([
                    room['room_name'],
                    room['room_height'] or 'Default',
                    room['room_area'],
                    room['total_panels'],
                    room['orientation'],
                    'Yes' if room['is_recommended_orientation'] else 'No',
                    f"{room['waste_percentage']:.2f}%",
                    room['waste_area']
                ])
            
            # Write recommendations
            if report_data['recommendations']:
                writer.writerow([])
                writer.writerow(['RECOMMENDATIONS'])
                writer.writerow(['Priority', 'Title', 'Description', 'Action'])
                
                for rec in report_data['recommendations']:
                    writer.writerow([
                        rec['priority'].upper(),
                        rec['title'],
                        rec['description'],
                        rec['action']
                    ])
            
            csv_content = output.getvalue()
            output.close()
            
            return {
                'csv_content': csv_content,
                'filename': f"ceiling_report_{report_data['project_name'].replace(' ', '_')}_{timezone.now().strftime('%Y%m%d_%H%M%S')}.csv"
            }
            
        except Exception as e:
            return {'error': f'CSV export failed: {str(e)}'}

    @staticmethod
    def generate_ceiling_plan_visualization_data(project_id, room_id=None):
        """Generate data for ceiling plan visualization"""
        try:
            from .models import Project, Room, CeilingPlan, CeilingPanel
            
            if room_id:
                # Single room visualization
                room = Room.objects.get(id=room_id)
                ceiling_plan = CeilingPlan.objects.filter(room=room).first()
                ceiling_panels = CeilingPanel.objects.filter(room=room) if ceiling_plan else []
                
                visualization_data = {
                    'room': {
                        'id': room.id,
                        'name': room.room_name,
                        'points': room.room_points,
                        'height': room.height
                    },
                    'panels': [{
                        'id': panel.panel_id,
                        'start_x': panel.start_x,
                        'start_y': panel.start_y,
                        'end_x': panel.end_x,
                        'end_y': panel.end_y,
                        'width': panel.width,
                        'length': panel.length,
                        'is_cut': panel.is_cut_panel,
                        'cut_notes': panel.cut_notes,
                        'color': '#3B82F6' if not panel.is_cut_panel else '#EF4444'
                    } for panel in ceiling_panels],
                    'statistics': {
                        'total_panels': len(ceiling_panels),
                        'full_panels': len([p for p in ceiling_panels if not p.is_cut_panel]),
                        'cut_panels': len([p for p in ceiling_panels if p.is_cut_panel])
                    }
                }
                
                return visualization_data
            else:
                # Project-wide visualization
                project = Project.objects.get(id=project_id)
                rooms = Room.objects.filter(project=project)
                
                project_visualization = {
                    'project': {
                        'id': project.id,
                        'name': project.name
                    },
                    'rooms': []
                }
                
                for room in rooms:
                    ceiling_plan = CeilingPlan.objects.filter(room=room).first()
                    ceiling_panels = CeilingPanel.objects.filter(room=room) if ceiling_plan else []
                    
                    room_data = {
                        'id': room.id,
                        'name': room.room_name,
                        'points': room.room_points,
                        'height': room.height,
                        'panels': [{
                            'id': panel.panel_id,
                            'start_x': panel.start_x,
                            'start_y': panel.start_y,
                            'end_x': panel.end_x,
                            'end_y': panel.end_y,
                            'width': panel.width,
                            'length': panel.length,
                            'is_cut': panel.is_cut_panel,
                            'color': '#3B82F6' if not panel.is_cut_panel else '#EF4444'
                        } for panel in ceiling_panels]
                    }
                    
                    project_visualization['rooms'].append(room_data)
                
                return project_visualization
                
        except Exception as e:
            return {'error': f'Visualization data generation failed: {str(e)}'}

    @staticmethod
    def _optimize_panel_widths(panels, max_panel_width=1150, min_panel_width=350, edge_panel_max_width=1130):
        """
        Optimize panel widths to meet minimum width requirements and edge panel constraints.
        
        Rules:
        1. No panel should be less than min_panel_width (350mm)
        2. Panels max width is max_panel_width (1150mm)
        3. Redistribute excess width from narrow panels to wider panels
        """
        try:
            if not panels or len(panels) <= 1:
                return panels
            
            # Sort panels by their position (x for horizontal, y for vertical)
            # Determine orientation by checking if panels are horizontal or vertical
            is_horizontal = panels[0]['width'] > panels[0]['length']
            
            if is_horizontal:
                # For horizontal panels, sort by x position
                sorted_panels = sorted(panels, key=lambda p: p['start_x'])
            else:
                # For vertical panels, sort by y position
                sorted_panels = sorted(panels, key=lambda p: p['start_y'])
            
            optimized_panels = []
            total_excess = 0
            narrow_panels = []
            
            # First pass: identify narrow panels and calculate excess width
            for i, panel in enumerate(sorted_panels):
                panel_width = panel['width']
                
                # Check if panel is too narrow
                if panel_width < min_panel_width:
                    shortage = min_panel_width - panel_width
                    narrow_panels.append({
                        'panel': panel,
                        'index': i,
                        'shortage': shortage,
                        'is_edge': (i == 0 or i == len(sorted_panels) - 1)
                    })
                else:
                    # Check if panel exceeds edge panel limit
                    if (i == 0 or i == len(sorted_panels) - 1) and panel_width > edge_panel_max_width:
                        excess = panel_width - edge_panel_max_width
                        total_excess += excess
                        # Reduce panel width to edge limit
                        panel['width'] = edge_panel_max_width
                        if is_horizontal:
                            panel['end_x'] = panel['start_x'] + edge_panel_max_width
                        else:
                            panel['end_y'] = panel['start_y'] + edge_panel_max_width
                        panel['area'] = panel['width'] * panel['length']
            
            # Second pass: redistribute excess width to narrow panels
            if narrow_panels and total_excess > 0:
                # Sort narrow panels by shortage (largest shortage first)
                narrow_panels.sort(key=lambda x: x['shortage'], reverse=True)
                
                for narrow_info in narrow_panels:
                    if total_excess <= 0:
                        break
                        
                    panel = narrow_info['panel']
                    shortage = narrow_info['shortage']
                    is_edge = narrow_info['is_edge']
                    
                    # Calculate how much we can add to this panel
                    max_addition = min(shortage, total_excess)
                    
                    # For edge panels, ensure we don't exceed edge_panel_max_width
                    if is_edge:
                        current_width = panel['width']
                        max_addition = min(max_addition, edge_panel_max_width - current_width)
                    
                    if max_addition > 0:
                        # Increase panel width
                        panel['width'] += max_addition
                        if is_horizontal:
                            panel['end_x'] = panel['start_x'] + panel['width']
                        else:
                            panel['end_y'] = panel['start_y'] + panel['width']
                        panel['area'] = panel['width'] * panel['length']
                        
                        # Update total excess
                        total_excess -= max_addition
                        
                        # Mark as cut if it's not a standard size
                        if panel['width'] != max_panel_width:
                            panel['is_cut'] = True
                            panel['cut_notes'] = f"Width optimized from {panel['width'] - max_addition}mm to {panel['width']}mm"
            
            # Third pass: if we still have excess from edge panels, try to redistribute to other edge panels
            if total_excess > 0 and len(sorted_panels) > 1:
                # Find edge panels that could accept more width
                first_panel = sorted_panels[0]
                last_panel = sorted_panels[-1]
                
                # Try to add excess to the last panel if it's an edge panel
                if last_panel['width'] < edge_panel_max_width:
                    available_space = edge_panel_max_width - last_panel['width']
                    addition = min(available_space, total_excess)
                    
                    if addition > 0:
                        last_panel['width'] += addition
                        if is_horizontal:
                            last_panel['end_x'] = last_panel['start_x'] + last_panel['width']
                        else:
                            last_panel['end_y'] = last_panel['start_y'] + last_panel['width']
                        last_panel['area'] = last_panel['width'] * last_panel['length']
                        
                        total_excess -= addition
                        
                        # Mark as cut since it's not standard size
                        last_panel['is_cut'] = True
                        last_panel['cut_notes'] = f"Edge panel width increased from {last_panel['width'] - addition}mm to {last_panel['width']}mm"
                
                # If still have excess, try to add to first panel if possible
                if total_excess > 0 and first_panel['width'] < edge_panel_max_width:
                    available_space = edge_panel_max_width - first_panel['width']
                    addition = min(available_space, total_excess)
                    
                    if addition > 0:
                        first_panel['width'] += addition
                        if is_horizontal:
                            first_panel['end_x'] = first_panel['start_x'] + first_panel['width']
                        else:
                            first_panel['end_y'] = first_panel['start_y'] + first_panel['width']
                        first_panel['area'] = first_panel['width'] * first_panel['length']
                        
                        total_excess -= addition
                        
                        # Mark as cut since it's not standard size
                        first_panel['is_cut'] = True
                        first_panel['cut_notes'] = f"Edge panel width increased from {first_panel['width'] - addition}mm to {first_panel['width']}mm"
            
            # Fourth pass: ensure all panels meet minimum width requirement
            for panel in sorted_panels:
                if panel['width'] < min_panel_width:
                    # If we still have narrow panels, mark them as cut
                    panel['is_cut'] = True
                    panel['cut_notes'] = f"Below minimum width ({panel['width']}mm < {min_panel_width}mm)"
                
                optimized_panels.append(panel)
            
            logger.debug(
                "Panel width optimization completed: total=%s narrow=%s excess=%smm edge_max=%s middle_max=%s min=%s redistributed=%s",
                len(panels),
                len(narrow_panels),
                total_excess,
                edge_panel_max_width,
                max_panel_width,
                min_panel_width,
                total_excess > 0,
            )
            
            return optimized_panels
            
        except Exception as e:
            return panels