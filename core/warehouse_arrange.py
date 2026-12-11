"""Group stock and place it on racks, leaving a lane to take things out."""

from __future__ import annotations

import math
import uuid
from collections import OrderedDict


def _number(value, fallback=0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if math.isnan(number) or math.isinf(number):
        return fallback
    return number


def _int(value, fallback):
    number = _number(value, fallback)
    return max(0, int(round(number)))


def room_bounds(points):
    if not points:
        return None
    xs = [_number(point.get('x')) for point in points]
    ys = [_number(point.get('y')) for point in points]
    return min(xs), min(ys), max(xs), max(ys)


def rack_footprint(length_mm, width_mm, position_x, position_y, rotation_deg):
    half_length = _number(length_mm) / 2
    half_depth = _number(width_mm) / 2
    theta = math.radians(_number(rotation_deg))
    cos = math.cos(theta)
    sin = math.sin(theta)
    corners = []
    for local_x, local_z in (
        (-half_length, -half_depth),
        (half_length, -half_depth),
        (half_length, half_depth),
        (-half_length, half_depth),
    ):
        corners.append((
            _number(position_x) + local_x * cos + local_z * sin,
            _number(position_y) - local_x * sin + local_z * cos,
        ))
    xs = [point[0] for point in corners]
    ys = [point[1] for point in corners]
    return min(xs), min(ys), max(xs), max(ys)


def _overlaps(first, second):
    return not (
        first[2] <= second[0]
        or second[2] <= first[0]
        or first[3] <= second[1]
        or second[3] <= first[1]
    )


def _inflate(box, gap):
    return (box[0] - gap, box[1] - gap, box[2] + gap, box[3] + gap)


def _group_key(item):
    group = str(item.get('group_name') or '').strip()
    if group:
        return group.lower()
    return str(item.get('name') or '').strip().lower()


def _item_key(item):
    return str(item.get('name') or 'Item').strip().lower()


def _item_length(item):
    return max(0, _number(item.get('length_mm')))


ARM_PLACES = 9
ARM_ROW_MM = 6500
ARM_DEPTH_MM = 3000


def rack_places(rack):
    """Empty places on a drawn rack. The warehouse system decides what sits in each one."""
    name = str(getattr(rack, 'name', '') or '')
    lower = name.lower()
    if lower.startswith('china'):
        origin = 'China'
    elif lower.startswith('local'):
        origin = 'Local'
    else:
        origin = ''
    if str(getattr(rack, 'rack_type', '') or '') == 'cantilever':
        count = ARM_PLACES
    else:
        bays = max(1, int(getattr(rack, 'bay_count', 1) or 1))
        levels = max(1, int(getattr(rack, 'level_count', 1) or 1))
        count = bays * levels
    length = float(getattr(rack, 'length_mm', 0) or 0)
    rack_id = getattr(rack, 'id', None)
    return [
        {
            'id': f'{rack_id}-{index}',
            'place': index,
            'rack_id': rack_id,
            'rack_name': name,
            'room_id': getattr(rack, 'room_id', None),
            'origin': origin,
            'max_length_mm': length,
        }
        for index in range(1, count + 1)
    ]


def _is_arm(rack):
    return str(rack.get('rack_type') or '') == 'cantilever'


def _origin_name(value):
    text = str(value or '').strip().lower()
    if text.startswith('china'):
        return 'china'
    if text.startswith('local'):
        return 'local'
    return ''


def _item_origin(item):
    return _origin_name(item.get('group_name'))


def _is_offcut_name(name):
    return 'offcut' in str(name or '').lower()


def _state_origin(state):
    named = _origin_name(state['rack'].get('name'))
    if named:
        return named
    for group in state.get('groups') or []:
        origin = _origin_name(group)
        if origin:
            return origin
    return ''


def _bay_widths(rack):
    count = max(1, _int(rack.get('bay_count'), 1))
    length = _number(rack.get('length_mm')) or count * max(1, _number(rack.get('bay_width_mm'), 1000))
    stored = rack.get('bay_widths_mm') or []
    parsed = [_number(value) for value in stored] if isinstance(stored, list) else []
    if len(parsed) == count and all(value > 0 for value in parsed):
        scale = length / sum(parsed)
        return [value * scale for value in parsed]
    each = length / count
    return [each for _ in range(count)]


def _slots(rack):
    levels = max(1, _int(rack.get('level_count'), 1))
    bays = max(1, _int(rack.get('bay_count'), 1))
    # Low levels first so the easiest reach is filled before the top.
    return [(level, bay) for level in range(1, levels + 1) for bay in range(1, bays + 1)]


def _new_state(rack):
    max_units = rack.get('max_units')
    slot_limit = rack.get('slot_limit')
    return {
        'rack': rack,
        'slots': _slots(rack),
        'used': set(),
        'units': 0,
        'max_units': None if max_units in (None, '') else max(0, _int(max_units, 0)),
        'slot_limit': None if slot_limit in (None, '') else max(1, _int(slot_limit, 1)),
        'lines': [],
        'groups': set(),
        'columns': {},
        'widths': _bay_widths(rack),
        'levels': max(1, _int(rack.get('level_count'), 1)),
        'spans': [],
        'holds': set(),
        'full': False,
    }


def _empty_run(state, length_mm):
    """Consecutive free columns wide enough for one piece."""
    widths = state['widths']
    columns = state['columns']
    count = len(widths)
    bay = 1
    while bay <= count:
        if columns.get(bay) is not None:
            bay += 1
            continue
        run = []
        total = 0
        cursor = bay
        while cursor <= count and columns.get(cursor) is None:
            run.append(cursor)
            total += widths[cursor - 1]
            if length_mm <= 0 or total + 0.5 >= length_mm:
                return run
            cursor += 1
        bay = cursor + 1
    return None


def _free_level(state, bays):
    for level in range(1, state['levels'] + 1):
        if all((level, bay) not in state['used'] for bay in bays):
            return level
    return None


def _free_slot(state, item_key=None, length_mm=0):
    """A new empty run. One catalog line keeps a single place, so it does not climb to the next level."""
    if _is_arm(state['rack']):
        if len(state['lines']) >= ARM_PLACES:
            return None
        limit = _number(state['rack'].get('length_mm'))
        if length_mm > 0 and limit > 0 and length_mm > limit + 0.5:
            return None
        return len(state['lines']) + 1, [1]
    run = _empty_run(state, length_mm)
    if not run:
        return None
    level = _free_level(state, run)
    if level is None:
        return None
    return level, run


def _can_take(state, item_key=None, length_mm=0, origin=''):
    if state['full']:
        return False
    if item_key and item_key in state['holds']:
        return False
    rack_origin = _state_origin(state)
    if origin and rack_origin and origin != rack_origin:
        return False
    if origin in ('china', 'local') and not _is_arm(state['rack']):
        return False
    if state['max_units'] is not None and state['units'] >= state['max_units']:
        state['full'] = True
        return False
    return _free_slot(state, item_key, length_mm) is not None


def _choose_state(states, group_key, item_key, length_mm=0, preferred_id=None, origin=''):
    if preferred_id not in (None, ''):
        preferred = [
            state for state in states
            if str(state['rack'].get('id')) == str(preferred_id) and _can_take(state, item_key, length_mm, origin)
        ]
        if preferred:
            return preferred[0]
    with_group = [
        state for state in states
        if group_key in state['groups'] and _can_take(state, item_key, length_mm, origin)
    ]
    if with_group:
        return with_group[0]
    open_states = [state for state in states if _can_take(state, item_key, length_mm, origin)]
    if not open_states:
        return None
    return min(open_states, key=lambda state: _free_slot(state, item_key, length_mm)[0])


def _place_on_states(states, items):
    unplaced = []
    missed = []
    missed_ids = set()
    ordered = sorted(
        items,
        key=lambda item: (
            0 if item.get('access') != 'forklift' else 1,
            -_item_length(item),
            -_number(item.get('quantity')),
            _group_key(item),
        ),
    )
    grouped = OrderedDict()
    for item in ordered:
        grouped.setdefault(_group_key(item), []).append(item)

    for group_key, members in grouped.items():
        for item in members:
            remaining = max(0, _number(item.get('quantity')))
            if remaining <= 0:
                continue
            preferred_id = item.get('preferred_rack')
            # One list row is one place. A second row of the same name is the user splitting it.
            item_key = str(item.get('id') or _item_key(item))
            length_mm = _item_length(item)
            origin = _item_origin(item)
            while remaining > 1e-9:
                state = _choose_state(states, group_key, item_key, length_mm, preferred_id, origin)
                if (
                    preferred_id not in (None, '')
                    and item.get('id') not in missed_ids
                    and (state is None or str(state['rack'].get('id')) != str(preferred_id))
                    and any(str(candidate['rack'].get('id')) == str(preferred_id) for candidate in states)
                ):
                    missed.append(item.get('name') or 'Item')
                    missed_ids.add(item.get('id'))
                if state is None:
                    unplaced.append({**item, 'quantity': remaining})
                    remaining = 0
                    break
                slot = _free_slot(state, item_key, length_mm)
                if slot is None:
                    state['full'] = True
                    continue
                take = remaining
                if state['slot_limit'] is not None:
                    take = min(take, state['slot_limit'])
                if state['max_units'] is not None:
                    room_left = state['max_units'] - state['units']
                    if room_left <= 0:
                        state['full'] = True
                        continue
                    take = min(take, room_left)
                if take <= 0:
                    state['full'] = True
                    continue
                level, bays = slot
                if _is_arm(state['rack']):
                    state['used'].add((level, 1))
                else:
                    for level_index in range(1, state['levels'] + 1):
                        for bay in bays:
                            state['used'].add((level_index, bay))
                            state['columns'][bay] = item_key
                state['holds'].add(item_key)
                state['units'] += take
                state['groups'].add(group_key)
                state['lines'].append({
                    'id': str(uuid.uuid4()),
                    'catalog_id': item.get('id'),
                    'name': item.get('name') or 'Item',
                    'level': level,
                    'bay': bays[0],
                    'bay_span': len(bays),
                    'quantity': take,
                    'unit': item.get('unit') or 'pcs',
                    'group_name': item.get('group_name') or item.get('name') or '',
                })
                remaining -= take
    return unplaced, missed


def _suggested_rack(index, access, longest_mm=0):
    depth = 1100 if access == 'forklift' else 700
    bay = 1200
    bays = 4
    if longest_mm > bay * bays:
        bays = max(bays, int(math.ceil(longest_mm / bay)))
    return {
        'id': f'suggested-{index}',
        'name': f'Suggested rack {index}',
        'rack_type': 'custom',
        'length_mm': bay * bays,
        'width_mm': depth,
        'height_mm': 2000 if access != 'forklift' else 4000,
        'bay_count': bays,
        'level_count': 4 if access != 'forklift' else 5,
        'bay_width_mm': bay,
        'bay_widths_mm': [bay for _ in range(bays)],
        'level_pitch_mm': 400 if access != 'forklift' else 750,
        'rotation_deg': 0,
        'slot_limit': None,
        'max_units': None,
        'suggested': True,
    }


def _arm_rack_spec(index, origin, longest_mm, offcut=False):
    """One arm rack holds 9 bundles. The row is long enough for a 20 ft bar."""
    label = 'China' if origin == 'china' else 'Local'
    length = max(ARM_ROW_MM, int(math.ceil(max(_number(longest_mm), 1) / 100.0) * 100))
    length = min(12000, length)
    uprights = max(2, int(round(length / 1200)))
    name = f'{label} offcuts' if offcut else f'{label} arm rack {index}'
    return {
        'name': name,
        'rack_type': 'cantilever',
        'length_mm': length,
        'width_mm': ARM_DEPTH_MM,
        'height_mm': 2500,
        'bay_count': uprights,
        'level_count': 5,
        'bay_width_mm': 800,
        'bay_widths_mm': [],
        'level_pitch_mm': 500,
        'rotation_deg': 0,
        'slot_limit': None,
        'max_units': None,
        'position_x': 0,
        'position_y': 0,
        'items': [],
    }


def arm_racks_to_add(existing, items):
    """Missing arm racks for the China list and the Local list, plus one empty offcut rack each."""
    counts = {'china': 0, 'local': 0}
    longest = {'china': 0, 'local': 0}
    for item in items or []:
        origin = _item_origin(item)
        if not origin:
            continue
        counts[origin] += 1
        longest[origin] = max(longest[origin], _item_length(item))
    specs = []
    for origin in ('china', 'local'):
        if counts[origin] <= 0:
            continue
        label = 'China' if origin == 'china' else 'Local'
        needed = int(math.ceil(counts[origin] / ARM_PLACES))
        have = {
            str(rack.get('name') or '')
            for rack in existing or []
            if _is_arm(rack) and _origin_name(rack.get('name')) == origin and not _is_offcut_name(rack.get('name'))
        }
        for index in range(1, needed + 1):
            name = f'{label} arm rack {index}'
            if name not in have:
                specs.append(_arm_rack_spec(index, origin, longest[origin], offcut=False))
        offcut_name = f'{label} offcuts'
        if not any(str(rack.get('name') or '') == offcut_name for rack in existing or []):
            specs.append(_arm_rack_spec(1, origin, longest[origin], offcut=True))
    return specs


def _place_suggested(room_points, existing_boxes, rack, aisle_mm):
    """Leave one walkway between a rack and a wall, and one walkway between two racks.

    The gap is the walkway width once. Two racks share that gap, so it is not added twice.
    """
    bounds = room_bounds(room_points)
    if bounds is None:
        return None
    margin = aisle_mm
    min_x, min_y, max_x, max_y = bounds
    length = _number(rack.get('length_mm'))
    depth = _number(rack.get('width_mm'))
    cursor_x = min_x + margin
    cursor_y = min_y + margin
    blocked = [_inflate(box, aisle_mm) for box in existing_boxes]
    for _ in range(400):
        if cursor_x + length > max_x - margin:
            cursor_x = min_x + margin
            cursor_y += depth + aisle_mm
        if cursor_y + depth > max_y - margin:
            return None
        box = (cursor_x, cursor_y, cursor_x + length, cursor_y + depth)
        if any(_overlaps(box, other) for other in blocked):
            cursor_x += 200
            continue
        rack['position_x'] = cursor_x + length / 2
        rack['position_y'] = cursor_y + depth / 2
        return box
    return None


def _empty_run_on_level(state, level, length_mm):
    """Free columns on one level. A long piece takes the neighbouring columns on that level only."""
    widths = state['widths']
    count = len(widths)
    bay = 1
    while bay <= count:
        if (level, bay) in state['used']:
            bay += 1
            continue
        run = []
        total = 0
        cursor = bay
        while cursor <= count and (level, cursor) not in state['used']:
            run.append(cursor)
            total += widths[cursor - 1]
            if length_mm <= 0 or total + 0.5 >= length_mm:
                return run
            cursor += 1
        bay = cursor + 1
    return None


def _next_rack_height(rack, levels, pitch):
    if rack.get('rack_type') == 'asrs':
        return levels * pitch + 250
    return _number(rack.get('height_mm')) + pitch


def _can_add_level(state, room_height_mm):
    rack = state['rack']
    pitch = max(300, _number(rack.get('level_pitch_mm')) or 400)
    height = _next_rack_height(rack, state['levels'] + 1, pitch)
    return room_height_mm > 0 and height <= room_height_mm + 0.5


def _add_one_level(state, room_height_mm):
    if not _can_add_level(state, room_height_mm):
        return False
    rack = state['rack']
    pitch = max(300, _number(rack.get('level_pitch_mm')) or 400)
    levels = state['levels'] + 1
    rack['height_mm'] = min(room_height_mm, _next_rack_height(rack, levels, pitch))
    rack['level_count'] = levels
    rack['level_pitch_mm'] = pitch
    state['levels'] = levels
    state['grown_levels'] = state.get('grown_levels', 0) + 1
    return True


def _revert_one_level(state, pitch):
    rack = state['rack']
    levels = max(1, state['levels'] - 1)
    state['levels'] = levels
    state['grown_levels'] = max(0, state.get('grown_levels', 0) - 1)
    rack['level_count'] = levels
    if rack.get('rack_type') == 'asrs':
        rack['height_mm'] = levels * pitch + 250
    else:
        rack['height_mm'] = max(pitch, _number(rack.get('height_mm')) - pitch)


def _place_on_one_level(state, items, level):
    """One leftover item takes one open spot on this new level, quantity kept together."""
    if _is_arm(state['rack']):
        return list(items)
    rack_id = str(state['rack'].get('id'))
    ordered = sorted(
        items,
        key=lambda item: 0 if str(item.get('preferred_rack') or '') == rack_id else 1,
    )
    still = []
    for item in ordered:
        remaining = max(0, _number(item.get('quantity')))
        if remaining <= 0:
            continue
        take = remaining
        if state['slot_limit'] is not None:
            take = min(take, state['slot_limit'])
        if state['max_units'] is not None:
            room_left = state['max_units'] - state['units']
            if room_left <= 0:
                still.append({**item, 'quantity': remaining})
                continue
            take = min(take, room_left)
        if take + 1e-9 < remaining:
            still.append({**item, 'quantity': remaining})
            continue
        run = _empty_run_on_level(state, level, _item_length(item))
        if not run:
            still.append({**item, 'quantity': remaining})
            continue
        for bay in run:
            state['used'].add((level, bay))
        state['units'] += take
        state['lines'].append({
            'id': str(uuid.uuid4()),
            'catalog_id': item.get('id'),
            'name': item.get('name') or 'Item',
            'level': level,
            'bay': run[0],
            'bay_span': len(run),
            'quantity': take,
            'unit': item.get('unit') or 'pcs',
            'group_name': item.get('group_name') or item.get('name') or '',
        })
    return still


def _copy_state(state):
    return {
        **state,
        'rack': dict(state['rack']),
        'used': set(state['used']),
        'lines': [dict(line) for line in state['lines']],
        'columns': dict(state['columns']),
        'holds': set(state['holds']),
        'groups': set(state['groups']),
        'spans': list(state['spans']),
        'grown_levels': 0,
    }


def _raise_racks(states, room_height_mm, unplaced):
    """Add levels upward until the leftover items fit or the next level would pass the room height."""
    pending = list(unplaced)
    guard = 0
    while pending and guard < 40:
        guard += 1
        progress = False
        ordered = sorted(
            states,
            key=lambda state: 0 if any(
                str(item.get('preferred_rack') or '') == str(state['rack'].get('id'))
                for item in pending
            ) else 1,
        )
        for state in ordered:
            if not pending or not _can_add_level(state, room_height_mm):
                continue
            pitch = max(300, _number(state['rack'].get('level_pitch_mm')) or 400)
            if not _add_one_level(state, room_height_mm):
                continue
            before = len(pending)
            pending = _place_on_one_level(state, pending, state['levels'])
            if len(pending) == before:
                _revert_one_level(state, pitch)
                continue
            progress = True
        if not progress:
            break
    grown = [
        {
            'id': state['rack'].get('id'),
            'name': state['rack'].get('name'),
            'added_levels': state.get('grown_levels') or 0,
            'level_count': state['levels'],
            'height_mm': state['rack'].get('height_mm'),
        }
        for state in states
        if state.get('grown_levels')
    ]
    return pending, grown


def _point_in_polygon(x, y, points):
    inside = False
    previous = len(points) - 1
    for index in range(len(points)):
        current = points[index]
        prior = points[previous]
        yi = _number(current.get('y'))
        yj = _number(prior.get('y'))
        xi = _number(current.get('x'))
        xj = _number(prior.get('x'))
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-9) + xi):
            inside = not inside
        previous = index
    return inside


