# How fishing works in Fisch (research notes)

Collected from player guides and macro setup guides (2024–2026), plus corrections
from you (marked **✔ confirmed**). Anything marked **?** isn't confirmed yet.

## The loop

1. **Equip the rod** (hotbar). Stand at the water facing open water (docks/pier;
   casting from the beach or while swimming reportedly gets no bites).
2. **Cast:** hold left click. A power bar **goes up and down repeatedly until you
   let go** (✔ confirmed). Releasing in the **green zone at the top** gives a
   **PERFECT!** cast (more distance, better fish). Clicking elsewhere cancels the cast.
   - What it looks like (✔ confirmed + measured): a thin vertical tube **right of the
     avatar**, black outline on both sides, small **green cap** on top. The **white
     part** rises from the bottom to the top, falls back to the bottom, and repeats.
   - After letting go it **flashes green** (good, near the top) or turns
     **red/pink** (bad, near the bottom), and "PERFECT!" can show above the avatar.
   - Unlike the shake and reel UI, it **scales with camera zoom** and moves with the
     avatar, so ReelTime finds it by shape each cast, not at a fixed spot.
   - **PERFECT only changes cast distance**, not luck or which fish you get (Luck is
     its own stat). Some rod passives do trigger on PERFECT casts (e.g. Destiny Rod
     stuns the fish). So ReelTime casts with a plain fixed hold by default; aiming for
     PERFECT is an opt-in setting.
