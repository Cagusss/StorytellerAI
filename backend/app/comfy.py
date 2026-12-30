"""Makes videos with MiniMax H3 in ComfyUI: the job, the connection, and the app's own copy of the program."""
import asyncio
import logging
import math
import os
import re
import subprocess
import time
from pathlib import Path

import httpx

from .config import Config
from .fetch import comfy_models
from .images import SMALL, ImageError, Stopped, checked_url
from .parts import Places
from .restrictions import EXPLICIT_LORA
from .settings import Values

log = logging.getLogger("storyteller.videos")

PORT = 7862  # the player's own copies use 8188 to 8190
FPS = 24
MAX_PIXELS = 1344 * 768  # H3 isn't trained above this
SIZES = {"0.4": 0.4, "0.6": 0.6, "0.9": 0.9, "max": MAX_PIXELS / 1e6}
SHAPES = {"16:9": 16 / 9, "3:2": 3 / 2, "1:1": 1.0, "2:3": 2 / 3, "9:16": 9 / 16}


# --- the job ---


def frames_for(seconds: float) -> int:
    """H3 only makes 17k + 5 frames; rounded up, so that a video is never shorter than asked."""
    frames = max(5, round(seconds * FPS))
    return frames + (5 - frames) % 17


def fit(shape: float, megapixels: float) -> tuple[int, int]:
    """Width and height in steps of 32, near this shape (width / height) and never above H3's largest size."""
    area = min(megapixels * 1e6, MAX_PIXELS)
    while True:
        width = max(32, round(math.sqrt(area * shape) / 32) * 32)
        height = max(32, round(math.sqrt(area / shape) / 32) * 32)
        if width * height <= MAX_PIXELS:
            return width, height
        area *= 0.98


def graph(*, prompt: str, width: int, height: int, seconds: float, steps: int, seed: int, prefix: str,
          model: str, text_encoder: str, video_vae: str, audio_vae: str,
          first_frame: str | None = None, portraits: list[str] = (), turbo_lora: str | None = None,
          sampler: str = "res_multistep", scheduler: str = "simple", sound: bool = True, smooth: str | None = None,
          turbo_strength: float = 1.0, lora: str | None = None, lora_strength: float = 0.7) -> dict:
    """The job in ComfyUI's own form. `first_frame` and `portraits` are names of uploaded pictures; each has its own H3 model.
    `smooth` is the model that adds pictures in between, for 48 a second."""
    if first_frame and portraits:
        raise ValueError("Either a first frame or portraits: each has its own H3 model.")

    def node(kind: str, **inputs) -> dict:
        return {"class_type": kind, "inputs": inputs}

    size = {"width": width, "height": height, "length": frames_for(seconds)}
    g = {
        "model": node("UNETLoader", unet_name=model, weight_dtype="default"),
        "clip": node("CLIPLoader", clip_name=text_encoder, type="minimax", device="default"),
        "vae": node("VAELoader", vae_name=video_vae),
        "audio_vae": node("VAELoader", vae_name=audio_vae),
    }
    used = ["model", 0]
    if turbo_lora:
        g["turbo"] = node("LoraLoaderModelOnly", model=used, lora_name=turbo_lora, strength_model=turbo_strength)
        used = ["turbo", 0]
    if lora:
        g["lora"] = node("LoraLoaderModelOnly", model=used, lora_name=lora, strength_model=lora_strength)
        used = ["lora", 0]
    if portraits:
        g["start"] = node("MiniMaxH3ReferenceToVideo", clip=["clip", 0], vae=["vae", 0], audio_vae=["audio_vae", 0],
                          prompt=prompt, ref_image_size="match", **size)
        for n, name in enumerate(portraits[:9]):
            g[f"portrait_{n}"] = node("LoadImage", image=name)
            g["start"]["inputs"][f"ref_images.ref_image_{n}"] = [f"portrait_{n}", 0]
    else:
        g["start"] = node("MiniMaxH3ImageToVideo", clip=["clip", 0], vae=["vae", 0], prompt=prompt, **size)
        if first_frame:
            g["picture"] = node("LoadImage", image=first_frame)
            # H3 stretches a first frame that has another shape, so the edges are cut here instead.
            g["cut"] = node("ImageScale", image=["picture", 0], upscale_method="lanczos", width=width, height=height, crop="center")
            g["start"]["inputs"]["first_frame"] = ["cut", 0]
    g |= {
        "noise": node("RandomNoise", noise_seed=seed),
        "guider": node("BasicGuider", model=used, conditioning=["start", 0]),
        "sampler": node("KSamplerSelect", sampler_name=sampler),
        "steps": node("BasicScheduler", model=used, scheduler=scheduler, steps=steps, denoise=1.0),
        "sample": node("SamplerCustomAdvanced", noise=["noise", 0], guider=["guider", 0], sampler=["sampler", 0],
                       sigmas=["steps", 0], latent_image=["start", 1]),
        "frames": node("VAEDecode", samples=["sample", 0], vae=["vae", 0]),
    }
    shown, fps = ["frames", 0], float(FPS)
    if smooth:
        g["smoother"] = node("FrameInterpolationModelLoader", model_name=smooth)
        g["smooth"] = node("FrameInterpolate", interp_model=["smoother", 0], images=shown, multiplier=2)
        shown, fps = ["smooth", 0], fps * 2
    g["video"] = node("CreateVideo", images=shown, fps=fps)
    if sound:
        g["sound"] = node("VAEDecodeAudio", samples=["sample", 0], vae=["audio_vae", 0])
        g["video"]["inputs"]["audio"] = ["sound", 0]
    g["save"] = node("SaveVideo", video=["video", 0], filename_prefix=prefix, format="mp4", **{"format.codec": "h264"})
    return g


