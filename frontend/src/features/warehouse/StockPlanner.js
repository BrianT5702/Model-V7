import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import api from '../../api/api';

const fieldClass = 'w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2 py-1.5 text-sm';

function errorText(error, fallback) {
    const data = error?.response?.data;
    if (!data) return fallback;
    if (data.detail) return String(data.detail);
    if (data.error) return String(data.error);
    return fallback;
}

export default function StockPlanner({ projectId, room, racks = [], canEdit, setRacks, onLayout }) {
    const [open, setOpen] = useState(false);
    const [items, setItems] = useState([]);
    const [draft, setDraft] = useState({ name: '', quantity: '', length: '' });
    const [access, setAccess] = useState('person');
    const [aisle, setAisle] = useState('1000');
    const [plan, setPlan] = useState(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [copied, setCopied] = useState(false);
    const fileRef = useRef(null);
    const dirtyQty = useRef(new Map());
    const dirtyLength = useRef(new Map());

    const load = () => {
        if (!projectId) return;
        api.get(`/warehouse-catalog/?project=${projectId}`)
            .then((response) => setItems(Array.isArray(response.data) ? response.data : []))
            .catch((err) => setError(errorText(err, 'Could not load the item list.')));
    };

    useEffect(() => {
        load();
    }, [projectId]);

    useEffect(() => {
        if (!open) return undefined;
        const onKeyDown = (event) => {
            if (event.key !== 'Escape') return;
            event.preventDefault();
            event.stopPropagation();
            setOpen(false);
        };
        window.addEventListener('keydown', onKeyDown, true);
        return () => window.removeEventListener('keydown', onKeyDown, true);
    }, [open]);

    const visible = items.filter((item) => !item.room || String(item.room) === String(room?.id));
    const groups = [];
    visible.forEach((item) => {
        const key = String(item.group_name || '').trim();
        let group = groups.find((entry) => entry.key === key);
        if (!group) {
            group = { key, label: key || 'No group', items: [] };
            groups.push(group);
        }
        group.items.push(item);
    });

    const setPreference = async (targets, rackId) => {
        if (!canEdit) return;
        const value = rackId ? Number(rackId) : null;
        try {
            const updated = await Promise.all(targets.map(async (item) => {
                const response = await api.patch(`/warehouse-catalog/${item.id}/`, { preferred_rack: value });
                return response.data;
            }));
            setItems((current) => current.map((row) => updated.find((item) => item.id === row.id) || row));
        } catch (err) {
            setError(errorText(err, 'Could not save the rack preference.'));
        }
    };
    const selectedCount = visible.filter((item) => String(item.room) === String(room?.id) && item.include).length;

    const addItem = async () => {
        if (!canEdit || !draft.name.trim() || !room) return;
        setBusy(true);
        setError('');
        try {
            const response = await api.post('/warehouse-catalog/', {
                project: Number(projectId),
                room: room.id,
                name: draft.name.trim(),
                quantity: Number(draft.quantity) || 0,
                unit: 'pcs',
                group_name: '',
                length_mm: Number(draft.length) || 0,
                stack_limit: 10,
                access,
                include: true,
                source: 'manual',
            });
            setItems((current) => [...current, response.data]);
            setDraft({ name: '', quantity: '', length: '' });
        } catch (err) {
            setError(errorText(err, 'Could not add the item.'));
        } finally {
            setBusy(false);
        }
    };

    const setIncluded = async (targets, include) => {
        if (!canEdit || !room || targets.length === 0) return;
        const payload = include
            ? { room: room.id, include: true }
            : { room: null, include: false };
        try {
            const updated = await Promise.all(targets.map(async (item) => {
                const response = await api.patch(`/warehouse-catalog/${item.id}/`, payload);
                return response.data;
            }));
            setItems((current) => current.map((row) => updated.find((item) => item.id === row.id) || row));
        } catch (err) {
            setError(errorText(err, 'Could not update the selection.'));
        }
    };

    const itemSelected = (item) => String(item.room) === String(room?.id) && item.include;

    const toggleItem = (item) => setIncluded([item], !itemSelected(item));

    const toggleGroup = (members) => {
        const allOn = members.every(itemSelected);
        setIncluded(members, !allOn);
    };

    const uploadFile = async (file) => {
        if (!file || !canEdit || !room) return;
        setBusy(true);
        setError('');
        try {
            const form = new FormData();
            form.append('file', file);
            form.append('project', String(projectId));
            form.append('room', String(room.id));
            const response = await api.post('/warehouse-catalog/import-file/', form);
            const added = Array.isArray(response.data) ? response.data : [];
            setItems((current) => [...current, ...added]);
            if (added.length > 0) {
                await arrange(false, false);
            }
        } catch (err) {
            setError(errorText(err, 'Could not read that file.'));
        } finally {
            setBusy(false);
            if (fileRef.current) fileRef.current.value = '';
        }
    };

    const onQuantityChange = (item, raw) => {
        dirtyQty.current.set(item.id, raw);
        setItems((current) => current.map((row) => (row.id === item.id ? { ...row, quantity: raw } : row)));
    };

    const onLengthChange = (item, raw) => {
        dirtyLength.current.set(item.id, raw);
        setItems((current) => current.map((row) => (row.id === item.id ? { ...row, length_mm: raw } : row)));
    };

    const flushField = async (dirty, key) => {
        const pending = [...dirty.current.entries()];
        if (pending.length === 0) return;
        dirty.current.clear();
        const saved = (await Promise.all(pending.map(async ([id, raw]) => {
            const number = Number(String(raw).replace(/,/g, ''));
            const value = Number.isFinite(number) && number >= 0 ? number : 0;
            const response = await api.patch(`/warehouse-catalog/${id}/`, { [key]: value });
            return response.data;
        }))).filter(Boolean);
        if (saved.length) {
            setItems((current) => current.map((row) => saved.find((item) => item.id === row.id) || row));
        }
    };

    const flushQuantities = () => flushField(dirtyQty, 'quantity');
    const flushLengths = () => flushField(dirtyLength, 'length_mm');

    const arrangeRoom = async () => {
        if (!room || !canEdit) return;
        const ok = window.confirm(
            'Move the racks already in this room? An open aisle stays in line with the widest door, and the space inside that door is left empty for items on the floor.'
        );
        if (!ok) return;
        setBusy(true);
        setError('');
        try {
            const response = await api.post('/warehouse-racks/arrange/', {
                project: Number(projectId),
                room: room.id,
                access,
                aisle_mm: Number(aisle) || (access === 'forklift' ? 3000 : 1000),
                layout_room: true,
            });
            if (Array.isArray(response.data.racks)) setRacks(response.data.racks);
            if (onLayout) onLayout(response.data);
            const note = (response.data.notes || []).join('\n');
            if (note) setPlan({ placement_note: note });
        } catch (err) {
            setError(errorText(err, 'Could not line the racks up.'));
        } finally {
            setBusy(false);
        }
    };

    const arrange = async (applyItems, createSuggested) => {
        if (!room) return;
        setBusy(true);
        setError('');
        setCopied(false);
        try {
            await flushQuantities();
            await flushLengths();
            const payload = {
                project: Number(projectId),
                room: room.id,
                access,
                aisle_mm: Number(aisle) || (access === 'forklift' ? 3000 : 1000),
                apply_items: applyItems,
                create_suggested: createSuggested,
                grow_levels: false,
            };
            const response = await api.post('/warehouse-racks/arrange/', payload);
            let result = response.data;
            const offer = result.level_up;
            let added = Array.isArray(result.created_rack_ids) && result.created_rack_ids.length > 0;
            if (createSuggested && offer?.possible) {
                const lines = (offer.racks || []).map((rack) => (
                    `${rack.name}: ${rack.added_levels} more level${rack.added_levels === 1 ? '' : 's'}, up to ${Math.round(rack.height_mm)} mm`
                )).join('\n');
                const ok = window.confirm(
                    `There is not enough floor left for another rack and a walkway.\n\nAdd levels on the racks already in this room? They stay under the room height (${Math.round(offer.room_height_mm)} mm).\n\n${lines}`
                );
                if (ok) {
                    const second = await api.post('/warehouse-racks/arrange/', {
                        ...payload,
                        create_suggested: false,
                        apply_items: true,
                        grow_levels: true,
                    });
                    result = second.data;
                    added = true;
                }
            }
            setPlan(result);
            if ((applyItems || createSuggested || added) && Array.isArray(result.racks)) {
                setRacks(result.racks);
            }
            if (createSuggested && added) {
                setOpen(false);
            }
        } catch (err) {
            setError(errorText(err, 'Could not arrange the items.'));
        } finally {
            setBusy(false);
        }
    };

    const stripFromRacks = async (removedIds) => {
        const idSet = new Set(removedIds.map(String));
        const changed = [];
        setRacks((current) => (current || []).map((rack) => {
            const next = (rack.items || []).filter((line) => !idSet.has(String(line.catalog_id)));
            if (next.length === (rack.items || []).length) return rack;
            const updated = { ...rack, items: next };
            changed.push(updated);
            return updated;
        }));
        await Promise.all(changed.map((rack) => api.patch(`/warehouse-racks/${rack.id}/`, { items: rack.items })));
    };

    const removeCatalogItems = async (targets) => {
        if (!canEdit || targets.length === 0) return;
        const label = targets.length === 1 ? targets[0].name : `${targets.length} items`;
        if (!window.confirm(`Remove ${label}? Arrange will no longer use them.`)) return;
        setBusy(true);
        setError('');
        try {
            await Promise.all(targets.map((item) => api.delete(`/warehouse-catalog/${item.id}/`)));
            const ids = targets.map((item) => item.id);
            const idSet = new Set(ids.map(String));
            setItems((current) => current.filter((row) => !idSet.has(String(row.id))));
            await stripFromRacks(ids);
            setPlan(null);
        } catch (err) {
            setError(errorText(err, 'Could not remove those items.'));
        } finally {
            setBusy(false);
        }
    };

    const copyNote = async () => {
        if (!plan?.placement_note) return;
        try {
            await navigator.clipboard.writeText(plan.placement_note);
            setCopied(true);
        } catch (err) {
            setError('Could not copy the note.');
        }
    };

    return (
        <div className="space-y-2">
            <button
                type="button"
                className="w-full rounded bg-violet-600 text-white text-sm py-2"
                onClick={() => setOpen(true)}
            >
                Open items
                {visible.length > 0 ? ` (${selectedCount} selected)` : ''}
            </button>
            <div className="space-y-1">
                <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Walkway</div>
                <div className="flex gap-2">
                    <button
                        type="button"
                        className={`flex-1 rounded px-2 py-1 text-xs ${access === 'person' ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                        onClick={() => { setAccess('person'); setAisle('1000'); }}
                    >
                        Person, 1000 mm
                    </button>
                    <button
                        type="button"
                        className={`flex-1 rounded px-2 py-1 text-xs ${access === 'forklift' ? 'bg-slate-800 text-white' : 'bg-gray-100 dark:bg-gray-800'}`}
                        onClick={() => { setAccess('forklift'); setAisle('3000'); }}
                    >
                        Forklift, 3000 mm
                    </button>
                </div>
                <label className="text-[11px] text-gray-500 block">
                    Clear width (mm)
                    <input className={`${fieldClass} mt-1`} value={aisle} onChange={(event) => setAisle(event.target.value)} />
                </label>
                <p className="text-[11px] text-gray-500">One gap of this width is kept between a rack and a wall, and between two racks. A new rack is added only when that gap still fits.</p>
                {canEdit && (
                    <button
                        type="button"
                        disabled={busy || !room}
                        className="w-full rounded border border-gray-300 dark:border-gray-600 text-xs py-1.5 disabled:opacity-50"
                        onClick={arrangeRoom}
                    >
                        Line the racks up with the door
                    </button>
                )}
            </div>

            {open && typeof document !== 'undefined' && createPortal(
                <div
                    className="modal-overlay fixed inset-0 z-[80] flex items-center justify-center bg-black/50 p-4"
                    onMouseDown={() => setOpen(false)}
                >
                    <div
                        className="flex w-full max-w-3xl max-h-[88vh] flex-col overflow-hidden rounded-xl bg-white text-gray-800 shadow-2xl dark:bg-gray-900 dark:text-gray-100"
                        onMouseDown={(event) => event.stopPropagation()}
                        role="dialog"
                        aria-modal="true"
                        aria-label="Items to arrange"
                    >
                        <div className="flex items-center justify-between gap-3 border-b border-gray-200 px-4 py-3 dark:border-gray-700">
                            <div>
                                <h3 className="text-base font-semibold">Items to arrange</h3>
                                <p className="text-xs text-gray-500">{selectedCount} of {visible.length} selected for this room</p>
                            </div>
                            <button
                                type="button"
                                className="rounded border border-gray-300 px-3 py-1 text-sm dark:border-gray-600"
                                onClick={() => setOpen(false)}
                            >
                                Close
                            </button>
                        </div>
                        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
                    <p className="text-[11px] text-gray-500">
                        Tick a group to include it. The mm box is the real length of one piece. Leave mm empty when it fits in one column.
                    </p>
                    {canEdit && (
                        <>
                            <input
                                ref={fileRef}
                                type="file"
                                accept=".xlsx,.xls,.csv,.pdf,application/pdf,text/csv"
                                className="block w-full text-xs"
                                disabled={busy || !room}
                                onChange={(event) => uploadFile(event.target.files?.[0])}
                            />
                            <div className="flex gap-2">
                                <input
                                    className={fieldClass}
                                    placeholder="Or type an item name"
                                    value={draft.name}
                                    onChange={(event) => setDraft({ ...draft, name: event.target.value })}
                                />
                                <input
                                    className={`${fieldClass} w-20`}
                                    placeholder="Qty"
                                    value={draft.quantity}
                                    onChange={(event) => setDraft({ ...draft, quantity: event.target.value })}
                                />
                                <input
                                    className={`${fieldClass} w-24`}
                                    placeholder="Length mm"
                                    value={draft.length}
                                    onChange={(event) => setDraft({ ...draft, length: event.target.value })}
                                />
                                <button
                                    type="button"
                                    disabled={busy || !room || !draft.name.trim()}
                                    className="rounded bg-violet-600 text-white text-xs px-2 disabled:opacity-50"
                                    onClick={addItem}
                                >
                                    Add
                                </button>
                            </div>
                        </>
                    )}
                    {visible.length === 0 && <p className="text-xs text-gray-500">No items for this room yet.</p>}
                    <div className="space-y-3">
                        {groups.map((group) => {
                            const shared = group.items.every((item) => String(item.preferred_rack || '') === String(group.items[0].preferred_rack || ''))
                                ? String(group.items[0].preferred_rack || '')
                                : '';
                            const allOn = group.items.every(itemSelected);
                            const someOn = group.items.some(itemSelected);
                            return (
                                <div key={group.key || 'none'}>
                                    <div className="flex items-center gap-2">
                                        <label className="flex items-center gap-2 min-w-0">
                                            <input
                                                type="checkbox"
                                                checked={allOn}
                                                ref={(node) => {
                                                    if (node) node.indeterminate = !allOn && someOn;
                                                }}
                                                disabled={!canEdit}
                                                onChange={() => toggleGroup(group.items)}
                                            />
                                            <span className="text-[11px] font-semibold uppercase tracking-wide text-gray-500 break-words">{group.label}</span>
                                        </label>
                                        <select
                                            className="ml-auto max-w-[9rem] rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-1 py-0.5 text-[11px]"
                                            value={shared}
                                            disabled={!canEdit || racks.length === 0}
                                            onChange={(event) => setPreference(group.items, event.target.value)}
                                        >
                                            <option value="">{racks.length ? 'Any rack' : 'No racks yet'}</option>
                                            {racks.map((rack) => (
                                                <option key={rack.id} value={rack.id}>{rack.name}</option>
                                            ))}
                                        </select>
                                    </div>
                                    {group.items.map((item) => {
                                        const checked = String(item.room) === String(room?.id) && item.include;
                                        return (
                                            <div key={item.id} className="flex items-center gap-2 text-xs py-0.5">
                                                <label className="flex flex-1 items-center gap-2 min-w-0">
                                                    <input
                                                        type="checkbox"
                                                        checked={checked}
                                                        disabled={!canEdit}
                                                        onChange={() => toggleItem(item)}
                                                    />
                                                    <span className="font-medium break-words" title={item.name}>{item.name}</span>
                                                </label>
                                                <input
                                                    className="w-14 rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-1 py-0.5 text-[11px]"
                                                    value={item.quantity}
                                                    disabled={!canEdit}
                                                    title="Quantity"
                                                    onChange={(event) => onQuantityChange(item, event.target.value)}
                                                />
                                                <span className="text-[11px] text-gray-500">{item.unit || 'pcs'}</span>
                                                <input
                                                    className="w-16 rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-1 py-0.5 text-[11px]"
                                                    value={item.length_mm || ''}
                                                    disabled={!canEdit}
                                                    placeholder="mm"
                                                    title="Length of one piece in mm. Empty fits in one column."
                                                    onChange={(event) => onLengthChange(item, event.target.value)}
                                                />
                                                <select
                                                    className="max-w-[8rem] rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-1 py-0.5 text-[11px]"
                                                    value={item.preferred_rack || ''}
                                                    disabled={!canEdit || racks.length === 0}
                                                    onChange={(event) => setPreference([item], event.target.value)}
                                                >
                                                    <option value="">Any</option>
                                                    {racks.map((rack) => (
                                                        <option key={rack.id} value={rack.id}>{rack.name}</option>
                                                    ))}
                                                </select>
                                                {canEdit && (
                                                    <button
                                                        type="button"
                                                        className="text-red-600 px-1"
                                                        title="Remove this item"
                                                        disabled={busy}
                                                        onClick={() => removeCatalogItems([item])}
                                                    >
                                                        ×
                                                    </button>
                                                )}
                                            </div>
                                        );
                                    })}
                                </div>
                            );
                        })}
                    </div>
                    {plan?.placement_note && (
                        <div className="rounded border border-gray-200 dark:border-gray-700 p-3 space-y-2">
                            <div className="flex items-center justify-between gap-2">
                                <div className="text-xs font-semibold uppercase tracking-wide text-gray-500">Placement note</div>
                                <button type="button" className="text-xs text-violet-700 dark:text-violet-300" onClick={copyNote}>
                                    {copied ? 'Copied' : 'Copy note'}
                                </button>
                            </div>
                            <pre className="whitespace-pre-wrap text-xs leading-5 text-gray-700 dark:text-gray-200 max-h-96 overflow-y-auto">{plan.placement_note}</pre>
                        </div>
                    )}
                        </div>
                        <div className="shrink-0 space-y-2 border-t border-gray-200 bg-white px-4 py-3 dark:border-gray-700 dark:bg-gray-900">
                            {error && <p className="text-sm text-red-600">{error}</p>}
                            <div className="flex gap-2">
                                <button
                                    type="button"
                                    disabled={busy || !room}
                                    className="flex-1 rounded bg-slate-800 text-white text-sm py-2 disabled:opacity-50"
                                    onClick={() => arrange(true, false)}
                                >
                                    {busy ? 'Working…' : 'Arrange'}
                                </button>
                                <button
                                    type="button"
                                    disabled={busy || !room}
                                    className="flex-1 rounded border border-gray-300 dark:border-gray-600 text-sm py-2 disabled:opacity-50"
                                    onClick={() => arrange(true, true)}
                                >
                                    Add racks for the rest
                                </button>
                            </div>
                            {canEdit && visible.length > 0 && (
                                <button
                                    type="button"
                                    disabled={busy}
                                    className="text-xs text-red-600"
                                    onClick={() => removeCatalogItems(visible)}
                                >
                                    Remove all items
                                </button>
                            )}
                        </div>
                    </div>
                </div>,
                document.body,
            )}
            {error && !open && <p className="text-sm text-red-600">{error}</p>}
        </div>
    );
}
