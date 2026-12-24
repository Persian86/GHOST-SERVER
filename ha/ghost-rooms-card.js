/*
 * Ghost Rooms card — Home Assistant rooms on a wall-tablet panel among the stars.
 * Ghost's Galaxy look (Dec 2026): a night sky, clear glass, big round-cornered buttons,
 * amber = lights on, blue = water running, coral = something needs a look.
 *
 *   type: custom:ghost-rooms-card
 *   title: Rooms                       # optional
 *   exclude_areas: [ghost_server, solar] # optional area ids to leave out
 *   names:  {living_room: Lounge, light.x: Lamp}  # set from the card's edit mode (pencil)
 *   icons:  {living_room: mdi:sofa}
 *   hidden: [office, switch.y]
 *   order:  [kitchen, living_room]
 *   extra:  {garden: [switch.pump, script.water]}  # devices added to a room in edit mode
 *   favourites: [light.x, camera.y]    # shown on the Home screen
 *   night: true                        # optional: dim clock 10 pm–6 am after 2 idle minutes
 *   night: {start: 22, end: 6, idle: 120}
 *
 * Screens: a room rail down the left (clock on top), then either Home (clock, scenes, every
 * room as a coloured tile, favourites, what's playing) or one room (scenes, garden taps with a
 * countdown ring, lights and switches as big square buttons, then speakers, aircon, cameras).
 * On a phone the rail becomes a row of chips and the rooms a list.
 *
 * Rooms come from Home Assistant Areas (entity area, or its device's area). Garden taps count
 * down from Ghost Server's turn-off time (sensor.ghost_watering, via the Ghost integration's
 * ghost.water service); without the integration they just open and close.
 */
const GRC_VERSION = "4.0.0";

const STARS = Array.from({ length: 70 }, (_, i) => {   // the same sky every time it opens
  const x = (i * 61.8034) % 100, y = (i * 38.1966 + (i * i) % 17) % 100, r = i % 9 ? 0.8 : 1.4, a = 0.16 + (i % 5) * 0.09;
  return `radial-gradient(circle at ${x.toFixed(1)}% ${y.toFixed(1)}%,rgba(${i % 3 ? "214,220,255" : "185,166,255"},${a.toFixed(2)}) ${r}px,transparent ${r + 0.8}px)`;
}).concat("radial-gradient(60vw 46vw at 86% -8%,rgba(123,107,255,.26),transparent 70%)", "radial-gradient(50vw 40vw at 4% 108%,rgba(107,231,255,.1),transparent 70%)").join(",");

