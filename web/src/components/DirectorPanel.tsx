import { Button } from "@astryxdesign/core/Button";
import { Divider } from "@astryxdesign/core/Divider";
import { Icon } from "@astryxdesign/core/Icon";
import { HStack, VStack } from "@astryxdesign/core/Layout";
import { List, ListItem } from "@astryxdesign/core/List";
import { Heading, Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { ToggleButton } from "@astryxdesign/core/ToggleButton";
import { ChatBubbleLeftIcon, FilmIcon, PhotoIcon, SparklesIcon, UserIcon } from "@heroicons/react/24/outline";
import { useEffect, useState } from "react";
import { AgentsConfig, api, ProjectView, Senaryo } from "../api";

const VISUAL: Record<string, [typeof UserIcon, string]> = {
  "konuşmacı": [UserIcon, "Konuşmacı"],
  "b-roll": [PhotoIcon, "B-roll"],
  animasyon: [SparklesIcon, "Animasyon"],
  "yazı": [ChatBubbleLeftIcon, "Yazı"],
};

/** Senaristin çıkardığı özet ve sahne planı. */
function ScriptView({ s }: { s: Senaryo }) {
  const br = s.script?.brief ?? {};
  const beats = s.script?.beats ?? [];
  return (
    <VStack gap={3}>
      <Heading level={4}>Senaryo</Heading>
      {br.logline && <Text className="keep-case">{br.logline}</Text>}
      {beats.length > 0 && (
        <List density="compact" hasDividers>
          {beats.map((b) => {
            const [icon, kind] = VISUAL[b.visual] ?? [FilmIcon, b.visual];
            return (
              <ListItem
                key={b.slot}
                startContent={<Icon icon={icon} color="secondary" />}
                label={b.idea ? <span className="keep-case">{b.idea}</span> : kind}
                description={b.idea ? kind : undefined}
              />
            );
          })}
        </List>
      )}
    </VStack>
  );
}

/** Stil talimatı ve senaryo. Ajanların sistem prompt'ları ve modelleri agents.yaml dosyasında ayarlanır. */
export function DirectorPanel({
  view,
  busy,
  runJob,
}: {
  view: ProjectView;
  busy: boolean;
  runJob: (p: Promise<{ id: string }>) => Promise<void>;
}) {
  const [cfg, setCfg] = useState<AgentsConfig | null>(null);
  const [style, setStyle] = useState("");
  const [script, setScript] = useState<Senaryo | null>(null);

  useEffect(() => {
    api.agents().then((c) => {
      setCfg(c);
      setStyle((s) => s || c.default_style || "");
    });
  }, []);
  useEffect(() => {
    api.senaryo(view.info.id).then(setScript).catch(() => setScript(null));
  }, [view.info.id, view.info.current_version]);

  if (!cfg) {
    return (
      <VStack padding={4}>
        <Text color="secondary">Yükleniyor…</Text>
      </VStack>
    );
  }

  return (
    <VStack gap={4} padding={4}>
      <VStack gap={3}>
        <Heading level={4}>Nasıl bir video olsun?</Heading>
        <HStack gap={1} wrap="wrap">
          {Object.entries(cfg.style_presets || {}).map(([name, text]) => (
            <ToggleButton key={name} label={name} size="sm" isPressed={style === text} onPressedChange={() => setStyle(text)} />
          ))}
        </HStack>
        <TextArea label="Talimat" isLabelHidden rows={4} value={style} onChange={setStyle} placeholder="Nasıl bir video istiyorsun? Ton, tempo, görsel dil…" />
        <Button label="Baştan kurgula" width="100%" isDisabled={busy} onClick={() => runJob(api.direct(view.info.id, style.trim() || null))} />
        <Text type="supporting" color="secondary">
          10-20 dk sürer
        </Text>
      </VStack>

      {script && (script.script || script.profile?.llm) && (
        <>
          <Divider />
          <ScriptView s={script} />
        </>
      )}

    </VStack>
  );
}
