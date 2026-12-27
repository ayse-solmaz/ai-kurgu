import { useRef } from "react";
import { fmt, ProjectView } from "../api";
import { TimeMap } from "../timemap";

interface Props {
  view: ProjectView;
  tm: TimeMap;
  outT: number;
  onSeek: (t: number) => void;
  onSelect?: (kind: string, id: string) => void;
}

const TRACKS = [
  { key: "brolls", label: "B-roll" },
  { key: "texts", label: "Yazı" },
  { key: "zooms", label: "Zoom" },
  { key: "motions", label: "Animasyon" },
] as const;

export function TimelineView({ view, tm, outT, onSeek, onSelect }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const D = Math.max(tm.duration, 0.1);
  const pct = (t: number) => `${(t / D) * 100}%`;
  const items = view.items!;
  const tracks = TRACKS.filter((t) => (items[t.key] as any[])?.some((it) => it.span?.out)); // boş satır gösterme

  const seekFromEvent = (e: React.MouseEvent) => {
    const r = box.current!.getBoundingClientRect();
    onSeek(Math.max(0, Math.min(D, ((e.clientX - r.left) / r.width) * D)));
  };

  const ticks: number[] = [];
  const step = [1, 2, 5, 10, 15, 30, 60, 120, 300].find((s) => D / s <= 5) ?? 600; // en çok 6 yazı: dar panelde üst üste binmez
  for (let t = 0; t <= D; t += step) ticks.push(t);

  return (
    <div className="glass card">
      <div className="select-none">
        <div className="flex">
          <div className="w-[84px] shrink-0" />
          <div className="relative h-4 flex-1 text-xs text-muted">
            {ticks.map((t) => (
              <span key={t} className="absolute -translate-x-1/2" style={{ left: pct(t) }}>
                {fmt(t).replace(/\.\d$/, "")}
              </span>
            ))}
          </div>
        </div>
        <div className="flex">
          <div className="w-[84px] shrink-0 space-y-1.5 text-xs text-muted">
            <div className="h-5 leading-5">Konuşma</div>
            {tracks.map((t) => (
              <div key={t.key} className="h-5 leading-5">
                {t.label}
              </div>
            ))}
          </div>
          <div ref={box} className="relative flex-1 cursor-pointer space-y-1.5" onMouseDown={seekFromEvent}>
            {/* konuşma şeridi: tutulan parçalar, kesim noktaları kırmızı çizgi */}
            <div className="track overflow-hidden">
              {tm.spans.map(([a, b, o]) => (
                <div key={o} className="speech" style={{ left: pct(o), width: pct(b - a) }} />
              ))}
              {tm.cutPoints().map((c) => (
                <div key={c} className="absolute top-0 h-full w-px bg-cut/80" style={{ left: pct(c) }} title="kesim" />
              ))}
            </div>
            {tracks.map((track) => (
              <div key={track.key} className="track">
                {(items[track.key] as any[]).map((it) =>
                  it.span?.out ? (
                    <div
                      key={it.id}
                      title={it.prompt ?? it.text ?? it.id}
                      onMouseDown={(e) => {
                        e.stopPropagation();
                        onSeek(it.span.out[0]);
                        onSelect?.(track.key, it.id);
                      }}
                      className="clip"
                      data-kind={track.key}
                      data-empty={it.asset === null && track.key === "brolls" ? "" : undefined}
                      style={{ left: pct(it.span.out[0]), width: `max(6px, ${pct(it.span.out[1] - it.span.out[0])})` }}
                    >
                      {(it.span.out[1] - it.span.out[0]) / D > 0.12 && <span>{it.text ?? it.name ?? ""}</span>}
                    </div>
                  ) : null,
                )}
              </div>
            ))}
            <div className="pointer-events-none absolute -top-1 bottom-0 w-0.5 bg-accent" style={{ left: pct(outT) }}>
              <div className="absolute -left-1 -top-1 h-2.5 w-2.5 rounded-full bg-accent" />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