def _segment_distance(px, py, ax, ay, bx, by):
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-9:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _edge_distance(x, y, points):
    best = None
    for index in range(len(points)):
        start = points[index]
        end = points[(index + 1) % len(points)]
        distance = _segment_distance(
            x, y,
            _number(start.get('x')), _number(start.get('y')),
            _number(end.get('x')), _number(end.get('y')),
        )
        if best is None or distance < best:
            best = distance
    return best if best is not None else 0


def _centroid(points):
    bounds = room_bounds(points)
    if bounds is None:
        return 0, 0
    min_x, min_y, max_x, max_y = bounds
    return (min_x + max_x) / 2, (min_y + max_y) / 2


def doors_on_room(room_points, doors):
    """Doors that sit on this room's outline."""
    found = []
    for door in doors or []:
        x = _number(door.get('x'))
        y = _number(door.get('y'))
        width = max(700, _number(door.get('width'), 900))
        if not room_points:
            continue
        near_edge = _edge_distance(x, y, room_points) <= max(1200, width)
        inside = _point_in_polygon(x, y, room_points)
        if near_edge or inside:
            found.append({'x': x, 'y': y, 'width': width})
    found.sort(key=lambda door: -door['width'])
    return found


def _pose_spans(rack, view_along_x, view_room):
    """Long side runs away from the door, so each aisle opens toward the door."""
    length = max(400, _number(rack.get('length_mm'), 1000))
    depth = max(300, _number(rack.get('width_mm'), 600))
    along_rotation = 0 if view_along_x else 90
    across_rotation = 90 if view_along_x else 0
    if length <= view_room + 1:
        return length, depth, along_rotation
    if depth <= view_room + 1:
        return depth, length, across_rotation
    return length, depth, along_rotation


