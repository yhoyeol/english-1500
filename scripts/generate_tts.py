#!/usr/bin/env python3
"""GitHub Actions TTS 생성 스크립트.

날짜별 {date}_audio.json 마다 audio/{date}/ 아래에 만든다:
- NN.mp3            영어+한국어 5쌍 (기존)
- en/NN.mp3         영어 문장 1회. 플레이어가 '영어만' 모드에서 5번 반복 재생한다.
- dialogue/NN.mp3   {date}.md '오늘의 미니 챌린지' 대화 한 줄씩. 화자마다 다른 목소리.
- dialogue.json     대화 줄·화자·목소리 목록. 플레이어가 읽어 대화 섹션을 그린다.
en/·dialogue 는 플레이어 페이지({date}_player.html)가 있는 날짜만 만든다.
"""
import asyncio
import json
import re
import sys
from pathlib import Path

import edge_tts
from pydub import AudioSegment

REPO_ROOT = Path(__file__).resolve().parent.parent
AUDIO_DIR = REPO_ROOT / "audio"
TMP_DIR = Path("/tmp/tts_temp")

SHORT_GAP_MS = 280
PAIR_GAP_MS = 600

# 미니 챌린지 대화: 화자가 처음 나오는 순서대로 목소리를 배정한다 (A → Aria, B → Guy …).
DIALOGUE_VOICES = [
    ("en-US-AriaNeural", "Aria (여)"),
    ("en-US-GuyNeural", "Guy (남)"),
    ("en-US-JennyNeural", "Jenny (여)"),
]
MINI_SECTION_RE = re.compile(r"미니 챌린지[^\n]*\n(.*?)(?=\n\s*📝|\n\s*🔥|\n━|\Z)", re.S)
SPEAKER_RE = re.compile(r"^[*_]*([A-Za-z][A-Za-z .'&-]{0,24}?)[*_]*\s*[:：](?!//)\s*(.+)$")
NOT_SPEAKERS = {"note", "notes", "tip", "tips", "hint", "example", "key", "point",
                "challenge", "mission", "http", "https"}


async def synth(text, voice, rate, out_path):
    """edge-tts로 out_path에 저장. 일시적 오류는 최대 3번까지 다시 시도한다."""
    out_path = Path(out_path)
    tmp = out_path.with_name(out_path.name + ".part")
    last = None
    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, voice, rate=rate).save(str(tmp))
            if tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(out_path)
                return
            last = RuntimeError("빈 오디오")
        except Exception as e:  # 네트워크 끊김·요청 제한 등
            last = e
        if attempt < 2:
            await asyncio.sleep(2 + 3 * attempt)
    tmp.unlink(missing_ok=True)
    raise RuntimeError(f"TTS 실패 ({voice}, {text[:40]!r}): {last}")


def clean_dialogue_text(text):
    text = re.sub(r"[*_`]", "", text)  # 마크다운 강조 기호
    text = re.sub(r"\s*[(（][^)）]*[가-힣][^)）]*[)）]\s*$", "", text)  # 끝에 붙은 한국어 해석
    text = text.strip()
    if len(text) >= 2 and text[0] in "\"“" and text[-1] in "\"”":
        text = text[1:-1].strip()
    return re.sub(r"\s+", " ", text)


def parse_mini_challenge(md_text):
    """md '오늘의 미니 챌린지'에서 (핵심 문장, [{speaker, en}, ...])을 뽑는다."""
    m = MINI_SECTION_RE.search(md_text)
    if not m:
        return None, []
    key, lines = None, []
    for raw in m.group(1).splitlines():
        s = re.sub(r"^(?:>\s*)+", "", raw.strip())
        s = re.sub(r"^[-*•]\s+", "", s).strip()
        if not s:
            continue
        if s.startswith("핵심"):
            q = re.search(r"[\"“](.+?)[\"”]", s)
            cand = q.group(1) if q else s.split(":", 1)[-1]
            cand = clean_dialogue_text(cand)
            if re.search(r"[A-Za-z]", cand) and not re.search(r"[가-힣]", cand):
                key = cand
            continue
        mm = SPEAKER_RE.match(s)
        if not mm:
            continue
        who = re.sub(r"[*_]", "", mm.group(1)).strip()
        if who.lower() in NOT_SPEAKERS:
            continue
        text = clean_dialogue_text(mm.group(2))
        if text and not re.search(r"[가-힣]", text):
            lines.append({"speaker": who, "en": text})
    return key, lines


