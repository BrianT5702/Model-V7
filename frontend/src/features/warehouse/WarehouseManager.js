import React, { useEffect, useMemo, useRef, useState } from 'react';
import api from '../../api/api';
import RackPlanCanvas from './RackPlanCanvas';
import StockPlanner from './StockPlanner';
import {
    ASRS_DEFAULTS,
    CANTILEVER_DEFAULTS,
    CUSTOM_DEFAULTS,
    asrsSize,
    bayWidthsMm,
    cantileverSize,
    customSize,
    formatMm,
    newItemId,
    pastedMaterials,
    pastedNumber,
    polygonCentroid,
    positionForWallDistance,
    rackEdgeDistances,
    stockByName,
    widthsForSize,
} from './rackSpecs';

function levelLabel(levels) {
    const sorted = [...new Set(levels)].sort((a, b) => a - b);
    if (sorted.length === 0) return '';
    if (sorted.length === 1) return `L${sorted[0]}`;
    const consecutive = sorted.every((value, index) => index === 0 || value === sorted[index - 1] + 1);
    if (consecutive) return `L${sorted[0]}–L${sorted[sorted.length - 1]}`;
    return sorted.map((value) => `L${value}`).join(', ');
}

function groupRackLines(items) {
    const groups = [];
    (items || []).forEach((item) => {
        const bay = Number(item.bay) || 1;
        const span = Number(item.bay_span) || 1;
        const unit = item.unit || 'pcs';
        const key = `${String(item.name || '').trim().toLowerCase()}|${unit}|${bay}|${span}`;
        let group = groups.find((row) => row.key === key);
        if (!group) {
            group = { key, name: item.name, unit, bay, span, levels: [], quantity: 0, ids: [], show: item };
            groups.push(group);
        }
        const level = Number(item.level) || 1;
        group.levels.push(level);
        group.quantity += Number(item.quantity) || 0;
        if (item.id) group.ids.push(item.id);
        if (level < (Number(group.show.level) || 1)) group.show = item;
    });
    return groups;
}

function errorText(error, fallback) {
    const data = error?.response?.data;
    if (!data) return fallback;
    if (typeof data === 'string') return data;
    if (data.detail) return String(data.detail);
    const first = Object.values(data)[0];
    if (Array.isArray(first)) return String(first[0]);
    if (first && typeof first === 'object') {
        const nested = Object.values(first)[0];
        if (Array.isArray(nested)) return String(nested[0]);
    }
    return fallback;
}

function roomLabel(room, storeys) {
    const storey = (storeys || []).find((item) => String(item.id) === String(room.storey));
    return storey ? `${room.room_name} · ${storey.name}` : room.room_name;
}

const fieldClass = 'w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2 py-1.5 text-sm';

