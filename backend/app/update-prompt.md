You are updating the install list of StorytellerAI, a private role-playing app that runs on one Windows PC. It uses Ollama for the story, Forge Neo for pictures and ComfyUI for videos. Search the web for every item. Don't answer from memory, because versions and models change every month.

**This PC:** graphics card {graphics card} with {graphics memory} GB, {RAM} GB of RAM, {free space} GB free on the drive, {Windows version}. Today is {date}.

**What I want from you**
1. For each component in the list below, check whether the link still works and whether a newer version or a clearly better model exists.
2. Then give me a short table: component, now, new, why, and what could break.
3. Then give me the complete new list as one JSON code block in exactly the same format, with unchanged components kept as they are.

**What each model is for**
- Story model: long role-playing in English, 16,000 tokens of context or more, replies in a given JSON format, and it must stay in character. It has to be an uncensored ("abliterated" or similar) model that Ollama can download, and it must leave about 3 GB of the graphics memory free.
- Background model: after each reply it judges what happened and fills in cards, so it must follow instructions exactly, reason well and keep to a given JSON format. It has to be uncensored too. It may be larger than the graphics memory if it is a mixture-of-experts model that is still fast with part of it in RAM.
- Embedding model: small, runs on the processor and is offered by Ollama.
- Picture model: portraits and places in many styles, in Forge Neo. It should take one or more portraits as references, so that faces stay the same.
- Video model: videos of 5 to 15 seconds with sound and speech, from a first picture and from portraits, in ComfyUI.

**Rules**
- Links must be https and come from the maker, or from the place the maker links to: github.com, huggingface.co, nodejs.org, or a model name for Ollama written as `ollama:name:tag`, or `ollama:hf.co/account/repository:tag` for a single GGUF file on huggingface.co. No mirrors, link shorteners or uploads by unknown people. If only such a source exists, leave the old entry and tell me.
- Open every page you use. Give the exact file name, the size in bytes, the license and the page address. Give the sha256 only if you read it on a page. If you couldn't check something, leave the field out and say so. Never guess a link, size or checksum.
- Ollama can't download a GGUF model that is split into several files. Such a model has `files`, each with `url`, `bytes` and `sha256`, and `build` with the `renderer`, `parser` and `parameters` for Ollama. Its `url` is then the name it gets in Ollama, and `bytes` is the size of all files together. Take `renderer` and `parser` only from Ollama's own page of the same base model.
- When a model gets a new name, change it in `sets` too.
- A model often needs its own text encoder and VAE. Change them together and set `needs` to match.
- The app only knows these model families by their file names: Krea 2, FLUX.2 Klein, Qwen-Image 2.1, Z-Image, SDXL for pictures, and MiniMax H3 for videos. If you suggest another one, don't put it in the list. Name it separately under "Needs a change in the app".
- Forge Neo and its add-on belong together, and so do ComfyUI and the video models. Read the release notes for breaking changes, and prefer a version that has been out for two weeks.
- Tell me when a license limits private use or leaves out some countries, and put that in `notice`.
- Tell me when a download needs an account or accepting terms on a page. Never put a password or access token in the list.
- "Better" needs a source: name the comparison or test you rely on. If there is none, say that it is only newer.
- Keep each `id`. Keep `folder` and `check` unless the new version needs others. Set `checked` to today for what you checked.

**The current list**
```json
{current list}
```