async def make_sentence_mp3(sent, voice_en, voice_ko, repeats, rate, out_path):
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    en_path = TMP_DIR / "en.mp3"
    ko_path = TMP_DIR / "ko.mp3"
    await synth(sent["en"], voice_en, rate, en_path)
    await synth(sent["ko"], voice_ko, rate, ko_path)
    en_clip = AudioSegment.from_mp3(str(en_path))
    ko_clip = AudioSegment.from_mp3(str(ko_path))
    silence_short = AudioSegment.silent(duration=SHORT_GAP_MS)
    silence_pair = AudioSegment.silent(duration=PAIR_GAP_MS)
    final = AudioSegment.silent(duration=200)
    for r in range(repeats):
        final += en_clip + silence_short + ko_clip
        if r < repeats - 1:
            final += silence_pair
    final.export(str(out_path), format="mp3", bitrate="64k",
                 tags={"title": sent["en"][:40], "artist": "Daily English"})


async def process_combo(date, combo, sentences, repeats, rate):
    combo_id = combo["id"]
    voice_en = combo["voiceEN"]
    voice_ko = combo["voiceKO"]
    out_dir = AUDIO_DIR / date / combo_id
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"  [{combo_id}] {combo.get('label', '')}: EN={voice_en}, KO={voice_ko}")
    for i, sent in enumerate(sentences, 1):
        out_path = out_dir / f"{i:02d}.mp3"
        if out_path.exists() and out_path.stat().st_size > 0:
            print(f"     [{i}/{len(sentences)}] skip")
            continue
        await make_sentence_mp3(sent, voice_en, voice_ko, repeats, rate, out_path)
        size_kb = round(out_path.stat().st_size / 1024)
        print(f"     [{i}/{len(sentences)}] {out_path.relative_to(REPO_ROOT)} ({size_kb} KB)")


async def process_legacy(date, voice_en, voice_ko, sentences, repeats, rate):
    out_dir = AUDIO_DIR / date
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"  (legacy single voice): EN={voice_en}, KO={voice_ko}")
    for i, sent in enumerate(sentences, 1):
        out_path = out_dir / f"{i:02d}.mp3"
        if out_path.exists() and out_path.stat().st_size > 0:
            print(f"     [{i}/{len(sentences)}] skip")
            continue
        await make_sentence_mp3(sent, voice_en, voice_ko, repeats, rate, out_path)
        size_kb = round(out_path.stat().st_size / 1024)
        print(f"     [{i}/{len(sentences)}] {out_path.relative_to(REPO_ROOT)} ({size_kb} KB)")


async def process_en_only(date, voice_en, sentences, rate):
    """'영어만' 반복용: 문장마다 영어 1회짜리 mp3 (반복과 쉬는 간격은 플레이어가 처리)."""
    out_dir = AUDIO_DIR / date / "en"
    out_dir.mkdir(parents=True, exist_ok=True)
    made = 0
    for i, sent in enumerate(sentences, 1):
        out_path = out_dir / f"{i:02d}.mp3"
        if out_path.exists() and out_path.stat().st_size > 0:
            continue
        await synth(sent["en"], voice_en, rate, out_path)
        made += 1
    print(f"  [영어만] {made}개 생성" if made else "  [영어만] skip")