def _pack_region(racks, view_start, view_end, cross_start, cross_end, forward, view_along_x, aisle):
    """One walkway between racks. The gap is not added on both sides."""
    pending = list(racks)
    placed = []
    cursor_view = view_start
    guard = 0
    while pending and guard < 30:
        guard += 1
        still = []
        cursor_cross = cross_start
        row_span = 0
        placed_any = False
        for rack in pending:
            room_left = abs(view_end - cursor_view)
            span_view, span_cross, rotation = _pose_spans(rack, view_along_x, abs(view_end - view_start))
            fits_view = room_left + 1 >= span_view
            fits_cross = cursor_cross + span_cross <= cross_end + 1
            if not fits_view or not fits_cross:
                still.append(rack)
                continue
            center_cross = cursor_cross + span_cross / 2
            center_view = cursor_view + forward * span_view / 2
            moved = dict(rack)
            if view_along_x:
                moved['position_x'] = center_view
                moved['position_y'] = center_cross
            else:
                moved['position_x'] = center_cross
                moved['position_y'] = center_view
            moved['rotation_deg'] = rotation
            placed.append(moved)
            cursor_cross += span_cross + aisle
            row_span = max(row_span, span_view)
            placed_any = True
        if not placed_any:
            break
        pending = still
        cursor_view = cursor_view + forward * (row_span + aisle)
    return placed, pending


