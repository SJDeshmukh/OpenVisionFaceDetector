import { Clock3, MapPin, UserRound } from 'lucide-react';

const DEFAULT_DAY_START_MINUTES = 7 * 60;
const DEFAULT_DAY_END_MINUTES = 19 * 60;
const CLOCK_CENTRE = 170;
const CLOCK_RADIUS = 112;
const CLOCK_CIRCUMFERENCE = 2 * Math.PI * CLOCK_RADIUS;
const SLOT_MINUTES = 15;

const palette = [
  '#2563eb', '#7c3aed', '#0891b2', '#059669', '#d97706', '#db2777', '#4f46e5', '#0f766e',
];

const toMinutes = (value) => {
  const match = /^(\d{1,2}):(\d{2})/.exec(String(value || ''));
  if (!match) return null;
  const hours = Number(match[1]);
  const minutes = Number(match[2]);
  if (hours > 23 || minutes > 59) return null;
  return (hours * 60) + minutes;
};

const toTime = (minutes) => {
  const bounded = Math.max(0, Math.min((24 * 60) - 1, Math.round(minutes)));
  return `${String(Math.floor(bounded / 60)).padStart(2, '0')}:${String(bounded % 60).padStart(2, '0')}`;
};

const formatTime = (value) => {
  const minutes = toMinutes(value);
  if (minutes == null) return 'Time not set';
  const hours = Math.floor(minutes / 60);
  const suffix = hours >= 12 ? 'PM' : 'AM';
  const displayHour = hours % 12 || 12;
  return `${displayHour}:${String(minutes % 60).padStart(2, '0')} ${suffix}`;
};

const polarPoint = (angle, radius) => {
  const radians = ((angle - 90) * Math.PI) / 180;
  return {
    x: CLOCK_CENTRE + (radius * Math.cos(radians)),
    y: CLOCK_CENTRE + (radius * Math.sin(radians)),
  };
};

const durationLabel = (minutes) => {
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  if (!hours) return `${remainder} min`;
  return remainder ? `${hours}h ${remainder}m` : `${hours}h`;
};

const buildTimeline = (entries) => entries
  .map((entry) => ({ ...entry, start: toMinutes(entry.start_time), end: toMinutes(entry.end_time) }))
  .filter((entry) => entry.start != null && entry.end != null && entry.end > entry.start)
  .sort((left, right) => left.start - right.start);

