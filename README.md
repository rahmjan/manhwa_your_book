# Manhwa Your Book

Paste a web-novel chapter URL and read it as a vertical webtoon. The app keeps the
chapter you're reading plus the **next 3** generated, and remembers your position.

- **Claude (your subscription, via the `claude` CLI), ComfyUI, or Ollama** builds
  the series bible (style, characters, locations, and glossary-like entries: items, abilities, factions,
  races, monsters, animals, materials and others) and turns each chapter into a panel script. Every entry
  gets a picture, drawn from the smallest pieces up: an entry's parts first, then the entry, then the
  looks, places and panels that show it. Pictures a chapter needs are drawn before its panels; the
  rest of the glossary is drawn when the GPU has nothing else to do.
- **ComfyUI (local GPU)** draws the panels. The app adds speech bubbles and stitches the panels into strips.

## Run after Setup
   ```bash
   cd ~/ComfyUI && .venv/bin/python main.py
   ```
   ```bash
   cd frontend && npm run build && cd .. && uv run --project backend --directory backend uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```

## Setup

1. Log the Claude CLI into your subscription (one time):
   ```bash
   claude /login
   ```
2. Backend + frontend:
   ```bash
   cd frontend && npm install && npm run build && cd ..
   uv run --project backend --directory backend uvicorn app.main:app --host 0.0.0.0 --port 8000
   ```
   Open http://localhost:8000
3. ComfyUI (for images):
   ```bash
   git clone https://github.com/comfyanonymous/ComfyUI ~/ComfyUI
   cd ~/ComfyUI && uv venv --python 3.12 && uv pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128 && uv pip install -r requirements.txt
   cd custom_nodes && git clone https://github.com/cubiq/ComfyUI_IPAdapter_plus && cd ..
   M=https://huggingface.co
   curl -L -o models/checkpoints/NoobAI-XL-v1.1.safetensors $M/Laxhar/noobai-XL-1.1/resolve/main/NoobAI-XL-v1.1.safetensors
   curl -L -o models/controlnet/noob_openpose.safetensors $M/Laxhar/noob_openpose/resolve/main/openpose_pre.safetensors
   # plus the IP-Adapter models: ip-adapter-plus(-face)_sdxl_vit-h and CLIP-ViT-H-14 (see app/config.py)
   .venv/bin/python main.py
   ```
   Places and things (location sheets, items, system windows) are drawn with a model that reads plain
   sentences, since tag models don't know what e.g. the inside of a carriage looks like. Install
   [Anima](https://huggingface.co/circlestone-labs/Anima) (Turbo is fast and fits 8 GB):
   ```bash
   A=$M/circlestone-labs/Anima/resolve/main/split_files
   curl -L -o models/diffusion_models/anima-turbo-v1.1.safetensors $A/diffusion_models/anima-turbo-v1.1.safetensors
   curl -L -o models/text_encoders/qwen_3_06b_base.safetensors $A/text_encoders/qwen_3_06b_base.safetensors
   curl -L -o models/vae/qwen_image_vae.safetensors $A/vae/qwen_image_vae.safetensors
   ```
   The Drawing card's **Places & things** selector picks it automatically (Z-Image / Z-Anime work
   too); without one, they are drawn with the checkpoint from tags.
   Any SDXL anime checkpoint works (choose it in the Drawing card); NoobAI-XL is an Illustrious
   fine-tune and the OpenPose ControlNet above is trained for it. The ControlNet holds every
   character sheet to the same layout (face: front, three-quarter, side; body: front, side,
   back); without it the sheets are drawn from the prompt alone. The body sheet is drawn first; the face sheet repaints its heads enlarged (the clothes below the neck only lightly, so both sheets wear the same outfit), and the finished heads are shrunk back onto the body sheet, so the full figure has that face. Small jewelry (a ring on a cord, a pendant, a chain) is drawn differently in every picture, so it is left out of sheets and panels and negated there; a panel that shows the item (its entry) still draws it.
