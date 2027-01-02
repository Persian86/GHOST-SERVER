# Camera pictures described on the AI PC

A small free model, Qwen3-VL 4B in [Ollama](https://ollama.com), describes who's at the front door in daylight. After dark, and for what Guard
sees, Gemini does it. It shares the graphics
card with Frigate and needs about 4.5 GB free (`nvidia-smi`). It's only for camera pictures: Ghost's voice, harder questions and
the child-safety checks don't use it.

## Install (on the AI PC)

```
sudo docker run -d --name ollama --restart unless-stopped --gpus all -p 127.0.0.1:11434:11434 \
  -v /opt/ghost/ollama:/root/.ollama -e OLLAMA_NUM_PARALLEL=1 -e OLLAMA_MAX_LOADED_MODELS=1 ollama/ollama
sudo docker exec ollama ollama pull qwen3-vl:4b-instruct
```

Then, on the admin page under "Describe camera pictures on this PC", press **Compare** and tick **Use it for the front door in daylight** if you're happy.
Only this PC can reach it (127.0.0.1).

## Order

1. The model here, for up to 12 seconds.
2. Gemini, if that was slow, failed or said there's danger. After a failure the local model is left alone for two minutes.
3. Claude.

## Remove

Untick it on the admin page, then `sudo docker rm -f ollama && sudo rm -r /opt/ghost/ollama`.

## Out of bed at night

Admin page, "Out of bed at night". Name the bedroom camera, tick it, and choose the hours. The model on this PC looks about every 20 seconds
and the owner's phone is told when somebody is out of bed (two looks in a row) or has left the room (four). Those pictures are never kept and
never go to Gemini or Claude, and Guard leaves that camera alone. If the model or the camera stops for 10 minutes, the phone is told.
It can be wrong, especially in the dark, so it isn't a safety device.

The looking is done by the model Ghost thinks with (LOCAL_BRAIN.md), not by the small one here. Untick "For the front door in daylight" to have Gemini look at every outside
camera. The small model is then unloaded, which leaves its memory for hearing and the voice.
