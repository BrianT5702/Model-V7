import React, { useEffect, useRef, useState } from 'react';
import { alignRackDrag, baySpans, formatMm, polygonCentroid, rackContainsPoint, rackCorners } from './rackSpecs';

function boundsOf(points) {
    return points.reduce((box, point) => ({
        minX: Math.min(box.minX, point.x),
        minY: Math.min(box.minY, point.y),
        maxX: Math.max(box.maxX, point.x),
        maxY: Math.max(box.maxY, point.y),
    }), { minX: Infinity, minY: Infinity, maxX: -Infinity, maxY: -Infinity });
}

function drawRackName(context, rack, toScreen, scale) {
    const places = rack.rack_type === 'cantilever' ? 9 : 0;
    const name = rack.name || 'Rack';
    const theta = ((Number(rack.rotation_deg) || 0) * Math.PI) / 180;
    const lengthPx = Math.max(12, (Number(rack.length_mm) || 1) * scale);
    const depthPx = Math.max(8, (Number(rack.width_mm) || 1) * scale);
    let alongX = Math.cos(theta);
    let alongY = -Math.sin(theta);
    if (alongX < -1e-6 || (Math.abs(alongX) <= 1e-6 && alongY < 0)) {
        alongX = -alongX;
        alongY = -alongY;
    }
    const angle = Math.atan2(alongY, alongX);

    let fontSize = Math.min(14, Math.max(9, depthPx * 0.62));
    context.font = `600 ${fontSize}px sans-serif`;
    const measured = context.measureText(name).width;
    if (measured > lengthPx * 0.88) {
        fontSize = Math.max(8, fontSize * ((lengthPx * 0.88) / measured));
    }

    const center = toScreen(Number(rack.position_x) || 0, Number(rack.position_y) || 0);
    const corners = rackCorners(rack);
    context.save();
    context.beginPath();
    corners.forEach((point, index) => {
        const screen = toScreen(point.x, point.y);
        if (index === 0) context.moveTo(screen.x, screen.y);
        else context.lineTo(screen.x, screen.y);
    });
    context.closePath();
    context.clip();
    context.translate(center.x, center.y);
    context.rotate(angle);
    context.font = `600 ${fontSize}px sans-serif`;
    context.textAlign = 'center';
    context.textBaseline = 'middle';
    context.lineJoin = 'round';
    context.lineWidth = Math.max(3, fontSize * 0.28);
    context.strokeStyle = 'rgba(15, 23, 42, 0.95)';
    const nameY = places ? -fontSize * 0.45 : 0;
    context.strokeText(name, 0, nameY);
    context.fillStyle = '#ffffff';
    context.fillText(name, 0, nameY);
    if (places) {
        const countSize = Math.max(8, fontSize - 2);
        context.font = `600 ${countSize}px sans-serif`;
        context.strokeText(`${places} places`, 0, fontSize * 0.7);
        context.fillStyle = '#fef3c7';
        context.fillText(`${places} places`, 0, fontSize * 0.7);
    }
    context.restore();
}

function fromLocal(rack, localX, localZ) {
    const theta = ((Number(rack.rotation_deg) || 0) * Math.PI) / 180;
    const cos = Math.cos(theta);
    const sin = Math.sin(theta);
    return {
        x: (Number(rack.position_x) || 0) + localX * cos + localZ * sin,
        y: (Number(rack.position_y) || 0) - localX * sin + localZ * cos,
    };
}

function pointInPolygon(x, y, points) {
    let inside = false;
    for (let index = 0, previous = points.length - 1; index < points.length; previous = index, index += 1) {
        const current = points[index];
        const prior = points[previous];
        const crosses = (current.y > y) !== (prior.y > y)
            && x < ((prior.x - current.x) * (y - current.y)) / ((prior.y - current.y) || 1e-9) + current.x;
        if (crosses) inside = !inside;
    }
    return inside;
}

function polygonArea(points) {
    let area = 0;
    for (let index = 0; index < points.length; index += 1) {
        const current = points[index];
        const next = points[(index + 1) % points.length];
        area += current.x * next.y - next.x * current.y;
    }
    return Math.abs(area) / 2;
}

