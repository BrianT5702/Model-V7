"""Read an item list from Excel, CSV, or PDF, and write the placement note."""

import csv
import io
import re
import zipfile
from xml.etree import ElementTree as ET

SHEET_NS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
NAME_HINTS = ('item name', 'item', 'description', 'material', 'product', 'name', 'part')
QTY_HINTS = ('quantity', 'qty', 'amount', 'count', 'pieces', 'pcs', 'on hand')
UNIT_HINTS = ('unit', 'uom', 'units')
GROUP_HINTS = ('group', 'category', 'type', 'family')
SKIP_NAMES = {
    'item', 'items', 'name', 'description', 'material', 'product', 'total', 'subtotal',
    'grand total', 'page', 'no', 'no.',
}


def parse_stock_file(filename, data):
    """Return [{name, quantity, unit, group_name, length_mm}] from an uploaded list."""
    name = (filename or '').lower()
    if name.endswith('.pdf'):
        rows = _pdf_rows(data)
    elif name.endswith('.csv'):
        rows = _csv_rows(data)
    elif name.endswith('.xlsx'):
        rows = _xlsx_rows(data)
    elif name.endswith('.xls'):
        raise ValueError('Save the Excel file as .xlsx or .csv, then upload it again.')
    else:
        raise ValueError('Upload an Excel file (.xlsx or .csv) or a PDF.')
    items = rows_to_items(rows)
    if not items:
        raise ValueError('No item names and quantities were found in that file.')
    for item in items:
        if item.get('group_name'):
            continue
        if 'china' in name:
            item['group_name'] = 'China'
        elif 'local' in name:
            item['group_name'] = 'Local'
    return items


def rows_to_items(rows):
    cleaned = []
    for row in rows or []:
        cells = [str(cell).strip() if cell is not None else '' for cell in row]
        if any(cells):
            cleaned.append(cells)
    if not cleaned:
        return []

    header = None
    start = 0
    for index, cells in enumerate(cleaned[:8]):
        header = _header_map(cells)
        if header:
            start = index + 1
            break

    found = []
    if header:
        current_group = ''
        for cells in cleaned[start:]:
            banner = _banner_group(cells)
            if banner is not None:
                current_group = banner
                continue
            item = _item_from_header(cells, header)
            if item:
                if not item['group_name'] and current_group:
                    item['group_name'] = current_group[:160]
                found.append(item)
    else:
        for cells in cleaned:
            item = _item_from_plain(cells)
            if item:
                found.append(item)
    return _merge(found)


def _level_text(levels):
    ordered = sorted({int(level) for level in levels if level is not None})
    if not ordered:
        return 'level 1'
    if len(ordered) == 1:
        return f'level {ordered[0]}'
    if ordered == list(range(ordered[0], ordered[-1] + 1)):
        return f'levels {ordered[0]}-{ordered[-1]}'
    return 'levels ' + ', '.join(str(level) for level in ordered)


def _stack_same_item(item_lines):
    """One shelf holds stack_limit pieces, so extra quantity is another level line. Show that as one item."""
    groups = []
    index = {}
    for line in item_lines or []:
        bay = int(line.get('bay') or 1)
        span = int(line.get('bay_span') or 1)
        key = (
            str(line.get('name') or '').strip().lower(),
            line.get('unit') or 'pcs',
            bay,
            span,
        )
        if key not in index:
            index[key] = {
                **line,
                'quantity': 0,
                'levels': [],
            }
            groups.append(index[key])
        bucket = index[key]
        bucket['quantity'] = (bucket.get('quantity') or 0) + (line.get('quantity') or 0)
        bucket['levels'].append(line.get('level'))
    for bucket in groups:
        bucket['level_text'] = _level_text(bucket['levels'])
    return groups


