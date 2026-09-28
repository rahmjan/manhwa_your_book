"""ComfyUI API client + workflow builder.

Every image is SDXL txt2img, optionally with:
  - a few-step distillation LoRA (DMD2) for speed,
  - IP-Adapter references (a character's face / body images), each optionally
    restricted to a region of the image with an attention mask,
  - a ControlNet (OpenPose) image that fixes the pose and layout,
  - regional prompts: a person's tags applied only to their part of the image, so hair,
    clothes and sex don't bleed from one character to another.
"""

import asyncio
import io
import json
import logging
import random
import re
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import websockets
from PIL import Image

from . import config, settings

log = logging.getLogger(__name__)

UPLOAD_SUBFOLDER = "manhwa"

# Live progress of the prompt each worker lane is running: lane -> {"value", "max", "unit"}.
progress: dict[str, dict] = {}
lane: ContextVar[str | None] = ContextVar("comfy_lane", default=None)  # set by the worker lanes
_gpu_lock = asyncio.Lock()
_loaded_mode: str | None = None
_interrupted_prompt: str | None = None


@dataclass
class Ref:
    """IP-Adapter reference: local image paths, which adapter, where it applies."""

    images: list[Path]
    face: bool = True  # face adapter (identity) vs plus adapter (whole look)
    weight: float = 0.4  # above ~0.5 the image falls apart into line noise
    start_at: float = 0.0  # >0 lets the composition form before identity kicks in
    end_at: float = 0.85
    mask: Path | None = None  # white = region the reference applies to


@dataclass
class Region:
    """A prompt that only conditions the white part of `mask`, averaged with the main prompt there."""

    prompt: str
    mask: Path
    strength: float = 1.0


@dataclass
class Control:
    """ControlNet guidance: a preprocessed hint image (e.g. an OpenPose skeleton)."""

    image: Path
    model: str
    strength: float = 1.0
    end_at: float = 1.0


@dataclass
class Design:
    """A diffusion model that reads plain sentences (not SDXL): places and things are drawn with it.

    Tag models (Illustrious, NoobAI) don't know what "the inside of a carriage" looks like and
    draw objects small or broken on a plain background; these models draw both as described.
    """

    unet: str  # models/diffusion_models
    clip: str  # models/text_encoders
    clip_type: str  # CLIPLoader type
    vae: str
    sampling: dict  # steps/cfg/sampler_name/scheduler
    shift: float | None = None  # ModelSamplingAuraFlow shift, for models that need it


# Families by file name: (text encoders, CLIPLoader type, VAEs, sampling, shift). The first installed
# text encoder and VAE of each list are used.
_FAMILIES = {
    "anima": (("qwen_3_06b_base.safetensors",), "stable_diffusion", ("qwen_image_vae.safetensors",), None),
    "z-anime": (("qwen_3_4b-fp8.safetensors", "qwen_3_4b.safetensors", "qwen_3_4b_fp8_mixed.safetensors"),
                "lumina2", ("z_anime_ae.safetensors", "ae.safetensors"), 3.0),
    "z_image": (("qwen_3_4b_fp8_mixed.safetensors", "qwen_3_4b.safetensors", "qwen_3_4b-fp8.safetensors"),
                "lumina2", ("ae.safetensors", "z_anime_ae.safetensors"), 3.0),
}
# Distilled versions (turbo, distill) need few steps and no CFG; they ignore the negative prompt.
DISTILLED_SAMPLING = dict(steps=10, cfg=1.0, sampler_name="euler", scheduler="simple")
BASE_SAMPLING = {"anima": dict(steps=30, cfg=4.5, sampler_name="er_sde", scheduler="simple"),
                 "z-anime": dict(steps=28, cfg=4.0, sampler_name="euler", scheduler="simple"),
                 "z_image": dict(steps=28, cfg=4.0, sampler_name="euler", scheduler="simple")}


def _family(name: str) -> str | None:
    return next((f for f in _FAMILIES if name.lower().startswith(f)), None)