async def process_dialogue(date, rate):
    """미니 챌린지 대화를 줄마다 화자별 목소리로 만들고 dialogue.json을 쓴다."""
    md_path = REPO_ROOT / f"{date}.md"
    if not md_path.exists():
        return
    key, lines = parse_mini_challenge(md_path.read_text(encoding="utf-8"))
    speakers = list(dict.fromkeys(ln["speaker"] for ln in lines))
    if len(lines) < 2 or len(speakers) > len(DIALOGUE_VOICES):
        print(f"  [대화] 건너뜀 (대화 {len(lines)}줄, 화자 {len(speakers)}명)")
        return
    voice_of = {s: DIALOGUE_VOICES[k] for k, s in enumerate(speakers)}
    manifest = {
        "date": date,
        "source": md_path.name,
        "key": key,
        "rate": rate,
        "speakers": [{"name": s, "voice": voice_of[s][0], "label": voice_of[s][1]} for s in speakers],
        "lines": [{"speaker": ln["speaker"], "en": ln["en"], "file": f"dialogue/{j:02d}.mp3"}
                  for j, ln in enumerate(lines, 1)],
    }
    day_dir = AUDIO_DIR / date
    man_path = day_dir / "dialogue.json"
    done = {}  # 이전에 만든 줄: file -> (speaker, en, voice)
    if man_path.exists():
        try:
            prev = json.loads(man_path.read_text(encoding="utf-8"))
            prev_voice = {s["name"]: s["voice"] for s in prev.get("speakers", [])}
            if prev.get("rate") == rate:
                done = {ln["file"]: (ln["speaker"], ln["en"], prev_voice.get(ln["speaker"]))
                        for ln in prev.get("lines", [])}
        except Exception:
            done = {}
    (day_dir / "dialogue").mkdir(parents=True, exist_ok=True)
    made = 0
    for ln in manifest["lines"]:
        voice = voice_of[ln["speaker"]][0]
        path = day_dir / ln["file"]
        if done.get(ln["file"]) == (ln["speaker"], ln["en"], voice) and path.exists() and path.stat().st_size > 0:
            continue
        await synth(ln["en"], voice, rate, path)
        made += 1
    keep = {Path(ln["file"]).name for ln in manifest["lines"]}
    for f in (day_dir / "dialogue").glob("*.mp3"):
        if f.name not in keep:
            f.unlink()
    text = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    if not man_path.exists() or man_path.read_text(encoding="utf-8") != text:
        man_path.write_text(text, encoding="utf-8")
    voices = ", ".join(f"{s}={voice_of[s][0]}" for s in speakers)
    print(f"  [대화] {len(lines)}줄 · {voices} · " + (f"{made}개 생성" if made else "skip"))


async def process_one(json_path):
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    date = data["date"]
    rate = data.get("rate", "-5%")
    repeats = int(data.get("repeats", 5))
    sentences = data["sentences"]
    print(f"\n== {date} ({len(sentences)} sentences, repeats={repeats}, rate={rate}) ==")
    if "voiceCombos" in data and data["voiceCombos"]:
        for combo in data["voiceCombos"]:
            await process_combo(date, combo, sentences, repeats, rate)
    else:
        voice_en = data.get("voiceEN", "en-US-AriaNeural")
        voice_ko = data.get("voiceKO", "ko-KR-SunHiNeural")
        await process_legacy(date, voice_en, voice_ko, sentences, repeats, rate)

    if not (REPO_ROOT / f"{date}_player.html").exists():
        return
    en_voice = data.get("voiceEN") or (data.get("voiceCombos") or [{}])[0].get("voiceEN") or "en-US-AriaNeural"
    try:
        await process_en_only(date, en_voice, sentences, rate)
    except Exception as e:
        print(f"ERROR [영어만] {date}: {e}", file=sys.stderr)
    try:
        await process_dialogue(date, rate)
    except Exception as e:
        print(f"ERROR [대화] {date}: {e}", file=sys.stderr)


async def main():
    json_files = sorted(REPO_ROOT.glob("*_audio.json"))
    print(f"Found {len(json_files)} audio metadata files")
    if not json_files:
        print("Nothing to do.")
        return
    for j in json_files:
        try:
            await process_one(j)
        except Exception as e:
            print(f"ERROR processing {j.name}: {e}", file=sys.stderr)
            continue
    if TMP_DIR.exists():
        for f in TMP_DIR.glob("*.mp3"):
            try: f.unlink()
            except Exception: pass


if __name__ == "__main__":
    asyncio.run(main())
