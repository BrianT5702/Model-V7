import React, { useState, useRef, useEffect, useCallback } from 'react';
import { useTheme } from '../theme/ThemeContext';
import { isPointInPolygon } from './utils';
import {
    formatRoomHeightForInput,
    formatRoomHeightLabel,
    parseRoomHeightInput,
} from '../room/roomHeightUtils';
import { buildRoomLabelLines, roomSpecMarkMetrics } from '../room/roomLabelUtils';
import RoomSpecMark from '../room/RoomSpecMark';
import { getPlanCanvasBackground } from './planCanvasTheme';

const InteractiveRoomLabel = ({ 
    room, 
    position, 
    scaleFactor, 
    initialScale = 1,
    offsetX, 
    offsetY, 
    onUpdateRoom,
    onPositionChange,
    isSelected = false,
    onSelect,
    currentMode,
    selectedRoomPoints = [],
    /** Actual plan viewport size — must match Canvas2D canvasSize (not hardcoded 1000×600). */
    canvasWidth = 1000,
    canvasHeight = 650,
    walls = [],
}) => {
    const [isEditing, setIsEditing] = useState(false);
    const [editName, setEditName] = useState('');
    const [editHeight, setEditHeight] = useState('');
    const [editDescription, setEditDescription] = useState('');
    const [isDragging, setIsDragging] = useState(false);
    const [dragOffset, setDragOffset] = useState({ x: 0, y: 0 });
    const [currentPosition, setCurrentPosition] = useState(position);
    const nameInputRef = useRef(null);
    const heightInputRef = useRef(null);
    const descriptionInputRef = useRef(null);
    const labelRef = useRef(null);
    const labelBoxRef = useRef(null);
    const { isDark } = useTheme();
    const labelTextColor = isDark ? '#e5e7eb' : '#1f2937';

    const displayLines = buildRoomLabelLines(room);

    /**
     * Room footprint in screen pixels. `initialScale` is the fit-to-view scale, so a plan
     * viewed at fit always reports zoom ratio 1 no matter how large it is — on a big plan
     * that leaves tiny rooms wearing a full-size label.
     */
    const roomScreenSize = React.useMemo(() => {
        const points = Array.isArray(room.room_points) ? room.room_points : [];
        if (points.length < 3) return null;
        const xs = points.map((pt) => Number(pt.x) || 0);
        const ys = points.map((pt) => Number(pt.y) || 0);
        return {
            width: (Math.max(...xs) - Math.min(...xs)) * scaleFactor,
            height: (Math.max(...ys) - Math.min(...ys)) * scaleFactor,
        };
    }, [room.room_points, scaleFactor]);
    const roomScreenWidth = roomScreenSize?.width ?? null;
    const roomScreenHeight = roomScreenSize?.height ?? null;

    // Helper function to find the closest point on a line segment to a given point
    const closestPointOnSegment = (px, py, x1, y1, x2, y2) => {
        const dx = x2 - x1;
        const dy = y2 - y1;
        const lengthSquared = dx * dx + dy * dy;
        
        if (lengthSquared === 0) {
            return { x: x1, y: y1 };
        }
        
        const t = Math.max(0, Math.min(1, ((px - x1) * dx + (py - y1) * dy) / lengthSquared));
        return {
            x: x1 + t * dx,
            y: y1 + t * dy
        };
    };

    // Calculate if room is large enough to contain the label
    const canRoomContainLabel = useCallback(() => {
        if (!room.room_points || room.room_points.length < 3) {
            return true; // No boundary, assume it can contain
        }
        
        const normalizedPolygon = room.room_points.map(pt => ({
            x: Number(pt.x) || 0,
            y: Number(pt.y) || 0
        }));
        
        // Calculate room bounding box
        const minX = Math.min(...normalizedPolygon.map(p => p.x));
        const maxX = Math.max(...normalizedPolygon.map(p => p.x));
        const minY = Math.min(...normalizedPolygon.map(p => p.y));
        const maxY = Math.max(...normalizedPolygon.map(p => p.y));
        
        const roomWidth = maxX - minX;
        const roomHeight = maxY - minY;
        
        // Estimate label size (in model coordinates, not scaled)
        // Use base dimensions to estimate minimum required space
        const baseLabelWidth = 140;
        // Name and height, plus the callout only when the room is tall enough to hold it.
        const textPx = displayLines.length * 8 * 1.25 + 8;
        const markPx = roomSpecMarkMetrics(8).height;
        const roomPxH = roomHeight * scaleFactor;
        const roomPxW = roomWidth * scaleFactor;
        const markFits = roomPxH >= textPx + markPx + 6 && roomPxW >= markPx + 8;
        const baseLabelHeight = markFits ? textPx + markPx + 2 : textPx;
        const labelWidth = baseLabelWidth / scaleFactor;
        const labelHeight = baseLabelHeight / scaleFactor;
        
        // Check if room can contain the label with some margin
        const margin = 20 / scaleFactor; // 20px margin in model coordinates
        return roomWidth >= labelWidth + margin && roomHeight >= labelHeight + margin;
    }, [room.room_points, scaleFactor, displayLines.length]);

    // Helper function to constrain a point to be inside the room polygon
    // But allow it outside if room is too small
    const constrainToRoomBoundary = useCallback((point) => {
        if (!room.room_points || room.room_points.length < 3) {
            return point; // No boundary to check, return as-is
        }
        
        const normalizedPolygon = room.room_points.map(pt => ({
            x: Number(pt.x) || 0,
            y: Number(pt.y) || 0
        }));
        
        // Check if point is inside the room polygon
        if (isPointInPolygon(point, normalizedPolygon)) {
            return point; // Already inside, return as-is
        }
        
        // Check if room is large enough to contain the label
        const roomCanContain = canRoomContainLabel();
        
        // If room is too small, allow label to be outside
        if (!roomCanContain) {
            return point; // Allow outside placement
        }
        
        // Room is large enough, so constrain to inside
        // Find the closest point inside the polygon
        let closestPoint = null;
        let minDistance = Infinity;
        
        for (let i = 0; i < normalizedPolygon.length; i++) {
            const p1 = normalizedPolygon[i];
            const p2 = normalizedPolygon[(i + 1) % normalizedPolygon.length];
            const segmentPoint = closestPointOnSegment(point.x, point.y, p1.x, p1.y, p2.x, p2.y);
            const distance = Math.hypot(segmentPoint.x - point.x, segmentPoint.y - point.y);
            
            if (distance < minDistance) {
                minDistance = distance;
                closestPoint = segmentPoint;
            }
        }
        
        // If the closest point on the edge is inside, use it
        if (closestPoint && isPointInPolygon(closestPoint, normalizedPolygon)) {
            return closestPoint;
        }
        
        // Move the point slightly inside the polygon
        const centerX = normalizedPolygon.reduce((sum, p) => sum + p.x, 0) / normalizedPolygon.length;
        const centerY = normalizedPolygon.reduce((sum, p) => sum + p.y, 0) / normalizedPolygon.length;
        
        let minT = 0;
        let maxT = 1;
        let bestPoint = { x: centerX, y: centerY };
        
        // Binary search for a point inside the polygon
        for (let i = 0; i < 20; i++) {
            const t = (minT + maxT) / 2;
            const testPoint = {
                x: centerX + ((closestPoint?.x || point.x) - centerX) * t,
                y: centerY + ((closestPoint?.y || point.y) - centerY) * t
            };
            
            if (isPointInPolygon(testPoint, normalizedPolygon)) {
                bestPoint = testPoint;
                minT = t;
            } else {
                maxT = t;
            }
        }
        
        return bestPoint;
    }, [room.room_points, canRoomContainLabel]);

    // Update current position when prop changes, ensuring it's within room boundary
    useEffect(() => {
        const constrainedPosition = constrainToRoomBoundary(position);
        setCurrentPosition(constrainedPosition);
    }, [position, constrainToRoomBoundary]);

    // Calculate canvas position
    const canvasX = currentPosition.x * scaleFactor + offsetX;
    const canvasY = currentPosition.y * scaleFactor + offsetY;
    
    // Check if room selection is disabled
    // Only disable room selection when actively defining a room (has polygon points)
    const isSelectionDisabled = currentMode === 'define-room' && selectedRoomPoints && selectedRoomPoints.length > 0;

    // Handle double click to start editing
    const handleDoubleClick = (e) => {
        e.stopPropagation();
        // Disable room editing when in room definition mode
        if (currentMode === 'define-room') {
            return;
        }
        setIsEditing(true);
        setEditName(room.room_name || '');
        setEditHeight(formatRoomHeightForInput(room));
        setEditDescription(room.remarks || '');
        setTimeout(() => {
            if (nameInputRef.current) {
                nameInputRef.current.focus();
                nameInputRef.current.select();
            }
        }, 0);
    };

    // Handle single click to select
    const handleClick = (e) => {
        e.stopPropagation();
        if (isSelectionDisabled) {
            return;
        }
        onSelect && onSelect(room.id);
    };

    // Handle mouse down for dragging
    const handleMouseDown = (e) => {
        if (isEditing) return;
        // Disable room label dragging when in room definition mode
        if (currentMode === 'define-room') {
            return;
        }
        e.stopPropagation();
        setIsDragging(true);
        
        // Calculate the initial mouse position in canvas coordinates
        const initialMouseX = (e.clientX - offsetX) / scaleFactor;
        const initialMouseY = (e.clientY - offsetY) / scaleFactor;
        
        // Store the offset between mouse and label position
        setDragOffset({
            x: initialMouseX - currentPosition.x,
            y: initialMouseY - currentPosition.y
        });
    };

    // Handle mouse move for dragging
    const handleMouseMove = useCallback((e) => {
        if (!isDragging) return;
        e.preventDefault();
        
        // Calculate the new mouse position in canvas coordinates
        const mouseX = (e.clientX - offsetX) / scaleFactor;
        const mouseY = (e.clientY - offsetY) / scaleFactor;
        
        // Calculate new label position by subtracting the drag offset
        const newX = mouseX - dragOffset.x;
        const newY = mouseY - dragOffset.y;
        
        // Constrain the position to be within the room boundary
        const constrainedPosition = constrainToRoomBoundary({ x: newX, y: newY });
        
        setCurrentPosition(constrainedPosition);
        onPositionChange && onPositionChange(room.id, constrainedPosition);
    }, [isDragging, dragOffset, offsetX, offsetY, scaleFactor, onPositionChange, room.id, constrainToRoomBoundary]);

    // Handle mouse up to stop dragging
    const handleMouseUp = useCallback(() => {
        if (isDragging) {
            // Save the final position
            onUpdateRoom && onUpdateRoom(room.id, { label_position: currentPosition });
        }
        setIsDragging(false);
    }, [isDragging, currentPosition, onUpdateRoom, room.id]);

    // Handle input changes
    const handleNameChange = (e) => {
        setEditName(e.target.value);
    };

    const handleHeightChange = (e) => {
        setEditHeight(e.target.value);
    };

    const handleDescriptionChange = (e) => {
        setEditDescription(e.target.value);
    };

    // Handle input key down
    const handleInputKeyDown = (e) => {
        if (e.key === 'Enter') {
            if (e.target === nameInputRef.current) {
                heightInputRef.current?.focus();
            } else if (e.target === heightInputRef.current) {
                descriptionInputRef.current?.focus();
            } else if (e.target === descriptionInputRef.current) {
                handleSave();
            }
        } else if (e.key === 'Escape') {
            setIsEditing(false);
            setEditName('');
            setEditHeight('');
            setEditDescription('');
        }
    };

    // Handle input blur
    const handleInputBlur = () => {
        // Only save if all inputs have lost focus
        setTimeout(() => {
            if (!nameInputRef.current?.contains(document.activeElement) &&
                !heightInputRef.current?.contains(document.activeElement) &&
                !descriptionInputRef.current?.contains(document.activeElement)) {
                handleSave();
            }
        }, 100);
    };

    // Save changes
    const handleSave = () => {
        const updates = {};
        
        if (editName.trim() !== room.room_name) {
            updates.room_name = editName.trim();
        }
        
        const parsedHeight = parseRoomHeightInput(editHeight);
        const currentHeightLabel = formatRoomHeightForInput(room);
        if (editHeight.trim() === '') {
            if (room.height !== null) {
                updates.height = null;
                updates.height_min = null;
                updates.height_max = null;
            }
        } else if (parsedHeight.ok && editHeight.trim() !== currentHeightLabel) {
            updates.height = parsedHeight.height;
            updates.height_min = parsedHeight.height_min;
            updates.height_max = parsedHeight.height_max;
        }
        
        if (editDescription !== room.remarks) {
            updates.remarks = editDescription;
        }
        
        if (Object.keys(updates).length > 0) {
            onUpdateRoom && onUpdateRoom(room.id, updates);
        }
        
        setIsEditing(false);
        setEditName('');
        setEditHeight('');
        setEditDescription('');
    };

    // Add global mouse event listeners for dragging
    useEffect(() => {
        if (isDragging) {
            document.addEventListener('mousemove', handleMouseMove);
            document.addEventListener('mouseup', handleMouseUp);
            return () => {
                document.removeEventListener('mousemove', handleMouseMove);
                document.removeEventListener('mouseup', handleMouseUp);
            };
        }
    }, [isDragging, handleMouseMove, handleMouseUp]);

    // Prevent text selection during drag
    useEffect(() => {
        if (isDragging) {
            document.body.style.userSelect = 'none';
            return () => {
                document.body.style.userSelect = '';
            };
        }
    }, [isDragging]);

    // Calculate scaled dimensions based on zoom ratio
    // Scale labels proportionally with zoom changes, but less aggressively
    // This ensures labels always scale when user zooms, regardless of project size
    const zoomRatio = initialScale > 0 ? scaleFactor / initialScale : 1; // Ratio of current zoom to initial zoom
    
    // Zooming in: damp with a square root so 2x zoom only grows the label ~1.41x.
    // Zooming out: track the zoom linearly, otherwise the damped curve keeps labels
    // near full size while the rooms shrink and they swamp the plan.
    const smoothZoomRatio = zoomRatio >= 1 ? Math.sqrt(zoomRatio) : zoomRatio;
    
    // Base dimensions at 1x zoom (initial scale) - made smaller
    const BASE_FONT_SIZE = 8; // Reduced from 12
    const BASE_PADDING_V = 4; // Reduced from 6
    const BASE_PADDING_H = 6; // Reduced from 10
    const BASE_MIN_WIDTH = 80; // Reduced from 120
    const BASE_MAX_WIDTH = 120; // Reduced to limit label width
    const BASE_BORDER_WIDTH = 0.8;
    const BASE_BORDER_WIDTH_SELECTED = 1.5;
    const BASE_BORDER_RADIUS = 3;
    const BASE_GAP = 3;
    
    // Fit the name and height inside the room. Width alone leaves a wide, shallow room
    // (an ante room) with full-size text that is taller than the room.
    const longestChars = displayLines.reduce((max, line) => Math.max(max, String(line).length), 1);
    const textWidthAtFull = longestChars * BASE_FONT_SIZE * 0.56 + BASE_PADDING_H * 2;
    const textHeightAtFull = displayLines.length * BASE_FONT_SIZE * 1.25 + BASE_PADDING_V * 2;
    const widthFit = !isEditing && roomScreenWidth != null
        ? (roomScreenWidth * 0.86) / textWidthAtFull
        : 1;
    const heightFit = !isEditing && roomScreenHeight != null
        ? (roomScreenHeight * 0.58) / textHeightAtFull
        : 1;
    const roomFitRatio = Math.min(1, Math.max(0.18, Math.min(widthFit, heightFit)));
    const labelScale = smoothZoomRatio * roomFitRatio;

    // Scale dimensions with smooth zoom ratio (less aggressive scaling)
    // This ensures labels scale immediately when zooming, but not too dramatically
    // Floors are kept low so a zoomed-out plan is not covered by label boxes.
    // Editing needs legible inputs, so that case keeps the old readable minimum.
    const scaledFontSize = Math.max(BASE_FONT_SIZE * labelScale, isEditing ? 6 : 2.5);
    const scaledPaddingV = Math.max(BASE_PADDING_V * labelScale, 0.5);
    const scaledPaddingH = Math.max(BASE_PADDING_H * labelScale, 0.75);
    const scaledMinWidthRaw = Math.max(BASE_MIN_WIDTH * labelScale, isEditing ? 60 : 14);
    const scaledMaxWidth = !isEditing && roomScreenWidth != null
        ? Math.max(Math.min(BASE_MAX_WIDTH * labelScale, roomScreenWidth * 0.86), 8)
        : Math.max(BASE_MAX_WIDTH * labelScale, isEditing ? 90 : 32);
    const scaledMinWidth = Math.min(scaledMinWidthRaw, scaledMaxWidth);
    const scaledBorderWidth = Math.max(BASE_BORDER_WIDTH * labelScale, 0.5);
    const scaledBorderWidthSelected = Math.max(BASE_BORDER_WIDTH_SELECTED * labelScale, 1);
    const scaledBorderRadius = Math.max(BASE_BORDER_RADIUS * labelScale, 2);
    const scaledGap = Math.max(BASE_GAP * labelScale, 1);
    const specMark = roomSpecMarkMetrics(scaledFontSize);
    const textBlockPx = displayLines.length * scaledFontSize * 1.25 + scaledPaddingV * 2;
    const showSpecMark = !isEditing
        && specMark.width >= 9
        && (roomScreenHeight == null || roomScreenHeight >= textBlockPx + specMark.height + 4)
        && (roomScreenWidth == null || roomScreenWidth >= specMark.width + 4);
    
    // Hide only when fully off the real viewport. A hardcoded 1000×600 check used to
    // drop rightmost-room labels on wide canvases (label center still on-screen).
    const labelWidth = scaledMaxWidth;
    const labelHeight = 50 * labelScale;
    const viewW = Number(canvasWidth) > 0 ? Number(canvasWidth) : 1000;
    const viewH = Number(canvasHeight) > 0 ? Number(canvasHeight) : 650;
    const isOutOfBounds =
        canvasX < -labelWidth ||
        canvasX > viewW + labelWidth ||
        canvasY < -labelHeight ||
        canvasY > viewH + labelHeight;

    if (isOutOfBounds) {
        return null;
    }

    // Check if label is outside the room and room is too small
    const isLabelOutsideRoom = room.room_points && room.room_points.length >= 3 && 
                               !isPointInPolygon(currentPosition, room.room_points.map(pt => ({
                                   x: Number(pt.x) || 0,
                                   y: Number(pt.y) || 0
                               })));
    const roomCanContain = canRoomContainLabel();
    const shouldShowArrow = isLabelOutsideRoom && !roomCanContain;

    // Calculate arrow position if needed
    let arrowPath = null;
    if (shouldShowArrow && room.room_points && room.room_points.length >= 3) {
        // Calculate room center (centroid)
        const normalizedPolygon = room.room_points.map(pt => ({
            x: Number(pt.x) || 0,
            y: Number(pt.y) || 0
        }));
        const roomCenterX = normalizedPolygon.reduce((sum, p) => sum + p.x, 0) / normalizedPolygon.length;
        const roomCenterY = normalizedPolygon.reduce((sum, p) => sum + p.y, 0) / normalizedPolygon.length;
        
        // Calculate direction from label center to room center
        const dx = roomCenterX - currentPosition.x;
        const dy = roomCenterY - currentPosition.y;
        const absDx = Math.abs(dx);
        const absDy = Math.abs(dy);
        
        // Get actual rendered dimensions from the label box element
        let actualLabelWidth, actualLabelHeight;
        const labelBoxElement = labelBoxRef.current;
        if (labelBoxElement) {
            const rect = labelBoxElement.getBoundingClientRect();
            // getBoundingClientRect returns dimensions including border and padding
            actualLabelWidth = rect.width;
            actualLabelHeight = rect.height;
        } else {
            // Fallback to calculated dimensions if ref not available yet
            const labelPaddingH = scaledPaddingH;
            const labelPaddingV = scaledPaddingV;
            const labelBorderWidth = isSelected ? scaledBorderWidthSelected : scaledBorderWidth;
            const contentWidth = scaledMaxWidth;
            const contentHeight = 50 * smoothZoomRatio;
            // Total label box dimensions (content + padding + border on both sides)
            actualLabelWidth = contentWidth + (labelPaddingH * 2) + (labelBorderWidth * 2);
            actualLabelHeight = contentHeight + (labelPaddingV * 2) + (labelBorderWidth * 2);
        }
        
        let startX, startY;
        let isHorizontalEdge = false; // Track if we're starting from horizontal or vertical edge
        
        // Determine which edge based on the direction
        if (absDx > absDy) {
            // Horizontal direction (left or right edge)
            isHorizontalEdge = true;
            if (dx > 0) {
                // Room is to the right, start from right edge
                startX = canvasX + actualLabelWidth / 2;
                startY = canvasY;
            } else {
                // Room is to the left, start from left edge
                startX = canvasX - actualLabelWidth / 2;
                startY = canvasY;
            }
        } else {
            // Vertical direction (top or bottom edge)
            isHorizontalEdge = false;
            if (dy > 0) {
                // Room is below, start from bottom edge
                startX = canvasX;
                startY = canvasY + actualLabelHeight / 2;
            } else {
                // Room is above, start from top edge
                startX = canvasX;
                startY = canvasY - actualLabelHeight / 2;
            }
        }
        
        // End point at room center (in canvas coordinates)
        const endX = roomCenterX * scaleFactor + offsetX;
        const endY = roomCenterY * scaleFactor + offsetY;
        
        // Create L-shaped path: extend in the direction of the edge first, then turn if needed
        let midX, midY;
        if (isHorizontalEdge) {
            // Starting from left or right edge: extend horizontally first
            // Go horizontally first (in the direction of the edge), then vertical if needed
            midX = endX; // Extend horizontally to the room center's X
            midY = startY; // Keep the same Y as the starting edge
        } else {
            // Starting from top or bottom edge: extend vertically first
            // Go vertically first (in the direction of the edge), then horizontal if needed
            midX = startX; // Keep the same X as the starting edge
            midY = endY; // Extend vertically to the room center's Y
        }
        
        arrowPath = {
            startX,
            startY,
            midX,
            midY,
            endX,
            endY
        };
    }

    return (
        <>
            <div
                ref={labelRef}
                style={{
                    position: 'absolute',
                    left: canvasX,
                    top: canvasY,
                    transform: 'translate(-50%, -50%)',
                    cursor: isSelectionDisabled ? 'not-allowed' : (isDragging ? 'grabbing' : 'grab'),
                    zIndex: isSelected ? 40 : 30,
                    pointerEvents: 'auto',
                    userSelect: 'none',
                }}
                onClick={handleClick}
                onDoubleClick={handleDoubleClick}
                onMouseDown={handleMouseDown}
                className={`room-label ${isSelected ? 'selected' : ''} ${isDragging ? 'dragging' : ''}`}
                title={isSelectionDisabled ? 'Room selection disabled while defining room points' : 'Click to select room, double-click to edit'}
            >
                {isEditing ? (
                    <div
                        ref={labelBoxRef}
                        style={{
                            background: 'transparent',
                            border: 'none',
                            borderRadius: `${scaledBorderRadius}px`,
                            padding: `${scaledPaddingV}px ${scaledPaddingH}px`,
                            fontSize: `${scaledFontSize}px`,
                            fontFamily: 'Arial',
                            minWidth: `${scaledMinWidth * 1.25}px`,
                            maxWidth: `${scaledMaxWidth * 1.25}px`,
                            display: 'flex',
                            flexDirection: 'column',
                            gap: `${scaledGap}px`
                        }}
                    >
                        <input
                            ref={nameInputRef}
                            type="text"
                            value={editName}
                            onChange={handleNameChange}
                            onKeyDown={handleInputKeyDown}
                            onBlur={handleInputBlur}
                            placeholder="Room Name"
                            style={{
                                border: 'none',
                                outline: 'none',
                                fontSize: `${scaledFontSize}px`,
                                fontFamily: 'Arial',
                                background: 'transparent',
                                textAlign: 'center'
                            }}
                        />
                        <input
                            ref={heightInputRef}
                            type="number"
                            value={editHeight}
                            onChange={handleHeightChange}
                            onKeyDown={handleInputKeyDown}
                            onBlur={handleInputBlur}
                            placeholder="Height (mm)"
                            style={{
                                border: 'none',
                                outline: 'none',
                                fontSize: `${scaledFontSize}px`,
                                fontFamily: 'Arial',
                                background: 'transparent',
                                textAlign: 'center'
                            }}
                        />
                        <input
                            ref={descriptionInputRef}
                            type="text"
                            value={editDescription}
                            onChange={handleDescriptionChange}
                            onKeyDown={handleInputKeyDown}
                            onBlur={handleInputBlur}
                            placeholder="Description"
                            style={{
                                border: 'none',
                                outline: 'none',
                                fontSize: `${scaledFontSize}px`,
                                fontFamily: 'Arial',
                                background: 'transparent',
                                textAlign: 'center'
                            }}
                        />
                    </div>
                ) : (
                    <div
                        ref={labelBoxRef}
                        style={{
                            background: 'transparent',
                            border: 'none',
                            borderRadius: `${scaledBorderRadius}px`,
                            padding: `${scaledPaddingV}px ${scaledPaddingH}px`,
                            fontSize: `${scaledFontSize}px`,
                            fontFamily: 'Arial',
                            lineHeight: '1.2',
                            textAlign: 'center',
                            color: labelTextColor,
                            minWidth: `${scaledMinWidth}px`,
                            maxWidth: `${scaledMaxWidth}px`,
                            wordWrap: 'break-word',
                            overflowWrap: 'break-word',
                            whiteSpace: 'normal',
                            overflow: 'visible',
                            boxShadow: 'none',
                            transition: 'opacity 0.2s ease',
                            opacity: isSelectionDisabled ? 0.6 : 1
                        }}
                    >
                        <div style={{ maxWidth: `${scaledMaxWidth}px`, overflow: 'hidden' }}>
                            {displayLines.map((line, index) => (
                                <React.Fragment key={index}>
                                    {index > 0 && <br />}
                                    {line}
                                </React.Fragment>
                            ))}
                        </div>
                        {showSpecMark && (
                            <RoomSpecMark
                                room={room}
                                walls={walls}
                                width={specMark.width}
                                color={labelTextColor}
                                fill={getPlanCanvasBackground()}
                            />
                        )}
                    </div>
                )}
            </div>
            {shouldShowArrow && arrowPath && (
                <svg
                    style={{
                        position: 'absolute',
                        left: 0,
                        top: 0,
                        width: `${canvasWidth}px`,
                        height: `${canvasHeight}px`,
                        pointerEvents: 'none',
                        zIndex: isSelected ? 39 : 29,
                        overflow: 'visible'
                    }}
                >
                    <defs>
                        <marker
                            id={`arrowhead-${room.id}`}
                            markerWidth="8"
                            markerHeight="8"
                            refX="7"
                            refY="2.5"
                            orient="auto"
                        >
                            <polygon
                                points="0 0, 8 2.5, 0 5"
                                fill="#ff0000"
                            />
                        </marker>
                    </defs>
                    {/* L-shaped path: horizontal line then vertical line */}
                    <line
                        x1={arrowPath.startX}
                        y1={arrowPath.startY}
                        x2={arrowPath.midX}
                        y2={arrowPath.midY}
                        stroke="#ff0000"
                        strokeWidth={Math.max(1.2 * smoothZoomRatio, 1)}
                    />
                    <line
                        x1={arrowPath.midX}
                        y1={arrowPath.midY}
                        x2={arrowPath.endX}
                        y2={arrowPath.endY}
                        stroke="#ff0000"
                        strokeWidth={Math.max(1.2 * smoothZoomRatio, 1)}
                        markerEnd={`url(#arrowhead-${room.id})`}
                    />
                </svg>
            )}
        </>
    );
};

export default InteractiveRoomLabel;