def _room_polygon(points):
    """The usable floor. A notch in the outline is not floor."""
    from shapely.geometry import Polygon
    from shapely.validation import make_valid

    ring = [(_number(point.get('x')), _number(point.get('y'))) for point in points or []]
    if len(ring) < 3:
        return None
    poly = Polygon(ring)
    if not poly.is_valid:
        poly = make_valid(poly)
    if poly.geom_type == 'MultiPolygon':
        poly = max(poly.geoms, key=lambda shape: shape.area)
    elif poly.geom_type == 'GeometryCollection':
        shapes = [shape for shape in poly.geoms if shape.geom_type == 'Polygon']
        poly = max(shapes, key=lambda shape: shape.area) if shapes else None
    if poly is None or poly.is_empty:
        return None
    return poly


def _inset_polygon(poly, aisle):
    """Floor a rack may cover: one walkway stays between the rack and the wall."""
    if poly is None:
        return None
    inner = poly.buffer(-max(0, aisle), join_style=2)
    if inner.is_empty:
        return None
    if inner.geom_type == 'MultiPolygon':
        inner = max(inner.geoms, key=lambda shape: shape.area)
    elif inner.geom_type == 'GeometryCollection':
        shapes = [shape for shape in inner.geoms if shape.geom_type in ('Polygon', 'MultiPolygon')]
        if not shapes:
            return None
        inner = max(shapes, key=lambda shape: shape.area)
        if inner.geom_type == 'MultiPolygon':
            inner = max(inner.geoms, key=lambda shape: shape.area)
    return inner