function wrapLabel(context, name, maxWidth, size) {
    context.font = `600 ${size}px sans-serif`;
    const words = String(name || 'Room').split(/\s+/).filter(Boolean);
    const lines = [];
    let current = '';
    words.forEach((word) => {
        const next = current ? `${current} ${word}` : word;
        if (current && context.measureText(next).width > maxWidth) {
            lines.push(current);
            current = word;
        } else {
            current = next;
        }
    });
    if (current) lines.push(current);
    return lines;
}

function fitRoomLabel(context, name, maxWidth, maxHeight) {
    const start = Math.min(12, Math.max(8, Math.floor(maxHeight * 0.42)));
    for (let size = start; size >= 7; size -= 1) {
        const lines = wrapLabel(context, name, maxWidth, size);
        context.font = `600 ${size}px sans-serif`;
        const tooWide = lines.some((line) => context.measureText(line).width > maxWidth + 1);
        const height = lines.length * (size + 1);
        if (!tooWide && lines.length <= 3 && height <= maxHeight) {
            return { size, lines };
        }
    }
    return null;
}

function drawProject(context, width, height, rooms, racks, hoverRoomId, matchIds) {
    const outlined = (rooms || []).filter((room) => Array.isArray(room.room_points) && room.room_points.length >= 3);
    if (outlined.length === 0) {
        context.fillStyle = '#64748b';
        context.font = '14px sans-serif';
        context.fillText('This floor has no room outlines yet. Draw the rooms on the Wall tab first.', 24, 36);
        return;
    }
    const box = boundsOf(outlined.flatMap((room) => room.room_points));
    const spanX = Math.max(box.maxX - box.minX, 1);
    const spanY = Math.max(box.maxY - box.minY, 1);
    const pad = 36;
    box.minX -= spanX * 0.04;
    box.maxX += spanX * 0.04;
    box.minY -= spanY * 0.04;
    box.maxY += spanY * 0.04;
    const fittedX = box.maxX - box.minX;
    const fittedY = box.maxY - box.minY;
    const scale = Math.min((width - pad * 2) / fittedX, (height - pad * 2) / fittedY);
    const offsetX = (width - fittedX * scale) / 2 - box.minX * scale;
    const offsetY = (height - fittedY * scale) / 2 - box.minY * scale;
    const canvas = context.canvas;
    canvas._plan = { scale, offsetX, offsetY };
    const toScreen = (x, y) => ({ x: x * scale + offsetX, y: y * scale + offsetY });

    outlined.forEach((room) => {
        const hovered = String(room.id) === String(hoverRoomId);
        const dimmed = matchIds && !matchIds.has(String(room.id));
        context.beginPath();
        room.room_points.forEach((point, index) => {
            const screen = toScreen(point.x, point.y);
            if (index === 0) context.moveTo(screen.x, screen.y);
            else context.lineTo(screen.x, screen.y);
        });
        context.closePath();
        context.fillStyle = hovered ? '#ddd6fe' : (dimmed ? '#f8fafc' : '#e8eef5');
        context.fill();
        context.strokeStyle = hovered ? '#7c3aed' : (dimmed ? '#e2e8f0' : '#64748b');
        context.lineWidth = hovered ? 2.5 : 1;
        context.stroke();
    });

    (racks || []).forEach((rack) => {
        const corners = rackCorners(rack);
        context.beginPath();
        corners.forEach((point, index) => {
            const screen = toScreen(point.x, point.y);
            if (index === 0) context.moveTo(screen.x, screen.y);
            else context.lineTo(screen.x, screen.y);
        });
        context.closePath();
        context.fillStyle = rack.rack_type === 'asrs' ? 'rgba(27, 58, 75, 0.9)' : 'rgba(71, 85, 105, 0.9)';
        context.fill();
    });

    outlined.forEach((room) => {
        if (matchIds && !matchIds.has(String(room.id)) && String(room.id) !== String(hoverRoomId)) return;
        const screens = room.room_points.map((point) => toScreen(point.x, point.y));
        const bounds = boundsOf(screens);
        const maxWidth = bounds.maxX - bounds.minX - 8;
        const maxHeight = bounds.maxY - bounds.minY - 6;
        if (maxWidth < 16 || maxHeight < 12) return;
        const fitted = fitRoomLabel(context, String(room.room_name || 'Room'), maxWidth, maxHeight);
        if (!fitted) return;
        const center = polygonCentroid(room.room_points);
        const screen = pointInPolygon(center.x, center.y, room.room_points)
            ? toScreen(center.x, center.y)
            : { x: (bounds.minX + bounds.maxX) / 2, y: (bounds.minY + bounds.maxY) / 2 };
        context.save();
        context.beginPath();
        screens.forEach((point, index) => {
            if (index === 0) context.moveTo(point.x, point.y);
            else context.lineTo(point.x, point.y);
        });
        context.closePath();
        context.clip();
        context.fillStyle = '#1e293b';
        context.textAlign = 'center';
        context.textBaseline = 'middle';
        context.font = `600 ${fitted.size}px sans-serif`;
        const lineHeight = fitted.size + 1;
        const top = screen.y - ((fitted.lines.length - 1) * lineHeight) / 2;
        fitted.lines.forEach((line, index) => {
            context.fillText(line, screen.x, top + index * lineHeight);
        });
        context.restore();
    });
}