# --- the connection ---

LISTS = {  # what the settings offer: the part of ComfyUI that knows it, and its field
    "models": ("UNETLoader", "unet_name"), "text_encoders": ("CLIPLoader", "clip_name"), "vaes": ("VAELoader", "vae_name"),
    "loras": ("LoraLoaderModelOnly", "lora_name"), "samplers": ("KSamplerSelect", "sampler_name"),
    "schedulers": ("BasicScheduler", "scheduler"), "smoothers": ("FrameInterpolationModelLoader", "model_name"),
}


def for_h3(found: dict) -> dict:
    """The lists also hold everything for pictures."""
    h3 = {k: [n for n in found[k] if re.search(r"h3", n, re.IGNORECASE)] for k in ("models", "text_encoders", "vaes", "loras")}
    return {**found, **h3, "extra_loras": [n for n in h3["loras"] if not re.search(r"turbo", n, re.IGNORECASE) and not EXPLICIT_LORA.search(n)]}


# --- what is installed, while ComfyUI isn't running ---

SAMPLERS = """euler euler_cfg_pp euler_ancestral euler_ancestral_cfg_pp heun heunpp2 exp_heun_2_x0 exp_heun_2_x0_sde dpm_2 dpm_2_ancestral lms dpm_fast dpm_adaptive
dpmpp_2s_ancestral dpmpp_2s_ancestral_cfg_pp dpmpp_sde dpmpp_sde_gpu dpmpp_2m dpmpp_2m_cfg_pp dpmpp_2m_sde dpmpp_2m_sde_gpu dpmpp_2m_sde_heun dpmpp_2m_sde_heun_gpu
dpmpp_3m_sde dpmpp_3m_sde_gpu ddpm lcm ipndm ipndm_v deis cfgpp_ud10_ab res_multistep res_multistep_cfg_pp res_multistep_ancestral res_multistep_ancestral_cfg_pp
gradient_estimation gradient_estimation_cfg_pp er_sde seeds_2 seeds_3 sa_solver sa_solver_pece ddim uni_pc uni_pc_bh2""".split()
SCHEDULERS = "simple sgm_uniform karras exponential ddim_uniform beta normal linear_quadratic kl_optimal".split()
FOLDERS = {  # list: ComfyUI's name for the folders, and those of its own
    "models": ("diffusion_models", ("unet", "diffusion_models")), "text_encoders": ("text_encoders", ("text_encoders", "clip")),
    "vaes": ("vae", ("vae",)), "loras": ("loras", ("loras",)), "smoothers": ("frame_interpolation", ("frame_interpolation",)),
}
OLD_NAMES = {"unet": "diffusion_models", "clip": "text_encoders"}
WEIGHTS = {".ckpt", ".pt", ".pt2", ".bin", ".pth", ".safetensors", ".pkl", ".sft"}