def _world_box(center_view, center_cross, span_view, span_cross, view_along_x):
    half_view = span_view / 2
    half_cross = span_cross / 2
    if view_along_x:
        return (
            center_view - half_view,
            center_cross - half_cross,
            center_view + half_view,
            center_cross + half_cross,
        )
    return (
        center_cross - half_cross,
        center_view - half_view,
        center_cross + half_cross,
        center_view + half_view,
    )


def _box_inside(region, rect):
    from shapely.geometry import box as shapely_box

    if region is None:
        return False
    return region.buffer(2).covers(shapely_box(*rect))


def _entrance_cross(usable, view_along_x, front, forward, door_cross):
    """The stretch of floor you step onto from the door. Side pockets are left out."""
    from shapely.geometry import Point

    if usable is None:
        return None
    min_x, min_y, max_x, max_y = usable.bounds
    view_at = front + forward * 300
    if view_along_x:
        cross_a, cross_b = min_y, max_y

        def point(cross):
            return (view_at, cross)
    else:
        cross_a, cross_b = min_x, max_x

        def point(cross):
            return (cross, view_at)
    runs = []
    run = None
    cross = cross_a
    step = 100
    while cross <= cross_b + 1:
        if usable.covers(Point(*point(cross))):
            if run is None:
                run = [cross, cross]
            else:
                run[1] = cross
        elif run is not None:
            runs.append(tuple(run))
            run = None
        cross += step
    if run is not None:
        runs.append(tuple(run))
    for start, end in runs:
        if start - step <= door_cross <= end + step:
            return start, end
    if not runs:
        return cross_a, cross_b
    return max(runs, key=lambda pair: pair[1] - pair[0])