async def design_models() -> dict[str, Design]:
    """Installed models places and things can be drawn with: file name -> Design."""
    unets, clips, vaes = await models("diffusion_models"), await models("text_encoders"), await models("vae")
    out = {}
    for name in unets:
        if not (family := _family(name)):
            continue
        clip_names, clip_type, vae_names, shift = _FAMILIES[family]
        clip = next((c for c in clip_names if c in clips), None)
        vae = next((v for v in vae_names if v in vaes), None)
        if clip and vae:
            distilled = re.search(r"turbo|distill", name, re.I)
            out[name] = Design(name, clip, clip_type, vae,
                               dict(DISTILLED_SAMPLING if distilled else BASE_SAMPLING[family]), shift)
    # Anima Turbo first: anime-native, small (fits 8 GB next to nothing else) and fast.
    return dict(sorted(out.items(), key=lambda kv: (not kv[0].startswith("anima-turbo"),
                                                     not kv[0].startswith("anima"), kv[0])))


async def design_model(place: bool = False) -> Design | None:
    """The model places (location sheets) or things are drawn with, or None to draw them with the
    checkpoint. Automatic: a full (not distilled) model for places, which are drawn once and set the
    look of every panel there, and follows the negative prompt ("white background, cutaway");
    the fast distilled one for things and panels."""
    choice = settings.get("design_model")
    if not choice:
        return None
    try:
        installed = await design_models()
    except httpx.HTTPError:
        return None
    if choice != settings.AUTO:
        return installed.get(choice)
    ranked = sorted(installed.values(), key=lambda d: (_family(d.unet) != "anima", (d.sampling["cfg"] > 1) != place))
    return next(iter(ranked), None)


@dataclass
class Job:
    positive: str
    negative: str
    width: int
    height: int
    seed: int = field(default_factory=lambda: random.randrange(2**32))
    refs: list[Ref] = field(default_factory=list)
    sampling: dict | None = None  # override steps/cfg/sampler_name/scheduler (+ lora_strength)
    control: Control | None = None
    regions: list[Region] = field(default_factory=list)
    # Paint only where this mask is white, on a white canvas; the rest stays blank.
    canvas_mask: Path | None = None
    # img2img: start from this image and repaint it with `denoise` strength, scaled per pixel
    # by `denoise_mask` (Differential Diffusion; white = full `denoise`).
    init_image: Path | None = None
    denoise: float = 1.0
    denoise_mask: Path | None = None
    # Drawn with this model instead of the checkpoint (refs, regions, control and masks unsupported).
    design: Design | None = None


# Panels: DMD2 LoRA, 8 steps (~10 s). lcm washes Illustrious out; euler stays crisp.
FAST_SAMPLING = dict(steps=8, cfg=1.0, sampler_name="euler", scheduler="sgm_uniform", lora_strength=1.0)
# Character references are drawn once per look, so they get full quality (and a
# working negative prompt): DMD2 turns plain backgrounds into scribbles.
QUALITY_SAMPLING = dict(steps=20, cfg=5.0, sampler_name="dpmpp_2m", scheduler="karras", lora_strength=0)
# Panels without the LoRA: the settings of the first run that looked best.
SLOW_SAMPLING = dict(steps=28, cfg=5.5, sampler_name="euler_ancestral", scheduler="normal", lora_strength=0)


# Share of the steps a Job.canvas_mask holds the blank canvas.
CANVAS_UNTIL = 0.35
CANVAS_COLOR = 0x808080


class Graph:
    def __init__(self):
        self.nodes: dict[str, dict] = {}

    def add(self, class_type: str, **inputs) -> str:
        nid = str(len(self.nodes) + 1)
        self.nodes[nid] = {"class_type": class_type, "inputs": inputs}
        return nid