export default function AcademicDayClock({
  entries = [],
  dayStart = '07:00',
  dayEnd = '19:00',
  selectedEntryId = null,
  onSelectEntry,
  onSelectSlot,
  disabled = false,
}) {
  const timeline = buildTimeline(entries);
  const configuredStart = toMinutes(dayStart) ?? DEFAULT_DAY_START_MINUTES;
  const configuredEndCandidate = toMinutes(dayEnd) ?? DEFAULT_DAY_END_MINUTES;
  const configuredEnd = configuredEndCandidate > configuredStart ? configuredEndCandidate : DEFAULT_DAY_END_MINUTES;
  const windowStart = Math.min(configuredStart, ...timeline.map((entry) => Math.floor(entry.start / 60) * 60));
  const windowEnd = Math.max(configuredEnd, ...timeline.map((entry) => Math.ceil(entry.end / 60) * 60));
  const windowMinutes = Math.max(60, windowEnd - windowStart);
  const positionedEntries = timeline.map((entry, index) => ({
    ...entry,
    color: palette[index % palette.length],
    offset: ((entry.start - windowStart) / windowMinutes) * CLOCK_CIRCUMFERENCE,
    length: ((entry.end - entry.start) / windowMinutes) * CLOCK_CIRCUMFERENCE,
    midpoint: (((entry.start + entry.end) / 2) - windowStart) / windowMinutes * 360,
  }));
  const untimedEntries = entries.filter((entry) => toMinutes(entry.start_time) == null || toMinutes(entry.end_time) == null);
  const selected = entries.find((entry) => String(entry.id) === String(selectedEntryId));
  const occupiedMinutes = timeline.reduce((total, entry) => total + (entry.end - entry.start), 0);

  const gaps = [];
  let cursor = windowStart;
  timeline.forEach((entry) => {
    if (entry.start > cursor) gaps.push({ start: cursor, end: entry.start });
    cursor = Math.max(cursor, entry.end);
  });
  if (cursor < windowEnd) gaps.push({ start: cursor, end: windowEnd });

  const chooseClockPoint = (event) => {
    if (disabled || !onSelectSlot) return;
    const svg = event.currentTarget;
    const rect = svg.getBoundingClientRect();
    const x = ((event.clientX - rect.left) / rect.width) * 340;
    const y = ((event.clientY - rect.top) / rect.height) * 340;
    const distance = Math.hypot(x - CLOCK_CENTRE, y - CLOCK_CENTRE);
    if (distance < 82 || distance > 146) return;
    let angle = (Math.atan2(y - CLOCK_CENTRE, x - CLOCK_CENTRE) * 180 / Math.PI) + 90;
    if (angle < 0) angle += 360;
    const raw = windowStart + ((angle / 360) * windowMinutes);
    const start = Math.round(raw / SLOT_MINUTES) * SLOT_MINUTES;
    const end = Math.min(start + 60, windowEnd);
    const isOccupied = timeline.some((entry) => start < entry.end && end > entry.start);
    if (!isOccupied && end > start) onSelectSlot(toTime(start), toTime(end));
  };

  return (
    <div className="rounded-2xl border border-slate-200 bg-gradient-to-br from-white to-blue-50/50 p-4 shadow-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-sm font-semibold text-slate-800">
            <Clock3 size={17} className="text-blue-600" /> Visual day clock
          </div>
          <p className="mt-1 text-xs leading-5 text-slate-500">Click an open section of the ring to prepare a one-hour lecture. Times snap to 15 minutes.</p>
        </div>
        <div className="rounded-lg bg-white px-3 py-2 text-right ring-1 ring-slate-200">
          <p className="text-[11px] font-medium uppercase tracking-wide text-slate-400">Scheduled</p>
          <p className="text-sm font-semibold text-slate-700">{timeline.length} lectures · {durationLabel(occupiedMinutes)}</p>
        </div>
      </div>

      <div className="mt-4 grid items-center gap-5 lg:grid-cols-[minmax(300px,390px)_1fr]">
        <div className="mx-auto w-full max-w-[390px]">
          <svg
            viewBox="0 0 340 340"
            className={`h-auto w-full select-none ${disabled ? 'cursor-not-allowed opacity-60' : 'cursor-crosshair'}`}
            role="img"
            aria-label={`Day clock showing ${timeline.length} scheduled lectures between ${formatTime(toTime(windowStart))} and ${formatTime(toTime(windowEnd))}`}
            onClick={chooseClockPoint}
          >
            <circle cx={CLOCK_CENTRE} cy={CLOCK_CENTRE} r="148" fill="#fff" stroke="#e2e8f0" strokeWidth="1" />
            <circle cx={CLOCK_CENTRE} cy={CLOCK_CENTRE} r={CLOCK_RADIUS} fill="none" stroke="#e2e8f0" strokeWidth="38" />
            {Array.from({ length: Math.floor(windowMinutes / 60) + 1 }, (_, index) => {
              const minute = windowStart + (index * 60);
              // The start and end of a circular scale share the same point.
              // Render the start label only; the full range remains visible in
              // the centre so labels such as 00:00/24:00 never overlap.
              if (minute >= windowEnd) return null;
              const angle = ((minute - windowStart) / windowMinutes) * 360;
              const lineStart = polarPoint(angle, 132);
              const lineEnd = polarPoint(angle, index % 2 === 0 ? 143 : 139);
              const label = polarPoint(angle, 156);
              return (
                <g key={minute}>
                  <line x1={lineStart.x} y1={lineStart.y} x2={lineEnd.x} y2={lineEnd.y} stroke="#94a3b8" strokeWidth={index % 2 === 0 ? 1.5 : 1} />
                  {(index % 2 === 0 || index === 0) && (
                    <text x={label.x} y={label.y} textAnchor="middle" dominantBaseline="middle" className="fill-slate-500 text-[9px] font-medium">
                      {toTime(minute).slice(0, 5)}
                    </text>
                  )}
                </g>
              );
            })}
            {positionedEntries.map((entry) => {
              const labelPoint = polarPoint(entry.midpoint, CLOCK_RADIUS);
              const isSelected = String(entry.id) === String(selectedEntryId);
              return (
                <g
                  key={entry.id}
                  role="button"
                  tabIndex="0"
                  aria-label={`${entry.subject_name}, ${formatTime(entry.start_time)} to ${formatTime(entry.end_time)}`}
                  className="cursor-pointer outline-none"
                  onClick={(event) => {
                    event.stopPropagation();
                    onSelectEntry?.(entry);
                  }}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault();
                      onSelectEntry?.(entry);
                    }
                  }}
                >
                  <circle
                    cx={CLOCK_CENTRE}
                    cy={CLOCK_CENTRE}
                    r={CLOCK_RADIUS}
                    fill="none"
                    stroke={entry.color}
                    strokeWidth={isSelected ? 42 : 34}
                    strokeDasharray={`${Math.max(3, entry.length - 2)} ${CLOCK_CIRCUMFERENCE}`}
                    strokeDashoffset={-entry.offset}
                    strokeLinecap="round"
                    transform={`rotate(-90 ${CLOCK_CENTRE} ${CLOCK_CENTRE})`}
                    className="transition-all hover:brightness-110"
                  />
                  {entry.end - entry.start >= 40 && (
                    <text
                      x={labelPoint.x}
                      y={labelPoint.y}
                      textAnchor="middle"
                      dominantBaseline="middle"
                      className="pointer-events-none fill-white text-[9px] font-bold"
                      style={{ paintOrder: 'stroke', stroke: entry.color, strokeWidth: 3 }}
                    >
                      {String(entry.subject_name || '').slice(0, 12)}
                    </text>
                  )}
                </g>
              );
            })}
            <circle cx={CLOCK_CENTRE} cy={CLOCK_CENTRE} r="76" fill="#fff" stroke="#e2e8f0" />
            <text x={CLOCK_CENTRE} y="148" textAnchor="middle" className="fill-slate-400 text-[9px] font-semibold uppercase tracking-wider">
              {selected ? 'Selected lecture' : 'Academic day'}
            </text>
            <text x={CLOCK_CENTRE} y="169" textAnchor="middle" className="fill-slate-800 text-[13px] font-bold">
              {selected ? String(selected.subject_name || '').slice(0, 19) : `${formatTime(toTime(windowStart))} – ${formatTime(toTime(windowEnd))}`}
            </text>
            <text x={CLOCK_CENTRE} y="188" textAnchor="middle" className="fill-slate-500 text-[10px] font-medium">
              {selected ? `${formatTime(selected.start_time)} – ${formatTime(selected.end_time)}` : 'Select an open slot'}
            </text>
          </svg>
        </div>

        <div className="space-y-4">
          {selected ? (
            <div className="rounded-xl border border-blue-200 bg-blue-50 p-4">
              <p className="text-xs font-semibold uppercase tracking-wide text-blue-600">Selected lecture</p>
              <h3 className="mt-1 text-base font-bold text-slate-900">{selected.subject_name}</h3>
              <p className="mt-2 text-sm font-medium text-slate-700">{formatTime(selected.start_time)} – {formatTime(selected.end_time)}</p>
              <div className="mt-2 space-y-1 text-xs text-slate-600">
                <p className="flex items-center gap-2"><UserRound size={13} />{selected.faculty_username}</p>
                {selected.room && <p className="flex items-center gap-2"><MapPin size={13} />{selected.room}</p>}
              </div>
              <button type="button" onClick={() => onSelectEntry?.(selected)} className="mt-3 rounded-lg bg-blue-600 px-3 py-2 text-xs font-semibold text-white">Edit this lecture</button>
            </div>
          ) : (
            <div className="rounded-xl border border-dashed border-slate-300 bg-white p-4 text-sm leading-6 text-slate-600">
              Occupied time is shown by colored arcs. Select an arc to inspect or edit it, or select a free part of the clock to fill the next available start and end time.
            </div>
          )}

          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Available gaps</h3>
            <div className="mt-2 flex flex-wrap gap-2">
              {gaps.filter((gap) => gap.end - gap.start >= 30).map((gap) => (
                <button
                  key={`${gap.start}-${gap.end}`}
                  type="button"
                  disabled={disabled}
                  onClick={() => onSelectSlot?.(toTime(gap.start), toTime(Math.min(gap.start + 60, gap.end)))}
                  className="rounded-full border border-emerald-200 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-700 transition hover:border-emerald-400 hover:bg-emerald-100 disabled:opacity-50"
                >
                  {formatTime(toTime(gap.start))} – {formatTime(toTime(gap.end))}
                </button>
              ))}
              {gaps.every((gap) => gap.end - gap.start < 30) && <span className="text-xs text-slate-500">No free gap of 30 minutes or more.</span>}
            </div>
          </div>

          {untimedEntries.length > 0 && (
            <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs leading-5 text-amber-800">
              {untimedEntries.length} older {untimedEntries.length === 1 ? 'period has' : 'periods have'} no usable time and cannot be placed on the clock. Edit {untimedEntries.length === 1 ? 'it' : 'them'} from the list below.
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export { formatTime, toMinutes, toTime };