def _spans_for(rack, view_along_x, along):
    length = max(400, _number(rack.get('length_mm'), 1000))
    depth = max(300, _number(rack.get('width_mm'), 600))
    along_rotation = 0 if view_along_x else 90
    across_rotation = 90 if view_along_x else 0
    if along:
        return length, depth, along_rotation
    return depth, length, across_rotation


def _fill_side(racks, usable, view_start, view_end, cross_near, cross_far, forward, view_along_x, aisle, along, end_gap=None):
    """Straight columns beside the clear view. A rack is placed only when it sits fully on the floor."""
    if not racks:
        return [], []
    span_view, span_cross, rotation = _spans_for(racks[0], view_along_x, along)
    # The full walkway is the side the bar is pulled into. The ends only need a small gap.
    view_gap = aisle if end_gap is None else end_gap
    outward = 1 if cross_far >= cross_near else -1
    pending = list(racks)
    placed = []
    cross_edge = cross_near
    slides = 0
    while pending and slides < 40:
        slides += 1
        far_cross = cross_edge + outward * span_cross
        if outward > 0 and far_cross > cross_far + 1:
            break
        if outward < 0 and far_cross < cross_far - 1:
            break
        cursor_view = view_start
        placed_here = 0
        steps = 0
        while pending and steps < 180:
            steps += 1
            if abs(view_end - cursor_view) + 1 < span_view:
                break
            center_view = cursor_view + forward * span_view / 2
            center_cross = cross_edge + outward * span_cross / 2
            box = _world_box(center_view, center_cross, span_view, span_cross, view_along_x)
            if not _box_inside(usable, box):
                cursor_view += forward * 200
                continue
            rack = pending.pop(0)
            moved = dict(rack)
            if view_along_x:
                moved['position_x'] = center_view
                moved['position_y'] = center_cross
            else:
                moved['position_x'] = center_cross
                moved['position_y'] = center_view
            moved['rotation_deg'] = rotation
            placed.append(moved)
            placed_here += 1
            cursor_view += forward * (span_view + view_gap)
        if placed_here == 0:
            cross_edge += outward * 200
            continue
        cross_edge += outward * (span_cross + aisle)
    return placed, pending


