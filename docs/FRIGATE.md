# Frigate: Guard mode's eyes

[Frigate](https://frigate.video) is an open-source camera recorder. On the AI PC it runs beside Ghost Server
and uses the RTX 3060. It watches the cameras for Guard mode and does the hard parts better than Ghost's
own detector:

- **Detection:** YOLOv9 on the graphics card instead of the small 2022 model on the processor.
- **Parked cars:** a car that's been sitting in the driveway is *stationary*, so it isn't reported as arriving.
- **Faces:** the family's faces are recognised with Frigate's large ArcFace model, trained on Frigate's own page.
- **Number plates:** your own cars are never reported as visitors, and a visitor's plate is read out.
- **Zones:** you draw where to look (the driveway, the front path). With zones drawn, Guard reports only what's inside them.

Ghost still does the rest: following one person from camera to camera, describing them, remembering
today's clothes of anyone recognised, and telling the household (tablets, phones, Home Assistant). If
Frigate stops answering for 3 minutes, Guard goes back to watching the cameras by itself.

## How Ghost and Frigate talk

- **Frigate's local API** (`127.0.0.1:5000`, this PC only) is how Ghost talks to Frigate. Ghost writes the camera list into
  Frigate's settings (**Send camera setup to Frigate** on the admin page), takes snapshots, and listens to
  live events over the websocket. The camera addresses go from Ghost's database straight to Frigate, and
  never into this repository.
- **Frigate's own page** (`https://<AI PC>:8971`, logged in) is where you train faces, draw zones and see what Frigate saw.
  Anything you set there is kept when Ghost sends the camera setup again. Ghost manages only the
  cameras' video addresses, the detector, faces, number plates and snapshots.

## Setting it up (on the AI PC)

1. **Let Docker use the graphics card:** check it with `docker run --rm --gpus all ubuntu nvidia-smi`. If that fails:
   `sudo apt install nvidia-container-toolkit && sudo nvidia-ctk runtime configure --runtime=docker && sudo systemctl restart docker`
2. **Build the model:** run `bash /opt/ghost/src/tools_build/frigate_model.sh`. It writes
   `/opt/ghost/frigate/config/model_cache/yolov9-s-320.onnx` and takes 5–15 minutes.
3. **Start Frigate:**
   `cp /opt/ghost/src/docker-compose.frigate.yml /opt/ghost/docker-compose.override.yml && cd /opt/ghost && docker compose up -d frigate`
4. **Get the first password:** run `docker logs frigate 2>&1 | grep -i -A2 password` to see Frigate's admin password.
   Log in at `https://192.168.80.165:8971` (accept the certificate warning) and change it.
5. **Admin page → Frigate:** tick **Use Frigate for Guard mode**, add the family cars (`Adam's car = ABC123`),
   then click **Send camera setup to Frigate**. Frigate restarts with the cameras in about a minute.
6. **Faces:** on Frigate's page, open **Face Library**, add each person with the *same name Ghost uses*, and
   upload 1–5 clear, front-on photos. Then, over the next days, train the ones Frigate shows under
   *Recent recognitions*: daytime and night, front-on first.
7. **Zones (optional, recommended):** on Frigate's page, open **Settings → Masks / Zones** for each camera and draw the
   driveway and the front path. Leave out the street and the neighbours.

## Notes

- Recording is off; Frigate keeps 7 days of snapshots. Turn recording on in Frigate's settings if you want it.
- Detection runs on each camera's main stream, scaled to 1280×720 at 5 frames a second. Faces and plates
  need the detail.
- The YOLOv9 weights are GPL-3.0 and the face models are for non-commercial use. Both are fine for a home.
