# Ghost thinking on the AI PC

For the devices named on the admin page, or `all` of them (System & security → "Think on this PC instead of Gemini"), speech is heard by Whisper, understood by
a free model in [Ollama](https://ollama.com) and spoken by Kokoro or Piper, all on the AI PC. Gemini isn't used. Hard questions go to Claude as
text: just the question. Web search, weather, news and music still use the internet.

Order: plain commands by rules, then the model here, which can hand a question to Claude. If it isn't running, Claude answers
from the words alone. With child safety on, its rules
go in front of every question until an adult is recognised.

## Install (on the AI PC)

It needs about 10 GB free on one graphics card (`nvidia-smi`). With two cards, keep this one on the bigger card and Frigate and the
camera model (docs/LOCAL_EYES.md) on the other. Cards are named by the codes in `nvidia-smi -L`.

```
docker run -d --name ghost-brain --restart unless-stopped --gpus '"device=GPU-…"' -p 127.0.0.1:11435:11434 \
  -v /opt/ghost/ollama-brain:/root/.ollama -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_FLASH_ATTENTION=1 ollama/ollama
docker exec ghost-brain ollama pull gemma4:12b
```

Press **Test this model** on the admin page, then name one device and try it for a few days.

## Better hearing and a better voice

Optional. If these are running they're used first; otherwise Whisper and Piper on the processor do it. Together they need about 4 GB on a card.

```
docker run -d --name ghost-ears --restart unless-stopped --gpus '"device=GPU-…"' -p 127.0.0.1:10301:10300 -v /opt/ghost/whisper-gpu:/config \
  -e PUID=1000 -e PGID=1000 -e WHISPER_MODEL=large-v3-turbo -e WHISPER_LANG=en lscr.io/linuxserver/faster-whisper:gpu
docker run -d --name ghost-voice --restart unless-stopped --gpus '"device=GPU-…"' -p 127.0.0.1:8880:8880 ghcr.io/remsky/kokoro-fastapi-gpu:latest
```

Without room on a card, use `kokoro-fastapi-cpu:latest` and leave out `--gpus`. Choose the voice on the admin page.

## Limits for now

- He has one of Kokoro's voices, not his usual one.
- Desktop Ghost can too: add the PC's name. The room screens still talk through Gemini.

## Remove

Clear the devices box, then `docker rm -f ghost-brain && sudo rm -r /opt/ghost/ollama-brain`.