export default function RackPlanCanvas({
    room,
    overviewRooms = null,
    racks,
    selectedRackId,
    highlight,
    sightAisle = null,
    canEdit,
    onSelectRack,
    onMoveRack,
    onEnterRoom,
    hoverRoomId: hoverRoomIdProp = null,
    onHoverRoom,
    matchRoomIds = null,
}) {
    const canvasRef = useRef(null);
    const wrapRef = useRef(null);
    const [drag, setDrag] = useState(null);
    const [localHoverId, setLocalHoverId] = useState(null);
    const hoverRoomId = onHoverRoom ? hoverRoomIdProp : localHoverId;
    const dragRef = useRef(null);
    const showingProject = Array.isArray(overviewRooms);

    const draw = () => {
        const canvas = canvasRef.current;
        const wrap = wrapRef.current;
        if (!canvas || !wrap) return;
        const width = wrap.clientWidth || 640;
        const height = wrap.clientHeight || 480;
        const dpr = window.devicePixelRatio || 1;
        canvas.width = Math.max(1, Math.floor(width * dpr));
        canvas.height = Math.max(1, Math.floor(height * dpr));
        canvas.style.width = `${width}px`;
        canvas.style.height = `${height}px`;
        const context = canvas.getContext('2d');
        context.setTransform(dpr, 0, 0, dpr, 0, 0);
        context.clearRect(0, 0, width, height);
        context.fillStyle = '#f8fafc';
        context.fillRect(0, 0, width, height);

        if (showingProject) {
            drawProject(context, width, height, overviewRooms, racks, hoverRoomId, matchRoomIds);
            return;
        }

        const points = room?.room_points || [];
        if (points.length < 3) {
            context.fillStyle = '#64748b';
            context.font = '14px sans-serif';
            context.fillText('This room has no outline yet. Draw the room on the Wall tab first.', 24, 36);
            return;
        }

        const box = boundsOf(points);
        const spanX = Math.max(box.maxX - box.minX, 1);
        const spanY = Math.max(box.maxY - box.minY, 1);
        const extraX = spanX * 0.08;
        const extraY = spanY * 0.08;
        box.minX -= extraX;
        box.maxX += extraX;
        box.minY -= extraY;
        box.maxY += extraY;
        const fittedX = box.maxX - box.minX;
        const fittedY = box.maxY - box.minY;
        const pad = 36;
        const scale = Math.min((width - pad * 2) / fittedX, (height - pad * 2) / fittedY);
        const offsetX = (width - fittedX * scale) / 2 - box.minX * scale;
        const offsetY = (height - fittedY * scale) / 2 - box.minY * scale;
        canvas._plan = { scale, offsetX, offsetY };

        const toScreen = (x, y) => ({ x: x * scale + offsetX, y: y * scale + offsetY });

        const placed = (racks || []).map((rack) => (
            drag && String(drag.id) === String(rack.id)
                ? { ...rack, position_x: drag.x, position_y: drag.y }
                : rack
        ));

        context.beginPath();
        points.forEach((point, index) => {
            const screen = toScreen(point.x, point.y);
            if (index === 0) context.moveTo(screen.x, screen.y);
            else context.lineTo(screen.x, screen.y);
        });
        context.closePath();
        context.fillStyle = '#e2e8f0';
        context.fill();
        context.strokeStyle = '#334155';
        context.lineWidth = 2;
        context.stroke();

        const drawZone = (zone, fill, stroke) => {
            if (!zone) return;
            const a = toScreen(zone.min_x, zone.min_y);
            const b = toScreen(zone.max_x, zone.max_y);
            const left = Math.min(a.x, b.x);
            const top = Math.min(a.y, b.y);
            const widthPx = Math.abs(b.x - a.x);
            const heightPx = Math.abs(b.y - a.y);
            context.save();
            context.fillStyle = fill;
            context.fillRect(left, top, widthPx, heightPx);
            context.strokeStyle = stroke;
            context.setLineDash([6, 4]);
            context.lineWidth = 1.5;
            context.strokeRect(left, top, widthPx, heightPx);
            context.setLineDash([]);
            context.beginPath();
            context.rect(left, top, widthPx, heightPx);
            context.clip();
            context.fillStyle = stroke;
            context.font = '600 12px sans-serif';
            context.textAlign = 'left';
            context.fillText(zone.label || '', left + 6, top + 16);
            context.restore();
        };
        drawZone(sightAisle, 'rgba(59, 130, 246, 0.12)', '#1d4ed8');

        context.fillStyle = '#334155';
        context.font = '600 14px sans-serif';
        context.textAlign = 'left';
        context.fillText(room?.room_name || 'Room', 16, 24);
        if ((racks || []).length === 0) {
            context.textAlign = 'center';
            context.fillStyle = '#475569';
            context.font = '14px sans-serif';
            context.fillText('No racks in this room yet.', width / 2, height / 2);
            context.fillText('Press Place in room, then drag the rack into position.', width / 2, height / 2 + 20);
        }

        placed.forEach((rack) => {
            const corners = rackCorners(rack);
            const selected = String(rack.id) === String(selectedRackId);
            const guided = highlight && String(highlight.rackId) === String(rack.id);
            context.beginPath();
            corners.forEach((point, index) => {
                const screen = toScreen(point.x, point.y);
                if (index === 0) context.moveTo(screen.x, screen.y);
                else context.lineTo(screen.x, screen.y);
            });
            context.closePath();
            context.fillStyle = rack.rack_type === 'cantilever'
                ? 'rgba(234, 179, 8, 0.35)'
                : (rack.rack_type === 'asrs' ? 'rgba(27, 58, 75, 0.88)' : 'rgba(71, 85, 105, 0.88)');
            context.fill();
            context.strokeStyle = guided ? '#f59e0b' : (selected ? '#7c3aed' : '#0f172a');
            context.lineWidth = guided || selected ? 3 : 1.5;
            context.stroke();
            if (rack.rack_type === 'cantilever') {
                const row = Number(rack.length_mm) || 1;
                const arm = Number(rack.bay_width_mm) || (Number(rack.width_mm) || 0) / 4;
                const uprights = Math.max(2, Math.round(Number(rack.bay_count) || 2));
                const spineA = toScreen(fromLocal(rack, -row / 2, 0).x, fromLocal(rack, -row / 2, 0).y);
                const spineB = toScreen(fromLocal(rack, row / 2, 0).x, fromLocal(rack, row / 2, 0).y);
                context.strokeStyle = '#a16207';
                context.lineWidth = 3;
                context.beginPath();
                context.moveTo(spineA.x, spineA.y);
                context.lineTo(spineB.x, spineB.y);
                context.stroke();
                context.lineWidth = 2;
                for (let index = 0; index < uprights; index += 1) {
                    const localX = uprights === 1 ? 0 : -row / 2 + (index * row) / (uprights - 1);
                    const armA = toScreen(fromLocal(rack, localX, -arm).x, fromLocal(rack, localX, -arm).y);
                    const armB = toScreen(fromLocal(rack, localX, arm).x, fromLocal(rack, localX, arm).y);
                    context.beginPath();
                    context.moveTo(armA.x, armA.y);
                    context.lineTo(armB.x, armB.y);
                    context.stroke();
                }
            }

            const spans = baySpans(rack);
            context.strokeStyle = 'rgba(255,255,255,0.45)';
            context.lineWidth = 1;
            spans.slice(0, -1).forEach((span) => {
                const start = fromLocal(rack, span.end, -Number(rack.width_mm) / 2);
                const end = fromLocal(rack, span.end, Number(rack.width_mm) / 2);
                const a = toScreen(start.x, start.y);
                const b = toScreen(end.x, end.y);
                context.beginPath();
                context.moveTo(a.x, a.y);
                context.lineTo(b.x, b.y);
                context.stroke();
            });

            if (guided && highlight.bay) {
                const bayIndex = Math.min(spans.length, Math.max(1, Number(highlight.bay))) - 1;
                const span = spans[bayIndex];
                const localX = span.center;
                const half = span.width * 0.42;
                const cell = [
                    fromLocal(rack, localX - half, -Number(rack.width_mm) * 0.38),
                    fromLocal(rack, localX + half, -Number(rack.width_mm) * 0.38),
                    fromLocal(rack, localX + half, Number(rack.width_mm) * 0.38),
                    fromLocal(rack, localX - half, Number(rack.width_mm) * 0.38),
                ];
                context.beginPath();
                cell.forEach((point, index) => {
                    const screen = toScreen(point.x, point.y);
                    if (index === 0) context.moveTo(screen.x, screen.y);
                    else context.lineTo(screen.x, screen.y);
                });
                context.closePath();
                context.fillStyle = 'rgba(251, 191, 36, 0.9)';
                context.fill();
            }

            drawRackName(context, rack, toScreen, scale);
            if (selected) {
                const screens = corners.map((point) => toScreen(point.x, point.y));
                const midX = screens.reduce((sum, point) => sum + point.x, 0) / screens.length;
                const bottom = Math.max(...screens.map((point) => point.y));
                const sizeLabel = `${formatMm(rack.length_mm)} × ${formatMm(rack.width_mm)} × ${formatMm(rack.height_mm)}`;
                context.save();
                context.font = '600 11px sans-serif';
                context.textAlign = 'center';
                context.textBaseline = 'top';
                context.lineWidth = 3;
                context.strokeStyle = 'rgba(248, 250, 252, 0.95)';
                context.strokeText(sizeLabel, midX, bottom + 4);
                context.fillStyle = '#0f172a';
                context.fillText(sizeLabel, midX, bottom + 4);
                context.restore();
            }
            if (guided) {
                const guide = highlight.level
                    ? `L${highlight.level} · Bay ${highlight.bay || 1}`
                    : '';
                if (guide) {
                    const center = toScreen(Number(rack.position_x) || 0, Number(rack.position_y) || 0);
                    context.save();
                    context.font = '600 11px sans-serif';
                    context.textAlign = 'center';
                    context.textBaseline = 'top';
                    context.lineWidth = 3;
                    context.strokeStyle = 'rgba(15, 23, 42, 0.95)';
                    context.strokeText(guide, center.x, center.y + 8);
                    context.fillStyle = '#fef3c7';
                    context.fillText(guide, center.x, center.y + 8);
                    context.restore();
                }
            }
        });

        (drag?.guides || []).forEach((guide) => {
            const start = guide.axis === 'x'
                ? toScreen(guide.at, guide.from)
                : toScreen(guide.from, guide.at);
            const end = guide.axis === 'x'
                ? toScreen(guide.at, guide.to)
                : toScreen(guide.to, guide.at);
            context.save();
            context.strokeStyle = '#e11d48';
            context.lineWidth = 1.5;
            if (guide.kind === 'space') {
                context.beginPath();
                context.moveTo(start.x, start.y);
                context.lineTo(end.x, end.y);
                const tick = 6;
                if (guide.axis === 'x') {
                    context.moveTo(start.x - tick, start.y);
                    context.lineTo(start.x + tick, start.y);
                    context.moveTo(end.x - tick, end.y);
                    context.lineTo(end.x + tick, end.y);
                } else {
                    context.moveTo(start.x, start.y - tick);
                    context.lineTo(start.x, start.y + tick);
                    context.moveTo(end.x, end.y - tick);
                    context.lineTo(end.x, end.y + tick);
                }
                context.stroke();
            } else {
                context.setLineDash([5, 4]);
                context.beginPath();
                context.moveTo(start.x, start.y);
                context.lineTo(end.x, end.y);
                context.stroke();
            }
            context.restore();
        });

        context.fillStyle = '#475569';
        context.font = '12px sans-serif';
        context.textAlign = 'left';
        context.fillText(
            canEdit ? 'Drag to align. A dashed line matches an edge. A ticked line means the gap matches the racks above.' : 'View only. Amber marks the searched bay.',
            16,
            height - 16,
        );
    };

    useEffect(() => {
        draw();
        const wrap = wrapRef.current;
        if (!wrap || typeof ResizeObserver === 'undefined') return undefined;
        const observer = new ResizeObserver(() => draw());
        observer.observe(wrap);
        return () => observer.disconnect();
    });

    const modelPoint = (event) => {
        const canvas = canvasRef.current;
        const plan = canvas?._plan;
        if (!canvas || !plan) return null;
        const rect = canvas.getBoundingClientRect();
        return {
            x: (event.clientX - rect.left - plan.offsetX) / plan.scale,
            y: (event.clientY - rect.top - plan.offsetY) / plan.scale,
        };
    };

    const roomAt = (point) => {
        if (!point || !showingProject) return null;
        const hits = (overviewRooms || []).filter((item) => (
            Array.isArray(item.room_points)
            && item.room_points.length >= 3
            && pointInPolygon(point.x, point.y, item.room_points)
        ));
        hits.sort((a, b) => polygonArea(a.room_points) - polygonArea(b.room_points));
        return hits[0] || null;
    };

    const onPointerDown = (event) => {
        const point = modelPoint(event);
        if (!point) return;
        if (showingProject) {
            const hitRoom = roomAt(point);
            if (hitRoom && onEnterRoom) onEnterRoom(hitRoom.id);
            return;
        }
        const hit = [...(racks || [])].reverse().find((rack) => rackContainsPoint(
            drag && String(drag.id) === String(rack.id)
                ? { ...rack, position_x: drag.x, position_y: drag.y }
                : rack,
            point.x,
            point.y,
        ));
        if (!hit) {
            onSelectRack(null);
            return;
        }
        onSelectRack(hit.id);
        if (!canEdit) return;
        const next = {
            id: hit.id,
            x: Number(hit.position_x) || 0,
            y: Number(hit.position_y) || 0,
            startX: Number(hit.position_x) || 0,
            startY: Number(hit.position_y) || 0,
            originX: point.x,
            originY: point.y,
            moved: false,
        };
        dragRef.current = next;
        setDrag(next);
        event.currentTarget.setPointerCapture(event.pointerId);
    };

    const onPointerMove = (event) => {
        if (showingProject) {
            const point = modelPoint(event);
            const hitRoom = roomAt(point);
            const nextId = hitRoom ? hitRoom.id : null;
            const same = String(hoverRoomId) === String(nextId);
            if (!same) {
                if (onHoverRoom) onHoverRoom(nextId);
                else setLocalHoverId(nextId);
            }
            return;
        }
        const current = dragRef.current;
        if (!current) return;
        const point = modelPoint(event);
        if (!point) return;
        const rack = (racks || []).find((item) => String(item.id) === String(current.id));
        const rawX = current.startX + (point.x - current.originX);
        const rawY = current.startY + (point.y - current.originY);
        const scale = canvasRef.current?._plan?.scale || 0.05;
        const tolerance = 10 / scale;
        const aligned = rack
            ? alignRackDrag(rack, rawX, rawY, racks, room?.room_points, tolerance)
            : { x: rawX, y: rawY, guides: [] };
        const next = {
            ...current,
            x: aligned.x,
            y: aligned.y,
            moved: true,
            guides: aligned.guides,
        };
        dragRef.current = next;
        setDrag(next);
    };

    const onPointerUp = () => {
        const current = dragRef.current;
        dragRef.current = null;
        setDrag(null);
        if (current?.moved) {
            onMoveRack(current.id, current.x, current.y);
        }
    };

    return (
        <div ref={wrapRef} className="absolute inset-0">
            <canvas
                ref={canvasRef}
                className={`block w-full h-full touch-none ${showingProject && hoverRoomId ? 'cursor-pointer' : ''}`}
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={onPointerUp}
                onPointerCancel={onPointerUp}
                onPointerLeave={() => {
                    if (!showingProject) return;
                    if (onHoverRoom) onHoverRoom(null);
                    else setLocalHoverId(null);
                }}
            />
        </div>
    );
}
