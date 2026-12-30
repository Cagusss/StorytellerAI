"""Makes IndexTTS-2's slow part faster, without changing or installing anything in the player's ComfyUI.

IndexTTS-2 writes its sound codes one at a time, about 50 for each second of speech, and the usual loop
spends most of that on one processor core while the graphics card waits. Here one step (the network and the choice of
the next code) is recorded once as a CUDA graph and then only replayed. It needs nothing but PyTorch.

Used only for one voice line at a time, with 1 beam and sampling. Everything else goes the old way, and so does
a line where this fails. Set STORYTELLER_FAST_VOICE=0 to turn it off.
"""
import os
import sys
from pathlib import Path

import torch
import torch.nn.functional as F

NODE_CLASS_MAPPINGS = {}
LOOK = 8  # steps between two looks at whether the line has ended


def _norm(ln, x):
    return F.layer_norm(x.float(), ln.normalized_shape, ln.weight.float(), ln.bias.float(), ln.eps).to(x.dtype)


def _conv1d(layer, x):
    return x @ layer.weight + layer.bias


class FastLoop:
    def __init__(self, model, room: int, top_k: int, greedy: bool = False):
        self.model, self.gpt, self.room, self.top_k, self.greedy = model, model.transformer, room, top_k, greedy
        weight = self.gpt.h[0].attn.c_attn.weight
        self.device, self.dtype = weight.device, weight.dtype
        self.heads = self.gpt.h[0].attn.num_heads
        self.width = weight.shape[0]
        size = (1, self.heads, room, self.width // self.heads)
        make = lambda *shape, dtype: torch.zeros(shape, dtype=dtype, device=self.device)
        self.k = [make(*size, dtype=self.dtype) for _ in self.gpt.h]
        self.v = [make(*size, dtype=self.dtype) for _ in self.gpt.h]
        self.codes = model.embeddings.weight.shape[0]
        self.token = make(1, dtype=torch.long)
        self.at = make(1, dtype=torch.long)     # where in the cache the next step writes
        self.place = make(1, dtype=torch.long)  # its number for the position embedding
        self.count = make(1, dtype=torch.long)  # codes chosen so far
        self.ended = make(1, dtype=torch.bool)
        self.stop = make(1, dtype=torch.long)
        self.seen = make(self.codes, dtype=torch.bool)
        self.usable = make(room, dtype=torch.bool)  # False on the padding in front
        self.numbers = torch.arange(room, device=self.device)
        self.out = make(room, dtype=torch.long)
        self.temperature, self.top_p, self.penalty = (make(1, dtype=torch.float32) for _ in range(3))
        self.graph = None

    # --- the network ---

    def _through(self, x, where, mask):
        for i, block in enumerate(self.gpt.h):
            b, n, _ = x.shape
            q, k, v = _conv1d(block.attn.c_attn, _norm(block.ln_1, x)).split(self.width, dim=2)
            q, k, v = (t.view(b, n, self.heads, -1).transpose(1, 2) for t in (q, k, v))
            self.k[i].index_copy_(2, where, k)
            self.v[i].index_copy_(2, where, v)
            y = F.scaled_dot_product_attention(q, self.k[i], self.v[i], attn_mask=mask)
            x = x + _conv1d(block.attn.c_proj, y.transpose(1, 2).reshape(b, n, self.width))
            x = x + _conv1d(block.mlp.c_proj, block.mlp.act(_conv1d(block.mlp.c_fc, _norm(block.ln_2, x))))
        return _norm(self.gpt.ln_f, x)

    def _logits(self, x):
        norm, linear = self.model.lm_head
        return F.linear(_norm(norm, x), linear.weight, linear.bias).float()

    # --- the choice: the same order as transformers (repetition, temperature, top k, top p) ---

    def scores(self, logits):
        punished = torch.where(logits < 0, logits * self.penalty, logits / self.penalty)
        logits = torch.where(self.seen, punished, logits) / self.temperature
        if 0 < self.top_k < self.codes:
            logits = logits.masked_fill(logits < logits.topk(self.top_k).values[..., -1:], -torch.inf)
        ordered, index = logits.sort(descending=False)
        gone = ordered.softmax(-1).cumsum(-1) <= 1 - self.top_p
        gone[..., -1:].fill_(False)  # an assignment would copy from the processor, which a recording can't hold
        return logits.masked_fill(torch.zeros_like(gone).scatter(-1, index, gone), -torch.inf)

    def _choose(self, logits):
        scores = self.scores(logits)
        if not self.greedy:
            scores = scores - torch.empty_like(scores).exponential_().clamp_min_(1e-20).log()
        token = scores.argmax(-1, keepdim=True)
        self.token.copy_(token)
        self.out.index_copy_(0, self.count, token)
        self.seen.index_fill_(0, token, True)
        self.ended.logical_or_(token == self.stop)
        self.count.add_(1)

    def _step(self):
        x = self.model.embeddings(self.token) + self.model.text_pos_embedding.emb(self.place)
        mask = (self.usable & (self.numbers <= self.at)).view(1, 1, 1, -1)
        x = self._through(x.to(self.dtype).view(1, 1, -1), self.at, mask)
        self._choose(self._logits(x[0, -1]))
        self.at.add_(1)
        self.place.add_(1)

    def _record(self):
        """Its result is thrown away: `run` sets everything anew after this."""
        self.at.fill_(1)
        self.place.fill_(2)
        self.count.zero_()
        self.usable.fill_(True)
        for value in (self.temperature, self.top_p, self.penalty):
            value.fill_(1)
        for _ in range(2):
            self._step()
        torch.cuda.synchronize(self.device)
        graph = torch.cuda.CUDAGraph()
        with torch.cuda.graph(graph):
            self._step()
        self.graph = graph

    @torch.no_grad()
    def run(self, before, mask, ids, *, stop: int, most: int, temperature: float, top_p: float, penalty: float):
        """`before`: the embeddings in front of the start code. Returns the new codes, the stop code included."""
        with torch.autocast(self.device.type, enabled=False):
            if self.device.type == "cuda" and self.graph is None:
                self._record()
            start = self.model.embeddings(ids[:, -1:])
            x = torch.cat([before.to(start.dtype), start + self.model.text_pos_embedding(start)], 1).to(self.dtype)
            length = x.shape[1]
            self.usable.fill_(True)
            self.usable[:length] = mask[0, :length].bool()
            self.seen.zero_()
            self.seen[ids[0]] = True
            self.count.zero_()
            self.ended.zero_()
            self.stop.fill_(stop)
            self.temperature.fill_(temperature)
            self.top_p.fill_(top_p)
            self.penalty.fill_(penalty)
            where = self.numbers[:length]
            see = self.usable[None] & (self.numbers[None] <= where[:, None])
            see = see | (self.numbers[None] == where[:, None])  # padding sees itself, or it would become NaN
            self._choose(self._logits(self._through(x, where, see[None, None])[0, -1]))
            self.at.fill_(length)
            self.place.fill_(2)  # not 1: the original loop counts like this, and the model's sound was judged with it
            step = self.graph.replay if self.graph else self._step
            made, most = 1, min(most, self.room - length)
            while made < most and not self.ended.item():
                for _ in range(min(LOOK, most - made)):
                    step()
                    made += 1
            codes = self.out[:made].clone()
            ends = (codes == stop).nonzero()
            return codes[: int(ends[0]) + 1] if len(ends) else codes


def _install(module) -> None:
    Model, Voice = module.GPT2InferenceModel, module.UnifiedVoice
    old_generate, old_apply = Model.generate, Voice._apply
    loops: dict = {}  # not kept on the model, whose parts must stay as they are

    def generate(self, inputs, *args, **more):
        plain = (not args and more.get("num_beams", 1) == 1 and more.get("do_sample") and more.get("num_return_sequences", 1) == 1
                 and not more.get("logits_processor") and inputs.shape[0] == 1 and inputs.is_cuda
                 and self.cached_mel_emb is not None and inputs.shape[1] == self.cached_mel_emb.shape[1] + 1)
        if plain:
            try:
                length, most, top_k = inputs.shape[1], more["max_length"] - inputs.shape[1], int(more.get("top_k") or 0)
                # The place embedding has a fixed number of rows, and the original stops there too.
                most = min(most, self.text_pos_embedding.emb.weight.shape[0] - 2)
                room = -(-(length + most) // 256) * 256
                key = (id(self), self.transformer.h[0].attn.c_attn.weight.data_ptr(), top_k)
                loop = loops.get(key)
                if loop is None or loop.room < room:
                    loops.clear()
                    loop = loops[key] = FastLoop(self, room, top_k)
                    print("[fast_voice] The fast loop is recorded for this voice model.")
                new = loop.run(self.cached_mel_emb, more["attention_mask"], inputs, stop=more["eos_token_id"], most=most,
                               temperature=more.get("temperature", 1.0), top_p=more.get("top_p", 1.0), penalty=more.get("repetition_penalty", 1.0))
                return torch.cat([inputs, new[None].to(inputs.dtype)], 1)
            except Exception as exc:
                print(f"[fast_voice] Going the old way for this line: {type(exc).__name__}: {exc}", flush=True)
                loops.clear()
        return old_generate(self, inputs, *args, **more)

    def _apply(self, fn, recurse=True):
        at = lambda: next(self.parameters()).data_ptr()  # noqa: E731
        before = at()
        done = old_apply(self, fn, recurse=recurse)
        if at() != before:  # it moved, for example off the card: what was recorded must not hold it there. Often it is only told to stay.
            loops.clear()
        return done

    Model.generate, Voice._apply = generate, _apply
    print("[fast_voice] Ready.")


def _begin() -> None:
    if os.environ.get("STORYTELLER_FAST_VOICE") == "0":
        return
    try:
        import folder_paths
        for root in folder_paths.get_folder_paths("custom_nodes"):
            engine = Path(root) / "TTS-Audio-Suite" / "engines" / "index_tts"
            if engine.is_dir():
                if str(engine) not in sys.path:
                    sys.path.append(str(engine))
                from indextts.gpt import model_v2
                return _install(model_v2)
        print("[fast_voice] TTS-Audio-Suite was not found.")
    except Exception as exc:
        print(f"[fast_voice] Not used: {type(exc).__name__}: {exc}")


if "folder_paths" in sys.modules:  # only inside ComfyUI
    _begin()