3. **Wait for the bite:** the bobber sits in the water. The wait varies from cast to cast.
4. **Shake (not always!):** round **SHAKE** buttons appear one after another in
   random spots (middle, left, bottom-left…). Each one must be clicked. After enough
   of them, the reel bar appears. **How many depends on lure speed** (rod + bait),
   and at **100% lure speed there's no shake at all**: it goes straight to the reel
   minigame (✔ confirmed). So after the bite, the macro must check which one shows up.
   **?** What happens if one is missed.
   - ReelTime uses **navigation** only: with Roblox's **UI Navigation Toggle** enabled
     (key is `\` or `#`, set in Roblox settings), Enter selects SHAKE. Other buttons
     (e.g. a boat's "Sit") can steal the highlight. Clicking the buttons was dropped:
     they're see-through (the background shows through) and text can cover them.
5. **Reel minigame:** a long dark track with **your white bar** on it and a
   **fish icon** that moves around. Holding click moves the white bar right;
   releasing lets it drift left. A thin **progress line** under the track fills
   while the fish is inside your bar and drains while it's outside.
   - Full progress → catch. Empty progress → **"It got away.."**.
   - Rod stats change it: **Control** (white bar size, presumably), **Resilience**
     (how fast progress drains, presumably). Some rods **recolor the minigame**, so
     macros keep a profile per rod.
6. **After the catch:** a message near the bottom ("You just caught a … at …kg!"),
   maybe Bestiary/XP/"Extra Find!" lines. The fish goes to the hotbar.
   **No re-equip needed**: just cast again (✔ confirmed).

## Settings that existing macros rely on

- Roblox **UI Navigation Toggle** on, key matching the macro (Navigation shake). Yours is `\` (✔ confirmed, matches the default).
- Fisch **Camera Mode** on: hides HUD clutter so the screen reads reliably.
- Zoomed in and looking down at the water, lower graphics.
- **Higher Brightness**, **Higher Saturation** and **Wind Shake** off: they break
  reel-bar color detection (in macros with hard-coded colors).

### Your settings (✔ confirmed)

| Setting | Yours | What it means for ReelTime |
|---|---|---|
| Brightness / Saturation | maxed | Fine: we calibrate on *your* colors. Keep them the same from now on, or recalibrate after changing. |
| Wind Shake | off | Good: the reel bar stays put. |
| Camera Mode | on while macroing | Take calibration snaps with it **on**, so colors and layout match real runs. |

## What ReelTime does wrong today, and the fix

| Stage | Now | Should be |
|---|---|---|
| Cast | holds a fixed 0.95 s | ✔ done: fixed hold by default, optional PERFECT aim for rod passives |
| Bite wait | lumped into shake | ✔ done: waits for **either** a SHAKE **or** the reel bar |
| Shake | spams Enter blindly for up to 35 s | ✔ done: SHAKE found by its blue ring (40/40 screenshots), Enter only while one is up |
| Reel | you do it by hand | ✔ built: auto-reel follows the fish line with hold/release (tuned in a simulator, live test pending) |
| End | timer | ✔ done: reel bar gone → cast again. Caught or got away doesn't matter (✔ confirmed) |

Sources: allthings.how (how to fish; V13 and V13-4 macro guides), robloxden.com
(how to fish), gamertweak.com (fish without shake).

## Calibration (2026-12-15, 40 screenshots, Sober window 1366×738, Camera Mode off)

- **SHAKE button:** see-through disc (navy over water, grey-green over land) with a
  bright light-blue ring (~(90–135, 150–240, 255)). Found as a ring-colored circle
  that's empty inside and outside. Pops in with a slight size animation.
- **Reel bar:** dark track ≈ (36,42,40), ~40% of the window wide, bottom middle;
  slides up into place when it appears. Your bar is white (241), fades through grey,
  and turns brown (82,69,56) → red (84,40,40) while the fish is outside it. The fish
  is a thin slate-blue line (67,75,91). The progress line sits just below the track.
- **Hotbar** (Camera Mode off) is also a long dark strip; the reel finder tells them
  apart by the track's simple "dark | bar | dark" layout.

## Auto-reel (how it works)

1. When the reel bar appears, the full finder locates it once (~50 ms).
2. Every new frame after that, only that one row is re-read (<1 ms): your bar's
   left/right edges and the fish line.
3. The controller aims the **middle of your bar** at the fish (bar size doesn't
   matter, it's measured every frame):
   - it measures how fast your bar and the fish are moving and predicts both
     `lookahead` seconds ahead (the screen capture is a little behind the game);
   - it switches hold/let-go at the moment the bar needs to start braking to stop
     on the fish, the fastest way to land a moving bar on a mark. How hard the
     bar speeds up and slows down is learned while reeling (rods differ);
     `brake_margin` < 1 brakes a bit early so it doesn't overshoot;
   - if the fish is further out than the bar's middle can ever go (the bar would
     hit the wall first), it just **holds** (right side) or **lets go** (left side);
     the walls are where the dark track ends (x 406–959 at 1366 wide), not the
     little red end markers.
4. When the bar can't be found for 0.8 s, the reel is over → cast again.

Every reel in a live run writes `logs/run-…/reel-NNN.csv` (time, bar edges, fish,
mouse held, bar tinted) so it can be tuned from real data. `tools/reel_sim.py`
replays the same code against a simulated bar for comparing settings.

Simulator results (`python tools/reel_sim.py`, 108 reels per bar size, fish moving
100–400 px/s, capture delay 30–80 ms): fish inside the bar 100%/98%/89% for a 259 px
bar (slow/medium/fast fish), 100% for a 400 px bar, and 88%/66%/28% for a 100 px bar.
A tiny bar with a very fast fish is mostly out of reach given the capture delay.

Live physics (first auto run, Camera Mode on): the bar speeds up at roughly
300–700 px/s² while held, slows by about 200–500 px/s² when released, tops out
near 330 px/s, and the minigame sits frozen for ~2 s at the start. Fish line is
always exactly (67, 75, 91); with Camera Mode on the water is green-teal, around
(67, 109, 99), which a loose "bluish" test confused with the fish.

## Reel UI in different places (caves, magma, crystal coves, snow, ...)

- **Solid** (same everywhere): your bar (white 241, brown→red when the fish is
  out), its grey arrow icons, the fish line (67, 75, 91).
- **See-through**: the track, ~26% of the brightness behind it. Its colour changes
  per place but it's always dark (no channel above ~70).
- **Walls**: the track is centred in the Fisch window and 553/1366 of its width
  (x 406–959). Measured walls are only trusted when they agree with that, so dark
  caves can't move them. This assumes you share the Sober window at a fixed size.
- `python tools/bg_test.py` swaps the background of real reel screenshots for 11
  kinds of places and checks bar, fish and walls (77/77 pass).
- Not yet known: whether the brown/red bar is see-through too (if so, magma or
  crystal places could still confuse it while the fish is outside the bar).
  Reel screenshots from other places would settle it.

## Auto-reel v2: steadier, quicker (from 59 live reels)

Measured from the traces: the bar speeds up ~600 px/s² whether you hold or let
go, and a click shows up on screen ~0.12–0.14 s later (game + capture). The old
controller assumed 0.10 s and ignored clicks still "in flight", so it reacted to
where the bar *was* and swayed (~18 px rms around the fish, 11 switches/s).

Changes:
- Capture: frames are no longer fully converted to RGB (that took ~19 ms per
  frame); only the pixels read get converted. More frames per second, less delay.
- Controller: smooths the bar's position/speed with that model, replays the
  clicks already sent to predict where the bar will be when the next click lands,
  then brakes so the middle stops on the fish (matching the fish's speed).
- Simulator, calm fish: wobble around the fish about halved (14 → 7 px) for
  100 and 259 px bars, with fewer switches. Fast fish are limited by the bar's
  physics either way.
- `reel.accel` / `reel.delay` are the model; `reel.learn = true` re-measures them
  while reeling (no gain in the simulator, so off by default).

## Black Fairy + Zanshin Zen skin (preset in progress)

From the Fisch wiki (fischipedia.org, Black_Fairy and Zanshin_Zen pages, read 2026-12-15):
- Lure speed 188% (likely no shake at all). Control 0.08 (since 2.12.0, was 0.18)
  → bar about 38% of the track.
- Black Fairy and Zanshin Zen both draw a **custom reel UI** (no description of it
  anywhere: screenshots/recordings are the only reference).
- **Soul Judgement**: hit the centre → +55% progress and the fish is stunned for 4 s
  (13% chance of Purgatorial); off centre → +10%.
- Souls (45% chance, +25% value each) are automatic: nothing to do.

From you (✔ confirmed by playing it):
- Only the **reel minigame** has the custom UI. Shaking looks and works as normal,
  so the preset keeps the standard shake (ENTER until the reel shows up).
- Soul Judgement shows up on a **variable cooldown**; with the mastery
  it also shows up right at the start of the reel. Mastery changes nothing else.
  It can come **more than once per reel** (hunt fish and bosses take several).
- What it looks like: a **blade** appears on screen. A **small vertical bar** starts
  at the left or the right end and slides to the other side. Press the **special
  action key (F)** to stop it; the goal is to stop it on the **middle of the blade**,
  marked by a **big black gem** (Zanshin Zen).
- Detection must use **several tells at once** (blade, gem, moving bar, …) so it never
  fires by mistake, and never misses one.

### What the recording showed (rec-20261215-211714: 4 reels, 4 Soul Judgements)

- **Reel UI:** silver blade track with yin-yang/katana decor; walls same as standard
  (406–959). Your bar = rounded **pure black (0,0,0)** box, white outline, white 禅
  in the middle, 206 px wide, 29 px tall (rows 616–644 once slid up from ~686).
  The fish is a **hanging kunai** (black ring + silver blade drawn over the bar).
  Reel starts with bar and kunai centred and frozen ~2.5 s, like the standard reel.
- **Soul Judgement** comes ~2.3–2.5 s into each reel (mastery). Screen-fixed blade,
  gem at x≈684.5, "F" prompt in a white diamond below it. A dark bar slides from
  one end (x≈520 or ≈846) to the other at ~220–290 px/s (whole blade ≈1.3 s).
  Stops: +10 and −6 px = hit; −21 and +24 px = miss → grace ≈ ±12–15 px.
  Hit: grey smoke, a knife drops, the kunai goes see-through (stunned ~4 s) with
  green smoke over the bar. Miss: the blade flashes pink and the bar falls over.
- **How ReelTime reads it** (`reeltime/zanshin.py`, templates from
  `tools/build_zanshin_templates.py`):
  - bar: pure-black run with white ends, consistent over rows;
  - kunai: template match on its exact pixels, or its shape when faded;
  - Soul Judgement needs the blade template (0.96–0.99 when shown, ≤0.11
    otherwise) **and** the F prompt **and** a dark bar sliding one way at 170–380
    px/s. The speed comes from a robust fit (the line most readings agree with),
    so stray dark spots (e.g. something still at x≈800 while the blade fades in)
    can't throw it off. F is timed from that speed, so it still lands when the bar
    is hard to see near the gem; the key lead is re-learned from where the bar
    actually stopped. Every reel frame is checked: any number per reel, ≥1 s apart.
  - Each Soul Judgement's blade area is saved as `logs/run-*/soul-NN.npz` for checking.
  - The blade's edges are see-through, so the recording's template matched live
    frames at only 0.75–0.85 (cut-off was 0.8: missed whenever the background
    changed). `tools/refine_zanshin_blade.py` re-learns it from saved live runs,
    keeping only the pixels that look the same over every background (3,108 of
    24,177). Live: ~0.99 when shown (lowest 0.53); everything else ≤ 0.25; cut-off 0.45.
  - **Chained bar** (a rare fish's ability, seen once at 23:13): your bar shrinks
    to ~82 px and gets wrapped in grey chains; same rows. (Its red left end was a
    second ability that happened at the same time.) The normal finder couldn't see
    it, so ReelTime thought the reel was over and cast again mid-reel. Now:
    - `_bar_chained` finds it: mostly black/red columns in the bar's rows, chains
      bridged, both ends looking like the bar's ends (white outline or red); never
      fires on normal reels. A red end is accepted by the normal finder too.
    - **A reel is never over while its area is on screen** (all presets): the
      standard track (a dark band 16-28 px tall that visibly ends at a wall; 0 of
      5,148 checks on other screens passed), or the Zanshin reel area learned from
      273 live reel screenshots lined up on the bar (`tools/learn_zanshin_reel_area.py`;
      reels 0.49-0.86, otherwise <= 0.31). Meanwhile it keeps steering towards the
      fish (kunai / fish line) and saves `reel-NNN-blind-NN.png` screenshots.
  - The key lead depends on how laggy the PC is: ~90 ms normally, ~250-350 ms when
    a run only gets 10-13 fps. A laggy run (00:24, 11 fps) once pushed it to 300 ms
    and saved that, so the next, normal run pressed ~50 px early; the bar stopped
    on a small side gem by coincidence (the gem is a fixed x = 684.5; nothing
    looks for gems). Now only leads of 50-160 ms are saved, a saved one outside
    that starts at 95 ms instead, and below 15 fps the log warns about the lag.
  - Live run 22:20 (32 Soul Judgements): 30 pressed; the 2 misses came from a
    still dark spot at the blade's fade-in locking the old speed check. Fixed; the
    saved frames of all 32 now press.
  - Replay: all 4 reels from their first frame, kunai found in 93–100% of frames,
    4 presses at the right moments; 0 false reels/prompts/blades on 532 earlier
    standard-UI screenshots.
