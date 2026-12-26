import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { HStack, VStack } from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { useMemo, useState } from "react";
import { fmt, ProjectView, Word } from "../api";

interface Props {
  view: ProjectView;
  srcT: number;
  onSeekSrc: (t: number) => void;
  onCut: (ids: number[], restore: boolean) => Promise<void>;
  onFix: (id: number, text: string, everywhere: boolean) => Promise<boolean>;
}

const REASON: Record<string, [string, "warning" | "info" | "neutral" | "purple"]> = {
  retake: ["Tekrar çekim", "warning"],
  filler: ["Dolgu (ııı/eee)", "info"],
  stutter: ["Kekeleme", "info"],
  unworded: ["Anlamsız ses", "neutral"],
  manual: ["Elle", "purple"],
  trim: ["Seçilen bölüm dışı", "neutral"],
};

/** Kelimenin gövdesi: noktalama ve kesmeli ek olmadan ("İzmir'de," → "izmir"). Sunucudaki fix_word ile aynı eşleşme. */
const wordBase = (t: string) =>
  t
    .replace(/^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu, "")
    .replace(/['’][\p{L}\p{N}_]+$/u, "")
    .toLocaleLowerCase("tr");

interface CutGroup {
  reason: string;
  start: number;
  end: number;
  words: Word[];
}

/** Aynı nedenli bitişik kesimleri birleştirir ve her grubun içindeki kelimeleri bulur (sessizlikler hariç). */
function cutGroups(view: ProjectView): CutGroup[] {
  const words = view.transcript?.words ?? [];
  const cuts = [...(view.timeline?.cuts ?? [])].filter((c) => c.reason !== "silence").sort((a, b) => a.start - b.start);
  const groups: CutGroup[] = [];
  for (const c of cuts) {
    const last = groups.filter((g) => g.reason === c.reason).at(-1);
    if (last && c.start - last.end < 0.4) last.end = Math.max(last.end, c.end);
    else groups.push({ reason: c.reason, start: c.start, end: c.end, words: [] });
  }
  for (const g of groups) g.words = words.filter((w) => w.start >= g.start - 0.05 && w.end <= g.end + 0.05);
  return groups.filter((g) => g.words.length > 0).sort((a, b) => a.start - b.start);
}

export function TranscriptPanel({ view, srcT, onSeekSrc, onCut, onFix }: Props) {
  const tr = view.transcript;
  const [sel, setSel] = useState<number[]>([]);
  const [anchor, setAnchor] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [mode, setMode] = useState("text");
  const [edit, setEdit] = useState<{ id: number; text: string; all: boolean } | null>(null);
  const words = tr?.words ?? [];
  const same = useMemo(() => {
    const base = edit && words[edit.id] ? wordBase(words[edit.id].text) : "";
    return base ? words.filter((w) => wordBase(w.text) === base).length : 1;
  }, [words, edit?.id]);
  const playing = useMemo(() => words.find((w) => srcT >= w.start && srcT <= w.end)?.id, [words, srcT]);
  const groups = useMemo(() => cutGroups(view), [view]);
  const reviewable = groups.filter((g) => g.reason !== "trim");

  if (!tr) {
    return (
      <VStack padding={4}>
        <Text color="secondary">Transkript henüz hazır değil.</Text>
      </VStack>
    );
  }

  const click = (id: number, e: React.MouseEvent) => {
    if (e.shiftKey && anchor !== null) {
      const [a, b] = [Math.min(anchor, id), Math.max(anchor, id)];
      setSel(Array.from({ length: b - a + 1 }, (_, i) => a + i));
    } else if (e.ctrlKey || e.metaKey) {
      setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]));
      setAnchor(id);
    } else {
      setSel([id]);
      setAnchor(id);
      if (!words[id].cut) onSeekSrc(words[id].start);
    }
  };

  const act = async (ids: number[], restore: boolean) => {
    setBusy(true);
    try {
      await onCut(ids, restore);
      setSel([]);
    } finally {
      setBusy(false);
    }
  };

  const startEdit = (id: number) => {
    setSel([id]);
    setEdit({ id, text: words[id].text, all: true });
  };

  const saveEdit = async () => {
    if (!edit || !edit.text.trim() || busy) return;
    if (edit.text.trim() === words[edit.id].text) return setEdit(null);
    setBusy(true);
    try {
      if (await onFix(edit.id, edit.text, edit.all)) {
        setEdit(null);
        setSel([]);
      }
    } finally {
      setBusy(false);
    }
  };

  const selCut = sel.some((i) => words[i]?.cut);
  const selKept = sel.some((i) => !words[i]?.cut);

  return (
    <VStack gap={0} height="100%">
      <div className="tools">
        <SegmentedControl label="Görünüm" value={mode} onChange={setMode} size="sm" layout="fill">
          <SegmentedControlItem value="text" label="Metin" />
          <SegmentedControlItem value="cuts" label={`Kesimler (${reviewable.length})`} />
        </SegmentedControl>
        {mode === "text" && (
          <HStack gap={1}>
            <Button label="Düzelt" size="sm" isDisabled={sel.length !== 1 || busy} onClick={() => startEdit(sel[0])} />
            <Button label="Kes" size="sm" isDisabled={!selKept || busy} onClick={() => act(sel, false)} />
            <Button label="Geri getir" size="sm" isDisabled={!selCut || busy} onClick={() => act(sel, true)} />
          </HStack>
        )}
      </div>
      {mode === "text" && edit && (
        <VStack gap={2} padding={4}>
          <TextInput
            key={edit.id}
            label="Doğru yazılışı"
            hasAutoFocus
            value={edit.text}
            onChange={(text) => setEdit({ ...edit, text })}
            onEnter={saveEdit}
            onKeyDown={(e) => e.key === "Escape" && setEdit(null)}
          />
          {same > 1 && <CheckboxInput label={`Geçtiği ${same} yerde de düzelt`} value={edit.all} onChange={(all) => setEdit({ ...edit, all })} />}
          <HStack gap={2}>
            <Button label="Kaydet" size="sm" isDisabled={!edit.text.trim() || busy} onClick={saveEdit} />
            <Button label="Vazgeç" size="sm" variant="ghost" onClick={() => setEdit(null)} />
          </HStack>
        </VStack>
      )}
      {mode === "cuts" ? (
        <VStack gap={2} padding={4} isScrollable>
          <Text type="supporting" color="secondary">
            Uygulamanın kestiği yerler. Tıklayınca o ana gider; yanlış kesildiyse "Geri al" ile videoya geri döner. Sessizlik kesimleri listelenmez.
          </Text>
          {reviewable.length === 0 ? (
            <Text color="secondary">Konuşmadan kesilen yer yok.</Text>
          ) : (
            <List density="compact" hasDividers>
              {reviewable.map((g) => {
                const [label, variant] = REASON[g.reason] ?? [g.reason, "neutral"];
                const text = g.words.map((w) => w.text).join(" ");
                return (
                  <ListItem
                    key={`${g.reason}-${g.start}`}
                    onClick={() => onSeekSrc(Math.max(0, g.start - 1))}
                    label={text.length > 140 ? text.slice(0, 140) + "…" : text}
                    description={`${fmt(g.start)} · ${(g.end - g.start).toFixed(1)} sn`}
                    startContent={<Badge label={label} variant={variant} />}
                    endContent={
                      <Button
                        label="Geri al"
                        size="sm"
                        variant="ghost"
                        isDisabled={busy}
                        onClick={(e: React.MouseEvent) => {
                          e.stopPropagation();
                          act(
                            g.words.map((w) => w.id),
                            true,
                          );
                        }}
                      />
                    }
                  />
                );
              })}
            </List>
          )}
        </VStack>
      ) : (
        <VStack gap={3} padding={4} isScrollable>
          <Text type="supporting" color="secondary">
            Tıkla: git · Çift tıkla: yazımı düzelt · Shift: aralık seç · Ctrl: çoklu seç · üstü çizili: kesildi
          </Text>
          {tr.sentences.map((s) => (
            <Text key={s.id} as="p" className="keep-case">
              {s.word_ids.map((id) => {
                const w = words[id];
                const tag = w.filler ? "dolgu" : w.stutter ? "kekeleme" : w.retake ? "tekrar" : "";
                return (
                  <span
                    key={id}
                    onClick={(e) => click(id, e)}
                    onDoubleClick={() => startEdit(id)}
                    title={`${w.start.toFixed(2)}s${tag ? " · " + tag : ""}`}
                    className={
                      "cursor-pointer select-none rounded px-0.5 transition-colors " +
                      (playing === id ? "bg-accent text-[var(--color-on-accent)] " : sel.includes(id) ? "bg-accent/30 " : "") +
                      (w.cut ? "line-through " + (playing === id ? "" : "text-cut/70 ") : playing === id ? "" : "hover:bg-accent/10 ") +
                      (tag && !w.cut ? "underline decoration-dotted decoration-accent " : "")
                    }
                  >
                    {w.text}{" "}
                  </span>
                );
              })}
            </Text>
          ))}
        </VStack>
      )}
    </VStack>
  );
}