def layout_racks(room_points, racks, doors, aisle_mm=1000):
    """Line the racks up on the usable floor so the door can see down an open aisle.

    One walkway stays between a rack and a wall, and one shared walkway between racks.
    The space in front of the door stays empty so people can walk in and out.
    A rack is not placed where the room outline has no floor.
    """
    aisle = max(600, _number(aisle_mm, 1000))
    notes = []
    empty = {
        'moved': [], 'kept': list(racks or []), 'floor_zone': None,
        'floor_areas': [], 'sight_aisle': None, 'notes': notes,
    }
    poly = _room_polygon(room_points)
    usable = _inset_polygon(poly, aisle)
    if poly is None or usable is None:
        if room_bounds(room_points) is not None:
            notes.append('This room is too small for the walkway, so the racks were left where they are.')
        return empty

    min_x, min_y, max_x, max_y = usable.bounds
    if max_x - min_x < 400 or max_y - min_y < 400:
        notes.append('This room is too small for the walkway, so the racks were left where they are.')
        return empty

    room_doors = doors_on_room(room_points, doors)
    center = poly.centroid
    if room_doors:
        door = room_doors[0]
        dx = center.x - door['x']
        dy = center.y - door['y']
        notes.append(
            f'The clear view is lined up with the widest door ({int(door["width"])} mm).'
        )
        if len(room_doors) > 1:
            notes.append('Other doors still open onto the walkway around the walls.')
    else:
        door = {'x': (min_x + max_x) / 2, 'y': max_y, 'width': aisle}
        dx = 0
        dy = center.y - door['y']
        notes.append('No door was found on this room, so the open side is the bottom of the plan.')

    view_along_x = abs(dx) >= abs(dy)
    forward = 1 if (dx if view_along_x else dy) >= 0 else -1
    if view_along_x:
        front = min_x if forward > 0 else max_x
        far = max_x if forward > 0 else min_x
        cross_min, cross_max = min_y, max_y
        door_cross = door['y']
    else:
        front = min_y if forward > 0 else max_y
        far = max_y if forward > 0 else min_y
        cross_min, cross_max = min_x, max_x
        door_cross = door['x']

    entrance = _entrance_cross(usable, view_along_x, front, forward, door_cross)
    if entrance is not None:
        cross_min = max(cross_min, entrance[0])
        cross_max = min(cross_max, entrance[1])

    view_depth = abs(far - front)
    # People have to walk in and out. This band stays empty in front of the opening.
    entrance_depth = min(max(aisle * 2, 2000), view_depth * 0.35)
    door_half_width = max(aisle, _number(door.get('width'), aisle) / 2)

    def zone(view_a, view_b, cross_a, cross_b):
        if view_along_x:
            return {
                'min_x': min(view_a, view_b),
                'max_x': max(view_a, view_b),
                'min_y': min(cross_a, cross_b),
                'max_y': max(cross_a, cross_b),
            }
        return {
            'min_x': min(cross_a, cross_b),
            'max_x': max(cross_a, cross_b),
            'min_y': min(view_a, view_b),
            'max_y': max(view_a, view_b),
        }

    by_origin = {'china': [], 'local': [], '': []}
    for rack in sorted(racks or [], key=lambda rack: (_is_offcut_name(rack.get('name')), rack.get('name') or '')):
        origin = _origin_name(rack.get('name'))
        by_origin[origin if origin in ('china', 'local') else ''].append(rack)

    def attempt(band_depth, sight_center, along):
        rack_front = front + forward * band_depth
        sight_lo = sight_center - aisle / 2
        sight_hi = sight_center + aisle / 2
        if sight_lo < cross_min or sight_hi > cross_max:
            return None
        end_gap = 300 if along else aisle
        china_placed, china_rest = _fill_side(
            by_origin['china'], usable, rack_front, far, sight_lo, cross_min, forward, view_along_x, aisle, along, end_gap,
        )
        local_placed, local_rest = _fill_side(
            by_origin['local'], usable, rack_front, far, sight_hi, cross_max, forward, view_along_x, aisle, along, end_gap,
        )
        other_placed, other_rest = [], list(by_origin[''])
        if other_rest and not china_rest:
            extra, other_rest = _fill_side(
                other_rest, usable, rack_front, far, sight_lo, cross_min, forward, view_along_x, aisle, along,
            )
            other_placed.extend(extra)
        if other_rest and not local_rest:
            extra, other_rest = _fill_side(
                other_rest, usable, rack_front, far, sight_hi, cross_max, forward, view_along_x, aisle, along,
            )
            other_placed.extend(extra)
        placed = china_placed + local_placed + other_placed
        rest = china_rest + local_rest + other_rest
        return placed, rest, rack_front, sight_lo, sight_hi

    shifts = [0]
    step = 500
    cursor = step
    while cursor <= door_half_width + 1:
        shifts.extend((cursor, -cursor))
        cursor += step
    best = None
    # Long bars lie along the aisle and are pulled out sideways into it.
    # Turning them end-on to the aisle leaves nowhere to drag a bar out.
    for shift in shifts:
        tried = attempt(entrance_depth, door_cross + shift, True)
        if tried is None:
            continue
        placed, rest, rack_front, sight_lo, sight_hi = tried
        score = (len(rest) == 0, -len(rest), -abs(shift))
        if best is None or score > best[0]:
            best = (score, placed, rest, rack_front, sight_lo, sight_hi)

    if best is None:
        notes.append('The racks did not fit on the usable floor, so they were left where they are.')
        return empty

    _score, moved, rest, rack_front, sight_lo, sight_hi = best
    sight_aisle = zone(rack_front, far, sight_lo, sight_hi)
    sight_aisle['label'] = 'Clear view'

    if not racks:
        notes.append('No racks yet.')
    elif rest:
        names = ', '.join(rack.get('name') or 'Rack' for rack in rest[:6])
        notes.append(f'These did not fit on the usable floor, so they stayed where they are: {names}.')
    else:
        notes.append(
            'China racks are on one side of the clear view, Local racks on the other. '
            'The long side faces the aisle, so a bar is pulled out into that aisle.'
        )
    notes.append(
        f'The space in front of the door is empty so people can walk in and out. '
        f'One {int(aisle)} mm walkway is the pull-out side, and the same width is kept off the walls.'
    )
    return {
        'moved': moved,
        'kept': rest,
        'floor_zone': None,
        'floor_areas': [],
        'sight_aisle': sight_aisle,
        'notes': notes,
    }


def _drop_in_room(room_points, rack, index):
    """Put a rack in the room even when the lane will not fit, so it can be dragged."""
    bounds = room_bounds(room_points)
    if bounds is None:
        rack['position_x'] = index * 400
        rack['position_y'] = index * 400
        return
    min_x, min_y, max_x, max_y = bounds
    rack['position_x'] = (min_x + max_x) / 2 + index * 250
    rack['position_y'] = (min_y + max_y) / 2 + index * 250


