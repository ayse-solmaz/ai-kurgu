"""Kurgu geliştirilirken arkada testleri döndürür: kod değişince birim testler ve kırpma puanı yeniden çalışır.

  uv run python scripts/watch_quality.py          # sürekli izle (Ctrl+C ile durur)
  uv run python scripts/watch_quality.py --once   # bir kez çalıştır, hata varsa 1 ile çık

Ses ya da dil modeli yüklemez; kurgu ya da render sürerken de çalışabilir. Sonuçlar eval/watch.log dosyasına eklenir.
"""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WATCH = [("src/kurgu", "*.py"), ("tests", "*.py"), ("scripts", "cut_*.json"), ("scripts", "eval_cuts.py")]
JOBS = {"testler": ["-m", "pytest", "-q", "--tb=line", "-p", "no:cacheprovider"],
        "kırpma": ["scripts/eval_cuts.py", "--check", "--stage", "rules"]}


def stamp() -> dict[str, float]:
    out = {}
    for folder, pattern in WATCH:
        for f in (ROOT / folder).rglob(pattern):
            try:
                out[str(f.relative_to(ROOT))] = f.stat().st_mtime
            except OSError:  # o anda yazılıyor / siliniyor
                pass
    return out


def run(changed: list[str]) -> bool:
    low = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)  # kurguyu yavaşlatmasın
    ok, lines = True, []
    for name, args in JOBS.items():
        r = subprocess.run([sys.executable, "-X", "utf8", *args], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", creationflags=low)
        ok &= r.returncode == 0
        text = (r.stdout + r.stderr).strip().splitlines()
        lines.append(f"  {'TAMAM' if r.returncode == 0 else 'HATA '} {name}: {text[-1] if text else 'çıktı yok'}")
        if r.returncode:
            lines += ["      " + t[:300] for t in text[-12:-1]]
    entry = f"{time.strftime('%H:%M:%S')} {'YEŞİL' if ok else 'KIRMIZI'}  {', '.join(changed[:4])}\n" + "\n".join(lines)
    print(entry, flush=True)
    (ROOT / "eval").mkdir(exist_ok=True)
    with open(ROOT / "eval" / "watch.log", "a", encoding="utf-8") as f:
        f.write(entry + "\n")
    return ok


def main() -> None:
    if "--once" in sys.argv:
        sys.exit(0 if run(["elle"]) else 1)
    seen: dict[str, float] = {}
    while True:
        now = stamp()
        if now != seen:
            time.sleep(3)  # art arda kayıtlar bitsin
            if (settled := stamp()) == now:
                changed = [k for k in now if seen.get(k) != now[k]] if seen else ["başlangıç"]
                seen = settled
                run(changed)
        time.sleep(2)


if __name__ == "__main__":
    main()
