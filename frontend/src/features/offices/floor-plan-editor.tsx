"use client";

import { type KeyboardEvent, type MouseEvent, type PointerEvent, useRef, useState } from "react";
import type { Outline, PlanInfo, Point, Room } from "./types";

/** An AI suggestion shown on the plan (DC-76): dashed, until staff keep or discard it. */
export type PlanSuggestion = { key: string; label: string; outline: Outline };

export type DrawMode = "view" | "rect" | "polygon";

/** A drag shorter than this (fraction of the plan) is a click, not a rectangle. */
const MIN_RECT = 0.01;
/** A click this close to the first point closes the polygon. */
const CLOSE_DISTANCE = 0.015;
const MAX_POINTS = 50;

const clamp = (n: number) => Math.min(1, Math.max(0, n));
const round = (n: number) => Math.round(n * 10000) / 10000;

/**
 * DC-75: the floor plan with its rooms drawn over it. In "rect" mode staff drag a rectangle;
 * in "polygon" mode they click each corner and close the shape on the first point (or press
 * Enter). Escape cancels; Backspace removes the last point. A finished shape goes to
 * `onShape`; clicking a room in "view" mode selects it.
 *
 * The SVG uses the plan's pixel size as its view box and stretches with the image, so outlines
 * (stored as fractions) fit the plan at any width.
 */