def _line_text(line):
    quantity = line.get('quantity') or 0
    quantity_text = f'{quantity:g}' if isinstance(quantity, (int, float)) else str(quantity)
    bay = int(line.get('bay') or 1)
    span = int(line.get('bay_span') or 1)
    column = f"columns {bay}-{bay + span - 1}" if span > 1 else f"column {bay}"
    unit = line.get('unit') or 'pcs'
    return f"{quantity_text} {unit} · {column}, {line.get('level_text')} · {line.get('name')}"


def placement_note(preview, suggested, unplaced, skipped=None, reasons=None):
    """Where each item sits, then what is still left off, one item per line."""
    placed = []
    placed_count = 0

    def add_rack(title, item_lines):
        nonlocal placed_count
        lines = _stack_same_item(item_lines or [])
        if not lines:
            return
        placed.append(title)
        for line in lines:
            placed_count += 1
            placed.append(f"  {_line_text(line)}")

    for row in preview or []:
        add_rack(row.get('rack_name') or 'Rack', row.get('items') or [])

    for rack in suggested or []:
        title = (
            f"Add {rack.get('name')} — {rack.get('bay_count')} columns, "
            f"{rack.get('level_count')} levels. The walkway stays clear."
        )
        add_rack(title, rack.get('items') or [])

    waiting = [item for item in (unplaced or []) if item.get('name')]
    zero_names = [item.get('name') for item in (skipped or []) if item.get('name')]
    if placed_count and not waiting:
        summary = f"{placed_count} placed."
    elif placed_count and waiting:
        summary = f"{placed_count} placed. {len(waiting)} not placed."
    elif waiting:
        summary = f"Nothing placed. {len(waiting)} not placed."
    elif zero_names:
        summary = 'Quantity is 0, so nothing was placed.'
    else:
        summary = 'No items are selected for this room yet.'

    parts = [summary]
    reason_lines = [str(reason).strip() for reason in (reasons or []) if str(reason).strip()]
    if reason_lines:
        parts.extend(reason_lines)
    if placed:
        parts.extend(['', 'Where they sit', *placed])
    if waiting:
        parts.extend(['', 'Not placed'])
        for item in waiting:
            parts.append(f"  {_qty(item.get('quantity'))} {item.get('unit') or 'pcs'} · {item.get('name')}")
    if zero_names:
        parts.extend(['', 'Quantity is 0, left off the racks'])
        parts.extend(f"  {name}" for name in zero_names)
    return '\n'.join(parts).strip()


def _qty(value):
    if isinstance(value, (int, float)):
        return f'{value:g}'
    return str(value or 0)


def _header_map(cells):
    indexes = {}
    for index, raw in enumerate(cells):
        label = re.sub(r'\s+', ' ', str(raw or '').strip().lower())
        if not label:
            continue
        if 'name' not in indexes and any(hint in label for hint in NAME_HINTS):
            indexes['name'] = index
        elif 'qty' not in indexes and _is_qty_label(label):
            indexes['qty'] = index
        elif 'code' not in indexes and ('code' in label or label == 'sku'):
            indexes['code'] = index
        elif 'unit' not in indexes and label in UNIT_HINTS:
            indexes['unit'] = index
        elif 'group' not in indexes and label in GROUP_HINTS:
            indexes['group'] = index
        elif 'length' not in indexes and _is_length_label(label):
            indexes['length'] = index
        elif 'source' not in indexes and label in ('source', 'origin', 'from'):
            indexes['source'] = index
        elif 'status' not in indexes and 'status' in label:
            indexes['status'] = index
    if 'name' not in indexes and 'code' in indexes:
        indexes['name'] = indexes['code']
    if 'name' in indexes and 'qty' in indexes:
        return indexes
    return None


def _is_length_label(label):
    if any(word in label for word in ('code', 'description', 'name', 'qty', 'quantity')):
        return False
    return (
        'length' in label
        or label in ('len', 'len mm', 'l mm', 'l (mm)', 'size mm')
    )