def build_design_workflow(job: Job, uploaded: dict[Path, str]) -> dict:
    d = job.design
    g = Graph()
    model = [g.add("UNETLoader", unet_name=d.unet, weight_dtype="default"), 0]
    if d.shift:
        model = [g.add("ModelSamplingAuraFlow", model=model, shift=d.shift), 0]
    clip = [g.add("CLIPLoader", clip_name=d.clip, type=d.clip_type, device="default"), 0]
    vae = [g.add("VAELoader", vae_name=d.vae), 0]
    pos = g.add("CLIPTextEncode", text=job.positive, clip=clip)
    neg = g.add("CLIPTextEncode", text=job.negative, clip=clip)
    if job.init_image:
        init = g.add("LoadImage", image=uploaded[job.init_image])
        latent = g.add("VAEEncode", pixels=[init, 0], vae=vae)
    else:
        latent = g.add("EmptySD3LatentImage", width=job.width, height=job.height, batch_size=1)
    sampler = g.add("KSampler", model=model, positive=[pos, 0], negative=[neg, 0], latent_image=[latent, 0],
                    seed=job.seed, denoise=job.denoise, **d.sampling)
    decoded = g.add("VAEDecode", samples=[sampler, 0], vae=vae)
    g.add("SaveImage", images=[decoded, 0], filename_prefix="manhwa")
    return g.nodes


def build_workflow(job: Job, uploaded: dict[Path, str]) -> dict:
    if job.design:
        return build_design_workflow(job, uploaded)
    g = Graph()
    ckpt = g.add("CheckpointLoaderSimple", ckpt_name=settings.get("image_model"))
    model, clip = [ckpt, 0], [ckpt, 1]
    sampling = dict(FAST_SAMPLING if config.COMFY_FAST_LORA else SLOW_SAMPLING)
    sampling.update(job.sampling or {})
    lora_strength = sampling.pop("lora_strength", 1.0)
    if config.COMFY_FAST_LORA and lora_strength:
        lora = g.add("LoraLoader", model=model, clip=clip, lora_name=config.COMFY_FAST_LORA,
                     strength_model=lora_strength, strength_clip=lora_strength)
        model, clip = [lora, 0], [lora, 1]

    if job.refs:
        vision = g.add("CLIPVisionLoader", clip_name=config.COMFY_CLIP_VISION)
        adapters = {}
        for ref in job.refs:
            if ref.face not in adapters:
                name = config.COMFY_IPADAPTER_FACE if ref.face else config.COMFY_IPADAPTER
                adapters[ref.face] = g.add("IPAdapterModelLoader", ipadapter_file=name)
            image = None
            for p in ref.images:
                img = [g.add("LoadImage", image=uploaded[p]), 0]
                image = img if image is None else [g.add("ImageBatch", image1=image, image2=img), 0]
            extra = {}
            if ref.mask:
                extra["attn_mask"] = [g.add("LoadImageMask", image=uploaded[ref.mask], channel="red"), 0]
            node = g.add(
                "IPAdapterAdvanced", model=model, ipadapter=[adapters[ref.face], 0], image=image,
                weight=ref.weight, weight_type="linear", combine_embeds="average",
                start_at=ref.start_at, end_at=ref.end_at, embeds_scaling="V only",
                clip_vision=[vision, 0], **extra,
            )
            model = [node, 0]

    pos = g.add("CLIPTextEncode", text=job.positive, clip=clip)
    for region in job.regions:
        text = g.add("CLIPTextEncode", text=region.prompt, clip=clip)
        mask = g.add("LoadImageMask", image=uploaded[region.mask], channel="red")
        masked = g.add("ConditioningSetMask", conditioning=[text, 0], mask=[mask, 0],
                       strength=region.strength, set_cond_area="default")
        pos = g.add("ConditioningCombine", conditioning_1=[pos, 0], conditioning_2=[masked, 0])
    neg = g.add("CLIPTextEncode", text=job.negative, clip=clip)
    if job.control:
        cn = g.add("ControlNetLoader", control_net_name=job.control.model)
        hint = g.add("LoadImage", image=uploaded[job.control.image])
        applied = g.add("ControlNetApplyAdvanced", positive=[pos, 0], negative=[neg, 0], control_net=[cn, 0],
                        image=[hint, 0], strength=job.control.strength, start_percent=0.0,
                        end_percent=job.control.end_at, vae=[ckpt, 2])
        pos, neg = applied, applied
    negative = [neg, 1 if job.control else 0]
    if job.canvas_mask:
        # Blank canvas outside the mask for the first steps, which settle the composition; the
        # rest is sampled everywhere, or the white canvas bleaches the colors.
        white = g.add("EmptyImage", width=job.width, height=job.height, batch_size=1, color=CANVAS_COLOR)
        encoded = g.add("VAEEncode", pixels=[white, 0], vae=[ckpt, 2])
        mask = g.add("LoadImageMask", image=uploaded[job.canvas_mask], channel="red")
        masked = g.add("SetLatentNoiseMask", samples=[encoded, 0], mask=[mask, 0])
        common = dict(model=model, positive=[pos, 0], negative=negative, noise_seed=job.seed, **sampling)
        switch = round(sampling["steps"] * CANVAS_UNTIL)
        first = g.add("KSamplerAdvanced", **common, add_noise="enable", latent_image=[masked, 0],
                      start_at_step=0, end_at_step=switch, return_with_leftover_noise="enable")
        everywhere = g.add("SolidMask", value=1.0, width=job.width, height=job.height)
        unmasked = g.add("SetLatentNoiseMask", samples=[first, 0], mask=[everywhere, 0])
        sampler = g.add("KSamplerAdvanced", **common, add_noise="disable", latent_image=[unmasked, 0],
                        start_at_step=switch, end_at_step=10000, return_with_leftover_noise="disable")
    else:
        if job.init_image:
            init = g.add("LoadImage", image=uploaded[job.init_image])
            latent = g.add("VAEEncode", pixels=[init, 0], vae=[ckpt, 2])
            if job.denoise_mask:
                model = [g.add("DifferentialDiffusion", model=model), 0]
                strengths = g.add("LoadImageMask", image=uploaded[job.denoise_mask], channel="red")
                latent = g.add("SetLatentNoiseMask", samples=[latent, 0], mask=[strengths, 0])
        else:
            latent = g.add("EmptyLatentImage", width=job.width, height=job.height, batch_size=1)
        sampler = g.add("KSampler", model=model, positive=[pos, 0], negative=negative,
                        latent_image=[latent, 0], seed=job.seed, denoise=job.denoise, **sampling)
    decoded = g.add("VAEDecode", samples=[sampler, 0], vae=[ckpt, 2])
    g.add("SaveImage", images=[decoded, 0], filename_prefix="manhwa")
    return g.nodes