export default function WarehouseManager({
    projectId,
    rooms = [],
    storeys = [],
    racks = [],
    setRacks,
    highlight,
    setHighlight,
    canEdit = true,
    onShowIn3D,
}) {
    const roomChoices = useMemo(() => {
        const list = [...(rooms || [])];
        list.sort((a, b) => roomLabel(a, storeys).localeCompare(roomLabel(b, storeys)));
        return list;
    }, [rooms, storeys]);
    const outlinedCount = roomChoices.filter((item) => Array.isArray(item.room_points) && item.room_points.length >= 3).length;
    const [roomId, setRoomId] = useState(roomChoices[0]?.id ?? null);
    const [insideRoom, setInsideRoom] = useState(false);
    const [storeyId, setStoreyId] = useState('');
    const [hoverRoomId, setHoverRoomId] = useState(null);
    const [roomQuery, setRoomQuery] = useState('');
    const [selectedRackId, setSelectedRackId] = useState(null);
    const [layoutMark, setLayoutMark] = useState(null);
    const [addRackOpen, setAddRackOpen] = useState(false);
    const [rackType, setRackType] = useState('asrs');
    const [asrsForm, setAsrsForm] = useState(ASRS_DEFAULTS);
    const [customForm, setCustomForm] = useState(CUSTOM_DEFAULTS);
    const [cantileverForm, setCantileverForm] = useState(CANTILEVER_DEFAULTS);
    const [query, setQuery] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [itemDraft, setItemDraft] = useState({ name: '', level: 1, bay: 1, quantity: 0, unit: 'pcs' });
    const [hasRackCopy, setHasRackCopy] = useState(false);
    const copiedRackRef = useRef(null);
    const pasteStepsRef = useRef(0);
    const selectedRef = useRef(null);
    const wallFocusRef = useRef(null);
    const columnFocusRef = useRef(null);
    const [wallDraft, setWallDraft] = useState({ left: '', right: '', top: '', bottom: '' });
    const [columnDraft, setColumnDraft] = useState([]);
    const [rackDetails, setRackDetails] = useState(false);

    const activeRoomId = roomChoices.some((item) => String(item.id) === String(roomId))
        ? roomId
        : (roomChoices.find((item) => Array.isArray(item.room_points) && item.room_points.length >= 3)?.id ?? roomChoices[0]?.id ?? null);
    const room = roomChoices.find((item) => String(item.id) === String(activeRoomId)) || null;
    const roomRacks = racks.filter((rack) => String(rack.room) === String(activeRoomId));
    const onThisFloor = roomChoices.filter((item) => !storeyId || String(item.storey) === String(storeyId));
    const mapRooms = onThisFloor.length > 0 ? onThisFloor : roomChoices;
    const mapRacks = racks.filter((rack) => mapRooms.some((item) => String(item.id) === String(rack.room)));
    const roomNeedle = roomQuery.trim().toLowerCase();
    const listedRooms = roomNeedle
        ? mapRooms.filter((item) => String(item.room_name || '').toLowerCase().includes(roomNeedle))
        : mapRooms;
    const hoveredRoom = mapRooms.find((item) => String(item.id) === String(hoverRoomId)) || null;
    const hoveredCount = hoveredRoom
        ? mapRacks.filter((rack) => String(rack.room) === String(hoveredRoom.id)).length
        : 0;
    const hoveredCaption = hoveredRoom
        ? `${hoveredRoom.room_name}${hoveredCount ? ` · ${hoveredCount} rack${hoveredCount === 1 ? '' : 's'}` : ' · No racks yet'}`
        : 'Point at a room, or pick one from the list';

    useEffect(() => {
        if (!hoverRoomId || insideRoom) return;
        document.getElementById(`rack-room-${hoverRoomId}`)?.scrollIntoView({ block: 'nearest' });
    }, [hoverRoomId, insideRoom]);

    useEffect(() => {
        if (storeyId || !(storeys || []).length) return;
        const ranked = [...storeys].sort((a, b) => {
            const count = (storey) => roomChoices.filter((item) => (
                String(item.storey) === String(storey.id)
                && Array.isArray(item.room_points)
                && item.room_points.length >= 3
            )).length;
            return count(b) - count(a);
        });
        if (ranked[0]) setStoreyId(ranked[0].id);
    }, [storeyId, storeys, roomChoices]);

    const enterRoom = (id) => {
        const next = roomChoices.find((item) => String(item.id) === String(id));
        if (next?.storey) setStoreyId(next.storey);
        setRoomId(id);
        setInsideRoom(true);
        setSelectedRackId(null);
    };
    const selected = racks.find((rack) => String(rack.id) === String(selectedRackId)) || null;
    selectedRef.current = selected;
    const stock = useMemo(() => stockByName(racks), [racks]);
    const wallDistances = useMemo(() => {
        if (!selected || !room?.room_points || room.room_points.length < 3) return null;
        return rackEdgeDistances(selected, room.room_points);
    }, [selected, room]);

    useEffect(() => {
        if (!wallDistances) return;
        setWallDraft((current) => {
            const next = {
                left: String(Math.round(wallDistances.left)),
                right: String(Math.round(wallDistances.right)),
                top: String(Math.round(wallDistances.top)),
                bottom: String(Math.round(wallDistances.bottom)),
            };
            const focused = wallFocusRef.current;
            if (focused && current) next[focused] = current[focused];
            return next;
        });
    }, [wallDistances]);

    useEffect(() => {
        if (!selected) {
            setColumnDraft([]);
            return;
        }
        const next = bayWidthsMm(selected).map((width) => String(Math.round(width)));
        setColumnDraft((current) => {
            const focused = columnFocusRef.current;
            if (focused == null || current[focused] == null) return next;
            const copy = next.slice();
            copy[focused] = current[focused];
            return copy;
        });
    }, [selected]);
    const needle = query.trim().toLowerCase();
    const matches = needle
        ? stock.filter((row) => row.name.toLowerCase().includes(needle))
        : [];

    const replaceRack = (saved) => {
        setRacks((current) => current.map((rack) => (rack.id === saved.id ? saved : rack)));
    };

    const saveRack = async (id, partial) => {
        const response = await api.patch(`/warehouse-racks/${id}/`, partial);
        replaceRack(response.data);
        return response.data;
    };

    const addRack = async () => {
        if (!room || !canEdit) return;
        setBusy(true);
        setError('');
        try {
            const size = rackType === 'asrs'
                ? asrsSize(asrsForm)
                : (rackType === 'cantilever' ? cantileverSize(cantileverForm) : customSize(customForm));
            const center = polygonCentroid(room.room_points);
            const sameRoom = racks.filter((rack) => String(rack.room) === String(room.id)).length;
            const kind = rackType === 'asrs' ? 'ASRS' : (rackType === 'cantilever' ? 'Arm rack' : 'Rack');
            const response = await api.post('/warehouse-racks/', {
                project: Number(projectId),
                room: room.id,
                name: `${kind} ${sameRoom + 1}`,
                ...size,
                position_x: center.x,
                position_y: center.y,
                rotation_deg: 0,
                items: [],
            });
            setRacks((current) => [...current, response.data]);
            setSelectedRackId(response.data.id);
            setAddRackOpen(false);
        } catch (err) {
            setError(errorText(err, 'Could not add the rack.'));
        } finally {
            setBusy(false);
        }
    };

    const moveRack = async (id, x, y) => {
        setRacks((current) => current.map((rack) => (
            rack.id === id ? { ...rack, position_x: x, position_y: y } : rack
        )));
        try {
            const response = await api.patch(`/warehouse-racks/${id}/`, { position_x: x, position_y: y });
            replaceRack(response.data);
        } catch (err) {
            setError(errorText(err, 'Could not save the rack position.'));
        }
    };

    const updateSelected = async (partial) => {
        if (!selected) return;
        setError('');
        try {
            await saveRack(selected.id, partial);
        } catch (err) {
            setError(errorText(err, 'Could not update the rack.'));
        }
    };

    const removeSelected = async () => {
        if (!selected || !canEdit) return;
        if (!window.confirm(`Remove ${selected.name}? The materials listed on it will be removed too.`)) return;
        setError('');
        try {
            await api.delete(`/warehouse-racks/${selected.id}/`);
            setRacks((current) => current.filter((rack) => rack.id !== selected.id));
            setSelectedRackId(null);
            if (highlight && String(highlight.rackId) === String(selected.id)) {
                setHighlight(null);
            }
        } catch (err) {
            setError(errorText(err, 'Could not remove the rack.'));
        }
    };

    const focusItem = (rack, item) => {
        if (rack.room) enterRoom(rack.room);
        setSelectedRackId(rack.id);
        setHighlight({
            rackId: rack.id,
            level: item.level,
            bay: item.bay,
            label: `${item.name} · L${item.level} bay ${item.bay} · ${item.quantity} ${item.unit || 'pcs'}`,
        });
    };

    const addItem = async () => {
        if (!selected || !itemDraft.name.trim()) return;
        const next = [
            ...(selected.items || []),
            {
                id: newItemId(),
                name: itemDraft.name.trim(),
                level: Math.max(1, Number(itemDraft.level) || 1),
                bay: Math.max(1, Number(itemDraft.bay) || 1),
                quantity: Number(itemDraft.quantity) || 0,
                unit: itemDraft.unit || 'pcs',
            },
        ];
        await updateSelected({ items: next });
        setItemDraft({ name: '', level: 1, bay: 1, quantity: 0, unit: 'pcs' });
    };

    const removeItems = async (itemIds) => {
        if (!selected) return;
        const drop = new Set(itemIds);
        await updateSelected({ items: (selected.items || []).filter((item) => !drop.has(item.id)) });
    };

    const copySelectedRack = () => {
        const source = selectedRef.current;
        if (!source) return;
        copiedRackRef.current = {
            ...source,
            items: (source.items || []).map((item) => ({ ...item })),
        };
        pasteStepsRef.current = 0;
        setHasRackCopy(true);
    };

    const pasteCopiedRack = async () => {
        const source = copiedRackRef.current;
        if (!source || !canEdit || !activeRoomId) return;
        pasteStepsRef.current += 1;
        const theta = ((Number(source.rotation_deg) || 0) * Math.PI) / 180;
        const distance = ((Number(source.length_mm) || 1000) + 200) * pasteStepsRef.current;
        const baseName = String(source.name || 'Rack').replace(/ copy( \d+)?$/, '');
        const used = new Set(racks.map((rack) => rack.name));
        let name = `${baseName} copy`;
        let count = 2;
        while (used.has(name)) {
            name = `${baseName} copy ${count}`;
            count += 1;
        }
        setBusy(true);
        setError('');
        try {
            const response = await api.post('/warehouse-racks/', {
                project: Number(projectId),
                room: activeRoomId,
                name,
                rack_type: source.rack_type,
                length_mm: source.length_mm,
                width_mm: source.width_mm,
                height_mm: source.height_mm,
                bay_count: source.bay_count,
                level_count: source.level_count,
                bay_width_mm: source.bay_width_mm,
                bay_widths_mm: Array.isArray(source.bay_widths_mm) ? source.bay_widths_mm.map((width) => Number(width)) : [],
                level_pitch_mm: source.level_pitch_mm,
                position_x: (Number(source.position_x) || 0) + Math.cos(theta) * distance,
                position_y: (Number(source.position_y) || 0) - Math.sin(theta) * distance,
                rotation_deg: source.rotation_deg || 0,
                items: (source.items || []).map((item) => ({ ...item, id: newItemId() })),
            });
            setRacks((current) => [...current, response.data]);
            setSelectedRackId(response.data.id);
            setRoomId(activeRoomId);
        } catch (err) {
            setError(errorText(err, 'Could not paste the rack.'));
        } finally {
            setBusy(false);
        }
    };

    const pasteMaterials = async (text) => {
        if (!selected || !canEdit) return;
        const rows = pastedMaterials(text);
        if (rows.length === 0) return;
        const next = [
            ...(selected.items || []),
            ...rows.map((row) => ({
                id: newItemId(),
                name: row.name,
                level: row.level || Math.max(1, Number(itemDraft.level) || 1),
                bay: row.bay || Math.max(1, Number(itemDraft.bay) || 1),
                quantity: row.quantity,
                unit: row.unit || itemDraft.unit || 'pcs',
            })),
        ];
        await updateSelected({ items: next });
        setItemDraft((current) => ({ ...current, name: '' }));
    };

    useEffect(() => {
        const onKeyDown = (event) => {
            if (document.querySelector('.modal-overlay')) return;
            const tag = event.target?.tagName;
            if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || event.target?.isContentEditable) {
                return;
            }
            if ((event.ctrlKey || event.metaKey) && !event.altKey) {
                const key = event.key.toLowerCase();
                if (key === 'c') {
                    const highlighted = window.getSelection ? String(window.getSelection()) : '';
                    if (highlighted.trim()) return;
                    if (!selectedRef.current) return;
                    event.preventDefault();
                    copySelectedRack();
                } else if (key === 'v' && copiedRackRef.current) {
                    event.preventDefault();
                    pasteCopiedRack();
                }
                return;
            }
            if (event.altKey || event.ctrlKey || event.metaKey) return;

            if (event.key === 'Escape') {
                if (addRackOpen) {
                    setAddRackOpen(false);
                    return;
                }
                if (selectedRef.current) {
                    setSelectedRackId(null);
                    setHighlight(null);
                }
                return;
            }

            if (event.key === 'Delete' || event.key === 'Backspace') {
                if (event.repeat || !insideRoom || !selectedRef.current || !canEdit) return;
                event.preventDefault();
                removeSelected();
                return;
            }

            if ((event.key === 'r' || event.key === 'R') && !event.repeat) {
                const rack = selectedRef.current;
                if (!insideRoom || !rack || !canEdit) return;
                event.preventDefault();
                updateSelected({ rotation_deg: ((Number(rack.rotation_deg) || 0) + 90) % 360 });
                return;
            }

            const nudge = {
                ArrowLeft: [-1, 0],
                ArrowRight: [1, 0],
                ArrowUp: [0, -1],
                ArrowDown: [0, 1],
            }[event.key];
            if (!nudge) return;
            const rack = selectedRef.current;
            if (!insideRoom || !rack || !canEdit) return;
            event.preventDefault();
            const step = event.shiftKey ? 100 : 10;
            moveRack(
                rack.id,
                (Number(rack.position_x) || 0) + nudge[0] * step,
                (Number(rack.position_y) || 0) + nudge[1] * step,
            );
        };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    });

    const commitWallDistance = (edge) => {
        if (!selected || !room?.room_points || !canEdit) return;
        const value = Number(wallDraft[edge]);
        if (!Number.isFinite(value)) return;
        const pos = positionForWallDistance(selected, room.room_points, edge, value);
        if (!pos) return;
        if (Math.abs(pos.x - Number(selected.position_x)) < 0.5 && Math.abs(pos.y - Number(selected.position_y)) < 0.5) {
            return;
        }
        moveRack(selected.id, pos.x, pos.y);
    };

    const commitSize = () => {
        if (!selected || !canEdit) return;
        const stored = Array.isArray(selected.bay_widths_mm)
            ? selected.bay_widths_mm.map((width) => Number(width)).filter((width) => width > 0)
            : [];
        if (selected.rack_type === 'asrs') {
            const size = asrsSize({
                bayCount: selected.bay_count,
                levelCount: selected.level_count,
                bayWidthMm: selected.bay_width_mm,
                depthMm: selected.width_mm,
                levelPitchMm: selected.level_pitch_mm,
            });
            const average = stored.length
                ? stored.reduce((sum, width) => sum + width, 0) / stored.length
                : size.bay_width_mm;
            const typedBay = Number(selected.bay_width_mm);
            const countChanged = stored.length !== size.bay_count;
            const widthChanged = Number.isFinite(typedBay) && Math.abs(typedBay - average) > 0.5;
            if (countChanged || widthChanged || stored.length === 0) {
                updateSelected(size);
                return;
            }
            updateSelected({
                level_count: size.level_count,
                width_mm: size.width_mm,
                level_pitch_mm: size.level_pitch_mm,
                height_mm: size.height_mm,
                bay_widths_mm: stored,
            });
            return;
        }
        if (selected.rack_type === 'cantilever') {
            const arm = Number(selected.bay_width_mm) || 800;
            const stick = Math.max(0, Number(selected.width_mm) / 2 - arm);
            updateSelected(cantileverSize({
                lengthMm: selected.length_mm,
                armMm: arm,
                stickOutMm: stick,
                heightMm: selected.height_mm,
                levelCount: selected.level_count,
            }));
            return;
        }
        const size = customSize({
            lengthMm: selected.length_mm,
            widthMm: selected.width_mm,
            heightMm: selected.height_mm,
            bayCount: selected.bay_count,
            levelCount: selected.level_count,
        });
        const widths = stored.length === size.bay_count
            ? widthsForSize({ ...selected, bay_count: stored.length, bay_widths_mm: stored }, size.bay_count, size.length_mm)
            : size.bay_widths_mm;
        updateSelected({ ...size, bay_widths_mm: widths });
    };

    const commitColumnWidth = (index) => {
        if (!selected || !canEdit) return;
        const raw = Number(columnDraft[index]);
        if (!Number.isFinite(raw) || raw <= 0) return;
        const widths = bayWidthsMm(selected).slice();
        if (index < 0 || index >= widths.length) return;
        widths[index] = Math.max(200, raw);
        if (Math.abs(widths[index] - bayWidthsMm(selected)[index]) < 0.5) return;
        updateSelected({ bay_widths_mm: widths });
    };

    const equalizeColumns = () => {
        if (!selected || !canEdit) return;
        const count = Math.max(1, Math.round(Number(selected.bay_count) || 1));
        const length = Math.max(count * 200, Number(selected.length_mm) || 0);
        const each = length / count;
        updateSelected({
            bay_count: count,
            length_mm: each * count,
            bay_width_mm: each,
            bay_widths_mm: Array.from({ length: count }, () => each),
        });
    };

    const showSelectedIn3D = () => {
        if (!selected) return;
        const item = (selected.items || [])[0];
        const already = highlight && String(highlight.rackId) === String(selected.id);
        setHighlight(already ? highlight : {
            rackId: selected.id,
            level: item?.level || 1,
            bay: item?.bay || 1,
            label: item
                ? `${selected.name}: ${item.name} · L${item.level} bay ${item.bay}`
                : selected.name,
        });
        onShowIn3D();
    };

    const roomHeight = Number(room?.height) || 0;
    const tooTall = selected && roomHeight > 0 && Number(selected.height_mm) > roomHeight + 1;

    return (
        <div className="flex flex-col lg:flex-row min-h-[72vh] bg-white dark:bg-gray-900 text-gray-800 dark:text-gray-100">
            <aside className="w-full lg:w-[380px] shrink-0 border-b lg:border-b-0 lg:border-r border-gray-200 dark:border-gray-700 overflow-y-auto max-h-[80vh] lg:max-h-[72vh] p-4 space-y-4 select-text">
                <div>
                    <h2 className="text-lg font-semibold">Warehouse racks</h2>
                    <p className="text-xs text-gray-500 dark:text-gray-400 mt-1">
                        {insideRoom
                            ? 'Open Items, choose what belongs in this room, then Arrange. Drag a rack to move it.'
                            : 'Click a room to work inside it.'}
                    </p>
                </div>

                {insideRoom && (
                    <button
                        type="button"
                        className="rounded border border-gray-300 dark:border-gray-600 px-3 py-1.5 text-sm"
                        onClick={() => {
                            setInsideRoom(false);
                            setSelectedRackId(null);
                        }}
                    >
                        All rooms
                    </button>
                )}

                {!insideRoom && (storeys || []).length > 1 && (
                    <div className="flex flex-wrap gap-1">
                        {storeys.map((storey) => (
                            <button
                                key={storey.id}
                                type="button"
                                className={`rounded px-2 py-1 text-xs ${String(storeyId) === String(storey.id) ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                                onClick={() => setStoreyId(storey.id)}
                            >
                                {storey.name}
                            </button>
                        ))}
                    </div>
                )}

                {!insideRoom && (
                    <div>
                        <label className="block text-xs font-semibold uppercase tracking-wide text-gray-500">
                            Rooms
                            <input
                                className={`${fieldClass} mt-1 font-normal normal-case tracking-normal`}
                                value={roomQuery}
                                placeholder="Find a room"
                                onChange={(event) => setRoomQuery(event.target.value)}
                            />
                        </label>
                        {listedRooms.length === 0 && <p className="text-xs text-gray-500 mt-2">No rooms match.</p>}
                        <div className="max-h-72 overflow-y-auto mt-2">
                            {listedRooms.map((item) => {
                                const outlined = Array.isArray(item.room_points) && item.room_points.length >= 3;
                                const count = racks.filter((rack) => String(rack.room) === String(item.id)).length;
                                const active = String(hoverRoomId) === String(item.id);
                                return (
                                    <button
                                        key={item.id}
                                        id={`rack-room-${item.id}`}
                                        type="button"
                                        className={`flex w-full items-center justify-between gap-2 border-b border-gray-100 dark:border-gray-800 px-1 py-1.5 text-left text-sm ${active ? 'bg-violet-50 dark:bg-gray-800 text-violet-800 dark:text-violet-200' : 'hover:bg-gray-50 dark:hover:bg-gray-800'}`}
                                        onMouseEnter={() => setHoverRoomId(item.id)}
                                        onMouseLeave={() => setHoverRoomId(null)}
                                        onClick={() => enterRoom(item.id)}
                                    >
                                        <span className="truncate">{item.room_name}</span>
                                        {!outlined && <span className="shrink-0 text-[10px] text-gray-400">No outline</span>}
                                        {outlined && count > 0 && <span className="shrink-0 text-xs text-violet-700 dark:text-violet-300">{count}</span>}
                                    </button>
                                );
                            })}
                        </div>
                    </div>
                )}

                {insideRoom && (
                <label className="block text-xs font-semibold uppercase tracking-wide text-gray-500">
                    Room
                    <select
                        className={`${fieldClass} mt-1`}
                        value={activeRoomId ?? ''}
                        onChange={(event) => enterRoom(event.target.value)}
                    >
                        {roomChoices.length === 0 && <option value="">No rooms yet</option>}
                        {roomChoices.map((item) => {
                            const outlined = Array.isArray(item.room_points) && item.room_points.length >= 3;
                            return (
                                <option key={item.id} value={item.id}>
                                    {roomLabel(item, storeys)}{outlined ? '' : ' · no outline'}
                                </option>
                            );
                        })}
                    </select>
                </label>
                )}
                {insideRoom && (
                    <StockPlanner
                        projectId={projectId}
                        room={room}
                        racks={roomRacks}
                        canEdit={canEdit}
                        setRacks={setRacks}
                        onLayout={setLayoutMark}
                    />
                )}
                {!insideRoom && roomChoices.length > 0 && outlinedCount < roomChoices.length && (
                    <p className="text-[11px] text-gray-500 -mt-2">
                        {outlinedCount} of {roomChoices.length} rooms have a wall outline, so only those can show a floor here. Draw the others on the Wall tab first.
                    </p>
                )}

                {(insideRoom || stock.length > 0) && (
                <div>
                    <label className="block text-xs font-semibold uppercase tracking-wide text-gray-500">
                        Find material
                        <input
                            className={`${fieldClass} mt-1`}
                            value={query}
                            placeholder="Search an item to open its rack"
                            onChange={(event) => setQuery(event.target.value)}
                        />
                    </label>
                    {needle && matches.length === 0 && (
                        <p className="text-xs text-gray-500 mt-2">Nothing with that name is on a rack yet.</p>
                    )}
                    {matches.map((row) => (
                        <div key={row.name} className="mt-2 rounded border border-amber-200 dark:border-amber-800 bg-amber-50 dark:bg-gray-800 p-2">
                            <div className="text-sm font-semibold">{row.name}</div>
                            <div className="text-xs text-gray-600 dark:text-gray-300">
                                {row.quantity} {row.unit} across {row.places.length} place{row.places.length === 1 ? '' : 's'}
                            </div>
                            {row.places.map(({ rack, item }) => (
                                <button
                                    key={`${rack.id}-${item.id}`}
                                    type="button"
                                    className="mt-1 block w-full text-left text-xs rounded px-2 py-1 hover:bg-amber-100 dark:hover:bg-gray-700"
                                    onClick={() => focusItem(rack, item)}
                                >
                                    {rack.name} · level {item.level}, bay {item.bay} · {item.quantity} {item.unit || 'pcs'}
                                </button>
                            ))}
                        </div>
                    ))}
                </div>
                )}

                {insideRoom && (<>
                <div className="space-y-2">
                    <button
                        type="button"
                        className="rounded border border-gray-300 dark:border-gray-600 px-3 py-1.5 text-sm"
                        onClick={() => setAddRackOpen((open) => !open)}
                    >
                        {addRackOpen ? 'Hide new rack' : 'Add a rack'}
                    </button>
                {addRackOpen && (
                <div className="rounded border border-gray-200 dark:border-gray-700 p-3 space-y-2">
                    <div className="flex gap-2">
                        <button
                            type="button"
                            className={`flex-1 rounded px-2 py-1.5 text-sm ${rackType === 'asrs' ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                            onClick={() => setRackType('asrs')}
                        >
                            ASRS
                        </button>
                        <button
                            type="button"
                            className={`flex-1 rounded px-2 py-1.5 text-sm ${rackType === 'custom' ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                            onClick={() => setRackType('custom')}
                        >
                            Custom
                        </button>
                        <button
                            type="button"
                            className={`flex-1 rounded px-2 py-1.5 text-sm ${rackType === 'cantilever' ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                            onClick={() => setRackType('cantilever')}
                        >
                            Arm rack
                        </button>
                    </div>
                    {rackType === 'asrs' ? (
                        <div className="grid grid-cols-2 gap-2">
                            <Field label="Bays" value={asrsForm.bayCount} onChange={(value) => setAsrsForm({ ...asrsForm, bayCount: value })} />
                            <Field label="Levels" value={asrsForm.levelCount} onChange={(value) => setAsrsForm({ ...asrsForm, levelCount: value })} />
                            <Field label="Bay width (mm)" value={asrsForm.bayWidthMm} onChange={(value) => setAsrsForm({ ...asrsForm, bayWidthMm: value })} />
                            <Field label="Depth (mm)" value={asrsForm.depthMm} onChange={(value) => setAsrsForm({ ...asrsForm, depthMm: value })} />
                            <Field label="Level pitch (mm)" value={asrsForm.levelPitchMm} onChange={(value) => setAsrsForm({ ...asrsForm, levelPitchMm: value })} />
                            <div className="text-xs text-gray-500 self-end">
                                {formatMm(asrsSize(asrsForm).length_mm)} long · {formatMm(asrsSize(asrsForm).height_mm)} high
                            </div>
                        </div>
                    ) : rackType === 'cantilever' ? (
                        <div className="grid grid-cols-2 gap-2">
                            <Field label="Row length (mm)" value={cantileverForm.lengthMm} onChange={(value) => setCantileverForm({ ...cantileverForm, lengthMm: value })} />
                            <Field label="Arm each side (mm)" value={cantileverForm.armMm} onChange={(value) => setCantileverForm({ ...cantileverForm, armMm: value })} />
                            <Field label="Pieces past the arm (mm)" value={cantileverForm.stickOutMm} onChange={(value) => setCantileverForm({ ...cantileverForm, stickOutMm: value })} />
                            <Field label="Height (mm)" value={cantileverForm.heightMm} onChange={(value) => setCantileverForm({ ...cantileverForm, heightMm: value })} />
                            <Field label="Arm levels" value={cantileverForm.levelCount} onChange={(value) => setCantileverForm({ ...cantileverForm, levelCount: value })} />
                        </div>
                    ) : (
                        <div className="grid grid-cols-2 gap-2">
                            <Field label="Length (mm)" value={customForm.lengthMm} onChange={(value) => setCustomForm({ ...customForm, lengthMm: value })} />
                            <Field label="Width (mm)" value={customForm.widthMm} onChange={(value) => setCustomForm({ ...customForm, widthMm: value })} />
                            <Field label="Height (mm)" value={customForm.heightMm} onChange={(value) => setCustomForm({ ...customForm, heightMm: value })} />
                            <Field label="Bays" value={customForm.bayCount} onChange={(value) => setCustomForm({ ...customForm, bayCount: value })} />
                            <Field label="Levels" value={customForm.levelCount} onChange={(value) => setCustomForm({ ...customForm, levelCount: value })} />
                        </div>
                    )}
                    {rackType === 'cantilever' && (
                        <p className="text-[11px] text-gray-500">
                            Like the yellow arm rack. Long pieces lie on the arms and stick out both sides. The walkway starts beyond the pieces, not at the steel.
                        </p>
                    )}
                    {rackType === 'custom' && (
                        <p className="text-[11px] text-gray-500">
                            Levels are the shelves you can put things on. Level 1 is just above the floor. The highest number is the top shelf.
                        </p>
                    )}
                    <button
                        type="button"
                        disabled={!canEdit || !room || busy}
                        onClick={addRack}
                        className="w-full rounded bg-violet-600 text-white text-sm py-2 disabled:opacity-50"
                    >
                        Place in room
                    </button>
                </div>
                )}
                </div>

                <div>
                    <div className="text-xs font-semibold uppercase tracking-wide text-gray-500 mb-1">Racks in this room</div>
                    {roomRacks.length === 0 && <p className="text-xs text-gray-500">None yet.</p>}
                    {roomRacks.map((rack) => {
                        const qty = (rack.items || []).reduce((sum, item) => sum + (Number(item.quantity) || 0), 0);
                        return (
                            <button
                                key={rack.id}
                                type="button"
                                onClick={() => setSelectedRackId(rack.id)}
                                className={`mb-1 w-full text-left rounded border px-2 py-1.5 text-sm ${String(selectedRackId) === String(rack.id) ? 'border-violet-500 bg-violet-50 dark:bg-gray-800' : 'border-gray-200 dark:border-gray-700'}`}
                            >
                                <div className="font-medium">{rack.name}</div>
                                <div className="text-xs text-gray-500">
                                    {rack.rack_type === 'asrs' ? 'ASRS' : (rack.rack_type === 'cantilever' ? 'Arm rack' : 'Custom')} · {formatMm(rack.length_mm)} × {formatMm(rack.width_mm)} · {rack.items?.length || 0} lines · {qty} pcs
                                </div>
                            </button>
                        );
                    })}
                </div>

                {selected && (
                    <div className="rounded border border-gray-200 dark:border-gray-700 p-3 space-y-2">
                        <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Selected rack</div>
                        <input
                            className={fieldClass}
                            value={selected.name}
                            disabled={!canEdit}
                            onChange={(event) => replaceRack({ ...selected, name: event.target.value })}
                            onBlur={() => updateSelected({ name: selected.name })}
                        />
                        <div className="text-xs text-gray-500">
                            {selected.rack_type === 'asrs' ? 'ASRS' : (selected.rack_type === 'cantilever' ? 'Arm rack' : 'Custom')} · {formatMm(selected.length_mm)} × {formatMm(selected.width_mm)} × {formatMm(selected.height_mm)}
                        </div>
                        {tooTall && (
                            <p className="text-xs text-amber-700 dark:text-amber-300">
                                This rack is taller than the room ({formatMm(roomHeight)}).
                            </p>
                        )}
                        <button
                            type="button"
                            className="text-xs text-violet-700 dark:text-violet-300"
                            onClick={() => setRackDetails((open) => !open)}
                        >
                            {rackDetails ? 'Hide size and columns' : 'Edit size and columns'}
                        </button>
                        {rackDetails && (<>
                        {selected.rack_type === 'asrs' ? (
                            <div
                                className="grid grid-cols-2 gap-2"
                                onBlur={(event) => {
                                    if (event.currentTarget.contains(event.relatedTarget)) return;
                                    commitSize();
                                }}
                            >
                                <Field disabled={!canEdit} label="Bays" value={selected.bay_count} onChange={(value) => replaceRack({ ...selected, bay_count: value })} />
                                <Field disabled={!canEdit} label="Levels" value={selected.level_count} onChange={(value) => replaceRack({ ...selected, level_count: value })} />
                                <Field disabled={!canEdit} label="Equal column (mm)" value={selected.bay_width_mm} onChange={(value) => replaceRack({ ...selected, bay_width_mm: value })} />
                                <Field disabled={!canEdit} label="Depth (mm)" value={selected.width_mm} onChange={(value) => replaceRack({ ...selected, width_mm: value })} />
                                <Field disabled={!canEdit} label="Level pitch (mm)" value={selected.level_pitch_mm} onChange={(value) => replaceRack({ ...selected, level_pitch_mm: value })} />
                            </div>
                        ) : selected.rack_type === 'cantilever' ? (
                            <div
                                className="grid grid-cols-2 gap-2"
                                onBlur={(event) => {
                                    if (event.currentTarget.contains(event.relatedTarget)) return;
                                    commitSize();
                                }}
                            >
                                <Field disabled={!canEdit} label="Row length (mm)" value={selected.length_mm} onChange={(value) => replaceRack({ ...selected, length_mm: value })} />
                                <Field disabled={!canEdit} label="Arm each side (mm)" value={selected.bay_width_mm} onChange={(value) => replaceRack({ ...selected, bay_width_mm: value })} />
                                <Field
                                    disabled={!canEdit}
                                    label="Pieces past the arm (mm)"
                                    value={Math.max(0, Math.round(Number(selected.width_mm) / 2 - Number(selected.bay_width_mm)))}
                                    onChange={(value) => replaceRack({
                                        ...selected,
                                        width_mm: 2 * ((Number(selected.bay_width_mm) || 0) + (Number(value) || 0)),
                                    })}
                                />
                                <Field disabled={!canEdit} label="Height (mm)" value={selected.height_mm} onChange={(value) => replaceRack({ ...selected, height_mm: value })} />
                                <Field disabled={!canEdit} label="Arm levels" value={selected.level_count} onChange={(value) => replaceRack({ ...selected, level_count: value })} />
                            </div>
                        ) : (
                            <div
                                className="grid grid-cols-2 gap-2"
                                onBlur={(event) => {
                                    if (event.currentTarget.contains(event.relatedTarget)) return;
                                    commitSize();
                                }}
                            >
                                <Field disabled={!canEdit} label="Length (mm)" value={selected.length_mm} onChange={(value) => replaceRack({ ...selected, length_mm: value })} />
                                <Field disabled={!canEdit} label="Width (mm)" value={selected.width_mm} onChange={(value) => replaceRack({ ...selected, width_mm: value })} />
                                <Field disabled={!canEdit} label="Height (mm)" value={selected.height_mm} onChange={(value) => replaceRack({ ...selected, height_mm: value })} />
                                <Field disabled={!canEdit} label="Bays" value={selected.bay_count} onChange={(value) => replaceRack({ ...selected, bay_count: value })} />
                                <Field disabled={!canEdit} label="Levels" value={selected.level_count} onChange={(value) => replaceRack({ ...selected, level_count: value })} />
                            </div>
                        )}
                        {selected.rack_type === 'cantilever' && (
                            <p className="text-[11px] text-gray-500">
                                The yellow arms are the steel. The pale area is how far the pieces stick out. The walkway is measured from that outer edge.
                            </p>
                        )}
                        {selected.rack_type === 'custom' && (
                            <p className="text-[11px] text-gray-500">
                                {selected.level_count} levels means {selected.level_count} shelves. Level 1 is just above the floor. Level {selected.level_count} is the top shelf.
                            </p>
                        )}
                        {selected.rack_type !== 'cantilever' && (<>
                        <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Column widths</div>
                        <p className="text-[11px] text-gray-500">
                            Columns start the same width. Change one to make it narrower or wider. The rack length becomes the total of the columns.
                        </p>
                        <div className="grid grid-cols-2 gap-2 max-h-40 overflow-y-auto">
                            {columnDraft.map((width, index) => (
                                <Field
                                    key={`${selected.id}-col-${index}`}
                                    disabled={!canEdit}
                                    label={`Column ${index + 1} (mm)`}
                                    value={width}
                                    onFocus={() => { columnFocusRef.current = index; }}
                                    onBlur={() => {
                                        columnFocusRef.current = null;
                                        commitColumnWidth(index);
                                    }}
                                    onChange={(value) => setColumnDraft((current) => current.map((item, itemIndex) => (
                                        itemIndex === index ? value : item
                                    )))}
                                />
                            ))}
                        </div>
                        {canEdit && (
                            <button
                                type="button"
                                className="text-xs text-violet-700 dark:text-violet-300"
                                onClick={equalizeColumns}
                            >
                                Make all columns equal
                            </button>
                        )}
                        </>)}
                        <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Distance to room walls</div>
                        <div className="grid grid-cols-2 gap-2">
                            {['left', 'right', 'top', 'bottom'].map((edge) => (
                                <Field
                                    key={edge}
                                    disabled={!canEdit}
                                    label={`From ${edge} wall (mm)`}
                                    value={wallDraft[edge]}
                                    onFocus={() => { wallFocusRef.current = edge; }}
                                    onBlur={() => {
                                        wallFocusRef.current = null;
                                        commitWallDistance(edge);
                                    }}
                                    onChange={(value) => setWallDraft((current) => ({ ...current, [edge]: value }))}
                                />
                            ))}
                        </div>
                        <p className="text-[11px] text-gray-500">
                            Left uses the rack’s leftmost point to the left wall. Right uses the rightmost point to the right wall. Top and bottom use the outer edge the same way.
                        </p>
                        <div className="grid grid-cols-2 gap-2">
                            <Field
                                disabled={!canEdit}
                                label="Max pieces on rack"
                                value={selected.max_units ?? ''}
                                onChange={(value) => replaceRack({ ...selected, max_units: value })}
                                onBlur={() => updateSelected({
                                    max_units: selected.max_units === '' || selected.max_units == null ? null : Number(selected.max_units),
                                })}
                            />
                            <Field
                                disabled={!canEdit}
                                label="Max per bay level"
                                value={selected.slot_limit ?? ''}
                                onChange={(value) => replaceRack({ ...selected, slot_limit: value })}
                                onBlur={() => updateSelected({
                                    slot_limit: selected.slot_limit === '' || selected.slot_limit == null ? null : Number(selected.slot_limit),
                                })}
                            />
                        </div>
                        <p className="text-[11px] text-gray-500">Leave these empty for no extra cap. If a rack is full, arrange moves the rest to another rack.</p>
                        </>)}
                        <div className="flex gap-2">
                            <button
                                type="button"
                                disabled={!canEdit}
                                className="flex-1 rounded border border-gray-300 dark:border-gray-600 text-sm py-1.5"
                                onClick={() => updateSelected({ rotation_deg: ((Number(selected.rotation_deg) || 0) + 90) % 360 })}
                            >
                                Rotate 90°
                            </button>
                            <button
                                type="button"
                                className="flex-1 rounded bg-slate-800 text-white text-sm py-1.5"
                                onClick={showSelectedIn3D}
                            >
                                Show in 3D
                            </button>
                        </div>
                        <div className="flex gap-2">
                            <button
                                type="button"
                                className="flex-1 rounded border border-gray-300 dark:border-gray-600 text-sm py-1.5"
                                onClick={copySelectedRack}
                            >
                                Copy
                            </button>
                            <button
                                type="button"
                                disabled={!canEdit || !hasRackCopy || busy}
                                className="flex-1 rounded border border-gray-300 dark:border-gray-600 text-sm py-1.5 disabled:opacity-50"
                                onClick={pasteCopiedRack}
                            >
                                Paste
                            </button>
                        </div>
                        <p className="text-[11px] text-gray-500">Delete asks before a rack is removed. Arrow keys nudge it. R turns it.</p>

                        <div className="text-xs font-semibold uppercase tracking-wide text-gray-500 pt-1">Materials on this rack</div>
                        {(selected.items || []).length === 0 && <p className="text-xs text-gray-500">No materials recorded.</p>}
                        {groupRackLines(selected.items).map((group) => {
                            const columns = group.span > 1
                                ? `columns ${group.bay}–${group.bay + group.span - 1}`
                                : `column ${group.bay}`;
                            return (
                                <div key={group.key} className="flex items-center gap-2 text-xs">
                                    <span className="flex-1 select-text cursor-text">
                                        {group.name} · {levelLabel(group.levels)} {columns} · {group.quantity} {group.unit}
                                    </span>
                                    <button type="button" className="text-violet-700 dark:text-violet-300" onClick={() => focusItem(selected, group.show)}>Show</button>
                                    {canEdit && (
                                        <button type="button" className="text-red-600" onClick={() => removeItems(group.ids)}>Remove</button>
                                    )}
                                </div>
                            );
                        })}
                        {canEdit && (
                            <div className="grid grid-cols-2 gap-2 pt-1">
                                <input
                                    className={`${fieldClass} col-span-2 select-text`}
                                    placeholder="Name, or paste Excel rows"
                                    value={itemDraft.name}
                                    onChange={(event) => setItemDraft({ ...itemDraft, name: event.target.value })}
                                    onPaste={(event) => {
                                        const text = event.clipboardData.getData('text');
                                        if (!text.includes('\n') && !text.includes('\t')) return;
                                        event.preventDefault();
                                        pasteMaterials(text);
                                    }}
                                />
                                <Field label="Level" value={itemDraft.level} onChange={(value) => setItemDraft({ ...itemDraft, level: value })} />
                                <Field label="Bay" value={itemDraft.bay} onChange={(value) => setItemDraft({ ...itemDraft, bay: value })} />
                                <Field label="Quantity" value={itemDraft.quantity} onChange={(value) => setItemDraft({ ...itemDraft, quantity: value })} />
                                <label className="text-[11px] text-gray-500">
                                    Unit
                                    <input className={`${fieldClass} mt-1`} value={itemDraft.unit} onChange={(event) => setItemDraft({ ...itemDraft, unit: event.target.value })} />
                                </label>
                                <button type="button" className="col-span-2 rounded bg-violet-600 text-white text-sm py-1.5" onClick={addItem}>
                                    Add to this rack
                                </button>
                            </div>
                        )}
                        {canEdit && (
                            <button type="button" className="text-xs text-red-600" onClick={removeSelected}>Delete rack</button>
                        )}
                    </div>
                )}

                </>)}

                {error && <p className="text-sm text-red-600">{error}</p>}
            </aside>
            <div className="relative flex-1 min-h-[480px] bg-slate-50 dark:bg-gray-950">
                {!insideRoom && (
                    <div className="pointer-events-none absolute left-3 top-3 z-10 rounded-md bg-slate-900/90 px-3 py-1.5 text-sm text-white">
                        {hoveredCaption}
                    </div>
                )}
                <RackPlanCanvas
                    room={insideRoom ? room : null}
                    overviewRooms={insideRoom ? null : mapRooms}
                    racks={insideRoom ? roomRacks : mapRacks}
                    selectedRackId={selectedRackId}
                    highlight={highlight}
                    floorZone={insideRoom ? layoutMark?.floor_zone : null}
                    sightAisle={insideRoom ? layoutMark?.sight_aisle : null}
                    canEdit={canEdit}
                    onSelectRack={setSelectedRackId}
                    onMoveRack={moveRack}
                    onEnterRoom={enterRoom}
                    hoverRoomId={insideRoom ? null : hoverRoomId}
                    onHoverRoom={insideRoom ? null : setHoverRoomId}
                    matchRoomIds={!insideRoom && roomNeedle ? new Set(listedRooms.map((item) => String(item.id))) : null}
                />
            </div>
        </div>
    );
}

function Field({ label, value, onChange, onBlur, onFocus, disabled = false }) {
    return (
        <label className="text-[11px] text-gray-500">
            {label}
            <input
                type="text"
                inputMode="decimal"
                disabled={disabled}
                className={`${fieldClass} mt-1 select-text`}
                value={value}
                onFocus={onFocus}
                onBlur={onBlur}
                onChange={(event) => onChange(event.target.value)}
                onPaste={(event) => {
                    const number = pastedNumber(event.clipboardData.getData('text'));
                    if (!number) return;
                    event.preventDefault();
                    onChange(number);
                }}
            />
        </label>
    );
}