def _is_qty_label(label):
    if any(word in label for word in ('code', 'description', 'name', 'item')):
        return False
    if label in ('stock', 'stock qty', 'stock on hand', 'on hand stock'):
        return True
    return any(hint in label for hint in QTY_HINTS)


def _banner_group(cells):
    text = ' | '.join(cell for cell in cells if cell)
    if not re.search(r'\bGROUP\s*:', text, re.I):
        return None
    parts = []
    for key in ('GROUP', 'BRAND', 'TYPE'):
        match = re.search(rf'{key}\s*:\s*([^|]+)', text, re.I)
        value = match.group(1).strip(' :-') if match else ''
        if value:
            parts.append(value)
    return ' · '.join(parts)


def _length_from_text(text):
    """Bar length, not the thickness. Thickness is the small mm number in the same description."""
    mm_values = [float(value) for value in re.findall(r'(\d+(?:\.\d+)?)\s*mm\b', str(text or ''), re.I)]
    long_mm = [value for value in mm_values if value >= 500]
    if long_mm:
        return max(long_mm)
    feet = re.search(r'(\d+(?:\.\d+)?)\s*ft\b', str(text or ''), re.I)
    if feet:
        return float(feet.group(1)) * 304.8
    return 0


def _origin_label(value):
    text = str(value or '').strip().lower()
    if text.startswith('china'):
        return 'China'
    if text.startswith('local'):
        return 'Local'
    return ''


def _item_from_header(cells, header):
    status = _cell(cells, header.get('status'))
    if status and 'rack' not in status.lower():
        return None
    name = _cell(cells, header.get('name'))
    code = _cell(cells, header.get('code'))
    quantity = _number(_cell(cells, header.get('qty')))
    if code and code.lower() not in name.lower():
        name = f'{code} · {name}'.strip(' ·')
    if not _usable_name(name) or quantity is None or quantity < 0:
        return None
    unit = _cell(cells, header.get('unit')) or 'pcs'
    group_name = _origin_label(_cell(cells, header.get('source'))) or _cell(cells, header.get('group'))
    if not re.fullmatch(r'[A-Za-z.]{1,12}', unit):
        unit = 'pcs'
    length = _number(_cell(cells, header.get('length'))) if header.get('length') is not None else 0
    if not length:
        length = _length_from_text(name)
    return {
        'name': name[:160],
        'quantity': quantity,
        'unit': unit[:20],
        'group_name': group_name[:160],
        'length_mm': max(0, length or 0),
    }


def _item_from_plain(cells):
    numbers = [index for index, cell in enumerate(cells) if _is_number(cell)]
    if not numbers:
        return _item_from_line(' '.join(cells))
    quantity_index = numbers[1] if numbers[0] == 0 and len(numbers) > 1 else numbers[0]
    if quantity_index == 0:
        return _item_from_line(' '.join(cells))
    name = ' '.join(
        cell for index, cell in enumerate(cells[:quantity_index])
        if cell and not (index == 0 and _is_number(cell))
    ).strip(' .-')
    quantity = _number(cells[quantity_index])
    if not _usable_name(name) or quantity is None or quantity < 0:
        return None
    unit = cells[quantity_index + 1] if quantity_index + 1 < len(cells) else 'pcs'
    if not re.fullmatch(r'[A-Za-z.]{1,12}', unit or ''):
        unit = 'pcs'
    return {'name': name[:160], 'quantity': quantity, 'unit': unit[:20], 'group_name': ''}


def _item_from_line(text):
    match = re.match(
        r'^(?:\d+[\).\s]+)?(?P<name>[A-Za-z].+?)\s+(?P<qty>\d+(?:\.\d+)?)\s*(?P<unit>[A-Za-z]{1,12})?\s*$',
        text.strip(),
    )
    if not match or not _usable_name(match.group('name')):
        return None
    return {
        'name': match.group('name').strip()[:160],
        'quantity': float(match.group('qty')),
        'unit': (match.group('unit') or 'pcs')[:20],
        'group_name': '',
    }


