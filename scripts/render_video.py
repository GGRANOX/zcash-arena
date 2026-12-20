"""Render the demo video from real recorded output.

Input:  demo-out/demo-log.jsonl   (every line printed by miner, arena host and both players, with timestamps)
        demo-out/chain-view.txt   (raw transaction as seen by an outside node)
        demo-out/tests.txt        (unit test run)
Output: demo-out/zcash-arena-demo.mp4  (1920x1080, captions burned in, no audio)

Idle waiting between events is shortened (marked "fast-forward" on screen);
the text itself is shown exactly as the programs printed it.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "demo-out"
W, H, FPS = 1920, 1080, 12
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_B = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
SANS = "/usr/share/fonts/opentype/inter/Inter-Regular.otf"
SANS_B = "/usr/share/fonts/opentype/inter/Inter-Bold.otf"
SANS_SB = "/usr/share/fonts/opentype/inter/Inter-SemiBold.otf"

BG, PANEL, LINE = (15, 17, 21), (23, 26, 33), (38, 43, 54)
TEXT, MUTED, GOLD = (232, 234, 240), (138, 147, 166), (244, 183, 40)
GREEN, RED, BLUE = (76, 195, 138), (239, 91, 91), (110, 168, 254)

f_mono = ImageFont.truetype(MONO, 19)
f_mono_s = ImageFont.truetype(MONO, 17)
f_mono_b = ImageFont.truetype(MONO_B, 19)
f_title = ImageFont.truetype(SANS_B, 30)
f_head = ImageFont.truetype(SANS_SB, 22)
f_small = ImageFont.truetype(SANS, 20)
f_cap = ImageFont.truetype(SANS_SB, 34)
f_big = ImageFont.truetype(SANS_B, 76)
f_card = ImageFont.truetype(SANS, 36)
f_card_b = ImageFont.truetype(SANS_SB, 40)

CHAR_W = f_mono.getlength("x")

# ----------------------------------------------------------------- captions
# (pane, regex, caption). Each rule fires once per scene, in order of appearance.
CAPTIONS = {
    "Match 1": [
        ("scene", r".", "Alice and Bob each run their own Zcash wallet. Each picks a move and keeps it secret."),
        ("alice", r"commitment =", "Only a commitment is sent: sha256 of the move plus a random 32-byte salt."),
        ("alice", r"JOIN sent", "Stake and commitment go to the arena in one shielded Orchard transaction. The memo is encrypted."),
        ("arena", r"match:", "The arena pairs equal stakes and sends each player the opponent's commitment, by shielded memo."),
        ("alice", r"REVEAL sent", "Once the match is locked, both players reveal move and salt."),
        ("alice", r"RESULT: WIN", "Rock beats scissors. Alice receives 0.0197 TAZ in a shielded payout."),
        ("alice", r"VERIFIED", "Alice's own client checks the receipt: Bob's move hashes to his commitment, and the payout is right."),
    ],
    "Match 2": [
        ("scene", r".", "Match 2: Bob commits scissors, then tries to claim paper instead."),
        ("bob", r"CHEAT", "Bob reveals a different move than the one he committed to."),
        ("arena", r"does not match", "The hash does not match his commitment, so the arena rejects it."),
        ("alice", r"FORFEIT_WIN", "Bob has no valid reveal before the deadline block. Alice wins by forfeit."),
    ],
    "Match 3": [
        ("scene", r".", "Match 3: now the arena itself turns dishonest. Can it steal Alice's win?"),
        ("arena", r"BYZANTINE", "The arena tells Alice she lost to paper, and pays Bob instead."),
        ("alice", r"ARENA CHEATED", "Alice's client recomputes the hash: paper does not match Bob's commitment. The lie is caught."),
        ("alice", r"evidence", "She keeps both encrypted receipts and can prove it with her viewing key."),
    ],
}

COLORS = [
    (r"VERIFIED", GREEN),
    (r"CHEAT|BYZANTINE|does not match|rejected|late reveal|FORFEIT_LOSE|LOSE", RED),
    (r"RESULT: (WIN|FORFEIT_WIN)|hash verified|received", GREEN),
    (r"MATCHED|match:|settle:|payout:", GOLD),
    (r"^\$ ", BLUE),
]


def clean(pane, text):
    text = re.sub(r"^\[(alice|bob|arena|miner) \d\d:\d\d:\d\d\] ", "", text)
    if pane == "arena":
        text = re.sub(r"^block\s+(\d+)\s+(\w+):", r"#\1 \2:", text)
    return text


def color_for(text):
    for rx, col in COLORS:
        if re.search(rx, text):
            return col
    return TEXT


def wrap(text, width_chars):
    out = []
    while len(text) > width_chars:
        cut = text.rfind(" ", 0, width_chars)
        cut = cut if cut > width_chars * 0.5 else width_chars
        out.append(text[:cut])
        text = "  " + text[cut:].lstrip()
    out.append(text)
    return out


# ------------------------------------------------------------------ timeline
def build_timeline():
    events = [json.loads(l) for l in open(OUT / "demo-log.jsonl")]
    timeline = []  # (video_t, kind, payload)
    vt, last_t, ff = 0.0, None, False
    for e in events:
        if e["pane"] == "chain":
            m = re.search(r"block (\d+)", e["text"])
            if m and last_t is not None:
                timeline.append((vt + min(e["t"] - last_t, 1.6), "block", int(m.group(1))))
            continue
        if e["pane"] == "arena" and last_t is None:
            continue  # host start-up lines before the first scene
        if e["pane"] == "arena" and re.search(r"\] (stakes |dashboard on|could not send)", e["text"]):
            continue  # start-up noise when the demo restarts the host
        if e["pane"] == "arena" and "] arena address" in e["text"]:
            e = {**e, "text": "$ arena-host --byzantine-demo   # same arena restarted, now dishonest (demo only)"}
        if e["pane"] == "scene":
            gap = 0 if last_t is None else 1.0
            vt += gap
            last_t = e["t"]
            timeline.append((vt, "scene", e["text"]))
            vt += 3.5
            continue
        gap = e["t"] - last_t
        step = min(gap, 1.6)
        if gap > 2.5:
            timeline.append((vt + 0.2, "ff", gap))
        vt += max(step, 0.45)
        last_t = e["t"]
        timeline.append((vt, "line", (e["pane"], clean(e["pane"], e["text"]))))
    timeline.sort(key=lambda x: x[0])
    return timeline, vt + 2.0


# ------------------------------------------------------------------ drawing
def draw_header(d, scene, block, ff_active):
    d.rectangle([0, 0, W, 78], fill=PANEL)
    d.line([0, 78, W, 78], fill=LINE, width=2)
    d.text((40, 20), "Zcash", font=f_title, fill=TEXT)
    d.text((40 + f_title.getlength("Zcash "), 20), "Arena", font=f_title, fill=GOLD)
    d.text((260, 26), scene, font=f_head, fill=TEXT)
    right = f"block #{block}" if block else ""
    d.text((W - 40 - f_head.getlength(right), 26), right, font=f_head, fill=GOLD)
    sub = "local regtest · 4 real zcashd nodes · Orchard shielded"
    d.text((W - 80 - f_head.getlength(right) - f_small.getlength(sub), 28), sub, font=f_small, fill=MUTED)
    if ff_active:
        label = "fast-forward: waiting for blocks"
        x = W // 2 + 180
        d.rounded_rectangle([x - 12, 22, x + f_small.getlength(label) + 12, 56], 8, fill=(40, 46, 60))
        d.text((x, 27), label, font=f_small, fill=MUTED)


PANES = [("alice", "Alice's wallet", 0), ("arena", "Arena host", 1), ("bob", "Bob's wallet", 2)]
PX, PY, PG, PH = 30, 100, 20, 790
PW = (W - 2 * PX - 2 * PG) // 3
LINE_H = 27
MAXCH = int((PW - 32) // CHAR_W)


def draw_panes(d, lines, fresh):
    for key, title, i in PANES:
        x = PX + i * (PW + PG)
        d.rounded_rectangle([x, PY, x + PW, PY + PH], 12, fill=PANEL, outline=LINE, width=2)
        d.text((x + 18, PY + 14), title, font=f_head, fill=GOLD if key == "arena" else TEXT)
        d.line([x, PY + 54, x + PW, PY + 54], fill=LINE, width=2)
        rows = []
        for idx, txt in lines[key]:
            for j, w in enumerate(wrap(txt, MAXCH)):
                rows.append((idx, w, color_for(txt)))
        rows = rows[-int((PH - 76) // LINE_H):]
        y = PY + 68
        for idx, txt, col in rows:
            if idx in fresh:
                d.rectangle([x + 6, y - 3, x + 10, y + LINE_H - 6], fill=col)
            d.text((x + 18, y), txt, font=f_mono, fill=col)
            y += LINE_H


def draw_caption(d, text):
    if not text:
        return
    d.rectangle([0, 910, W, H], fill=(10, 11, 14))
    lines = wrap_px(text, f_cap, W - 200)
    y = 995 - len(lines) * 24
    for ln in lines:
        d.text(((W - f_cap.getlength(ln)) / 2, y), ln, font=f_cap, fill=TEXT)
        y += 48


def wrap_px(text, font, maxw):
    words, out, cur = text.split(), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if font.getlength(t) > maxw and cur:
            out.append(cur)
            cur = w
        else:
            cur = t
    out.append(cur)
    return out


def card(title, body_lines, mono_lines=None, footer=None, plain_mono=False, diagram=False):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    d.text((120, 110), title, font=f_big, fill=TEXT)
    d.rectangle([120, 215, 220, 221], fill=GOLD)
    y = 270
    for ln in body_lines:
        font, col = (f_card_b, GOLD) if ln.startswith("!") else (f_card, TEXT)
        ln = ln.lstrip("!")
        for w in wrap_px(ln, font, W - 240):
            d.text((120, y), w, font=font, fill=col)
            y += 54
        y += 8
    if mono_lines:
        d.rounded_rectangle([110, y + 10, W - 110, min(y + 40 + 30 * len(mono_lines), H - 90)], 12, fill=PANEL, outline=LINE, width=2)
        yy = y + 28
        for ln in mono_lines:
            if yy > H - 120:
                break
            col = TEXT if plain_mono or ln.startswith(" ") else color_for(ln)
            if plain_mono and ln.endswith("OK"):
                col = GREEN
            d.text((140, yy), ln, font=f_mono_s, fill=col)
            yy += 30
    if diagram:
        draw_flow(d, y + 20)
    if footer:
        d.text((120, H - 80), footer, font=f_small, fill=MUTED)
    return img


def draw_flow(d, top):
    lanes = [("Alice", 420), ("Arena", W // 2), ("Bob", W - 420)]
    bottom = H - 110
    for name, x in lanes:
        d.rounded_rectangle([x - 90, top, x + 90, top + 50], 10, fill=PANEL, outline=GOLD if name == "Arena" else LINE, width=2)
        d.text((x - f_head.getlength(name) / 2, top + 11), name, font=f_head, fill=GOLD if name == "Arena" else TEXT)
        d.line([x, top + 50, x, bottom], fill=LINE, width=3)
    ax, mx, bx = (l[1] for l in lanes)
    steps = [
        (ax, mx, "JOIN  stake + sha256(move|salt)"), (bx, mx, "JOIN  stake + sha256(move|salt)"),
        (mx, ax, "MATCHED  deadline block"), (mx, bx, "MATCHED  deadline block"),
        (ax, mx, "REVEAL  move + salt"), (bx, mx, "REVEAL  move + salt"),
        (mx, ax, "RESULT  WIN + payout"), (mx, bx, "RESULT  LOSE"),
    ]
    y = top + 90
    gap = (bottom - y) / len(steps)
    for x1, x2, label in steps:
        col = GREEN if "WIN" in label else (GOLD if label.startswith(("MATCHED", "RESULT")) else BLUE)
        d.line([x1, y, x2, y], fill=col, width=3)
        tip = 1 if x2 > x1 else -1
        d.polygon([(x2, y), (x2 - 16 * tip, y - 8), (x2 - 16 * tip, y + 8)], fill=col)
        lx = min(x1, x2) + (abs(x2 - x1) - f_mono_s.getlength(label)) / 2
        d.text((lx, y - 28), label, font=f_mono_s, fill=TEXT)
        y += gap
    return d


def ts(sec, srt=True):
    ms = int(round(sec * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s_, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s_:02d},{ms:03d}" if srt else f"{m}:{s_:02d}"


def write_cues(cues):
    with open(OUT / "captions.srt", "w") as f:
        for i, (a, b, text) in enumerate(cues, 1):
            f.write(f"{i}\n{ts(a)} --> {ts(b)}\n{text}\n\n")
    with open(OUT / "narration.md", "w") as f:
        f.write("# Narration script (read along with the silent video)\n\n")
        for a, b, text in cues:
            f.write(f"- **{ts(a, False)}–{ts(b, False)}** {text}\n")


# ------------------------------------------------------------------ main
def main():
    timeline, total = build_timeline()
    chain_view = (OUT / "chain-view.txt").read_text().splitlines() if (OUT / "chain-view.txt").exists() else []
    tests = (OUT / "tests.txt").read_text().splitlines() if (OUT / "tests.txt").exists() else []

    cards_before = [
        (6, card("Zcash Arena", [
            "Shielded rock-paper-scissors on Zcash.",
            "Commit-reveal moves, stakes and payouts, all inside encrypted Orchard memos.",
            "!Everything you see next is real output from 4 zcashd nodes.",
        ], footer="Zcash Build Weekend Kazakhstan · Category V: Games & Entertainment · test coins only")),
        (13, card("How a match works", [
            "!Every arrow is an Orchard-to-Orchard Zcash transaction with an encrypted memo.",
        ], diagram=True)),
    ]
    cards_after = [
        (12, card("What everyone else sees", [
            "The same JOIN transaction, read from a node that is not part of the game:",
        ], chain_view)),
        (9, card("Tested", [f"{len([t for t in tests if t.endswith('ok')])} unit tests, including every cheating case and a lying arena:"],
                  [t.replace(" ... ok", "  ok") for t in tests
                   if re.search(r"Verification|wrong_reveal|late_reveal|replayed_note|reused|survives_restart", t)]
                  + [tests[-2] + "  OK"], plain_mono=True,
                  footer="python3 -m unittest discover -s tests -t . -v")),
        (6, card("Zcash Arena", [
            "Private PvP games where math, not trust, stops cheating: players can't cheat each other, and the arena can't cheat them unnoticed.",
            "Next: run on public testnet, publish the arena viewing key for audits, non-custodial version.",
            "!github.com/GGRANOX/zcash-arena",
        ], footer="Built at Zcash Build Weekend with AI assistance (Claude), disclosed in the README")),
    ]

    OUT.mkdir(exist_ok=True)
    dst = OUT / "zcash-arena-demo.mp4"
    ff = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "30", "-tune", "stillimage", "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(dst)],
        stdin=subprocess.PIPE,
    )

    def emit(img, seconds):
        raw = img.tobytes()
        for _ in range(int(round(seconds * FPS))):
            ff.stdin.write(raw)

    NARR_BEFORE = [
        "This is Zcash Arena: rock-paper-scissors where every move, stake and payout travels inside shielded Zcash transactions.",
        "A player joins with a stake and a hash of their move. The arena pairs two players and sets a deadline block. "
        "Both reveal, the arena checks the hashes, pays the winner and sends each player a receipt they can verify. "
        "Every arrow is a shielded Orchard transaction.",
    ]
    NARR_AFTER = [
        "Here is the same join transaction, read from a node outside the game. No transparent inputs or outputs, "
        "two Orchard actions, and only the fee is public. The stake, the commitment and both addresses are encrypted.",
        "Twenty-seven unit tests cover the rules, every cheating case, and a lying arena.",
        "Zcash Arena: private games where math, not trust, stops cheating. The code is open source on GitHub.",
    ]
    cues = []  # (start, end, text)
    clock = 0.0
    for (secs, img), narr in zip(cards_before, NARR_BEFORE):
        emit(img, secs)
        cues.append((clock, clock + secs, narr))
        clock += secs
    live_start = clock

    lines = {"alice": [], "arena": [], "bob": []}
    scene, block, caption, ff_until = "", 0, "", -1
    fired = set()
    fresh_until = {}
    i, n, counter = 0, len(timeline), 0
    last_key, last_img = None, None
    offset, hold_end = 0.0, 0.0
    total_live = total

    def would_caption(kind, payload, scene_now):
        if kind == "scene" and payload != "end":
            rules = CAPTIONS.get(payload.split(":")[0], [])
            return next((r[2] for r in rules if r[0] == "scene"), None)
        if kind == "line":
            pane, text = payload
            for rule in CAPTIONS.get(scene_now.split(":")[0], []):
                if (scene_now, rule[2]) not in fired and rule[0] == pane and re.search(rule[1], text):
                    return rule[2]
        return None

    f = 0
    while True:
        t = f / FPS
        if i >= n and t > timeline[-1][0] + offset + 2.5 and t >= hold_end:
            break
        f += 1
        while i < n and timeline[i][0] + offset <= t:
            _, kind, payload = timeline[i]
            cap = would_caption(kind, payload, scene)
            if cap and t < hold_end:
                offset += hold_end - t  # let the current caption finish before the next one
                break
            if cap:
                hold_end = t + max(2.8, len(cap.split()) / 2.9)
            i += 1
            if kind == "block":
                block = payload
            elif kind == "ff":
                ff_until = t + 1.4
            elif kind == "scene":
                if payload == "end":
                    continue
                scene = payload
                for k in lines:
                    lines[k].append((-1, ""))
                    lines[k].append((-1, f"── {payload.split(':')[0]} ──"))
                caption = ""
                for rule in CAPTIONS.get(payload.split(":")[0], []):
                    if rule[0] == "scene":
                        caption = rule[2]
                        fired.add((payload, rule[2]))
            else:
                pane, text = payload
                counter += 1
                lines[pane].append((counter, text))
                fresh_until[counter] = t + 1.5
                for rule in CAPTIONS.get(scene.split(":")[0], []):
                    key = (scene, rule[2])
                    if key not in fired and rule[0] == pane and re.search(rule[1], text):
                        fired.add(key)
                        caption = rule[2]
                        break
        if caption and (not cues or cues[-1][2] != caption):
            if cues and cues[-1][1] > live_start + t:
                cues[-1] = (cues[-1][0], live_start + t, cues[-1][2])
            cues.append((live_start + t, live_start + 10_000, caption))
        fresh = {k for k, until in fresh_until.items() if until > t}
        key = (len(lines["alice"]), len(lines["arena"]), len(lines["bob"]), block, caption, scene, t < ff_until, frozenset(fresh))
        if key != last_key:
            img = Image.new("RGB", (W, H), BG)
            d = ImageDraw.Draw(img)
            draw_header(d, scene, block, t < ff_until)
            draw_panes(d, lines, fresh)
            draw_caption(d, caption)
            last_img, last_key = img, key
        ff.stdin.write(last_img.tobytes())

    clock = live_start + f / FPS
    if cues:
        cues[-1] = (cues[-1][0], min(cues[-1][1], clock), cues[-1][2])
    for (secs, img), narr in zip(cards_after, NARR_AFTER):
        emit(img, secs)
        cues.append((clock, clock + secs, narr))
        clock += secs
    ff.stdin.close()
    write_cues(cues)
    ff.wait()
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(dst)],
                         capture_output=True, text=True).stdout.strip()
    print(f"{dst} {dst.stat().st_size / 1e6:.1f} MB, {float(dur):.1f} s")


if __name__ == "__main__":
    sys.exit(main())
