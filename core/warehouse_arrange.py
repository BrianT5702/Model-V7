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
    run = _empty_run(state, length_mm)
    if not run:
        return None
    level = _free_level(state, run)
    if level is None:
        return None
    return level, run


def _can_take(state, item_key=None, length_mm=0):
    if state['full']:
        return False
    if item_key and item_key in state['holds']:
        return False
    if state['max_units'] is not None and state['units'] >= state['max_units']:
        state['full'] = True
        return False
    return _free_slot(state, item_key, length_mm) is not None


def _choose_state(states, group_key, item_key, length_mm=0, preferred_id=None):
    if preferred_id not in (None, ''):
        preferred = [
            state for state in states
            if str(state['rack'].get('id')) == str(preferred_id) and _can_take(state, item_key, length_mm)
        ]
        if preferred:
            return preferred[0]
    with_group = [
        state for state in states
        if group_key in state['groups'] and _can_take(state, item_key, length_mm)
    ]
    if with_group:
        return with_group[0]
    open_states = [state for state in states if _can_take(state, item_key, length_mm)]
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
            while remaining > 1e-9:
                state = _choose_state(states, group_key, item_key, length_mm, preferred_id)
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


def layout_racks(room_points, racks, doors, aisle_mm=1000):
    """Line the racks up so the door can see down an open aisle.

    One walkway stays between a rack and a wall, and one shared walkway between racks.
    The band inside the widest door is left empty for items that will sit on the floor.
    """
    aisle = max(600, _number(aisle_mm, 1000))
    notes = []
    bounds = room_bounds(room_points)
    if bounds is None or not racks:
        return {'moved': [], 'kept': list(racks or []), 'floor_zone': None, 'sight_aisle': None, 'notes': notes}

    min_x, min_y, max_x, max_y = bounds
    inner_min_x = min_x + aisle
    inner_min_y = min_y + aisle
    inner_max_x = max_x - aisle
    inner_max_y = max_y - aisle
    if inner_max_x - inner_min_x < 400 or inner_max_y - inner_min_y < 400:
        notes.append('This room is too small for the walkway, so the racks were left where they are.')
        return {'moved': [], 'kept': list(racks), 'floor_zone': None, 'sight_aisle': None, 'notes': notes}

    room_doors = doors_on_room(room_points, doors)
    center_x, center_y = _centroid(room_points)
    if room_doors:
        door = room_doors[0]
        dx = center_x - door['x']
        dy = center_y - door['y']
        notes.append(
            f'The clear view is lined up with the widest door ({int(door["width"])} mm).'
        )
        if len(room_doors) > 1:
            notes.append('Other doors still open onto the walkway around the walls.')
    else:
        door = {'x': (min_x + max_x) / 2, 'y': max_y, 'width': aisle}
        dx = 0
        dy = center_y - door['y']
        notes.append('No door was found on this room, so the open side is the bottom of the plan.')

    view_along_x = abs(dx) >= abs(dy)
    forward = 1 if (dx if view_along_x else dy) >= 0 else -1
    if view_along_x:
        front = inner_min_x if forward > 0 else inner_max_x
        far = inner_max_x if forward > 0 else inner_min_x
        cross_min, cross_max = inner_min_y, inner_max_y
        door_cross = door['y']
    else:
        front = inner_min_y if forward > 0 else inner_max_y
        far = inner_max_y if forward > 0 else inner_min_y
        cross_min, cross_max = inner_min_x, inner_max_x
        door_cross = door['x']

    view_depth = abs(far - front)
    band = min(max(aisle * 2, 1800), view_depth * 0.4)
    if view_depth - band < 800:
        band = min(aisle, view_depth * 0.35)
    rack_front = front + forward * band
    sight_lo = max(cross_min, door_cross - aisle / 2)
    sight_hi = min(cross_max, door_cross + aisle / 2)
    if sight_hi - sight_lo < aisle * 0.8:
        mid = (cross_min + cross_max) / 2
        sight_lo = mid - aisle / 2
        sight_hi = mid + aisle / 2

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

    floor_zone = zone(front, rack_front, cross_min, cross_max)
    floor_zone['label'] = 'Floor items'
    sight_aisle = zone(rack_front, far, sight_lo, sight_hi)
    sight_aisle['label'] = 'Clear view'

    left = (cross_min, sight_lo)
    right = (sight_hi, cross_max)
    ordered = sorted(racks, key=lambda rack: -_number(rack.get('length_mm')) * _number(rack.get('width_mm')))
    moved = []
    rest = ordered
    for cross_a, cross_b in (left, right):
        if cross_b - cross_a < 400 or not rest:
            continue
        packed, rest = _pack_region(
            rest, rack_front, far, cross_a, cross_b, forward, view_along_x, aisle,
        )
        moved.extend(packed)

    if rest:
        names = ', '.join(rack.get('name') or 'Rack' for rack in rest[:6])
        notes.append(f'These did not fit without blocking the view, so they stayed where they are: {names}.')
    else:
        notes.append('Every rack is beside an aisle that opens toward the door.')
    notes.append(
        'The space inside the door is empty for now. Items that sit on the floor can go there later, where the door can see them.'
    )
    notes.append(f'One {int(aisle)} mm walkway is shared between racks, and the same width is kept off the walls.')
    return {
        'moved': moved,
        'kept': rest,
        'floor_zone': floor_zone,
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
    while unplaced and not grow_levels and guard < 8:
        guard += 1
        longest = max((_item_length(item) for item in unplaced), default=0)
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