def _usable_name(name):
    text = str(name or '').strip()
    if len(text) < 2 or text.lower() in SKIP_NAMES:
        return False
    return bool(re.search(r'[A-Za-z]', text))


def _cell(cells, index):
    if index is None or index >= len(cells):
        return ''
    return cells[index]


def _is_number(value):
    return bool(re.fullmatch(r'[\d,]+(?:\.\d+)?', str(value or '').replace(' ', '')))


def _number(value):
    match = re.search(r'\d+(?:\.\d+)?', str(value or '').replace(',', ''))
    if not match:
        return None
    return float(match.group(0))


def _merge(items):
    merged = []
    index_by_key = {}
    for item in items:
        key = (
            item['name'].lower(),
            item['unit'].lower(),
            item.get('group_name') or '',
            round(item.get('length_mm') or 0),
        )
        if key in index_by_key:
            merged[index_by_key[key]]['quantity'] += item['quantity']
            continue
        index_by_key[key] = len(merged)
        merged.append(dict(item))
    return merged[:500]


def _csv_rows(data):
    text = _decode(data)
    sample = text[:2000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=',;\t')
    except csv.Error:
        dialect = csv.excel
    return list(csv.reader(io.StringIO(text), dialect))


def _decode(data):
    for encoding in ('utf-8-sig', 'utf-8', 'cp1252'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def _xlsx_rows(data):
    try:
        book = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError('That Excel file could not be read. Save it as .xlsx and try again.') from exc
    with book:
        names = book.namelist()
        shared = []
        if 'xl/sharedStrings.xml' in names:
            root = ET.fromstring(book.read('xl/sharedStrings.xml'))
            for node in root.findall(f'{{{SHEET_NS}}}si'):
                texts = [part.text or '' for part in node.iter(f'{{{SHEET_NS}}}t')]
                shared.append(''.join(texts))
        sheets = sorted(name for name in names if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', name))
        if not sheets:
            raise ValueError('That Excel file has no sheet to read.')
        root = ET.fromstring(book.read(sheets[0]))
        rows = []
        for row in root.findall(f'{{{SHEET_NS}}}sheetData/{{{SHEET_NS}}}row'):
            cells = []
            for cell in row.findall(f'{{{SHEET_NS}}}c'):
                column = re.match(r'[A-Z]+', cell.attrib.get('r', 'A'))
                index = _column_index(column.group(0) if column else 'A')
                while len(cells) < index:
                    cells.append('')
                cells.append(_xlsx_value(cell, shared))
            rows.append(cells)
        return rows


def _column_index(letters):
    number = 0
    for char in letters:
        number = number * 26 + (ord(char.upper()) - 64)
    return number - 1


def _xlsx_value(cell, shared):
    kind = cell.attrib.get('t')
    if kind == 'inlineStr':
        return ''.join(part.text or '' for part in cell.iter(f'{{{SHEET_NS}}}t'))
    value = cell.find(f'{{{SHEET_NS}}}v')
    if value is None or value.text is None:
        return ''
    if kind == 's':
        try:
            return shared[int(value.text)]
        except (IndexError, ValueError):
            return ''
    return value.text


def _pdf_rows(data):
    try:
        import fitz
    except ImportError as exc:
        raise ValueError('PDF reading is not available on this server.') from exc
    try:
        document = fitz.open(stream=data, filetype='pdf')
    except Exception as exc:
        raise ValueError('That PDF could not be read.') from exc
    rows = []
    for page in document:
        grouped = {}
        for word in page.get_text('words'):
            grouped.setdefault((word[5], word[6]), []).append(word)
        for key in sorted(grouped):
            ordered = sorted(grouped[key], key=lambda item: item[0])
            rows.append([item[4] for item in ordered])
    document.close()
    return rows
