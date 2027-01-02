# Ghost thinking on the AI PC

For the devices named on the admin page (Voice & AI → "Think on this PC instead of Gemini"), speech is heard by Whisper, understood by
a free model in [Ollama](https://ollama.com) and spoken by Piper, all on the AI PC. Gemini isn't used. Hard questions go to Claude as
text: just the question. Web search, weather, news and music still use the internet.

Order: plain commands by rules, then the model here, which can hand a question to Claude. If it isn't running, the device goes back to
Gemini. Devices with child safety on stay on Gemini.

## Install (on the AI PC)

It needs about 10 GB free on one graphics card (`nvidia-smi`). With two cards, keep this one on the bigger card and Frigate and the
camera model (docs/LOCAL_EYES.md) on the other. Cards are named by the codes in `nvidia-smi -L`.

```
docker run -d --name ghost-brain --restart unless-stopped --gpus '"device=GPU-…"' -p 127.0.0.1:11435:11434 \
  -v /opt/ghost/ollama-brain:/root/.ollama -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 -e OLLAMA_FLASH_ATTENTION=1 ollama/ollama
docker exec ghost-brain ollama pull gemma4:12b
```

Press **Test this model** on the admin page, then name one device and try it for a few days.

## Limits for now

- One question for each time you say his name.
- He speaks in Piper's voice, not his usual one.
- He can't work the device itself (open an app, change its volume).

## Remove

Clear the devices box, then `docker rm -f ghost-brain && sudo rm -r /opt/ghost/ollama-brain`.