# ---- region masks -------------------------------------------------------------

_ORDER = {"left": 0, "center": 1, "right": 2}


def region_masks(positions: list[str], width: int, height: int, out_dir: Path) -> list[Path | None]:
    """One mask per cast member: vertical slices left→right, slightly overlapping.

    A solo character gets no mask (the reference applies to the whole image).
    """
    n = len(positions)
    if n <= 1:
        return [None] * n
    order = sorted(range(n), key=lambda i: (_ORDER.get(positions[i], 1), i))
    masks: list[Path | None] = [None] * n
    out_dir.mkdir(parents=True, exist_ok=True)
    for slot, i in enumerate(order):
        x0 = max(0.0, slot / n - 0.06)
        x1 = min(1.0, (slot + 1) / n + 0.06)
        path = out_dir / f"mask_{width}x{height}_{n}_{slot}.png"
        if not path.exists():
            m = Image.new("L", (width, height), 0)
            m.paste(255, (int(x0 * width), 0, int(x1 * width), height))
            m.save(path)
        masks[i] = path
    return masks


def region_center(index: int, positions: list[str]) -> float:
    """Horizontal center (0..1) of cast member `index`'s region, matching region_masks."""
    n = len(positions)
    if n <= 1:
        return {"left": 0.3, "right": 0.7}.get(positions[0] if positions else "", 0.5)
    order = sorted(range(n), key=lambda i: (_ORDER.get(positions[i], 1), i))
    return (order.index(index) + 0.5) / n


# ---- server ---------------------------------------------------------------------

async def is_up() -> bool:
    try:
        async with httpx.AsyncClient(timeout=3) as c:
            return (await c.get(f"{config.COMFY_URL}/system_stats")).status_code == 200
    except httpx.HTTPError:
        return False


_node_cache: dict[str, bool] = {}


async def has_node(name: str) -> bool:
    cache = _node_cache
    if name not in cache:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{config.COMFY_URL}/object_info/{name}")
            cache[name] = r.status_code == 200 and name in r.json()
    return cache[name]