const CSS = `
:host{display:block;--bg:#04050f;--panel:#13141e;--line:rgba(255,255,255,.1);--line2:rgba(255,255,255,.07);--ink:#fff;--mute:#c6c8e0;--soft:rgba(255,255,255,.08);
  --violet:#8e7bff;--amber:#ffb13d;--amberInk:#fff;--water:#58ccff;--waterInk:#fff;--waterSoft:rgba(255,255,255,.18);--bad:#2a1420;--badLine:rgba(255,122,92,.6);--badInk:#ffb3a1;--off:#44465f;
  --glass:inset 0 1px 0 rgba(255,255,255,.16);
  --lit:linear-gradient(135deg,rgba(255,177,61,.44),rgba(255,177,61,.14) 60%,rgba(255,177,61,.1)),#0b0a1c;--wet:linear-gradient(135deg,rgba(88,204,255,.42),rgba(88,204,255,.14) 60%,rgba(88,204,255,.1)),#0b0a1c;
  --rainbow:linear-gradient(135deg,#6be7ff,#8e7bff 55%,#ff7ac6)}
ha-card{display:block;background:${STARS},var(--bg);color:var(--ink);color-scheme:dark;border:0;border-radius:0;padding:22px 24px 26px;font-family:Roboto,system-ui,-apple-system,"Segoe UI",sans-serif;font-size:16px;min-height:calc(100vh - 56px);box-sizing:border-box;-webkit-tap-highlight-color:transparent}
ha-card.kiosk{height:100dvh!important;min-height:0!important;overflow-y:auto;overscroll-behavior:contain;-webkit-overflow-scrolling:touch}
button{font:inherit;color:inherit;cursor:pointer}
button:focus-visible,[tabindex]:focus-visible,a:focus-visible{outline:3px solid #b9a6ff;outline-offset:2px}
ha-icon{--mdc-icon-size:24px;display:inline-flex}
.wrap{display:grid;grid-template-columns:268px minmax(0,1fr);gap:24px;align-items:start}
.wrap.solo{grid-template-columns:1fr}
/* rail */
.rail{position:sticky;top:12px;display:flex;flex-direction:column;gap:6px;max-height:calc(100vh - 80px);overflow:auto;padding-bottom:6px}
.clock{padding:4px 8px 14px}.clock b{display:block;font-size:52px;font-weight:600;letter-spacing:-.03em;line-height:1}.clock span{display:block;color:var(--mute);font-size:15px;margin-top:6px}
.ritem{all:unset;cursor:pointer;display:flex;align-items:center;gap:12px;min-height:56px;flex:none;padding:0 16px;border-radius:18px;box-sizing:border-box}
.ritem:hover{background:var(--soft)}.ritem:focus-visible{outline:3px solid #b9a6ff}
.ritem .dot{width:10px;height:10px;border-radius:50%;background:var(--off);flex:none}
.ritem .dot.home{background:var(--ink);border-radius:3px}.ritem.sel .dot.home{background:var(--panel)}
.ritem .dot.on{background:var(--amber)}.ritem .dot.water{background:var(--water)}.ritem .dot.bad{background:#ff7a5c}
.ritem .nm{flex:1;min-width:0}.ritem b{display:block;font-weight:600;font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ritem small{display:block;color:var(--mute);font-size:13px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.ritem small.bad{color:var(--badInk);font-weight:600}
.ritem.sel{background:var(--ink);color:#0b0a1c}.ritem.sel small{color:#4a4c66}.ritem.sel small.bad{color:#a8321a}
.ritem .mv{font-size:11px;font-weight:600;color:#4fe6a4;background:rgba(79,230,164,.14);border-radius:99px;padding:3px 8px}
.ritem.sel .mv{background:#0f3d2a;color:#7df0bd}
.rfoot{display:flex;gap:8px;flex-wrap:wrap;padding:12px 4px 0}
/* shared */
.pill{height:48px;padding:0 18px;border-radius:99px;border:1px solid var(--off);background:var(--panel);font-weight:600;display:inline-flex;align-items:center;gap:8px;white-space:nowrap}
.pill{box-shadow:var(--glass)}.pill.dark,.pill.amber{background:var(--ink);color:var(--panel);border-color:var(--ink)}
.pill ha-icon{--mdc-icon-size:20px}
.iconbtn{width:48px;height:48px;border-radius:50%;border:1px solid var(--off);background:var(--panel);display:inline-flex;align-items:center;justify-content:center;flex:none}
.lbl{margin:28px 0 12px;font-size:18px;font-weight:600;color:var(--ink)}
.lbl small{font-weight:400;font-size:15px;color:var(--mute);margin-left:10px}
.empty{color:var(--mute);padding:28px 4px}
.main{min-width:0}
/* home */
.hhead{display:flex;align-items:flex-end;gap:16px;flex-wrap:wrap}
.hhead .hl{flex:1;min-width:220px}.hhead .big{font-size:64px;font-weight:600;letter-spacing:-.03em;line-height:1}
.hhead .sub{color:var(--mute);font-size:18px;margin-top:8px}
.info{display:flex;gap:12px;flex-wrap:wrap}
.infoc{background:var(--panel);border:1px solid var(--line);border-radius:22px;padding:14px 20px;min-width:140px}
.infoc small{display:block;color:var(--mute);font-size:13px}.infoc b{display:block;font-size:26px;font-weight:600;line-height:1.25}.infoc span{display:block;color:var(--mute);font-size:13px}
.scenes{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:12px;margin-top:22px}
.scene{height:80px;border-radius:24px;border:1px solid var(--line);background:var(--panel);font-weight:600;font-size:17px;padding:0 14px;display:flex;align-items:center;justify-content:center;gap:10px;text-align:center}
.scene,.infoc,.rtile,.np,.sq,.tap,.card,.room,.tile,.chip{box-shadow:var(--glass)}
.scene.last{background:var(--rainbow);color:#0b0a1c;border-color:transparent}
.chiprow{display:flex;gap:10px;flex-wrap:wrap;margin-top:16px}
.chip{height:48px;padding:0 20px;border-radius:99px;border:1px solid var(--line);background:var(--panel);font-weight:600}
.chip.last{background:var(--ink);color:var(--panel);border-color:var(--ink)}
.rtiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:14px}
.rtile{all:unset;cursor:pointer;box-sizing:border-box;height:128px;border-radius:24px;background:var(--panel);border:1px solid var(--line);padding:18px;display:flex;flex-direction:column;justify-content:space-between}
.rtile:focus-visible{outline:3px solid #b9a6ff}
.rtile b{font-weight:600;font-size:19px;display:flex;align-items:center;gap:10px}.rtile b ha-icon{--mdc-icon-size:22px;opacity:.75}
.rtile span{font-size:14px;color:var(--mute)}
.rtile.on{background:var(--lit);border-color:rgba(255,177,61,.75);color:var(--amberInk)}.rtile.on span{color:#ffe1b0}.rtile.on b ha-icon{color:var(--amber);opacity:1}
.rtile.water{background:var(--wet);border-color:rgba(88,204,255,.75);color:var(--waterInk)}.rtile.water span{color:#c5edff}.rtile.water b ha-icon{color:var(--water);opacity:1}
.rtile.bad{background:var(--bad);border-color:var(--badLine)}.rtile.bad span{color:var(--badInk);font-weight:600}
.rtile .mv{font-size:12px;font-weight:600;color:#4fe6a4}
.np{margin-top:26px;background:var(--panel);border:1px solid var(--line);border-radius:24px;padding:14px 18px;display:flex;align-items:center;gap:16px}
.np .art{width:56px;height:56px;border-radius:14px;background:var(--off) center/cover;flex:none}
.np .t{flex:1;min-width:0}.np .t b{display:block;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.np .t small{color:var(--mute);font-size:14px}
.play{width:56px;height:56px;border-radius:50%;border:0;background:var(--rainbow);color:#0b0a1c;display:inline-flex;align-items:center;justify-content:center;flex:none}
/* room */
.rhead{display:flex;align-items:flex-start;gap:12px;flex-wrap:wrap}
.rhead .hl{flex:1;min-width:200px}.rhead h2{margin:0;font-size:44px;font-weight:600;letter-spacing:-.02em;line-height:1.05}
.rhead .meta{color:var(--mute);font-size:17px;margin-top:6px}
.squares{display:grid;grid-template-columns:repeat(auto-fill,minmax(168px,1fr));gap:14px}
.sq{position:relative;min-height:168px;border-radius:28px;background:var(--panel);border:1px solid var(--line);display:flex;flex-direction:column;overflow:hidden}
.sq .hit{all:unset;cursor:pointer;flex:1;box-sizing:border-box;padding:18px;display:flex;flex-direction:column;gap:6px}
.sq .hit:focus-visible{outline:3px solid #b9a6ff;outline-offset:-3px;border-radius:28px}
.sq .ic{width:48px;height:48px;border-radius:50%;background:var(--soft);display:flex;align-items:center;justify-content:center;margin-bottom:auto}
.sq .nm{font-weight:600;font-size:17px;line-height:1.2;margin-top:14px}
.sq .st{font-size:14px;color:var(--mute)}
.sq.lit{background:var(--lit);border-color:rgba(255,177,61,.75);color:var(--amberInk)}.sq.lit .st{color:#ffe1b0}.sq.lit .ic{background:var(--amber);color:#2a1d00}
.sq.gone{opacity:.55}.sq.gone .hit{cursor:default}
.sq input[type=range]{margin:0 16px 16px;width:calc(100% - 32px);accent-color:var(--amber);height:28px}
.waters{display:grid;grid-template-columns:repeat(auto-fill,minmax(340px,1fr));gap:14px}
.tap{border-radius:28px;background:var(--panel);border:1px solid var(--line);padding:20px;display:flex;align-items:center;gap:18px;flex-wrap:wrap}
.tap .tx{flex:1;min-width:150px}.tap .tx b{display:block;font-size:20px;font-weight:600}.tap .tx small{display:block;font-size:14px;color:var(--mute);margin-top:2px}
.tap .acts{display:flex;gap:8px;flex-wrap:wrap}
.tap .acts button{height:52px;min-width:64px;padding:0 18px;border-radius:99px;border:1px solid var(--off);background:var(--panel);font-weight:600}
.tap .tapic{width:64px;height:64px;border-radius:50%;background:rgba(88,204,255,.16);color:var(--water);display:flex;align-items:center;justify-content:center;flex:none}.tap .tapic ha-icon{--mdc-icon-size:30px}
.tap.on{background:var(--wet);border-color:rgba(88,204,255,.75);color:var(--waterInk)}.tap.on .tx small{color:#c5edff}
.tap.on .acts button{background:rgba(255,255,255,.16);border-color:transparent;color:var(--waterInk)}
.tap.on .acts button.dark{background:#fff;color:#052231}
.tap.bad{background:var(--bad);border-color:var(--badLine)}.tap.bad .tx small{color:var(--badInk);font-weight:600}.tap.bad .tapic{background:rgba(255,122,92,.2);color:var(--badInk)}
.ring{width:84px;height:84px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none}
.ring>div{width:66px;height:66px;border-radius:50%;background:#123a52;display:flex;flex-direction:column;align-items:center;justify-content:center;line-height:1}
.ring b{font-size:24px;font-weight:600}.ring small{font-size:11px;font-weight:600}
.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
.card{border-radius:26px;background:var(--panel);border:1px solid var(--line);padding:18px;display:flex;flex-direction:column;gap:12px;min-width:0}
.card .hd{font-size:15px;font-weight:500;color:var(--mute)}
.card .big{font-size:20px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.card.on{background:var(--lit);border-color:rgba(255,177,61,.75);color:var(--amberInk)}.card.on .hd,.card.on small{color:var(--amberInk)}
.card.gone{opacity:.55}
.card .tog{all:unset;cursor:pointer;display:flex;align-items:center;gap:14px}
.card .tog .ic{width:48px;height:48px;border-radius:50%;background:var(--soft);display:flex;align-items:center;justify-content:center;flex:none}
.card.on .tog .ic{background:var(--amber);color:#2a1d00}
.card .tog b{display:block;font-size:17px}.card .tog small{color:var(--mute)}
.media{flex-direction:row;align-items:center;gap:16px}
.media .art{width:104px;height:104px;flex:none;border-radius:18px;background:var(--off) center/cover}
.media .body{flex:1;min-width:0;display:flex;flex-direction:column;gap:8px}
.ctl{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.round{width:52px;height:52px;border-radius:50%;border:1px solid var(--off);background:var(--panel);display:inline-flex;align-items:center;justify-content:center;font-size:22px;flex:none}
.round.dark{background:var(--ink);color:var(--panel);border-color:var(--ink)}
.mode{height:46px;padding:0 16px;border-radius:99px;border:1px solid var(--off);background:var(--panel);font-weight:600}
.mode.sel{background:var(--ink);color:var(--panel);border-color:var(--ink)}
.mode[disabled]{opacity:.4;cursor:default}
.dial{font-size:46px;font-weight:600;letter-spacing:-.02em;line-height:1;margin-right:8px}
input[type=range]{accent-color:var(--violet)}
.cam{position:relative;min-height:200px;padding:0;overflow:hidden;background:#12122a}
.cam img{position:absolute;inset:0;width:100%;height:100%;object-fit:cover}
.cam span{position:absolute;left:12px;bottom:12px;padding:6px 10px;border-radius:10px;background:#04050f;color:#fff;font-size:14px;font-weight:600}
.card.readout{flex-direction:row;align-items:center;gap:16px}.readout ha-icon{--mdc-icon-size:32px;color:#b9a6ff}.readout .big{font-size:28px}.readout small{color:var(--mute);font-size:13px}
.card.favempty{flex-direction:row;align-items:center;gap:16px;flex-wrap:wrap}.favempty>ha-icon{--mdc-icon-size:32px;color:#b9a6ff}.favempty>div{flex:1;min-width:200px}.favempty b{display:block}.favempty small{color:var(--mute)}
/* night */
ha-card.night{background:${STARS},#04050f;color:#c6c8e0;display:flex;flex-direction:column;cursor:pointer}
.night{flex:1;display:flex;flex-direction:column;min-height:calc(100vh - 110px)}
.night .nc{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px}
.night .nc b{font-size:clamp(96px,16vw,180px);font-weight:500;letter-spacing:-.045em;line-height:1;color:#e6e7f6}
.night .nc span{font-size:22px;color:#9a9dbd;text-align:center}
.night .nchips{display:flex;gap:12px;justify-content:center;flex-wrap:wrap}
.night .nchip{display:flex;align-items:center;gap:8px;border:1px solid rgba(255,255,255,.12);border-radius:99px;padding:10px 16px;font-size:15px}
.night .nchip i{width:8px;height:8px;border-radius:50%;background:#4fe6a4}.night .nchip i.on{background:#ffb13d}.night .nchip i.water{background:#58ccff}
.night button{height:48px;padding:0 22px;border-radius:99px;border:1px solid rgba(255,255,255,.16);background:#13141e;color:#e6e7f6;font-weight:600}
.night .nh{text-align:center;color:#7d80a3;font-size:14px;margin-top:18px}
/* edit mode */
.top{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin:0 0 12px}
.title{font-size:30px;font-weight:600;margin-right:4px}
.sub{flex:1;min-width:120px;color:var(--mute)}
.hint{color:var(--mute);font-size:15px;margin:0 0 16px;max-width:780px}
.back{padding:0 18px 0 10px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}
.room{border-radius:24px;border:1px solid var(--line);background:var(--panel);padding:16px;display:flex;flex-direction:column;gap:10px}
.room .row,.tile .row{display:flex;justify-content:space-between;align-items:center;width:100%;gap:8px}
.badge{width:48px;height:48px;border-radius:16px;background:var(--soft);display:flex;align-items:center;justify-content:center}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:12px}
.tile{border-radius:24px;border:1px solid var(--line);background:var(--panel);padding:16px;display:flex;flex-direction:column;gap:10px}
.tile .label{font-size:17px;font-weight:600;display:flex;align-items:center;gap:8px}
.tile .state{font-size:14px;color:var(--mute)}
.edit{border-style:dashed;border-color:rgba(185,166,255,.5)}
.edit.hid{opacity:.5}
.edit input[type=text],.edit select{width:100%;box-sizing:border-box;height:46px;border-radius:14px;border:1px solid var(--off);background:#0b0a1c;color:var(--ink);padding:0 12px;font:inherit}
.edit input[type=text]:focus,.edit select:focus{outline:3px solid #b9a6ff;outline-offset:0}
.edit .small{height:40px;font-size:14px}
.edit .ctl .mode{height:40px;padding:0 12px;font-size:14px}
.add{grid-column:span 2}
.results{display:flex;flex-direction:column;gap:6px;max-height:260px;overflow:auto}
.results button{all:unset;cursor:pointer;padding:10px 12px;border-radius:12px;background:var(--soft);font-size:15px}
.results button small{display:block;color:var(--mute);font-size:12px}
.results button:focus-visible,.results button:hover{outline:2px solid var(--ink)}
/* phone */
@media(max-width:820px){
  ha-card{padding:14px 14px 22px}
  .wrap{grid-template-columns:1fr;gap:14px}
  .rail{position:static;flex-direction:row;overflow-x:auto;max-height:none;gap:6px;padding-bottom:4px}
  .clock,.rfoot{display:none}
  .ritem{min-height:46px;flex:none;padding:0 14px;border:1px solid var(--line);background:var(--panel)}.ritem small,.ritem .mv{display:none}
  .ritem.sel{background:var(--ink);border-color:var(--ink)}
  .hhead .big{font-size:34px}.hhead .sub{font-size:14px}.info{display:none}
  .scenes{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:16px}.scene{height:56px;border-radius:18px;font-size:15px}
  .rtile:last-child{border-bottom:0}
  .rtiles{grid-template-columns:1fr;gap:0;background:var(--panel);border:1px solid var(--line);border-radius:22px;overflow:hidden}
  .rtile{height:auto;min-height:58px;border-radius:0;border:0;border-bottom:1px solid var(--line2);flex-direction:row;align-items:center;padding:0 16px;gap:12px}
  .rtile b{flex:1;font-size:16px}.rtile b ha-icon{display:none}.rtile span{font-size:13px}
  .rtile:before{content:"";width:10px;height:10px;border-radius:50%;background:var(--off);flex:none}
  .rtile{box-shadow:none}.rtile.on,.rtile.water,.rtile.bad{background:none;color:var(--ink);border-color:var(--line2)}.rtile.on span,.rtile.water span{color:var(--mute)}
  .rtile.on:before{background:var(--amber)}.rtile.water:before{background:var(--water)}.rtile.bad:before{background:#ff7a5c}
  .rhead h2{font-size:30px}
  .squares{grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.sq{min-height:140px;border-radius:22px}
  .waters,.cards{grid-template-columns:1fr}
  .add{grid-column:span 1}
  .np{border-radius:22px;padding:12px 14px}.np .iconbtn{display:none}.np .art{width:46px;height:46px}.np .play{width:48px;height:48px}
}
`;

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
/** A picture address for a style attribute: only http(s) or same-site paths, with nothing that could end url(...). */
const bg = (u) => { const t = String(u || "");
  if (!/^(https?:\/\/|\/(?!\/))/i.test(t)) return "";
  return `background-image:url("${t.replace(/["'()\\\s<>]/g, (c) => "%" + c.charCodeAt(0).toString(16).padStart(2, "0"))}")`; };
const UNPLACED = "_not_in_a_room";
const OVERVIEW = "_overview";
const FAV_DOMAINS = ["light", "switch", "valve", "fan", "climate", "cover", "media_player", "lock", "vacuum", "scene", "script", "button", "input_boolean", "automation", "remote", "alarm_control_panel", "camera", "sensor", "binary_sensor", "weather"];
const UNPLACED_DOMAINS = ["light", "switch", "valve", "fan", "climate", "cover", "media_player", "lock", "vacuum", "remote", "alarm_control_panel"];
const DOMAINS = ["light", "switch", "valve", "fan", "climate", "cover", "media_player", "lock", "vacuum", "scene", "sensor", "binary_sensor", "camera", "remote", "alarm_control_panel"];
const MOTION = ["motion", "occupancy", "presence"];
// Anything that can be added to a room by hand in edit mode.
const ADDABLE = ["light", "switch", "valve", "fan", "climate", "cover", "media_player", "lock", "vacuum", "scene", "script", "button", "input_boolean", "automation", "sensor", "remote", "alarm_control_panel"];
const ON = new Set(["on", "open", "opening", "playing", "cleaning", "heat", "cool", "heat_cool", "auto", "dry", "fan_only", "unlocked"]);
const MODES = ["off", "cool", "heat", "heat_cool", "auto", "dry", "fan_only"];
const MODE_WORD = { off: "Off", cool: "Cool", heat: "Heat", heat_cool: "Auto", auto: "Auto", dry: "Dry", fan_only: "Fan" };