4. Optional Ollama text generation: install [Ollama](https://ollama.com/download) and
   run `ollama serve`. In the Text card, choose **Ollama**, then download
   `qwen3.5:2b`, `qwen3.5:4b`, `qwen3.5:9b` (best quality; needs ~7 GB VRAM) or
   `qwen3.5-9b-text:iq4_xs` (the 9b at ~5 GB without its vision part, built from
   `hf.co/unsloth/Qwen3.5-9B-GGUF:IQ4_XS`; fits fully on an 8 GB card), then click **Use**. Models already installed
   through `ollama pull` also appear in the Ollama model selector. Downloads
   and **Use** buttons are in the separate **Ollama text models** card.

Without ComfyUI running, chapters stop at a text storyboard, which you can already read.

On a series page, **Stop generation** / **Start generation** controls the text lane
(chapter fetching, bible, and scripts). **Regenerate bible** clears the retry
delay and schedules a new bible when the text lane is running;
if a bible already exists, it discards scripts, character references, and chapter
images so they can be generated consistently from the new bible.
With Ollama, the bible is designed from notes taken on each opening chapter; they are saved
to `data/series/<id>/bible_notes.md` so you can check what the bible was built from. If a local text
model fails with an out-of-memory error, stop drawing and choose Claude
(CLI) or a smaller/quantized local model before starting or retrying generation.
Local text and drawing jobs share the GPU exclusively: switching between them
unloads the previous model before loading the next one, including when
a running job is stopped. A BF16 text model
that is too large for the GPU can still run out of memory on its own.

Each look (character version) in the bible has **Regenerate from chN**: the text
model rewrites that look's tags from the chapter where it was first described
(for the initial bible, the chapter the character first appears in; for later
looks, the chapter whose script added them), then its face and body references
are redrawn. Already drawn chapters keep the old look until you redraw them.

Scripts split each chapter into scenes: one place in one light (e.g. `caravan_carriage` by
`day`, `farlier_storeroom` by `candlelight`). Every panel of a scene gets that place's and
light's tags, and each location + lighting is drawn once, empty, as a **location sheet**
(listed under Locations on the series page, with Regenerate and earlier versions). Panels use
it as their background reference, and wide shots are painted over it, so a place looks the same
in every panel and chapter that uses it. A place's other lightings are its brightest sheet repainted (graded darker and bluer for night, warmer for sunset or candlelight, then redrawn at 0.55), so the camp at night is the camp at sunset with the fire lit; that is also why a place's brightest lighting is drawn first. Scripts written before scenes are drawn as before.
With a **Places & things** model installed (see Setup), location sheets are drawn with it from the
place's name and tags in a sentence; the inside of a vehicle is described as such ("the cramped
inside of a carriage, seen from inside"), while panels there leave the vehicle's name out, since
the drawing checkpoint would draw the carriage itself standing in a room. A sheet drawn as a
cut-away on white is drawn again. Panels without characters (a thing in close-up, an empty place)
are drawn entirely with that model too. After regenerating a location sheet, **Redraw panels here**
(under that sheet) draws again every panel set in that place and light, keeping the old ones as versions.

**Art theme**: when adding a novel on the home page, choose a theme (also changeable on the
series page). **Exiled Heavy Knight (dark)** draws like the webtoon of *The Exiled Heavy Knight
Knows How to Game the System*: close-ups in front of dark, near-black backdrops, medium shots with a
darkened background, and high contrast with rim light everywhere, while establishing and wide shots
still show the location. The theme also steers the bible (palette, dramatic lightings) and the scripts
(emotional beats as close-ups). Changing it affects panels and location sheets drawn afterwards;
redraw a chapter to apply it to pages already drawn.

A panel follows the ones before it: the last panel of the same scene that showed a character alone is a light reference for that character (in their part of the panel), so clothes, wounds and light carry over from panel to panel. The script repeats temporary states (blood, bruises, sitting on the floor) in every panel until the story ends them. Close-ups are not used as such a reference (their face-sized details spread), and hair colors nobody in the panel has are negated, so brown hair doesn't drift to orange.

When more than one person is in a panel, each one's tags are applied only to their own part of the
image (regional prompts), so hair, clothes and sex don't bleed between characters. A faction's tags
are not added to its members (their outfit tags say what they wear), and a location's entries are
things only, never a faction or race, so a place doesn't put masked escorts into every panel there.
Close-ups leave the location's tags out (and where the light comes from: "light through plank
gaps" would put planks across the face), and medium shots use only its first three. Close-ups are
framed as portraits and get only the face reference: a full figure in a tall close-up panel is
drawn as a collage of several shots.

The **Chapters** card has **Disable automatic generation**: chapters are then
only scripted and drawn when you ask (**Generate** in the chapter list or
**Generate chapter** in the reader); the series bible is still built automatically.
Rewrite/redraw requests also finish their chapter even outside the reading window.

The right-side **Drawing** and **Text** cards show each lane's controls and status.
In the reader, a card on the right holds the chapter's actions (generate, rewrite, redraw).
Drawing offers installed ComfyUI checkpoints; Text lets you select **Claude CLI**,
**ComfyUI**, or **Ollama** as the generator. Claude offers Opus, Sonnet, or Haiku.
The Claude thinking effort selector uses the CLI default unless you choose
low, medium, high, xhigh, or max; changes apply to the next text job.
When ComfyUI is selected, a separate **ComfyUI text models** card shows installed
models and download/remove controls. That card can download the verified stock-ComfyUI
Qwen3.5 2B text encoder to `COMFY_HOME/models/text_encoders` (default
`~/ComfyUI/models/text_encoders`). The download is SHA-256 checked before it
becomes available; it does not automatically switch the active text model.
Existing local text models can also be removed from disk after switching away
from them and stopping text generation. Model selections persist in
`MANHWA_DATA/settings.json`, along with Claude thinking effort. ComfyUI must be able to see the same model directory
for downloads and removal to work. Ollama model downloads show progress in
the **Ollama text models** card and do not change the active model until you select **Use**.
Ollama and ComfyUI take turns using the GPU; Ollama unloads its model after
each text request so drawing can resume. During generation the Text card shows
the exact number of output characters received; once Ollama finishes a response,
it shows prompt and generated token counts, throughput calculated from Ollama's timings, and load
and total time. Ollama only reports exact token counts and rates at completion;
the last response remains visible until the backend restarts.
For long chapters, Ollama plans the script and generates its 20-40 panels in
four smaller batches with compact surrounding context, avoiding incomplete
JSON when a single response exceeds the model's output/context limit. If a
batch still hits that limit, the Text card reports it instead of treating the
partial JSON as a completed script.

## Config (env vars)

| var | default |
|---|---|
| (the next five are defaults; change them in the **Chapters** card) | |
| `MANHWA_SCRIPT_AHEAD` | `2`: the current chapter + 2 more get scripted |
| `MANHWA_DRAW_AHEAD` | `1`: the current chapter + 1 more get drawn |
| `MANHWA_CONTEXT_CHAPTERS` | `10` earlier chapters read for continuity when scripting |
| `MANHWA_NEXT_CONTEXT_CHAPTERS` | `3` later chapters read for foreshadowing when scripting; novel text is fetched only this far past the last scripted chapter |
| `MANHWA_BIBLE_CHAPTERS` | `10` opening chapters the series bible is designed from |
| `MANHWA_CLAUDE_MODEL` | `opus` |
| `MANHWA_CLAUDE_EFFORT` | `default` (CLI default; can be low, medium, high, xhigh, or max) |
| `COMFY_URL` | `http://127.0.0.1:8188` |
| `OLLAMA_URL` | `http://127.0.0.1:11434` |
| `MANHWA_OLLAMA_CONTEXT` | `32768` tokens |
| `MANHWA_OLLAMA_OUTPUT_RESERVE` | `6144` tokens kept free for the answer |
| `COMFY_CHECKPOINT` | `NoobAI-XL-v1.1.safetensors` (default until one is chosen in the UI) |
| `COMFY_OPENPOSE` | `noob_openpose.safetensors` (ControlNet for character sheets) |
| `MANHWA_DATA` | `./data` |

## Phone

Install Tailscale on the PC and the phone, open `http://<pc-name>:8000`, then "Add to Home Screen".

## Dev

```bash
cd backend && uv run pytest
cd frontend && npm run dev   # proxies /api to :8000
```