def more_folders(file: Path) -> dict[str, list[Path]]:
    """The folders in extra_model_paths.yaml. It only uses "key: value" and lists of lines under "key: |", so that is all this reads."""
    try:
        lines = file.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    parts: list[dict[str, list[str]]] = []
    key, inside = "", -1
    for line in lines:
        depth, text = len(line) - len(line.lstrip()), line.strip()
        if not text or text.startswith("#"):
            continue
        if key and depth > inside:
            parts[-1][key].append(text)
            continue
        key = ""
        if depth == 0:
            parts.append({})
        elif parts and (m := re.match(r"([\w.-]+):\s*(.*)$", text)):
            value = re.sub(r"\s+#.*$", "", m[2]).strip("\"' ")
            parts[-1][m[1]] = [] if value in ("|", "|-", ">", "") else [value]
            if not parts[-1][m[1]]:
                key, inside = m[1], depth
    found: dict[str, list[Path]] = {}
    for part in parts:
        base = file.parent / os.path.expandvars(os.path.expanduser((part.pop("base_path", None) or ["."])[0]))
        for name, folders in part.items():
            found.setdefault(OLD_NAMES.get(name, name), []).extend(base / f for f in folders)
    return found


def on_disk(folder: str) -> dict | None:
    """The same lists as `catalog`, read from the model folders. None: no ComfyUI there."""
    comfy = Path(folder) / "ComfyUI"
    if not folder or not comfy.is_dir():
        return None
    more, found = more_folders(comfy / "extra_model_paths.yaml"), {"samplers": SAMPLERS, "schedulers": SCHEDULERS}
    for name, (kind, own) in FOLDERS.items():
        names = {}
        for root in [*(comfy / "models" / o for o in own), *more.get(kind, [])]:
            for place, _, files in os.walk(root, followlinks=True):
                names |= {os.path.relpath(os.path.join(place, f), root): None for f in files if Path(f).suffix.lower() in WEIGHTS}
        found[name] = sorted(names)
    return for_h3(found)


class ComfyUI:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url
        self._http = httpx.AsyncClient(base_url=url, transport=transport, timeout=httpx.Timeout(20, connect=3), trust_env=False)

    async def _json(self, method: str, path: str, **more):
        try:
            response = await self._http.request(method, path, **more)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise ImageError(f"ComfyUI at {self.url} didn't answer as expected.") from exc

    async def is_up(self) -> bool:
        try:
            return (await self._http.get("/system_stats")).is_success
        except httpx.TransportError:
            return False

    async def catalog(self) -> dict:
        async def names(kind: str, field: str) -> list[str]:
            inputs = (await self._json("GET", f"/object_info/{kind}")).get(kind, {}).get("input") or {}
            found = ({**(inputs.get("required") or {}), **(inputs.get("optional") or {})}.get(field) or [[]])
            options = found[0] if isinstance(found[0], list) else (found[1] if len(found) > 1 else {}).get("options") or []
            return [n for n in options if isinstance(n, str)]

        found = dict(zip(LISTS, await asyncio.gather(*(names(*where) for where in LISTS.values()))))
        return for_h3(found)

    async def upload(self, name: str, data: bytes) -> str:
        answer = await self._json("POST", "/upload/image", files={"image": (name, data, "image/png")})
        return "/".join(x for x in (answer.get("subfolder"), answer["name"]) if x)

    async def outputs(self, job: dict, job_id: str, what: str = "video", every: float = 0.5) -> dict:
        """Starts the job and waits for it."""
        try:
            response = await self._http.post("/prompt", json={"prompt": job, "prompt_id": job_id})
        except httpx.TransportError as exc:
            raise ImageError("The connection to ComfyUI broke.") from exc
        if not response.is_success:
            raise ImageError(f"ComfyUI refused the {what}: {refusal(response)}")
        while True:
            try:
                done = (await self._http.get(f"/history/{job_id}")).json().get(job_id)
            except httpx.TimeoutException:
                done = None  # busy; the next look tells
            except (httpx.TransportError, ValueError) as exc:
                raise ImageError(f"ComfyUI stopped while it made the {what}. It may have run out of memory" + ("; a smaller size or a shorter video needs less." if what == "video" else ".")) from exc
            if done:
                break
            await asyncio.sleep(every)
        status = done.get("status") or {}
        if status.get("status_str") != "success":
            raise ImageError(failure(status, what))
        return done.get("outputs") or {}

    async def fetch(self, file: dict) -> httpx.Response:
        try:
            return await self._http.get("/view", params={k: file.get(k) or "" for k in ("filename", "subfolder", "type")}, timeout=120)
        except httpx.TransportError as exc:
            raise ImageError("The connection to ComfyUI broke.") from exc

    async def run(self, job: dict, job_id: str) -> tuple[bytes, dict]:
        """Returns the video, and where ComfyUI put it."""
        files = ((await self.outputs(job, job_id)).get("save") or {}).get("images") or []
        if not files:
            raise ImageError("ComfyUI returned no video.")
        response = await self.fetch(files[0])
        if not response.is_success or response.content[4:8] != b"ftyp":
            raise ImageError("ComfyUI returned something that isn't a video.")
        return response.content, files[0]

    async def cancel(self, job_id: str) -> None:
        """Also right for a job that is still waiting."""
        try:
            await self._http.post(f"/api/jobs/{job_id}/cancel")
        except httpx.TransportError:
            pass

    async def jobs(self) -> list[str]:
        """The ids of what it is doing or has waiting."""
        queue = await self._json("GET", "/queue")
        return [job[1] for job in [*(queue.get("queue_running") or []), *(queue.get("queue_pending") or [])]]

    async def memory(self) -> tuple[int, int] | None:
        """Bytes on the graphics card: held by ComfyUI, and free."""
        try:
            device = (await self._http.get("/system_stats")).json()["devices"][0]
            return int(device["torch_vram_total"]), int(device["vram_free"])
        except (httpx.TransportError, ValueError, KeyError, IndexError, TypeError):
            return None

    async def free(self, ram: bool = False) -> None:
        """Its models leave the graphics card and stay in RAM, or leave that too. It does that only between two jobs."""
        try:
            await self._http.post("/free", json={"unload_models": True, **({"free_memory": True} if ram else {})})
        except httpx.TransportError:
            pass