class GhostRoomsCard extends HTMLElement {
  setConfig(config) {
    this._config = { title: "Rooms", exclude_areas: [], names: {}, icons: {}, hidden: [], order: [], extra: {}, favourites: [], ...config };
    // Keep the open room when the dashboard reloads after a save.
    this._room = this._room || null;
    this._sig = null;
    if (this._hass) Promise.resolve().then(() => this._render());
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      // Any touch counts as someone using the screen (keeps the night clock away); a touch on the
      // night clock itself wakes it, unless it was on a button there.
      this.addEventListener("pointerdown", (e) => {
        this._touched = Date.now();
        if (this._night && !e.composedPath().some((el) => el.tagName === "BUTTON")) { this._sig = null; this._render(); }
      }, true);
    }
  }
  connectedCallback() {
    this._touched = Date.now();
    clearInterval(this._tick);
    // The clock, tap countdowns and the night clock move on without Home Assistant sending anything.
    this._tick = setInterval(() => { if (this._hass && !document.hidden) this.hass = this._hass; }, 15000);
  }
  disconnectedCallback() { clearInterval(this._tick); clearInterval(this._camTimer); }
  getCardSize() { return 12; }
  static getStubConfig() { return { title: "Rooms" }; }

  set hass(hass) {
    this._hass = hass;
    // Don't redraw under a finger that's dragging a slider, or over names being typed.
    if (this._dragging || (this._edit && this.shadowRoot && this.shadowRoot.childElementCount)) { this._pending = true; return; }
    const sig = this._signature();
    if (sig === this._sig) return;
    this._sig = sig;
    this._render();
  }

  /* ── data ─────────────────────────────────────────────────────────────── */
  _rooms() {
    const h = this._hass, skip = new Set(this._config.exclude_areas || []);
    const devArea = {};
    Object.values(h.devices || {}).forEach((d) => (devArea[d.id] = d.area_id));
    // Speakers and TVs bring helper switches (shuffle, repeat, do not disturb): those stay with the player.
    const players = new Set(Object.values(h.entities || {}).filter((e) => e.entity_id.startsWith("media_player.") && e.device_id).map((e) => e.device_id));
    const rooms = {};
    const cfg = this._config, names = cfg.names || {}, icons = cfg.icons || {}, hidden = new Set(cfg.hidden || []);
    Object.values(h.areas || {}).forEach((a) => { if (!skip.has(a.area_id)) rooms[a.area_id] = {
      id: a.area_id, haName: a.name, name: names[a.area_id] || a.name, icon: icons[a.area_id] || a.icon || "mdi:home",
      hidden: hidden.has(a.area_id), items: [] }; });
    const borrowed = new Set(Object.values(cfg.extra || {}).flat());
    rooms[UNPLACED] = { id: UNPLACED, haName: "Not in a room", name: "Not in a room", icon: "mdi:map-marker-question-outline", hidden: false, items: [], unplaced: true };
    Object.values(h.entities || {}).forEach((e) => {
      if (e.hidden || e.entity_category || e.disabled_by) return;
      const domain = e.entity_id.split(".")[0];
      if (!DOMAINS.includes(domain)) return;
      if (domain === "switch" && e.device_id && players.has(e.device_id)) return;
      let area = e.area_id || devArea[e.device_id];
      const st = h.states[e.entity_id];
      if (!st) return;
      if (!area && UNPLACED_DOMAINS.includes(domain) && !borrowed.has(e.entity_id)) area = UNPLACED;
      if (!area || !rooms[area]) return;
      if (domain === "sensor" && !["temperature", "humidity"].includes(st.attributes.device_class)) return;
      if (domain === "binary_sensor" && !MOTION.includes(st.attributes.device_class)) return;
      if (hidden.has(e.entity_id) && !this._edit) return;
      rooms[area].items.push(st);
    });
    // Devices added to a room by hand (any room can borrow any device).
    Object.entries(cfg.extra || {}).forEach(([area, ids]) => {
      const r = rooms[area]; if (!r) return;
      (ids || []).forEach((id) => {
        const st = h.states[id];
        if (!st || r.items.some((x) => x.entity_id === id) || (hidden.has(id) && !this._edit)) return;
        r.items.push(st);
      });
    });
    const order = cfg.order || [], rank = (r) => { const i = order.indexOf(r.id); return i < 0 ? 1e6 : i; };
    Object.values(rooms).forEach((r) => { const seen = new Set();
      r.items = r.items.filter((s) => { if (!s.entity_id.startsWith("vacuum.")) return true;   // one robot, two integrations
        const k = s.attributes.friendly_name || s.entity_id;
        if (seen.has(k)) return false; seen.add(k); return true; }); });
    const controls = (r) => r.items.some((s) => !["binary_sensor", "sensor"].includes(s.entity_id.split(".")[0]));
    return Object.values(rooms).filter((r) => controls(r) && (this._edit || !r.hidden))
      .sort((a, b) => (a.unplaced ? 1 : 0) - (b.unplaced ? 1 : 0) || rank(a) - rank(b) || a.name.localeCompare(b.name));
  }
  _signature() {
    if (!this._hass) return "";
    const now = new Date();
    const parts = [this._room || "", now.getHours(), now.getMinutes(), this._nightNow(), this._canWater()];
    const w0 = this._hass.states["sensor.ghost_watering"]; if (w0) parts.push(JSON.stringify(w0.attributes.close_at || {}));
    Object.values(this._hass.states).forEach((x) => { if (x.entity_id.startsWith("scene.") || x.entity_id.startsWith("person.") || x.entity_id.startsWith("alarm_control_panel.") || x.entity_id.startsWith("lock.")) parts.push(x.entity_id, x.state); });
    (this._config.favourites || []).forEach((id) => { const s = this._hass.states[id]; if (s) parts.push(id, s.state, s.attributes.brightness, s.attributes.temperature, s.attributes.media_title, s.attributes.volume_level, s.attributes.unit_of_measurement); });
    const w = Object.values(this._hass.states).find((x) => x.entity_id.startsWith("weather.")); if (w) parts.push(w.state, w.attributes.temperature);
    this._rooms().forEach((r) => parts.push("#" + r.id) && r.items.forEach((s) => parts.push(s.entity_id, s.state, s.attributes.brightness, s.attributes.temperature,
      s.attributes.current_temperature, s.attributes.media_title, s.attributes.volume_level, s.attributes.hvac_action, s.attributes.entity_picture && !s.entity_id.startsWith("camera.") ? s.attributes.entity_picture : "")));
    return parts.join("|");
  }
  _haName(st, room) {
    let n = st.attributes.friendly_name || st.entity_id;
    // Multi-gang wall switches often come through as "Channel 1 Switch": the entity id (laundry_switch_1) says more.
    if (/^channel \d/i.test(n)) { const id = st.entity_id.split(".")[1].replace(/_/g, " "); n = id.charAt(0).toUpperCase() + id.slice(1); }
    if (room && n.toLowerCase().startsWith(room.haName.toLowerCase() + " ")) n = n.slice(room.haName.length + 1);
    return n;
  }
  /** "Side House Fluent" → "Side House": Reolink adds the stream quality to every camera's name. */
  _camName(s, room) {
    const n = this._name(s, room).replace(/(\s+(snapshots?|fluent|balanced|clear|sub|main|stream))+\s*$/i, "").trim() || this._name(s, room);
    return n.charAt(0).toUpperCase() + n.slice(1);
  }

  _name(st, room) { return (this._config.names || {})[st.entity_id] || this._haName(st, room); }
  _of(room, domain) { return room.items.filter((s) => s.entity_id.startsWith(domain + ".")); }
  _climate(room) {
    const t = this._of(room, "sensor").find((s) => s.attributes.device_class === "temperature" && !isNaN(parseFloat(s.state)));
    const c = this._of(room, "climate").find((s) => s.attributes.current_temperature != null);
    const temp = t ? parseFloat(t.state) : c ? c.attributes.current_temperature : null;
    const hum = this._of(room, "sensor").find((s) => s.attributes.device_class === "humidity" && !isNaN(parseFloat(s.state)));
    return { temp: temp == null ? "" : `${Math.round(temp * 10) / 10}°`, humidity: hum ? `${Math.round(parseFloat(hum.state))}% humidity` : "" };
  }
  _summary(room) {
    const lights = this._of(room, "light").filter((s) => s.state === "on").length;
    const bits = [];
    if (lights) bits.push(`${lights} light${lights > 1 ? "s" : ""} on`);
    const playing = this._of(room, "media_player").find((s) => s.state === "playing");
    if (playing) bits.push(`${this._name(playing, room)} playing`);
    const ac = this._of(room, "climate").find((s) => s.state !== "off" && s.state !== "unavailable");
    if (ac) bits.push(`${MODE_WORD[ac.state] || ac.state} ${ac.attributes.temperature ?? ""}°`.trim());
    const sw = this._of(room, "switch").filter((s) => s.state === "on").length + this._of(room, "fan").filter((s) => s.state === "on").length;
    if (sw) bits.push(`${sw} switch${sw > 1 ? "es" : ""} on`);
    const water = this._of(room, "valve").filter((s) => s.state === "open");
    if (water.length) bits.push(water.length > 1 ? "Water on" : `${this._name(water[0], room)} on`);
    const open = this._of(room, "cover").find((s) => s.state === "open");
    if (open) bits.push(`${this._name(open, room)} open`);
    const unlocked = this._of(room, "lock").find((s) => s.state === "unlocked");
    if (unlocked) bits.push("unlocked");
    return { on: bits.length > 0, text: bits.length ? bits.slice(0, 2).join(" · ") : "All off" };
  }

  /* ── actions ──────────────────────────────────────────────────────────── */
  _call(domain, service, data) { return this._hass.callService(domain, service, data); }
  _toggle(st) {
    const d = st.entity_id.split(".")[0], id = st.entity_id;
    if (d === "scene") return this._call("scene", "turn_on", { entity_id: id });
    if (d === "alarm_control_panel") { this.dispatchEvent(new CustomEvent("hass-more-info", { detail: { entityId: id }, bubbles: true, composed: true })); return; }
    if (d === "lock") return this._call("lock", st.state === "locked" ? "unlock" : "lock", { entity_id: id });
    if (d === "cover") return this._call("cover", "toggle", { entity_id: id });
    if (d === "valve") return this._call("valve", ["open", "opening"].includes(st.state) ? "close_valve" : "open_valve", { entity_id: id });
    if (d === "vacuum") return this._call("vacuum", st.state === "cleaning" ? "return_to_base" : "start", { entity_id: id });
    if (d === "media_player") return this._call("media_player", "media_play_pause", { entity_id: id });
    if (d === "script") return this._call("script", "turn_on", { entity_id: id });
    if (d === "button") return this._call("button", "press", { entity_id: id });
    return this._call(d, "toggle", { entity_id: id });
  }


  /* ── drawing ──────────────────────────────────────────────────────────── */
  _render() {
    if (!this.shadowRoot || !this._hass) return;
    const rooms = this._rooms();
    clearInterval(this._camTimer);
    // A room screen can open one room on its own: …/ghost-rooms/rooms?room=master_bedroom&solo=1
    const params = new URLSearchParams(location.search);
    const want = (params.get("room") || "").toLowerCase();
    this._solo = params.get("solo") === "1" && !!want;
    if (want && !this._edit) {
      const hit = rooms.find((r) => r.id === want || r.name.toLowerCase() === want.replace(/_/g, " "));
      if (hit && (this._solo || !this._room)) this._room = hit.id;
    }
    if (!this._edit && !this._room) {
      let saved = null; try { saved = localStorage.getItem("ghost-rooms-room"); } catch (e) { /* private mode */ }
      this._room = saved === OVERVIEW || !rooms.some((r) => r.id === saved) ? OVERVIEW : saved;
    }
    const ov = this._overviewRoom();
    const room = this._room === OVERVIEW ? ov : this._room && rooms.find((r) => r.id === this._room);
    if (this._room && !room) this._room = this._edit ? null : OVERVIEW;
    const sel = room || (this._edit ? null : ov);
    this._night = !this._edit && this._nightNow();
    const body = this._edit ? (room === ov ? this._editFavs() : room ? this._editRoom(room) : this._editGrid(rooms))
      : this._night ? this._nightView(rooms) : this._focusView(rooms, sel);
    // The Ghost hub and tablet apps show this dashboard full screen in a box exactly the screen's height
    // that doesn't scroll (they add a style here to say so). Then the card scrolls itself.
    const kiosk = this.shadowRoot.getElementById("ghost-floorplan-fullscreen");
    if (kiosk) this._kiosk = kiosk.textContent;
    const top = this._kiosk ? (this.shadowRoot.querySelector("ha-card") || {}).scrollTop || 0 : 0;
    this.shadowRoot.innerHTML = `<style>${CSS}</style>${this._kiosk ? `<style id="ghost-floorplan-fullscreen">${this._kiosk}</style>` : ""}` +
      `<ha-card class="${this._night ? "night" : ""} ${this._kiosk ? "kiosk" : ""}">${body}</ha-card>`;
    if (top) this.shadowRoot.querySelector("ha-card").scrollTop = top;
    if (this._edit) { if (room === ov) this._wireFavs(); else this._wireEdit(rooms, room); }
    else { this._wire(rooms, sel); if (!this._night) this._wireFocus(rooms, sel); }
  }

  /* ── little helpers for the panel ───────────────────────────────────── */
  _clock() {
    const d = new Date();
    return { time: d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }).replace(/\s*[ap]\.?m\.?$/i, ""),
      day: d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" }),
      short: d.toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "short" }) };
  }
  _hello() { const h = new Date().getHours(); return h < 5 ? "Good night" : h < 12 ? "Good morning" : h < 17 ? "Good afternoon" : "Good evening"; }
  _weather() {
    const w = Object.values(this._hass.states).find((x) => x.entity_id.startsWith("weather."));
    if (!w || w.attributes.temperature == null) return null;
    return { temp: `${Math.round(w.attributes.temperature)}°`, cond: (w.state || "").replace(/-/g, " ").replace(/^./, (c) => c.toUpperCase()),
      humidity: w.attributes.humidity != null ? `${Math.round(w.attributes.humidity)}% humidity` : "" };
  }
  _isOn(s) { const d = s.entity_id.split(".")[0]; return d === "valve" ? ["open", "opening"].includes(s.state) : d === "lock" ? false : ON.has(s.state); }
  _tapName(s, room) { const n = this._name(s, room); return (this._config.names || {})[s.entity_id] ? n : n.replace(/\s+valve$/i, "") || n; }
  _canWater() { return !!(this._hass.services && this._hass.services.ghost && this._hass.services.ghost.water); }
  /** When Ghost will turn a tap off (ms), and how long it was set to run (minutes). */
  _waterTimes(s) {
    const w = this._hass.states["sensor.ghost_watering"], at = w && w.attributes.close_at && w.attributes.close_at[s.entity_id];
    const since = Date.parse(s.last_changed) || Date.now();
    const def = (w && w.attributes.default_minutes) || 15;
    const close = at ? at * 1000 : since + def * 60000;
    return { close, total: Math.max(1, (close - since) / 60000), left: Math.max(0, Math.ceil((close - Date.now()) / 60000)), known: !!at };
  }
  _hhmm(ms) { return new Date(ms).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" }); }
  _battery(s) {
    const ents = this._hass.entities || {}, e = ents[s.entity_id];
    if (!e || !e.device_id) return null;
    const b = Object.values(ents).find((x) => x.device_id === e.device_id && x.entity_id.startsWith("sensor.") &&
      ((this._hass.states[x.entity_id] || {}).attributes || {}).device_class === "battery");
    const v = b && parseFloat(this._hass.states[b.entity_id].state);
    return b && !isNaN(v) ? Math.round(v) : null;
  }
  /** What a room's tile and rail dot say: water running, something on, something offline, or all off. */
  _tone(r) {
    const water = this._of(r, "valve").filter((s) => this._isOn(s));
    if (water.length) {
      const t = this._waterTimes(water[0]);
      return { cls: "water", text: `${this._tapName(water[0], r)} · ${t.left} min left` };
    }
    const s = this._summary(r);
    if (s.on) return { cls: "on", text: s.text };
    const gone = r.items.find((x) => x.state === "unavailable" && /^(camera|light|switch|valve|lock|alarm_control_panel|climate)\./.test(x.entity_id) &&
      !/map/i.test(x.entity_id));
    if (gone) return { cls: "bad", text: `${gone.entity_id.startsWith("camera.") ? this._camName(gone, r) : this._tapName(gone, r)} offline` };
    const c = this._climate(r);
    return { cls: "", text: ["All off", c.temp].filter(Boolean).join(" · ") };
  }
  /** The scene run most recently (a scene's state is when it last ran), if that was in the last 6 hours. */
  _lastScene(list) {
    let best = null, at = Date.now() - 6 * 3600e3;
    list.forEach((s) => { const t = Date.parse(s.state); if (t > at) { at = t; best = s.entity_id; } });
    return best;
  }

  /* ── the room rail ───────────────────────────────────────────────────── */
  _motion(room) { return this._of(room, "binary_sensor").some((s) => s.state === "on"); }
  _focusView(rooms, room) {
    if (this._solo && room.id !== OVERVIEW) return `<div class="wrap solo"><main class="main">${this._roomPanel(room, rooms)}</main></div>`;
    const lightsOn = rooms.flatMap((r) => this._of(r, "light")).filter((s) => s.state === "on").length;
    const c = this._clock();
    const list = rooms.map((r) => {
      const t = this._tone(r), sel = r.id === room.id;
      return `<button class="ritem ${sel ? "sel" : ""}" data-pick="${esc(r.id)}" aria-current="${sel}" aria-label="${esc(r.name)}: ${esc(t.text)}${this._motion(r) ? ", movement now" : ""}">
        <span class="dot ${t.cls}" aria-hidden="true"></span>
        <span class="nm"><b>${esc(r.name)}</b><small class="${t.cls === "bad" ? "bad" : ""}">${esc(t.text)}</small></span>
        ${this._motion(r) ? `<span class="mv" aria-hidden="true">Here</span>` : ""}</button>`;
    }).join("");
    return `<div class="wrap">
      <nav class="rail" aria-label="${esc(this._config.title)}">
        <div class="clock" aria-hidden="true"><b>${esc(c.time)}</b><span>${esc(c.short)}</span></div>
        <button class="ritem ${room.id === OVERVIEW ? "sel" : ""}" data-pick="${OVERVIEW}" aria-current="${room.id === OVERVIEW}" aria-label="Home: the whole house">
          <span class="dot home" aria-hidden="true"></span>
          <span class="nm"><b>Home</b><small>${lightsOn ? `${lightsOn} light${lightsOn > 1 ? "s" : ""} on` : "Everything at a glance"}</small></span></button>
        ${list}
        <div class="rfoot">
          ${lightsOn ? `<button class="pill" data-act="all-off"><ha-icon icon="mdi:lightbulb-group-off-outline"></ha-icon>All lights off</button>` : ""}
          ${this._canEdit() ? `<button class="pill" data-act="edit-all" aria-label="Edit rooms: rename, hide, reorder"><ha-icon icon="mdi:pencil"></ha-icon>Edit</button>` : ""}
        </div>
      </nav>
      <main class="main">${room.id === OVERVIEW ? this._overview(rooms) : this._roomPanel(room, rooms)}</main>
    </div>`;
  }

  /* ── Home: the whole house ───────────────────────────────────────────── */
  _overview(rooms) {
    const h = this._hass, c = this._clock(), w = this._weather();
    const all = rooms.flatMap((r) => r.items.map((s) => ({ s, r })));
    const lightsOn = all.filter(({ s }) => s.entity_id.startsWith("light.") && s.state === "on").length;
    const alarm = Object.values(h.states).find((x) => x.entity_id.startsWith("alarm_control_panel.") && x.state !== "unavailable");
    const people = Object.values(h.states).filter((x) => x.entity_id.startsWith("person."));
    const home = people.filter((p) => p.state === "home").length;
    const roomScenes = new Set(rooms.flatMap((r) => this._of(r, "scene")).map((s) => s.entity_id));
    const favs = (this._config.favourites || []).map((id) => h.states[id]).filter(Boolean);
    const scenes = [...favs.filter((s) => s.entity_id.startsWith("scene.")),
      ...Object.values(h.states).filter((s) => s.entity_id.startsWith("scene.") && !roomScenes.has(s.entity_id) && !(this._config.favourites || []).includes(s.entity_id)
        && !(this._config.hidden || []).includes(s.entity_id) && !(h.entities[s.entity_id] || {}).hidden)].slice(0, 8);
    const last = this._lastScene(scenes);
    const taps = all.filter(({ s }) => s.entity_id.startsWith("valve.") && this._isOn(s));
    const tiles = rooms.map((r) => { const t = this._tone(r);
      return `<button class="rtile ${t.cls}" data-pick="${esc(r.id)}" aria-label="${esc(r.name)}: ${esc(t.text)}. Open room.">
        <b><ha-icon icon="${esc(r.icon)}" aria-hidden="true"></ha-icon>${esc(r.name)}</b><span>${esc(t.text)}${this._motion(r) ? ` <i class="mv">· someone's here</i>` : ""}</span></button>`; }).join("");
    const bars = [], cards = [];
    favs.filter((s) => !s.entity_id.startsWith("scene.")).forEach((s) => {
      const d = s.entity_id.split(".")[0], r = this._homeOf(s.entity_id, rooms);
      if (["light", "switch", "remote", "fan", "input_boolean", "script", "button", "automation"].includes(d)) bars.push(this._square(s, r));
      else if (d === "valve") cards.push(this._tapCard(s, r));
      else if (d === "media_player") cards.push(this._mediaCard(s, r));
      else if (d === "climate") cards.push(this._climateTile(s, r));
      else if (d === "camera") cards.push(`<div class="card cam"><img data-cam="${esc(s.entity_id)}" alt="${esc(this._camName(s, r))}, latest snapshot"><span>${esc(this._camName(s, r))}</span></div>`);
      else if (d === "sensor" || d === "binary_sensor" || d === "weather") cards.push(this._readout(s, r));
      else cards.push(this._simpleTile(s, r));
    });
    const playing = all.map(({ s, r }) => ({ s, r })).find(({ s }) => s.entity_id.startsWith("media_player.") && s.state === "playing")
      || Object.values(h.states).filter((s) => s.entity_id.startsWith("media_player.") && s.state === "playing").map((s) => ({ s, r: null }))[0];
    return `
      <header class="hhead">
        <div class="hl"><div class="big">${esc(c.time)}</div><div class="sub">${esc(this._hello())} · ${esc(c.day)}</div></div>
        <div class="info">
          ${w ? `<div class="infoc"><small>Outside</small><b>${esc(w.temp)}</b><span>${esc([w.cond, w.humidity].filter(Boolean).join(" · "))}</span></div>` : ""}
          <div class="infoc"><small>Home</small><b>${people.length ? (home === people.length ? (people.length > 1 ? `All ${people.length}` : "Home") : home ? `${home} of ${people.length}` : "Nobody") : lightsOn ? `${lightsOn} on` : "All off"}</b>
            <span>${esc(alarm ? `Alarm ${({ disarmed: "off", armed_home: "on (home)", armed_away: "on (away)", armed_night: "on (night)", triggered: "going off!", arming: "arming", pending: "pending" }[alarm.state] || alarm.state)}` : lightsOn ? `${lightsOn} light${lightsOn > 1 ? "s" : ""} on` : "All lights off")}</span></div>
          ${this._canEdit() ? `<button class="iconbtn" data-act="edit-room" aria-label="Edit favourites"><ha-icon icon="mdi:pencil"></ha-icon></button>` : ""}
        </div>
      </header>
      ${scenes.length ? `<section class="scenes" aria-label="Scenes">${scenes.map((s) => `<button class="scene ${s.entity_id === last ? "last" : ""}" data-scene="${esc(s.entity_id)}">${esc(this._name(s))}</button>`).join("")}</section>` : ""}
      ${taps.length ? `<div class="lbl">Water running</div><div class="waters">${taps.map(({ s, r }) => this._tapCard(s, r)).join("")}</div>` : ""}
      <div class="lbl">Rooms</div>
      ${rooms.length ? `<div class="rtiles">${tiles}</div>` : `<div class="empty">No rooms yet. Give your devices an Area in Home Assistant and they'll show up here.</div>`}
      <div class="lbl">Favourites</div>
      ${bars.length || cards.length ? `${bars.length ? `<div class="squares">${bars.join("")}</div>` : ""}${cards.length ? `<div class="cards" style="margin-top:14px">${cards.join("")}</div>` : ""}`
        : `<div class="card favempty"><ha-icon icon="mdi:star-outline"></ha-icon><div><b>Pin what you use most</b><small>Lights, switches, a scene, the TV, a camera, the temperature: any device can be a favourite.</small></div>
           ${this._canEdit() ? `<button class="pill dark" data-act="edit-room"><ha-icon icon="mdi:plus"></ha-icon>Add favourites</button>` : ""}</div>`}
      ${playing ? this._nowPlaying(playing.s, playing.r) : ""}`;
  }
  _nowPlaying(s, room) {
    const a = s.attributes, playing = s.state === "playing";
    const what = [a.media_title, a.media_artist].filter(Boolean).join(" · ") || "Playing";
    return `<section class="np" aria-label="Now playing">
      <div class="art" style="${esc(bg(a.entity_picture))}" aria-hidden="true"></div>
      <div class="t"><b>${esc(what)}</b><small>${esc(this._name(s, room))}</small></div>
      <button class="play" data-svc="media_player.media_play_pause|${esc(s.entity_id)}" aria-label="${playing ? "Pause" : "Play"}"><ha-icon icon="${playing ? "mdi:pause" : "mdi:play"}"></ha-icon></button>
      <button class="iconbtn" data-svc="media_player.media_next_track|${esc(s.entity_id)}" aria-label="Next"><ha-icon icon="mdi:skip-next"></ha-icon></button>
      <button class="iconbtn" data-pick="${esc(room ? room.id : OVERVIEW)}" aria-label="Open ${esc(room ? room.name : "player")}"><ha-icon icon="mdi:chevron-right"></ha-icon></button>
    </section>`;
  }

  /* ── one room ────────────────────────────────────────────────────────── */
  _roomPanel(room, rooms) {
    const c = this._climate(room), moved = this._motion(room);
    const meta = [c.temp, c.humidity, moved ? "someone's here" : ""].filter(Boolean).join(" · ");
    const lights = this._of(room, "light"), anyOn = lights.some((s) => s.state === "on");
    const taps = this._of(room, "valve");
    const toggles = ["switch", "remote", "input_boolean", "fan", "script", "button", "automation"].flatMap((d) => this._of(room, d));
    const scenes = this._of(room, "scene"), last = this._lastScene(scenes);
    const cards = [
      ...this._of(room, "media_player").map((s) => this._mediaCard(s, room)),
      ...this._of(room, "climate").map((s) => this._climateTile(s, room)),
      ...this._of(room, "camera").filter((s) => s.state !== "unavailable" && !/map/i.test(s.entity_id + " " + (s.attributes.friendly_name || ""))).slice(0, 8).map((s) => { const n = this._camName(s, room); return `<div class="card cam"><img data-cam="${esc(s.entity_id)}" alt="${esc(n)}, latest snapshot"><span>${esc(n)}</span></div>`; }),
      ...["alarm_control_panel", "cover", "lock", "vacuum"].flatMap((d) => this._of(room, d)).map((s) => this._simpleTile(s, room)),
      // Smoke alarms, SOS buttons, doors… (motion only shows as "someone's here"), and any sensor added by hand.
      ...this._of(room, "binary_sensor").filter((s) => !MOTION.includes(s.attributes.device_class)).map((s) => this._readout(s, room)),
      ...this._of(room, "sensor").filter((s) => ((this._config.extra || {})[room.id] || []).includes(s.entity_id)).map((s) => this._readout(s, room)),
    ];
    const offCams = this._of(room, "camera").filter((s) => s.state === "unavailable" && !/map/i.test(s.entity_id));
    return `
      <header class="rhead">
        <div class="hl"><h2>${esc(room.name)}</h2>${meta ? `<div class="meta">${esc(meta)}</div>` : ""}</div>
        ${anyOn ? `<button class="pill dark" data-act="room-off"><ha-icon icon="mdi:lightbulb-off-outline"></ha-icon>Lights off</button>` : ""}
        ${this._canEdit() ? `<button class="iconbtn" data-act="edit-room" aria-label="Edit ${esc(room.name)}"><ha-icon icon="mdi:pencil"></ha-icon></button>` : ""}
      </header>
      ${scenes.length ? `<div class="chiprow" aria-label="Scenes">${scenes.map((s) => `<button class="chip ${s.entity_id === last ? "last" : ""}" data-scene="${esc(s.entity_id)}">${esc(this._name(s, room))}</button>`).join("")}</div>` : ""}
      ${taps.length ? `<div class="lbl">Water<small>${this._canWater() ? "turns itself off when the time's up" : "turns itself off after 15 minutes"}</small></div><div class="waters">${taps.map((s) => this._tapCard(s, room)).join("")}</div>` : ""}
      ${lights.length ? `<div class="lbl">Lights</div><div class="squares">${lights.map((s) => this._square(s, room)).join("")}</div>` : ""}
      ${toggles.length ? `<div class="lbl">Switches</div><div class="squares">${toggles.map((s) => this._square(s, room)).join("")}</div>` : ""}
      ${cards.length ? `<div class="lbl">More</div><div class="cards">${cards.join("")}</div>` : ""}
      ${offCams.length ? `<div class="card" style="margin-top:14px;background:var(--bad);border-color:var(--badLine)"><b style="color:var(--badInk)">${offCams.map((s) => esc(this._camName(s, room))).join(", ")} offline</b><small style="color:var(--mute)">Check the camera's power and Wi-Fi.</small></div>` : ""}
      ${!lights.length && !toggles.length && !taps.length && !cards.length ? `<div class="empty">Nothing to control in this room yet.</div>` : ""}`;
  }
  /** A big square button: lights, switches, fans, scripts. Lit lights that dim get a slider. */
  _square(s, room) {
    const d = s.entity_id.split(".")[0], name = this._name(s, room), gone = s.state === "unavailable";
    const run = d === "script" || d === "button";
    const on = !run && s.state === "on";
    const dims = d === "light" && (s.attributes.supported_color_modes || []).some((m) => m !== "onoff");
    const pct = on && d === "light" ? (s.attributes.brightness != null ? Math.max(1, Math.round(s.attributes.brightness / 2.55)) : 100) : 0;
    const icon = s.attributes.icon || { light: on ? "mdi:lightbulb-on" : "mdi:lightbulb-outline", fan: "mdi:fan", script: "mdi:play-circle-outline",
      button: "mdi:gesture-tap-button", automation: "mdi:robot", remote: "mdi:remote-tv" }[d] || (on ? "mdi:toggle-switch" : "mdi:toggle-switch-off-outline");
    const word = gone ? "Offline" : run ? "Tap to run" : on ? (dims ? `${pct}%` : "On") : "Off";
    const rgb = s.attributes.rgb_color, tint = on && rgb && s.attributes.color_mode && !["color_temp", "brightness", "onoff"].includes(s.attributes.color_mode)
      ? `box-shadow:inset 0 -6px 0 rgb(${rgb.join(",")})` : "";
    return `<div class="sq ${on ? "lit" : ""} ${gone ? "gone" : ""}" style="${tint}">
      <button class="hit" ${gone ? "disabled" : `data-toggle="${esc(s.entity_id)}"`} ${run ? "" : `aria-pressed="${on}"`} aria-label="${esc(name)}, ${esc(word)}">
        <span class="ic" aria-hidden="true"><ha-icon icon="${esc(icon)}"></ha-icon></span><span class="nm">${esc(name)}</span><span class="st">${esc(word)}</span></button>
      ${dims && on ? `<input type="range" min="1" max="100" value="${pct}" data-bright="${esc(s.entity_id)}" aria-label="${esc(name)} brightness">` : ""}
    </div>`;
  }
  /** A garden tap: off (5/15/30 minutes), running (ring counting down, off, +10), or offline. */
  _tapCard(s, room) {
    const name = this._tapName(s, room), id = esc(s.entity_id), can = this._canWater();
    const bat = this._battery(s), sprink = /sprinkl/i.test(s.entity_id + " " + (s.attributes.friendly_name || ""));
    const icon = s.attributes.icon || (sprink ? "mdi:sprinkler-variant" : "mdi:water-pump");
    if (s.state === "unavailable")
      return `<div class="tap bad"><div class="tapic" aria-hidden="true"><ha-icon icon="${esc(icon)}"></ha-icon></div>
        <div class="tx"><b>${esc(name)}</b><small>Offline: check the tap timer's batteries and Wi-Fi${bat != null ? ` (battery ${bat}%)` : ""}</small></div></div>`;
    if (this._isOn(s)) {
      const t = this._waterTimes(s), deg = Math.round(Math.min(1, t.left / t.total) * 360);
      return `<div class="tap on">
        <div class="ring" role="img" aria-label="${t.left} minutes left" style="background:conic-gradient(var(--waterInk) 0 ${deg}deg, var(--waterSoft) ${deg}deg 360deg)"><div><b>${t.left}</b><small>min</small></div></div>
        <div class="tx"><b>${esc(name)} on</b><small>Off at ${esc(this._hhmm(t.close))}${t.known ? "" : " (about)"}${bat != null ? ` · battery ${bat}%` : ""}</small></div>
        <div class="acts"><button class="dark" data-water="${id}|0">Turn off</button>${can ? `<button data-water="${id}|10|add" aria-label="Ten more minutes">+10 min</button>` : ""}</div></div>`;
    }
    return `<div class="tap"><div class="tapic" aria-hidden="true"><ha-icon icon="${esc(icon)}"></ha-icon></div>
      <div class="tx"><b>${esc(name)}</b><small>Off${bat != null ? ` · battery ${bat}%` : ""}</small></div>
      <div class="acts">${can ? [5, 15, 30].map((m) => `<button data-water="${id}|${m}" aria-label="${esc(name)} on for ${m} minutes">${m} min</button>`).join("")
        : `<button data-water="${id}|15" aria-label="Turn ${esc(name)} on">Turn on</button>`}</div></div>`;
  }
  _mediaCard(s, room) {
    const a = s.attributes, playing = s.state === "playing";
    const what = a.media_title ? [a.media_title, a.media_artist].filter(Boolean).join(" · ") : { off: "Off", idle: "Idle", paused: "Paused", standby: "Standby", unavailable: "Offline" }[s.state] || s.state;
    return `<div class="card media ${s.state === "unavailable" ? "gone" : ""}">
      <div class="art" style="${esc(bg(a.entity_picture))}" aria-hidden="true"></div>
      <div class="body">
        <div class="hd">${esc(this._name(s, room))}</div>
        <div class="big">${esc(what)}</div>
        <span class="ctl">
          <button class="round" data-svc="media_player.media_previous_track|${esc(s.entity_id)}" aria-label="Previous"><ha-icon icon="mdi:skip-previous"></ha-icon></button>
          <button class="round dark" data-svc="media_player.media_play_pause|${esc(s.entity_id)}" aria-label="${playing ? "Pause" : "Play"}"><ha-icon icon="${playing ? "mdi:pause" : "mdi:play"}"></ha-icon></button>
          <button class="round" data-svc="media_player.media_next_track|${esc(s.entity_id)}" aria-label="Next"><ha-icon icon="mdi:skip-next"></ha-icon></button>
        </span>
        ${a.volume_level != null ? `<input type="range" min="0" max="100" value="${Math.round(a.volume_level * 100)}" data-volume="${esc(s.entity_id)}" aria-label="${esc(this._name(s, room))} volume" style="width:100%">` : ""}
      </div></div>`;
  }
  _simpleTile(s, room) {
    const d = s.entity_id.split(".")[0], on = this._isOn(s);
    const icon = s.attributes.icon || { switch: on ? "mdi:toggle-switch" : "mdi:toggle-switch-off-outline", fan: "mdi:fan", cover: on ? "mdi:blinds-open" : "mdi:blinds",
      lock: s.state === "locked" ? "mdi:lock" : "mdi:lock-open-variant", vacuum: "mdi:robot-vacuum", script: "mdi:play-circle-outline", light: "mdi:lightbulb-outline",
      button: "mdi:gesture-tap-button", input_boolean: on ? "mdi:toggle-switch" : "mdi:toggle-switch-off-outline", automation: "mdi:robot", remote: "mdi:remote-tv", valve: "mdi:water-pump", alarm_control_panel: s.state === "disarmed" ? "mdi:shield-off-outline" : "mdi:shield-home" }[d] || "mdi:gesture-tap";
    const word = { locked: "Locked", unlocked: "Unlocked", open: "Open", closed: "Closed", cleaning: "Cleaning", docked: "Docked", returning: "Returning",
      on: "On", off: "Off", unavailable: "Offline", disarmed: "Off", armed_home: "On (home)", armed_away: "On (away)", armed_night: "On (night)", triggered: "Going off!", arming: "Arming" }[s.state] || s.state;
    const extra = d === "vacuum" ? `<span class="ctl">
        <button class="mode" data-svc="vacuum.start|${esc(s.entity_id)}">Clean</button>
        <button class="mode" data-svc="vacuum.return_to_base|${esc(s.entity_id)}">Dock</button></span>` : d === "cover" ? `<span class="ctl">
        <button class="mode" data-svc="cover.open_cover|${esc(s.entity_id)}">Open</button>
        <button class="mode" data-svc="cover.stop_cover|${esc(s.entity_id)}">Stop</button>
        <button class="mode" data-svc="cover.close_cover|${esc(s.entity_id)}">Close</button></span>` : "";
    const warn = d === "lock" && s.state === "unlocked" || d === "alarm_control_panel" && s.state === "triggered";
    return `<div class="card ${on && d !== "lock" ? "on" : ""} ${s.state === "unavailable" ? "gone" : ""}" style="${warn ? "background:var(--bad);border-color:var(--badLine)" : ""}">
      <button class="tog" data-toggle="${esc(s.entity_id)}" aria-label="${esc(this._name(s, room))}, ${esc(word)}">
        <span class="ic" aria-hidden="true"><ha-icon icon="${esc(icon)}"></ha-icon></span><span><b>${esc(this._name(s, room))}</b><small>${esc(word)}</small></span></button>${extra}</div>`;
  }
  _climateTile(s, room) {
    const a = s.attributes, target = a.temperature, cur = a.current_temperature;
    const modes = (a.hvac_modes || []).filter((m) => MODES.includes(m));
    return `<div class="card climate ${s.state === "unavailable" ? "gone" : ""}">
      <div class="hd">${esc(this._name(s, room))}${cur != null ? ` · room ${esc(cur)}°` : ""}${a.hvac_action ? " · " + esc(a.hvac_action) : ""}</div>
      <span class="ctl"><span class="dial">${target != null ? esc(target) + "°" : "—"}</span>
        ${target != null ? `<button class="round" data-temp="${esc(s.entity_id)}|-${a.target_temp_step || 0.5}" aria-label="Lower temperature">−</button>
        <button class="round" data-temp="${esc(s.entity_id)}|${a.target_temp_step || 0.5}" aria-label="Raise temperature">+</button>` : ""}</span>
      <span class="ctl">${modes.map((m) => `<button class="mode ${s.state === m ? "sel" : ""}" data-svc="climate.set_hvac_mode|${esc(s.entity_id)}|${m}" aria-pressed="${s.state === m}">${MODE_WORD[m]}</button>`).join("")}</span>
    </div>`;
  }

  /* ── night: a dim clock when nobody's using the screen ──────────────── */
  _nightCfg() { const n = this._config.night; if (!n) return null; return { start: 22, end: 6, idle: 120, ...(typeof n === "object" ? n : {}) }; }
  _nightNow() {
    const n = this._nightCfg(); if (!n) return false;
    const h = new Date().getHours(), late = n.start > n.end ? h >= n.start || h < n.end : h >= n.start && h < n.end;
    return late && Date.now() - (this._touched || 0) > n.idle * 1000;
  }
  _nightView(rooms) {
    const c = this._clock(), w = this._weather();
    const all = rooms.flatMap((r) => r.items.map((s) => ({ s, r })));
    const lit = all.filter(({ s }) => s.entity_id.startsWith("light.") && s.state === "on");
    const locks = Object.values(this._hass.states).filter((s) => s.entity_id.startsWith("lock."));
    const taps = all.filter(({ s }) => s.entity_id.startsWith("valve.") && this._isOn(s));
    const chips = [];
    if (locks.length) chips.push(locks.every((l) => l.state === "locked") ? ["", "Doors locked"] : ["on", `${this._name(locks.find((l) => l.state !== "locked"))} unlocked`]);
    chips.push(lit.length ? ["on", lit.length === 1 ? `${lit[0].r.name} light still on` : `${lit.length} lights still on`] : ["", "All lights off"]);
    taps.forEach(({ s, r }) => chips.push(["water", `${this._tapName(s, r)} on · ${this._waterTimes(s).left} min`]));
    return `<div class="night" role="button" tabindex="0" aria-label="Wake the screen">
      <div class="nc"><b>${esc(c.time)}</b><span>${esc([new Date().toLocaleDateString(undefined, { weekday: "long" }), w ? `${w.temp} outside` : ""].filter(Boolean).join(" · "))}</span></div>
      <div class="nchips">${chips.map(([k, t]) => `<span class="nchip"><i class="${k}"></i>${esc(t)}</span>`).join("")}
        ${lit.length ? `<button data-act="all-off">All lights off</button>` : ""}</div>
      <div class="nh">Touch the screen to wake it</div></div>`;
  }

  _wireFocus(rooms, room) {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-pick]").forEach((b) => b.addEventListener("click", () => {
      this._room = b.dataset.pick; try { localStorage.setItem("ghost-rooms-room", this._room); } catch (e) { /* ignore */ }
      this._sig = null; this._render();
      const box = this.shadowRoot.querySelector("ha-card.kiosk"); if (box) box.scrollTop = 0;
      const main = this.shadowRoot.querySelector(".main"); if (!box && main && main.getBoundingClientRect().top < 0) main.scrollIntoView({ block: "start" });
    }));
    root.querySelectorAll("[data-act='edit-all']").forEach((b) => b.addEventListener("click", () => { this._focusRoom = this._room; this._room = null; this._startEdit(); }));
    root.querySelectorAll("[data-act='edit-room']").forEach((b) => b.addEventListener("click", () => { this._focusRoom = this._room; this._startEdit(); }));
    root.querySelectorAll("[data-water]").forEach((b) => b.addEventListener("click", () => {
      const [id, m, add] = b.dataset.water.split("|"), mins = parseInt(m, 10);
      b.disabled = true;
      const done = this._canWater() ? this._call("ghost", "water", { entity_id: id, minutes: mins, add: add === "add" })
        : this._call("valve", mins ? "open_valve" : "close_valve", { entity_id: id });
      Promise.resolve(done).catch((e) => { b.disabled = false; alert("Couldn't change the tap: " + (e && e.message ? e.message : e)); });
    }));
    // Camera snapshots, refreshed every 10 s while shown. The card fetches them itself and keeps them between
    // redraws (the room is redrawn often), three at a time: the browser allows only 6 requests at once to
    // Home Assistant, and the cameras send full-size pictures. Every camera is fetched once when the card
    // opens too, so a room's cameras appear straight away instead of a second or two each.
    const cams = [...root.querySelectorAll("[data-cam]")];
    const show = () => cams.forEach((img) => { const u = (this._camPics || {})[img.dataset.cam]; if (u && img.src !== u) img.src = u; });
    cams.forEach((img) => (img.onerror = () => { const card = img.closest(".cam"); if (card) card.style.display = "none"; }));
    this._camShow = show; show();
    // Battery cameras wake up for every picture, which drains them: they're never fetched ahead of time
    // and refresh once a minute instead of every 10 s.
    let ticks = 0;
    const refresh = () => { ticks++; this._fetchCams(cams.map((img) => img.dataset.cam).filter((id) => !this._onBattery(id) || ticks % 6 === 1)); };
    if (!this._camsPrimed) { this._camsPrimed = true;
      const everyCam = this._rooms().flatMap((r) => this._of(r, "camera")).map((x) => x.entity_id).filter((id) => !/map/i.test(id) && !this._onBattery(id));
      const here = new Set(cams.map((img) => img.dataset.cam));
      this._fetchCams([...here, ...everyCam.filter((id) => !here.has(id))]);
    } else if (cams.length) refresh();
    if (cams.length) this._camTimer = setInterval(() => { if (this.isConnected && !document.hidden) refresh(); }, 10000);
  }

  /** Is this camera battery powered (its device has a battery sensor)? */
  _onBattery(id) {
    const e = this._hass.entities[id]; if (!e || !e.device_id) return false;
    return Object.values(this._hass.entities).some((x) => x.device_id === e.device_id && x.entity_id.startsWith("sensor.")
      && /battery/.test(x.entity_id) && !/state/.test(x.entity_id));
  }

  /** Fetch these cameras' latest pictures, three at a time, into this._camPics (blob URLs). */
  async _fetchCams(ids) {
    if (this._camBusy || !ids.length) return; this._camBusy = true;
    const cache = (this._camPics = this._camPics || {}), queue = [...new Set(ids)];
    const one = async (id) => {
      const st = this._hass.states[id], u = st && st.attributes.entity_picture; if (!u) return;
      const stop = new AbortController(), t = setTimeout(() => stop.abort(), 12000);
      try {
        const r = await fetch(u + (u.includes("?") ? "&" : "?") + "t=" + Date.now(), { signal: stop.signal, cache: "no-store" });
        if (r.ok) { const old = cache[id]; cache[id] = URL.createObjectURL(await r.blob());
          if (old) setTimeout(() => URL.revokeObjectURL(old), 30000); if (this._camShow) this._camShow(); }
      } catch (e) { /* slow or offline camera: keep its last picture */ }
      clearTimeout(t);
    };
    const worker = async () => { while (queue.length && this.isConnected) await one(queue.shift()); };
    try { await Promise.all([worker(), worker(), worker()]); } finally { this._camBusy = false; }
  }

  _overviewRoom() {
    const items = (this._config.favourites || []).map((id) => this._hass.states[id]).filter(Boolean);
    return { id: OVERVIEW, name: "Overview", haName: "Overview", icon: "mdi:view-dashboard-outline", items };
  }
  /** The room a device lives in, so its name drops the room prefix only where that still reads well. */
  _homeOf(id, rooms) { return rooms.find((r) => r.items.some((s) => s.entity_id === id)) || null; }
  _readout(s, room) {
    const d = s.entity_id.split(".")[0], a = s.attributes, name = this._name(s, room);
    let big = { unavailable: "Offline", unknown: "—" }[s.state] || s.state, small = name, icon = a.icon || "mdi:gauge";
    if (d === "weather") { big = a.temperature != null ? `${Math.round(a.temperature)}°` : "—"; small = `${name} · ${(s.state || "").replace(/-/g, " ")}`; icon = "mdi:weather-partly-cloudy"; }
    else if (d === "binary_sensor") { const dc = a.device_class; big = s.state === "on" ? ({ door: "Open", window: "Open", garage_door: "Open", motion: "Movement", occupancy: "Occupied", moisture: "Wet", smoke: "Smoke!", safety: "Help!", gas: "Gas!", carbon_monoxide: "CO!" }[dc] || "On") : ({ door: "Closed", window: "Closed", garage_door: "Closed", motion: "Clear", occupancy: "Clear", moisture: "Dry", smoke: "Clear", safety: "OK", gas: "Clear", carbon_monoxide: "Clear" }[dc] || "Off");
      icon = a.icon || ({ door: "mdi:door", window: "mdi:window-closed-variant", motion: "mdi:motion-sensor", garage_door: "mdi:garage" }[dc] || "mdi:checkbox-blank-circle-outline"); }
    else { const n = parseFloat(s.state); if (!isNaN(n)) big = `${Math.round(n * 10) / 10}${a.unit_of_measurement ? (a.unit_of_measurement === "°C" || a.unit_of_measurement === "°F" ? "°" : " " + a.unit_of_measurement) : ""}`;
      icon = a.icon || ({ temperature: "mdi:thermometer", humidity: "mdi:water-percent", power: "mdi:flash", energy: "mdi:lightning-bolt", battery: "mdi:battery" }[a.device_class] || "mdi:gauge"); }
    return `<div class="card readout" role="group" aria-label="${esc(name)}: ${esc(big)}"><ha-icon icon="${esc(icon)}" aria-hidden="true"></ha-icon><div><div class="big">${esc(big)}</div><small>${esc(small)}</small></div></div>`;
  }
  _editFavs() {
    const favs = this._draft.favourites;
    return this._editTop("Edit favourites", "Add any device to the Overview. Arrows change the order; lights and switches show as bars, everything else as cards.") +
      `<div class="tiles">
      <div class="tile edit add">
        <span class="label"><ha-icon icon="mdi:star-plus-outline"></ha-icon> Add a favourite</span>
        <input type="text" data-search placeholder="Search lights, TV, camera, temperature…" aria-label="Search for a device to add to favourites" value="${esc(this._query || "")}">
        <div class="results" data-results></div>
      </div>
      ${favs.map((id, i) => { const s = this._hass.states[id], nm = s ? this._haName(s, null) : id;
        return `<div class="tile edit">
        <span class="row"><span class="state">${esc(id.split(".")[0].replace("_", " "))}${s ? "" : " · missing"}</span>
          <span class="ctl"><button class="mode" data-fmove="${i}|-1" aria-label="Move ${esc(nm)} earlier" ${i === 0 ? "disabled" : ""}>◀</button>
          <button class="mode" data-fmove="${i}|1" aria-label="Move ${esc(nm)} later" ${i === favs.length - 1 ? "disabled" : ""}>▶</button>
          <button class="mode" data-funfav="${esc(id)}" aria-label="Remove ${esc(nm)} from favourites"><ha-icon icon="mdi:star-off-outline"></ha-icon></button></span></span>
        <span class="label">${esc(nm)}</span></div>`; }).join("")}</div>`;
  }
  _wireFavs() {
    const root = this.shadowRoot, f = this._draft.favourites, redraw = () => { this._sig = null; this._render(); };
    root.querySelectorAll("[data-fmove]").forEach((b) => b.addEventListener("click", () => {
      const [i, dir] = b.dataset.fmove.split("|").map((x) => parseInt(x, 10)), j = i + dir;
      if (j < 0 || j >= f.length) return; [f[i], f[j]] = [f[j], f[i]]; redraw();
    }));
    root.querySelectorAll("[data-funfav]").forEach((b) => b.addEventListener("click", () => { const i = f.indexOf(b.dataset.funfav); if (i >= 0) f.splice(i, 1); redraw(); }));
    const box = root.querySelector("[data-search]"), out = root.querySelector("[data-results]");
    const show = () => {
      this._query = box.value;
      const q = box.value.trim().toLowerCase(), have = new Set(f);
      if (q.length < 2) { out.innerHTML = q ? "" : `<small style="color:var(--mute)">Type at least two letters.</small>`; return; }
      const hits = Object.values(this._hass.states).filter((s) => FAV_DOMAINS.includes(s.entity_id.split(".")[0]) && !have.has(s.entity_id) &&
        ((s.attributes.friendly_name || "").toLowerCase().includes(q) || s.entity_id.includes(q)))
        .sort((a, b) => FAV_DOMAINS.indexOf(a.entity_id.split(".")[0]) - FAV_DOMAINS.indexOf(b.entity_id.split(".")[0])).slice(0, 12);
      out.innerHTML = hits.length ? hits.map((s) => `<button data-add="${esc(s.entity_id)}">${esc(this._haName(s, null))}<small>${esc(s.entity_id)}</small></button>`).join("")
        : `<small style="color:var(--mute)">Nothing matches “${esc(box.value.trim())}”.</small>`;
      out.querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () => { f.push(b.dataset.add); this._query = ""; redraw(); }));
    };
    box.addEventListener("input", show); show();
    root.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", async () => {
      const act = b.dataset.edit;
      if (act === "back" || act === "cancel") { this._stopEdit(); return; }
      b.disabled = true; b.textContent = "Saving…";
      this._config = { ...this._saved, ...this._draft };
      try { await this._save(); this._saved = { ...this._saved, ...this._draft }; this._stopEdit(); }
      catch (e) { b.disabled = false; b.textContent = "Save"; alert("Couldn't save: " + (e && e.message ? e.message : e)); }
    }));
  }

  /* ── edit mode: rename, re-icon, hide and reorder; saved into this dashboard ── */
  _canEdit() { return !!(this._hass && this._hass.user && this._hass.user.is_admin); }
  _startEdit() {
    const c = this._config;
    const extra = {}; Object.entries(c.extra || {}).forEach(([k, v]) => (extra[k] = [...(v || [])]));
    this._draft = { names: { ...(c.names || {}) }, icons: { ...(c.icons || {}) }, hidden: [...(c.hidden || [])], order: [...(c.order || [])], extra, favourites: [...(c.favourites || [])] };
    this._saved = this._config;
    this._config = { ...c, ...this._draft };
    this._edit = true; this._sig = null; this._render();
  }
  _stopEdit() {
    this._edit = false; this._query = ""; this._config = this._saved || this._config; this._sig = null; this._pending = false;
    if (this._focusRoom) { this._room = this._focusRoom; this._focusRoom = null; }
    this._render();
  }
  _editTop(title, hint) {
    return `<div class="top">
        ${this._room && this._room !== OVERVIEW ? `<button class="pill back" data-edit="back"><ha-icon icon="mdi:chevron-left"></ha-icon>All rooms</button>` : ""}
        <span class="title">${esc(title)}</span><span class="sub"></span>
        <button class="pill" data-edit="cancel">Cancel</button>
        <button class="pill amber" data-edit="save"><ha-icon icon="mdi:check"></ha-icon>Save</button>
      </div><div class="hint">${esc(hint)}</div>`;
  }
  _editGrid(rooms) {
    return this._editTop("Edit rooms", "Rename a room or give it an icon (e.g. mdi:sofa). Arrows reorder; the eye hides a room. Leave a name empty to use Home Assistant's. Open a room to rename or hide its devices.") +
      `<div class="grid editing">${rooms.map((r, i) => `<div class="room edit ${r.hidden ? "hid" : ""}">
        <span class="row"><span class="badge"><ha-icon icon="${esc(r.icon)}"></ha-icon></span>
          <span class="ctl"><button class="mode" data-move="${esc(r.id)}|-1" aria-label="Move ${esc(r.name)} earlier" ${i === 0 ? "disabled" : ""}>◀</button>
          <button class="mode" data-move="${esc(r.id)}|1" aria-label="Move ${esc(r.name)} later" ${i === rooms.length - 1 ? "disabled" : ""}>▶</button>
          <button class="mode" data-hide="${esc(r.id)}" aria-label="${r.hidden ? "Show" : "Hide"} ${esc(r.name)}"><ha-icon icon="${r.hidden ? "mdi:eye-off" : "mdi:eye"}"></ha-icon></button></span></span>
        <input type="text" data-name="${esc(r.id)}" value="${esc((this._draft.names || {})[r.id] || "")}" placeholder="${esc(r.haName)}" aria-label="Name for ${esc(r.haName)}">
        <input type="text" class="small" data-icon="${esc(r.id)}" value="${esc((this._draft.icons || {})[r.id] || "")}" placeholder="${esc(r.icon)}" aria-label="Icon for ${esc(r.haName)}">
        <button class="mode" data-open="${esc(r.id)}">Edit devices ›</button>
      </div>`).join("")}</div>`;
  }
  _editRoom(room) {
    const hidden = new Set(this._draft.hidden);
    const added = new Set((this._draft.extra || {})[room.id] || []);
    const items = room.items.filter((s) => s.entity_id.split(".")[0] !== "sensor" || added.has(s.entity_id));
    return this._editTop(`Edit ${room.name}`, "Rename a device, hide it, or pick the room it really lives in (that also updates its Area in Home Assistant). Leave a name empty to use Home Assistant's. Add any other device with the search box.") +
      `<div class="tiles">
      <div class="tile edit add">
        <span class="label"><ha-icon icon="mdi:plus-circle-outline"></ha-icon> Add a device</span>
        <input type="text" data-search placeholder="Search lights, switches, scripts…" aria-label="Search for a device to add to ${esc(room.name)}" value="${esc(this._query || "")}">
        <div class="results" data-results></div>
      </div>
      ${items.map((s) => `<div class="tile edit ${hidden.has(s.entity_id) ? "hid" : ""}">
        <span class="row"><span class="state">${esc(s.entity_id.split(".")[0].replace("_", " "))}${added.has(s.entity_id) ? " · added" : ""}</span>
          <span class="ctl"><button class="mode" data-fav="${esc(s.entity_id)}" aria-pressed="${this._draft.favourites.includes(s.entity_id)}" aria-label="${this._draft.favourites.includes(s.entity_id) ? "Remove from" : "Add to"} favourites: ${esc(this._haName(s, room))}"><ha-icon icon="${this._draft.favourites.includes(s.entity_id) ? "mdi:star" : "mdi:star-outline"}" style="${this._draft.favourites.includes(s.entity_id) ? "color:#ffb347" : ""}"></ha-icon></button>
          ${added.has(s.entity_id) ? `<button class="mode" data-remove="${esc(s.entity_id)}" aria-label="Remove ${esc(this._haName(s, room))} from ${esc(room.name)}">Remove</button>` : `<button class="mode" data-hide="${esc(s.entity_id)}" aria-label="${hidden.has(s.entity_id) ? "Show" : "Hide"} ${esc(this._haName(s, room))}"><ha-icon icon="${hidden.has(s.entity_id) ? "mdi:eye-off" : "mdi:eye"}"></ha-icon></button>`}</span></span>
        ${this._hass.entities[s.entity_id] && !added.has(s.entity_id) ? `<select data-area="${esc(s.entity_id)}" aria-label="Room for ${esc(this._haName(s, room))}">
          ${room.unplaced ? `<option value="">Choose a room…</option>` : ""}${this._areaOptions(room.unplaced ? "" : room.id)}</select>` : ""}
        <input type="text" data-name="${esc(s.entity_id)}" value="${esc((this._draft.names || {})[s.entity_id] || "")}" placeholder="${esc(this._haName(s, room))}" aria-label="Name for ${esc(this._haName(s, room))}">
      </div>`).join("")}</div>`;
  }
  _areaOptions(cur) {
    const skip = new Set(this._config.exclude_areas || []);
    return Object.values(this._hass.areas || {}).filter((a) => !skip.has(a.area_id)).sort((a, b) => a.name.localeCompare(b.name))
      .map((a) => `<option value="${esc(a.area_id)}" ${a.area_id === cur ? "selected" : ""}>${esc(a.name)}</option>`).join("");
  }
  _readInputs() {
    const d = this._draft;
    this.shadowRoot.querySelectorAll("[data-name]").forEach((i) => { const v = i.value.trim(); if (v) d.names[i.dataset.name] = v; else delete d.names[i.dataset.name]; });
    this.shadowRoot.querySelectorAll("[data-icon]").forEach((i) => { const v = i.value.trim(); if (/^[a-z]+:[a-z0-9-]+$/.test(v)) d.icons[i.dataset.icon] = v; else delete d.icons[i.dataset.icon]; });
    this._config = { ...this._saved, ...d };
  }
  _wireEdit(rooms, room) {
    const root = this.shadowRoot, redraw = () => { this._readInputs(); this._sig = null; this._render(); };
    root.querySelectorAll("[data-hide]").forEach((b) => b.addEventListener("click", () => {
      const id = b.dataset.hide, h = this._draft.hidden, i = h.indexOf(id);
      if (i < 0) h.push(id); else h.splice(i, 1);
      redraw();
    }));
    root.querySelectorAll("[data-move]").forEach((b) => b.addEventListener("click", () => {
      const [id, dir] = b.dataset.move.split("|");
      const ids = rooms.map((r) => r.id), i = ids.indexOf(id), j = i + parseInt(dir, 10);
      if (j < 0 || j >= ids.length) return;
      [ids[i], ids[j]] = [ids[j], ids[i]];
      this._draft.order = ids;
      redraw();
    }));
    if (room) {
      const box = root.querySelector("[data-search]"), out = root.querySelector("[data-results]");
      const show = () => {
        this._query = box.value;
        const q = box.value.trim().toLowerCase(), have = new Set(room.items.map((s) => s.entity_id));
        if (q.length < 2) { out.innerHTML = q ? "" : `<small style="color:var(--mute)">Type at least two letters.</small>`; return; }
        const useful = (s) => { const d = s.entity_id.split(".")[0];
          return ADDABLE.includes(d) && (d !== "sensor" || ["temperature", "humidity"].includes(s.attributes.device_class)); };
        const hits = Object.values(this._hass.states).filter((s) => useful(s) && !have.has(s.entity_id) &&
          ((s.attributes.friendly_name || "").toLowerCase().includes(q) || s.entity_id.includes(q))).slice(0, 12);
        out.innerHTML = hits.length ? hits.map((s) => `<button data-add="${esc(s.entity_id)}">${esc(s.attributes.friendly_name || s.entity_id)}<small>${esc(s.entity_id)}</small></button>`).join("")
          : `<small style="color:var(--mute)">Nothing matches “${esc(box.value.trim())}”.</small>`;
        out.querySelectorAll("[data-add]").forEach((b) => b.addEventListener("click", () => {
          const ex = this._draft.extra; (ex[room.id] = ex[room.id] || []).push(b.dataset.add);
          const hi = this._draft.hidden.indexOf(b.dataset.add); if (hi >= 0) this._draft.hidden.splice(hi, 1);
          this._query = ""; redraw();
        }));
      };
      box.addEventListener("input", show); show();
      root.querySelectorAll("[data-fav]").forEach((b) => b.addEventListener("click", () => {
        const f = this._draft.favourites, i = f.indexOf(b.dataset.fav); if (i < 0) f.push(b.dataset.fav); else f.splice(i, 1); redraw();
      }));
      root.querySelectorAll("[data-area]").forEach((sel) => sel.addEventListener("change", async () => {
        if (!sel.value) return;
        sel.disabled = true;
        const id = sel.dataset.area, move = (extra) =>
          this._hass.callWS({ type: "config/entity_registry/update", entity_id: id, area_id: sel.value, ...extra });
        try { await move({}); }
        catch (e) {
          // Home Assistant won't give a room to an entity that borrows its device's name (a device's
          // main entity, e.g. a Tuya Local remote). Give it its own name, the one shown, and try again.
          const shown = (this._hass.states[id] && this._hass.states[id].attributes.friendly_name) || id;
          try { if (!(e && e.code === "invalid_info")) throw e; await move({ name: shown }); }
          catch (e2) { sel.disabled = false; alert("Couldn't move it: " + (e2 && e2.message ? e2.message : e2)); return; }
        }
        setTimeout(redraw, 400);
      }));
      root.querySelectorAll("[data-remove]").forEach((b) => b.addEventListener("click", () => {
        const list = this._draft.extra[room.id] || []; const i = list.indexOf(b.dataset.remove);
        if (i >= 0) list.splice(i, 1); if (!list.length) delete this._draft.extra[room.id];
        redraw();
      }));
    }
    root.querySelectorAll("[data-open]").forEach((b) => b.addEventListener("click", () => { this._readInputs(); this._room = b.dataset.open; this._sig = null; this._render(); }));
    root.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", async () => {
      const act = b.dataset.edit;
      if (act === "back") { this._readInputs(); this._room = null; this._sig = null; this._render(); return; }
      if (act === "cancel") { this._stopEdit(); return; }
      this._readInputs();
      b.disabled = true; b.textContent = "Saving…";
      try { await this._save(); this._saved = { ...this._saved, ...this._draft }; this._stopEdit(); }
      catch (e) { b.disabled = false; b.textContent = "Save"; alert("Couldn't save: " + (e && e.message ? e.message : e)); }
    }));
  }
  /** Write the names, icons, hidden items and order into this card's entry in the dashboard. */
  async _save() {
    const path = (window.location.pathname.split("/")[1]) || null;
    const urlPath = path === "lovelace" ? null : path;
    const lovelace = await this._hass.callWS({ type: "lovelace/config", url_path: urlPath });
    const d = this._draft, clean = (o) => Object.fromEntries(Object.entries(o).filter(([, v]) => v));
    let found = 0;
    const visit = (node) => {
      if (Array.isArray(node)) return node.forEach(visit);
      if (!node || typeof node !== "object") return;
      if (node.type === "custom:ghost-rooms-card") {
        found++;
        node.names = clean(d.names); node.icons = clean(d.icons); node.hidden = [...new Set(d.hidden)]; node.order = d.order;
        node.extra = Object.fromEntries(Object.entries(d.extra || {}).filter(([, v]) => v && v.length).map(([k, v]) => [k, [...new Set(v)]]));
        node.favourites = [...new Set(d.favourites || [])];
        ["names", "icons", "extra"].forEach((k) => { if (!Object.keys(node[k]).length) delete node[k]; });
        ["hidden", "order", "favourites"].forEach((k) => { if (!node[k].length) delete node[k]; });
      }
      Object.values(node).forEach(visit);
    };
    visit(lovelace);
    if (!found) throw new Error("this card isn't in the dashboard's saved layout (is the dashboard in YAML mode?)");
    await this._hass.callWS({ type: "lovelace/config/save", url_path: urlPath, config: lovelace });
  }


  _wire(rooms, room) {
    const root = this.shadowRoot;
    root.querySelectorAll("[data-room]").forEach((b) => b.addEventListener("click", () => { this._room = b.dataset.room; this._sig = null; this._render(); }));
    root.querySelectorAll("[data-act]").forEach((b) => b.addEventListener("click", () => {
      const act = b.dataset.act;
      if (act === "back") { this._room = null; this._sig = null; this._render(); return; }
      if (act === "edit") { this._startEdit(); return; }
      if (act !== "room-off" && act !== "all-off") return;      // edit buttons have their own handlers
      const lights = (act === "room-off" ? this._of(room, "light") : rooms.flatMap((r) => this._of(r, "light"))).filter((s) => s.state === "on").map((s) => s.entity_id);
      if (lights.length) this._call("light", "turn_off", { entity_id: lights });
    }));
    root.querySelectorAll("[data-scene]").forEach((b) => b.addEventListener("click", () => this._call("scene", "turn_on", { entity_id: b.dataset.scene })));
    root.querySelectorAll("[data-toggle]").forEach((b) => b.addEventListener("click", () => { const st = this._hass.states[b.dataset.toggle]; if (st) this._toggle(st); }));
    root.querySelectorAll("[data-svc]").forEach((b) => b.addEventListener("click", () => {
      const [svc, id, mode] = b.dataset.svc.split("|"), [d, s] = svc.split(".");
      this._call(d, s, mode ? { entity_id: id, hvac_mode: mode } : { entity_id: id });
    }));
    root.querySelectorAll("[data-temp]").forEach((b) => b.addEventListener("click", () => {
      const [id, step] = b.dataset.temp.split("|"), st = this._hass.states[id];
      if (st && st.attributes.temperature != null) this._call("climate", "set_temperature", { entity_id: id, temperature: Math.round((st.attributes.temperature + parseFloat(step)) * 10) / 10 });
    }));
    const slider = (attr, fn) => root.querySelectorAll(`[${attr}]`).forEach((r) => {
      const start = () => { this._dragging = true; };
      const end = () => { this._dragging = false; if (this._pending) { this._pending = false; this._sig = null; this.hass = this._hass; } };
      r.addEventListener("pointerdown", start); r.addEventListener("touchstart", start, { passive: true });
      r.addEventListener("change", () => { fn(r.getAttribute(attr), parseInt(r.value, 10)); end(); });
      r.addEventListener("pointerup", end); r.addEventListener("pointercancel", end); r.addEventListener("touchend", end);
    });
    slider("data-bright", (id, v) => this._call("light", "turn_on", { entity_id: id, brightness_pct: v }));
    slider("data-volume", (id, v) => this._call("media_player", "volume_set", { entity_id: id, volume_level: v / 100 }));
  }
}

if (!customElements.get("ghost-rooms-card")) {
  customElements.define("ghost-rooms-card", GhostRoomsCard);
  window.customCards = window.customCards || [];
  window.customCards.push({ type: "ghost-rooms-card", name: "Ghost Rooms", description: "Every room on a calm wall-tablet panel: big buttons, garden taps that count down, a night clock." });
  console.info(`%c GHOST-ROOMS-CARD %c ${GRC_VERSION} `, "background:#8e7bff;color:#04050f", "background:#04050f;color:#b9a6ff");
}