def arrange_warehouse(room_points, racks, items, aisle_mm=1000, access='person', room_height_mm=0, grow_levels=False):
    """Place each list row in one spot. A second row of the same name is a split the user made."""
    aisle = max(600, _number(aisle_mm, 1000))
    skipped = [
        item for item in items
        if str(item.get('name') or '').strip() and _number(item.get('quantity')) <= 0
    ]
    selected = [item for item in items if _number(item.get('quantity')) > 0]
    states = [_new_state(rack) for rack in racks if not rack.get('suggested')]
    notes = []
    if not selected:
        if skipped:
            names = ', '.join(item.get('name') for item in skipped[:8])
            notes.append(f'Quantity is 0, so nothing was placed: {names}.')
        else:
            notes.append('No items are selected for this room yet.')
        return {'notes': notes, 'states': states, 'suggested': [], 'unplaced': [], 'skipped': skipped}

    if access == 'forklift' and aisle < 2500:
        notes.append('A forklift lane is usually at least 2500 mm. The aisle you set is tighter than that.')

    unplaced, missed = _place_on_states(states, selected)
    if missed:
        notes.append(
            'These did not fit on the rack you preferred, so the rest moved on: '
            + ', '.join(missed[:8])
            + '.'
        )
    suggested = []
    existing_boxes = [
        rack_footprint(
            rack.get('length_mm'),
            rack.get('width_mm'),
            rack.get('position_x'),
            rack.get('position_y'),
            rack.get('rotation_deg'),
        )
        for rack in racks
        if not rack.get('suggested')
    ]
    guard = 0
    while unplaced and not grow_levels and guard < 16:
        guard += 1
        longest = max((_item_length(item) for item in unplaced), default=0)
        origins = [_item_origin(item) for item in unplaced]
        origin = ''
        if any(origins):
            origin = max(('china', 'local'), key=lambda key: origins.count(key))
        if origin:
            same_origin = sum(1 for rack in suggested if _origin_name(rack.get('name')) == origin)
            proposal = _arm_rack_spec(same_origin + 1, origin, longest, offcut=False)
            proposal['id'] = f'suggested-{len(suggested) + 1}'
            proposal['suggested'] = True
        else:
            proposal = _suggested_rack(len(suggested) + 1, access, longest)
        proposal_state = _new_state(proposal)
        still, _missed = _place_on_states([proposal_state], unplaced)
        if not proposal_state['lines']:
            break
        placed_box = _place_suggested(room_points, existing_boxes, proposal, aisle)
        proposal['items'] = proposal_state['lines']
        proposal['fits'] = placed_box is not None
        if placed_box is None:
            notes.append(
                f'Not enough floor for another rack with a {int(aisle)} mm walkway, '
                'so no rack was added on top of the aisle.'
            )
            break
        existing_boxes.append(placed_box)
        if proposal.get('rack_type') == 'cantilever':
            notes.append(
                f'Add {proposal["name"]}: 9 places, bars up to {int(proposal["length_mm"])} mm. '
                f'China and Local stay on different racks. Walkway {int(aisle)} mm.'
            )
        else:
            notes.append(
                f'Add {proposal["name"]}: {proposal["bay_count"]} bays, {proposal["level_count"]} levels, '
                f'with {int(aisle)} mm clear for taking stock in and out.'
            )
        suggested.append(proposal)
        unplaced = still

    level_up = None
    grown = []
    if unplaced and room_height_mm > 0:
        if grow_levels:
            unplaced, grown = _raise_racks(states, room_height_mm, unplaced)
            for row in grown:
                notes.append(
                    f'{row["name"]} is {row["added_levels"]} level(s) taller, '
                    f'{int(row["height_mm"])} mm, still under the room height of {int(room_height_mm)} mm.'
                )
            if grown:
                notes.append('The extra items are on those new levels, so the walkway stays open.')
        else:
            _pending, preview = _raise_racks([_copy_state(state) for state in states], room_height_mm, unplaced)
            level_up = {
                'possible': bool(preview),
                'room_height_mm': room_height_mm,
                'racks': preview,
            }
            if preview:
                notes.append(
                    'There is not enough floor for another rack and a walkway. '
                    'Levels can be added on the racks already here, without going past the room height.'
                )
            elif not states:
                notes.append(
                    'There is not enough floor for a rack and a walkway, and there is no rack here to add a level to.'
                )
            else:
                notes.append(
                    'There is not enough floor for another rack and a walkway, '
                    'and another level would go past the room height.'
                )

    if unplaced:
        names = ', '.join(f"{item.get('name')} ({item.get('quantity'):g} {item.get('unit') or 'pcs'})" for item in unplaced[:6])
        notes.append(f'Still not placed: {names}.')
    elif selected and any(state['lines'] for state in states):
        notes.append('Each item stays in one place. Add that name again in the item list if you want it in two places.')
        notes.append(f'Racks stay {int(aisle)} mm apart so a {"forklift" if access == "forklift" else "person"} can pass.')

    capped = [state['rack'].get('name') for state in states if state['max_units'] is not None or state['slot_limit'] is not None]
    if capped:
        notes.append('Racks with a piece limit were filled only up to that limit, and the rest moved on.')

    return {
        'notes': notes,
        'states': states,
        'suggested': suggested,
        'unplaced': unplaced,
        'skipped': skipped,
        'level_up': level_up,
        'grown': grown,
    }