def refusal(response: httpx.Response) -> str:
    """The setting or file ComfyUI didn't accept."""
    try:
        answer = response.json()
        told = [f"{e.get('message')}: {e.get('details')}" for n in (answer.get("node_errors") or {}).values() for e in n.get("errors") or []]
        return "; ".join(told) or (answer.get("error") or {}).get("message") or "no reason given"
    except (ValueError, AttributeError):
        return response.text[:300]


def failure(status: dict, what: str = "video") -> str:
    for kind, detail in status.get("messages") or []:
        if kind == "execution_error":
            text = " ".join(str(detail.get("exception_message") or "").split())[:300]
            if re.search(r"out of memory|OutOfMemory", f"{text} {detail.get('exception_type')}", re.IGNORECASE):
                return "The graphics card ran out of memory." + (" A smaller size or a shorter video needs less." if what == "video" else "")
            return f"ComfyUI reported an error: {text}"
    return f"ComfyUI stopped the {what}."


# --- the program ---


def command(folder: Path, data: Path, port: int = PORT, more: list[str] = ()) -> list[str]:
    return [
        str(folder / "python_embeded" / "python.exe"), "-s", str(Path("ComfyUI") / "main.py"),
        "--listen", "127.0.0.1", "--port", str(port), "--disable-auto-launch", "--disable-all-custom-nodes",
        *more, "--offline",
        *(x for name in ("user", "input", "output", "temp") for x in (f"--{name}-directory", str(data / name))),
        "--database-url", "sqlite:///:memory:",
    ]


def start(folder: str, data: Path, output, port: int = PORT, more: list[str] = (), page: str = "Videos", patient: bool = True) -> subprocess.Popen:
    """A second, private copy. It shares the models, keeps its own files in the app's folder, and downloads nothing."""
    root = Path(folder)
    if root.is_dir() and not (root / "ComfyUI" / "main.py").is_file():  # the folder around the portable version means it too
        root = next((r for r in sorted(root.iterdir()) if (r / "ComfyUI" / "main.py").is_file()), root)
    if not (root / "ComfyUI" / "main.py").is_file() or not (root / "python_embeded" / "python.exe").is_file():
        raise FileNotFoundError(f"ComfyUI was not found in {root}. Set its folder under Settings, {page}.")
    for name in ("user", "input", "output", "temp"):
        (data / name).mkdir(parents=True, exist_ok=True)
    return subprocess.Popen(
        command(root, data, port, more), cwd=root,
        env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTHONDONTWRITEBYTECODE": "1"},
        stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
        # Below normal priority: the story and the desktop come first.
        creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if patient else 0,
    )


