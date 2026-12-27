import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { FileInput } from "@astryxdesign/core/FileInput";
import { TextArea } from "@astryxdesign/core/TextArea";
import { useState } from "react";
import { api } from "../api";

const PRESETS = [
  { id: "shorts", label: "Shorts", hint: "En iyi bölüm, 60 sn", wide: false },
  { id: "dikey", label: "Dikey", hint: "Videonun tamamı, telefon için", wide: false },
  { id: "youtube", label: "YouTube", hint: "Videonun tamamı, yatay", wide: true },
];

/** Yeni video ekranı: video, biçim, istek ve başlat. `waiting` doluysa başka bir iş sürüyordur. */
export function NewVideo({
  waiting,
  offline,
  onCreated,
}: {
  waiting: boolean;
  offline: boolean;
  onCreated: (id: string, job: Promise<{ id: string }>) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [preset, setPreset] = useState("shorts");
  const [smart, setSmart] = useState(true);
  const [instruction, setInstruction] = useState("");
  const [uploading, setUploading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async () => {
    if (!file) return;
    setUploading(true);
    setErr(null);
    const fd = new FormData();
    fd.append("file", file);
    fd.append("preset", preset);
    fd.append("smart", String(smart));
    if (smart && instruction.trim()) fd.append("instruction", instruction.trim());
    try {
      const r = await api.create(fd);
      onCreated(r.project.id, Promise.resolve(r.job));
    } catch (e: any) {
      setErr(e.message);
      setUploading(false);
    }
  };

  return (
    <div className="new">
      <h1 className="t-title">yeni video</h1>
      {offline && <Banner status="error" title="Sunucuya ulaşılamıyor" description="Uygulamayı kapatıp yeniden aç." />}
      <div className="new-drop">
        <FileInput
          label="Video"
          isLabelHidden
          mode="dropzone"
          accept="video/*"
          placeholder="Videoyu buraya sürükle veya seç"
          value={file}
          onChange={(f) => setFile(Array.isArray(f) ? (f[0] ?? null) : f)}
        />
      </div>
      {file && (
        <>
          <div className="formats" role="radiogroup" aria-label="Biçim">
            {PRESETS.map((p) => (
              <label key={p.id} className="format">
                <input type="radio" name="preset" value={p.id} checked={preset === p.id} onChange={() => setPreset(p.id)} />
                <span className="shape" data-wide={p.wide || undefined} aria-hidden="true" />
                <span>
                  <b>{p.label}</b>
                  <small>{p.hint}</small>
                </span>
              </label>
            ))}
          </div>
          <CheckboxInput label="Animasyon, görsel ve müzik de ekle" value={smart} onChange={setSmart} />
          {smart && (
            <TextArea label="Nasıl bir video olsun? (isteğe bağlı)" rows={2} placeholder="Enerjik, eğitici…" value={instruction} onChange={setInstruction} />
          )}
          <Button
            label={uploading ? "Yükleniyor…" : waiting ? "Önce süren iş bitmeli" : "Kurguya başla"}
            variant="primary"
            width="100%"
            isLoading={uploading}
            isDisabled={waiting || offline}
            onClick={submit}
          />
        </>
      )}
      {err && <Banner status="error" title="Video yüklenemedi" description={err} />}
    </div>
  );
}