export function FloorPlanEditor({
  imageUrl,
  plan,
  rooms,
  selectedId,
  mode,
  suggestions = [],
  selectedSuggestion = null,
  onSelect,
  onSelectSuggestion,
  onShape,
  onCancel,
}: {
  imageUrl: string | null;
  plan: PlanInfo;
  rooms: Room[];
  selectedId: string | null;
  mode: DrawMode;
  suggestions?: PlanSuggestion[];
  selectedSuggestion?: string | null;
  onSelect: (room: Room) => void;
  onSelectSuggestion?: (key: string) => void;
  onShape: (outline: Outline) => void;
  onCancel: () => void;
}) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [points, setPoints] = useState<Point[]>([]);
  const [drag, setDrag] = useState<{ from: Point; to: Point } | null>(null);
  const [hover, setHover] = useState<Point | null>(null);
  const { width: w, height: h } = plan;
  // Text and strokes scale with the plan, so they look the same at any image size.
  const unit = Math.max(w, h) / 1000;

  function at(event: MouseEvent<SVGSVGElement>): Point {
    const box = svgRef.current!.getBoundingClientRect();
    return [round(clamp((event.clientX - box.left) / box.width)), round(clamp((event.clientY - box.top) / box.height))];
  }

  function finish(outline: Outline) {
    setPoints([]);
    setDrag(null);
    setHover(null);
    onShape(outline);
  }

  function cancel() {
    setPoints([]);
    setDrag(null);
    onCancel();
  }

  function onPointerDown(event: PointerEvent<SVGSVGElement>) {
    if (mode !== "rect" || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const p = at(event);
    setDrag({ from: p, to: p });
  }

  function onPointerMove(event: PointerEvent<SVGSVGElement>) {
    if (mode === "rect" && drag) setDrag({ ...drag, to: at(event) });
    if (mode === "polygon") setHover(at(event));
  }

  function onPointerUp() {
    if (mode !== "rect" || !drag) return;
    const [x1, y1] = drag.from;
    const [x2, y2] = drag.to;
    setDrag(null);
    if (Math.abs(x2 - x1) < MIN_RECT || Math.abs(y2 - y1) < MIN_RECT) return;
    const [left, right, top, bottom] = [Math.min(x1, x2), Math.max(x1, x2), Math.min(y1, y2), Math.max(y1, y2)];
    finish([
      [left, top],
      [right, top],
      [right, bottom],
      [left, bottom],
    ]);
  }

  function onClick(event: MouseEvent<SVGSVGElement>) {
    if (mode !== "polygon") return;
    const p = at(event);
    const first = points[0];
    if (first && points.length >= 3) {
      const closeX = Math.abs(p[0] - first[0]) < CLOSE_DISTANCE;
      const closeY = Math.abs(p[1] - first[1]) < CLOSE_DISTANCE * (w / h);
      if (closeX && closeY) {
        finish(points);
        return;
      }
    }
    if (points.length < MAX_POINTS) setPoints([...points, p]);
  }

  function onKeyDown(event: KeyboardEvent<SVGSVGElement>) {
    if (mode === "view") return;
    if (event.key === "Escape") cancel();
    else if (event.key === "Backspace") setPoints(points.slice(0, -1));
    else if (event.key === "Enter" && points.length >= 3) finish(points);
    else return;
    event.preventDefault();
  }

  const toSvg = (outline: Outline) => outline.map(([x, y]) => `${x * w},${y * h}`).join(" ");
  const centre = (outline: Outline): Point => [
    (outline.reduce((s, [x]) => s + x, 0) / outline.length) * w,
    (outline.reduce((s, [, y]) => s + y, 0) / outline.length) * h,
  ];

  return (
    <div className="plan-canvas" style={{ aspectRatio: `${w} / ${h}` }}>
      {imageUrl ? (
        // eslint-disable-next-line @next/next/no-img-element -- an object URL, not a static asset
        <img src={imageUrl} alt="Floor plan" draggable={false} />
      ) : (
        <div className="plan-loading">Loading the plan…</div>
      )}
      <svg
        ref={svgRef}
        viewBox={`0 0 ${w} ${h}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={mode === "view" ? "Rooms on the floor plan" : "Draw the room on the floor plan"}
        tabIndex={mode === "view" ? -1 : 0}
        className={mode === "view" ? undefined : "drawing"}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onClick={onClick}
        onKeyDown={onKeyDown}
      >
        {rooms
          .filter((room) => room.outline)
          .map((room) => {
            const selected = room.id === selectedId;
            const [cx, cy] = centre(room.outline!);
            return (
              <g
                key={room.id}
                className={`plan-room plan-room-${room.kind}${room.status === "inactive" ? " plan-room-inactive" : ""}`}
                onClick={(event) => {
                  if (mode !== "view") return;
                  event.stopPropagation();
                  onSelect(room);
                }}
              >
                <title>{`${room.name}${room.outline_to_check ? " (outline to check)" : ""}`}</title>
                <polygon
                  points={toSvg(room.outline!)}
                  strokeWidth={(selected ? 3 : 1.5) * unit}
                  strokeDasharray={room.outline_to_check ? `${6 * unit} ${4 * unit}` : undefined}
                  className={selected ? "selected" : undefined}
                />
                <text x={cx} y={cy} fontSize={14 * unit} textAnchor="middle" dominantBaseline="middle">
                  {room.name}
                </text>
              </g>
            );
          })}
        {suggestions.map((suggestion) => {
          const [cx, cy] = centre(suggestion.outline);
          return (
            <g
              key={suggestion.key}
              className={`plan-suggestion${suggestion.key === selectedSuggestion ? " selected" : ""}`}
              onClick={(event) => {
                if (mode !== "view") return;
                event.stopPropagation();
                onSelectSuggestion?.(suggestion.key);
              }}
            >
              <title>{`AI suggestion: ${suggestion.label}`}</title>
              <polygon
                points={toSvg(suggestion.outline)}
                strokeWidth={2 * unit}
                strokeDasharray={`${8 * unit} ${5 * unit}`}
              />
              <text x={cx} y={cy} fontSize={13 * unit} textAnchor="middle" dominantBaseline="middle">
                {`AI: ${suggestion.label}`}
              </text>
            </g>
          );
        })}
        {drag && (
          <rect
            className="plan-draft"
            x={Math.min(drag.from[0], drag.to[0]) * w}
            y={Math.min(drag.from[1], drag.to[1]) * h}
            width={Math.abs(drag.to[0] - drag.from[0]) * w}
            height={Math.abs(drag.to[1] - drag.from[1]) * h}
            strokeWidth={2 * unit}
          />
        )}
        {mode === "polygon" && points.length > 0 && (
          <>
            <polyline
              className="plan-draft"
              points={toSvg(hover ? [...points, hover] : points)}
              strokeWidth={2 * unit}
            />
            {points.map(([x, y], i) => (
              <circle
                key={i}
                className="plan-draft-point"
                cx={x * w}
                cy={y * h}
                r={(i === 0 && points.length >= 3 ? 7 : 4) * unit}
              />
            ))}
          </>
        )}
      </svg>
    </div>
  );
}