class ComfyHost:
    """Finds the ComfyUI to use, starting the app's own copy when needed."""

    IDLE = 600  # seconds without a video after which the own copy ends; it holds many GB of RAM
    PART, PAGE, PORT, PATIENT = "videos", "Videos", PORT, True  # whose settings count, where they stand, and whether everything else on the PC comes first
    NONE = "Videos need ComfyUI. Get it under Settings, Install, or give the folder of yours under Settings, Videos."
    FILES = "comfy"

    def __init__(self, config: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.places = Places(config.db_path.parent, config.work)
        self.data = config.work / self.FILES
        self._log_path = config.work / f"{self.FILES}.log"
        self._transport = transport
        self._process: subprocess.Popen | None = None
        self._maker: ComfyUI | None = None
        self._ending: asyncio.Task | None = None

    def _for(self, values: Values) -> ComfyUI:
        given = values[f"{self.PART}.comfy_url"]
        url = checked_url(given, "ComfyUI", 8188) if given else f"http://127.0.0.1:{self.PORT}"
        if self._maker is None or self._maker.url != url:
            self._maker = ComfyUI(url, self._transport)
        return self._maker

    def owns(self, maker: ComfyUI) -> bool:
        return maker.url == f"http://127.0.0.1:{self.PORT}"

    async def current(self, values: Values) -> ComfyUI | None:
        """The running one, or None. Never starts anything."""
        maker = self._for(values)
        return maker if await maker.is_up() else None

    async def ready(self, values: Values, should_stop) -> ComfyUI:
        self.keep()
        maker = self._for(values)
        if await maker.is_up():
            return maker
        if not self.owns(maker):
            raise ImageError(f"No ComfyUI is running at {maker.url}. Start it, or clear that address under Settings, {self.PAGE}.")
        if self._process is None or self._process.poll() is not None:
            if not values[f"{self.PART}.comfy_folder"]:
                raise ImageError(self.NONE)
            self._log_path.parent.mkdir(parents=True, exist_ok=True)
            folder, root = Path(self.places.fill(values[f"{self.PART}.comfy_folder"])), self.places.root
            try:
                if folder.resolve().is_relative_to(root / "tools") and (folder / "ComfyUI").is_dir():
                    comfy_models(folder, root / "models")
                with open(self._log_path, "wb") as output:
                    self._process = start(str(folder), self.data.resolve(), output, self.PORT, self.more(), self.PAGE, self.PATIENT)
            except OSError as exc:
                raise ImageError(str(exc)) from exc
        deadline = time.monotonic() + 300
        while not await maker.is_up():
            if should_stop():
                raise Stopped
            if self._process.poll() is not None:
                raise ImageError(f"ComfyUI stopped while starting. Details are in {self._log_path}.")
            if time.monotonic() > deadline:
                raise ImageError(f"ComfyUI took too long to start. Details are in {self._log_path}.")
            await asyncio.sleep(1)
        return maker

    def more(self) -> list[str]:
        """What the own copy is started with besides."""
        return []

    @property
    def running(self) -> bool:
        """Is the app's own copy there?"""
        return bool(self._process and self._process.poll() is None)

    def keep(self) -> None:
        if self._ending:
            self._ending.cancel()
            self._ending = None

    def rest(self) -> None:
        """Nothing to do for now: the own copy ends if that stays so."""
        async def end():
            await asyncio.sleep(self.IDLE)
            self._ending = None
            await self.shut_down()
        self.keep()
        if self._process and self._process.poll() is None:
            self._ending = asyncio.create_task(end())

    async def unload(self, values: Values) -> list[str]:
        """As with Forge: the own copy ends, another one gives its models back."""
        if self._process and self._process.poll() is None:
            await self.shut_down()
            return ["the app's own ComfyUI"]
        maker = await self.current(values)
        if not maker:
            return []
        await maker.free(ram=True)
        return [f"the models of ComfyUI at {maker.url}"]

    async def shut_down(self) -> None:
        """Stops only the copy this app started."""
        self.keep()
        if self._process and self._process.poll() is None:
            self._process.terminate()
            await asyncio.to_thread(self._process.wait)
        self._process = None

    def tidy(self, file: dict, uploads: list[str]) -> None:
        """The app keeps the video itself, so the own copy's files can go."""
        for folder, name in [(self.data / "output", "/".join(x for x in (file.get("subfolder"), file.get("filename")) if x)), *((self.data / "input", u) for u in uploads)]:
            path = (folder / name).resolve()
            if name and path.is_relative_to(folder.resolve()):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    log.warning("A file of a finished video couldn't be removed: %s", path)


async def released(maker: ComfyUI, before: int | None, seconds: float = 20) -> bool:
    """Asks for the graphics card and waits until it is as free as it was before the video."""
    deadline = time.monotonic() + seconds
    while True:
        await maker.free()
        memory = await maker.memory()
        if memory is None:
            return False
        if memory[0] < SMALL and (before is None or memory[1] >= before - SMALL):
            return True
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.5)
