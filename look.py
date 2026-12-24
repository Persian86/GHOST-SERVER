import base64,io,time,threading,sys
sys.path.insert(0,'.')
import os;os.environ["GHOST_DATA"]="/tmp/gd";os.makedirs("/tmp/gd",exist_ok=True)
import httpx,uvicorn
from pathlib import Path
from ghost_server import store,tracking,family
from ghost_server.app import app
import datetime as dt
store.init(Path('/tmp/look.db')) if hasattr(store,'init') else None
now=time.time(); iso=lambda t:dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()
H=(-37.8183,144.9671)
def z(i,n,a,o): return {"entity_id":"zone."+i,"attributes":{"latitude":a,"longitude":o,"friendly_name":n,"radius":90}}
def p(i,n,st,a,o,**k): return {"entity_id":"person."+i,"state":st,"last_updated":iso(now-30),"last_changed":iso(now-5400),"attributes":{"friendly_name":n,"latitude":a,"longitude":o,"gps_accuracy":12,"source":f"device_tracker.{i}",**k}}
S=[z("home","Home",*H),z("work","Office",-37.8136,144.9631),z("school","School",-37.8036,144.9666),
 p("alex","Alex","not_home",-37.8102,144.9708,speed=12,course=40),p("sam","Sam","home",*H),p("kit","Kit","home",H[0]+.00003,H[1]),p("jo","Jo","Office",-37.8136,144.9631),
 {"entity_id":"sensor.alex_battery_level","state":"18"},{"entity_id":"sensor.sam_battery_level","state":"77"}]
hist=[[{"state":"home","last_updated":iso(now-9000),"attributes":{"latitude":H[0],"longitude":H[1]}}]+[{"state":"not_home","last_updated":iso(now-3000+i*120),"attributes":{"latitude":H[0]+i*.0008,"longitude":H[1]+i*.0004}} for i in range(1,11)]]
def ha(m,path,**k):
    b=S if path=="/api/states" else hist if "history" in path else {}
    return httpx.Response(200,json=b,request=httpx.Request(m,"http://ha"+path))
tracking._ha=ha; tracking.place_name=lambda *a:"High Street"; tracking.drive_minutes=lambda *a:9
threading.Thread(target=lambda:uvicorn.run(app,port=8099,log_level="warning"),daemon=True).start(); time.sleep(6)
from playwright.sync_api import sync_playwright
from PIL import Image
shots=[]
with sync_playwright() as pw:
    b=pw.chromium.launch(args=["--use-gl=swiftshader","--enable-webgl","--ignore-gpu-blocklist","--enable-unsafe-swiftshader"])
    def go(w,h,steps,n):
        pg=b.new_page(viewport={"width":w,"height":h}); pg.on("console",lambda m:print("CONSOLE",m.type,m.text[:200])); pg.on("pageerror",lambda e:print("PAGEERROR",str(e)[:300]))
        pg.goto("http://127.0.0.1:8099/family/"+tracking.issue("*")); pg.wait_for_timeout(15000)
        for k,s in enumerate(["" ]+steps):
            if s:
                try: pg.locator(s).first.click(timeout=8000)
                except Exception as e: print("CLICKFAIL",s,str(e)[:150])
                pg.wait_for_timeout(11000)
            shots.append(pg.screenshot())
        pg.close()
    go(1280,800,["text=Alex",".place","text=Today","text=Everyone","#look"],1)
    go(412,860,["text=Alex"],2)
for n,d in enumerate(shots,1):
    im=Image.open(io.BytesIO(d)).convert("RGB"); im.thumbnail((900,900)); o=io.BytesIO(); im.save(o,"JPEG",quality=80); e=base64.b64encode(o.getvalue()).decode()
    for i in range(0,len(e),3000): print(f"PIC{n}:"+e[i:i+3000])
print("LOOKDONE")