async def _upload(c: httpx.AsyncClient, path: Path) -> str:
    # Name by path so the same reference is reused; ComfyUI re-hashes on content change.
    name = "_".join(path.parts[-4:]).replace("/", "_")
    buf = io.BytesIO()
    Image.open(path).save(buf, "PNG")
    r = await c.post("/upload/image", files={"image": (name, buf.getvalue(), "image/png")},
                     data={"overwrite": "true", "subfolder": UPLOAD_SUBFOLDER})
    r.raise_for_status()
    info = r.json()
    return f"{info['subfolder']}/{info['name']}" if info.get("subfolder") else info["name"]


async def render(job: Job, out: Path) -> Path:
    async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=60) as c:
        uploaded: dict[Path, str] = {}
        paths = [p for ref in job.refs for p in [*ref.images, *([ref.mask] if ref.mask else [])]]
        paths += [r.mask for r in job.regions]
        extra = [p for p in (job.control and job.control.image, job.canvas_mask, job.init_image, job.denoise_mask) if p]
        for p in [*paths, *extra]:
            if p not in uploaded:
                uploaded[p] = await _upload(c, p)
        image_model = job.design.unet if job.design else settings.get("image_model")
        entry = await _execute(c, build_workflow(job, uploaded), "steps", f"image:{image_model}")
        images = [img for node in entry["outputs"].values() for img in node.get("images", [])]
        img = images[0]
        data = await c.get("/view", params={"filename": img["filename"], "subfolder": img["subfolder"], "type": img["type"]})
        data.raise_for_status()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data.content)
    return out


async def _run(c: httpx.AsyncClient, workflow: dict, unit: str) -> dict:
    """Queue a workflow and wait for it, reporting its progress under the calling lane."""
    client_id = uuid.uuid4().hex
    key = lane.get()
    watcher = asyncio.create_task(_watch(client_id, key, unit)) if key else None
    try:
        submission = asyncio.create_task(c.post("/prompt", json={"prompt": workflow, "client_id": client_id}))
        try:
            r = await asyncio.shield(submission)
        except asyncio.CancelledError:
            # The server may have accepted the prompt even if the caller stopped waiting.
            r = await submission
            r.raise_for_status()
            await cancel(r.json()["prompt_id"])
            raise
        if r.status_code == 400:
            raise RuntimeError(f"ComfyUI rejected workflow: {r.text[:800]}")
        r.raise_for_status()
        return await _wait(c, r.json()["prompt_id"])
    finally:
        if watcher:
            watcher.cancel()
            progress.pop(key, None)


async def _unload(c: httpx.AsyncClient) -> None:
    response = await c.post("/free", json={"unload_models": True, "free_memory": True})
    response.raise_for_status()


@asynccontextmanager
async def other_gpu():
    """Give another local provider exclusive GPU access after unloading ComfyUI."""
    global _loaded_mode
    async with _gpu_lock:
        # Unload even when _loaded_mode is None: after a backend restart ComfyUI may still hold
        # models from before, which pushes the other provider's model onto the CPU.
        try:
            async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=10) as c:
                await _wait_for_interrupted(c)
                await _unload(c)
        except httpx.ConnectError:
            log.warning("ComfyUI is offline; its previous model is no longer loaded")
        _loaded_mode = None
        yield


async def _execute(c: httpx.AsyncClient, workflow: dict, unit: str, mode: str) -> dict:
    """Only one of our ComfyUI jobs runs at a time; unload on text/image switches."""
    global _loaded_mode
    async with _gpu_lock:
        await _wait_for_interrupted(c)
        if _loaded_mode != mode:
            await _unload(c)
            _loaded_mode = mode
        try:
            return await _run(c, workflow, unit)
        except (Exception, asyncio.CancelledError):
            _loaded_mode = None
            raise


async def _watch(client_id: str, key: str, unit: str) -> None:
    """Follow ComfyUI's progress messages (sampler steps, generated tokens) for our prompts."""
    url = f"{config.COMFY_URL.replace('http', 'ws', 1)}/ws?clientId={client_id}"
    try:
        async with websockets.connect(url, max_size=None) as ws:
            async for msg in ws:
                if isinstance(msg, bytes):  # preview images
                    continue
                m = json.loads(msg)
                if m.get("type") == "progress":
                    progress[key] = {"value": m["data"]["value"], "max": m["data"]["max"], "unit": unit}
    except (OSError, websockets.WebSocketException) as e:
        log.warning("no ComfyUI progress: %s", e)


