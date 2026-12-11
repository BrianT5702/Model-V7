import React, { useState } from 'react';
import api from '../../api/api';

const fieldClass = 'w-full rounded border border-gray-300 dark:border-gray-600 bg-white dark:bg-gray-800 px-2 py-1.5 text-sm';

function errorText(error, fallback) {
    const data = error?.response?.data;
    if (!data) return fallback;
    if (data.detail) return String(data.detail);
    if (data.error) return String(data.error);
    return fallback;
}

export default function StockPlanner({ projectId, room, canEdit, setRacks, onLayout }) {
    const [access, setAccess] = useState('person');
    const [aisle, setAisle] = useState('1000');
    const [note, setNote] = useState('');
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');

    const placeRacks = async () => {
        if (!room || !canEdit) return;
        const ok = window.confirm(
            'Line the racks up on the usable floor? China stays on one side of the clear view from the door, Local on the other. The doorway stays empty. The Warehouse tab puts the bars on the places.'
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
            setNote((response.data.notes || []).join('\n'));
        } catch (err) {
            setError(errorText(err, 'Could not line the racks up.'));
        } finally {
            setBusy(false);
        }
    };

    return (
        <div className="space-y-2">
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
            <p className="text-[11px] text-gray-500">
                One gap of this width is kept off the walls and between racks. Long bars pull out into that gap. The bars themselves are placed in the Warehouse tab.
            </p>
            {canEdit && (
                <button
                    type="button"
                    disabled={busy || !room}
                    className="w-full rounded border border-gray-300 dark:border-gray-600 text-xs py-1.5 disabled:opacity-50"
                    onClick={placeRacks}
                >
                    Place racks
                </button>
            )}
            {note && (
                <p className="whitespace-pre-wrap text-[11px] text-gray-600 dark:text-gray-300">{note}</p>
            )}
            {error && <p className="text-xs text-red-600">{error}</p>}
        </div>
    );
}
