import React from 'react';
import { buildRoomSpecMark } from './roomLabelUtils';

/**
 * Three-part room callout.
 * Top triangle: ceiling thickness. Middle band: wall thickness. Bottom triangle: floor, or NIL.
 */
export default function RoomSpecMark({ room, walls = [], width = 52, color = 'currentColor', fill = 'none' }) {
    const spec = buildRoomSpecMark(room, walls);
    const height = width * 1.2;
    const fontSize = spec.floor.length > 5 ? 13 : 16;

    return (
        <svg
            width={width}
            height={height}
            viewBox="0 0 100 120"
            aria-hidden="true"
            style={{ display: 'block', margin: '1px auto 0', overflow: 'visible' }}
        >
            <polygon
                points="50,6 94,42 94,78 50,114 6,78 6,42"
                fill={fill}
                stroke={color}
                strokeWidth="1.4"
                vectorEffect="non-scaling-stroke"
            />
            <line x1="6" y1="42" x2="94" y2="42" stroke={color} strokeWidth="1.4" vectorEffect="non-scaling-stroke" />
            <line x1="6" y1="78" x2="94" y2="78" stroke={color} strokeWidth="1.4" vectorEffect="non-scaling-stroke" />
            <text x="50" y="26" textAnchor="middle" dominantBaseline="middle" fill={color} fontSize={fontSize} fontFamily="Arial">
                {spec.ceiling}
            </text>
            <text x="50" y="60" textAnchor="middle" dominantBaseline="middle" fill={color} fontSize={fontSize} fontFamily="Arial">
                {spec.wall}
            </text>
            <text x="50" y="94" textAnchor="middle" dominantBaseline="middle" fill={color} fontSize={fontSize} fontFamily="Arial">
                {spec.floor}
            </text>
        </svg>
    );
}

/** Draw the same callout in a jsPDF document. Returns the mark height in PDF mm. */
export function drawRoomSpecMarkPdf(doc, cx, cy, spec, widthMm) {
    const half = widthMm / 2;
    const midH = widthMm * 0.4;
    const tip = widthMm * 0.4;
    const top = cy - midH / 2 - tip;
    const midTop = cy - midH / 2;
    const midBot = cy + midH / 2;
    const bottom = cy + midH / 2 + tip;
    const outline = [
        [cx, top],
        [cx + half, midTop],
        [cx + half, midBot],
        [cx, bottom],
        [cx - half, midBot],
        [cx - half, midTop],
    ];
    const deltas = [];
    for (let i = 1; i < outline.length; i += 1) {
        deltas.push([outline[i][0] - outline[i - 1][0], outline[i][1] - outline[i - 1][1]]);
    }

    doc.setFillColor(255, 255, 255);
    doc.setDrawColor(90, 90, 90);
    doc.setLineWidth(Math.max(0.06, widthMm * 0.012));
    doc.lines(deltas, outline[0][0], outline[0][1], [1, 1], 'FD', true);
    doc.line(cx - half, midTop, cx + half, midTop);
    doc.line(cx - half, midBot, cx + half, midBot);

    const write = (text, x, y) => {
        let size = Math.max(2.1, widthMm * 1.05);
        doc.setFont('helvetica', 'normal');
        doc.setFontSize(size);
        while (doc.getTextWidth(String(text)) > widthMm * 0.86 && size > 1.5) {
            size -= 0.15;
            doc.setFontSize(size);
        }
        doc.setTextColor(70, 70, 70);
        doc.text(String(text), x, y, { align: 'center', baseline: 'middle' });
    };

    write(spec.ceiling, cx, (top + midTop) / 2);
    write(spec.wall, cx, cy);
    write(spec.floor, cx, (midBot + bottom) / 2);
    return bottom - top;
}