async def _wait(c: httpx.AsyncClient, prompt_id: str) -> dict:
    """Poll until the prompt produced output; returns its history entry."""
    try:
        while True:
            await asyncio.sleep(1.0)
            hist = (await c.get(f"/history/{prompt_id}")).json()
            if prompt_id not in hist:
                continue
            entry = hist[prompt_id]
            if entry.get("status", {}).get("status_str") == "error":
                msgs = [m for m in entry["status"].get("messages", []) if m[0] == "execution_error"]
                raise RuntimeError(f"ComfyUI error: {msgs[-1][1].get('exception_message') if msgs else entry['status']}")
            if any(entry["outputs"].values()):
                return entry
    except asyncio.CancelledError:  # lane stopped from the UI
        await cancel(prompt_id)
        raise


async def _wait_for_interrupted(c: httpx.AsyncClient) -> None:
    """Do not load another model until ComfyUI has stopped the cancelled prompt."""
    global _interrupted_prompt
    while _interrupted_prompt:
        r = await c.get("/queue")
        r.raise_for_status()
        queue = r.json()
        if not any(item[1] == _interrupted_prompt
                   for name in ("queue_running", "queue_pending")
                   for item in queue[name]):
            _interrupted_prompt = None
            return
        await asyncio.sleep(0.2)


# ---- text generation (LLMs loaded as text encoders: Qwen3.5, Qwen3-VL, Gemma 4) ------------

async def text_models() -> list[str]:
    async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=10) as c:
        r = await c.get("/models/text_encoders")
        r.raise_for_status()
        return r.json()


async def models(folder: str) -> list[str]:
    async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=10) as c:
        r = await c.get(f"/models/{folder}")
        r.raise_for_status()
        return r.json()


async def image_models() -> list[str]:
    return await models("checkpoints")


async def generate_text(model: str, system: str, prompt: str, max_length: int = 16384,
                        temperature: float = 0.4) -> str:
    wf = Graph()
    clip = wf.add("CLIPLoader", clip_name=model, type="stable_diffusion")
    gen = wf.add(
        "TextGenerate", clip=[clip, 0], prompt=prompt, system_prompt=system, max_length=max_length,
        thinking=False, use_default_template=True, mtp="off",  # MTP's CUDA graphs OOM on 8 GB cards
        **{"sampling_mode": "on", "sampling_mode.temperature": temperature, "sampling_mode.top_k": 64,
           "sampling_mode.top_p": 0.95, "sampling_mode.min_p": 0.05,
           "sampling_mode.repetition_penalty": 1.1, "sampling_mode.seed": random.randrange(2**32)},
    )
    wf.add("PreviewAny", source=[gen, 0])
    async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=60) as c:
        entry = await _execute(c, wf.nodes, "tokens", f"text:{model}")
    return next(t for node in entry["outputs"].values() for t in node.get("text", []))


async def cancel(prompt_id: str) -> None:
    """Drop a queued prompt and wait for any running execution to stop."""
    global _interrupted_prompt
    _interrupted_prompt = prompt_id
    async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=10) as c:
        r = await c.post("/queue", json={"delete": [prompt_id]})
        r.raise_for_status()
        r = await c.post("/interrupt", json={"prompt_id": prompt_id})
        r.raise_for_status()
        await _wait_for_interrupted(c)


async def free_memory() -> None:
    """Unload models so the GPU's VRAM is free while drawing is stopped."""
    global _loaded_mode
    try:
        async with _gpu_lock:
            async with httpx.AsyncClient(base_url=config.COMFY_URL, timeout=10) as c:
                await _wait_for_interrupted(c)
                if _loaded_mode and _loaded_mode.startswith("text:"):
                    return  # stopping drawing must not interrupt an active text job
                await _unload(c)
            _loaded_mode = None
    except httpx.HTTPError as e:
        log.warning("could not free ComfyUI memory: %s", e)
