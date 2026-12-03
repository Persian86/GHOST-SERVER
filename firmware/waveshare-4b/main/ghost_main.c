#include <math.h>
#include <stdio.h>
#include <string.h>
#include <stdatomic.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/ringbuf.h"
#include "freertos/queue.h"
#include "freertos/semphr.h"
#include "esp_system.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "esp_websocket_client.h"
#include "esp_codec_dev.h"
#include "esp_log.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "lvgl.h"
#include "bsp/esp-bsp.h"
#include "bsp/display.h"
#include "ghost_config.h"
#include "ghost_wifi_ui.h"
#include "ghost_audio.h"
#include "ghost_wake.h"
#include "ghost_ota.h"
#include "ghost_motion.h"
#include "ghost_rules.h"
#include "ghost_art.h"
#include "cJSON.h"
#include <ctype.h>
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "freertos/idf_additions.h"

enum {IDLE, CONNECTING, LISTENING, THINKING, SPEAKING, ERROR_STATE, SETUP};
static atomic_int state = SETUP;
static atomic_int mic_level;
static atomic_int speech_level;
static atomic_bool auto_finish;
static atomic_bool continuous_supported,remote_follow_up,follow_up;
static atomic_int output_volume=70;
static atomic_bool audio_ready;
static atomic_bool abort_turn, finish_turn, remote_done, disconnected, cert_rejected;
static ghost_config_t config;
static esp_codec_dev_handle_t microphone, speaker;
static esp_websocket_client_handle_t socket_client;
static RingbufHandle_t playback;
static QueueHandle_t commands;
static lv_obj_t *avatar, *mouth, *status_label, *talk_label, *talk_button;
static lv_obj_t *sparkles[10];
static lv_obj_t *end_button,*setup_button;
static lv_obj_t *mic_meter,*mic_caption;
static lv_obj_t *eyes[2],*irises[2],*brows[2],*arms[2],*shadow;
static ghost_motion_t motion;
// Weather card. The websocket task fills `incoming` and raises card_ready; the
// LVGL task copies it and builds the panel once. The panel is opaque and never
// changes while shown, and Ghost's face is hidden underneath it, so a card
// costs nothing per frame (no extra redraws competing with the wake word).
typedef struct {char dow[8];int hi,lo,rain;char desc[20];} card_day_t;
typedef struct {char city[28];int temp;char desc[28];bool day;int days;card_day_t day_info[3];} weather_card_t;
static weather_card_t incoming;
static portMUX_TYPE card_mux=portMUX_INITIALIZER_UNLOCKED;
static atomic_bool card_ready;
static lv_obj_t *card_panel;
static int64_t card_until;
// Where the avatar sits on the 480x480 screen (centred near the top).
#define AVATAR_X ((480-(int)ghost_art_body.header.w)/2)
#define AVATAR_Y 40   // clear of the Setup button in the top-right corner
static const lv_image_dsc_t *const mouths[GHOST_ART_MOUTHS]={&ghost_art_mouth0,&ghost_art_mouth1,
    &ghost_art_mouth2,&ghost_art_mouth3,&ghost_art_mouth4,&ghost_art_mouth5};
static const lv_image_dsc_t *const arm_left[GHOST_ART_ARM_POSES]={&ghost_art_arm_l0,&ghost_art_arm_l1,
    &ghost_art_arm_l2,&ghost_art_arm_l3,&ghost_art_arm_l4,&ghost_art_arm_l5,&ghost_art_arm_l6};
static const lv_image_dsc_t *const arm_right[GHOST_ART_ARM_POSES]={&ghost_art_arm_r0,&ghost_art_arm_r1,
    &ghost_art_arm_r2,&ghost_art_arm_r3,&ghost_art_arm_r4,&ghost_art_arm_r5,&ghost_art_arm_r6};
static char error_text[160] = "Tap Ghost to try again";
static char packet[4097];
static char voice_pin[GHOST_PIN_MAX];
static int64_t connect_started;
static bool connect_secure;
static int packet_opcode;

bool ghost_audio_ready(void) {return audio_ready;}
int ghost_audio_volume(void) {return output_volume;}

static esp_err_t apply_volume(int volume)
{
    if(esp_codec_dev_set_out_vol(speaker,volume)!=ESP_OK) return ESP_FAIL;
    return esp_codec_dev_set_out_mute(speaker,volume==0)==ESP_OK?ESP_OK:ESP_FAIL;
}

esp_err_t ghost_audio_set_volume(int volume)
{
    if(volume<0 || volume>100) return ESP_ERR_INVALID_ARG;
    if(!audio_ready) return ESP_ERR_INVALID_STATE;
    int previous=output_volume;
    if(volume==previous) return ESP_OK;
    esp_err_t result=apply_volume(volume);
    if(result==ESP_OK) {
        nvs_handle_t handle;
        result=nvs_open("ghost_audio",NVS_READWRITE,&handle);
        if(result==ESP_OK) {
            result=nvs_set_u8(handle,"volume",(uint8_t)volume);
            if(result==ESP_OK) result=nvs_commit(handle);
            nvs_close(handle);
        }
    }
    if(result==ESP_OK) output_volume=volume;
    else apply_volume(previous);
    return result;
}

static void status_message(const char *message)
{
    if (bsp_display_lock(1000)) {
        lv_label_set_text(status_label,message);
        bsp_display_unlock();
    }
}

static lv_obj_t *shape(lv_obj_t *parent, int x, int y, int w, int h, uint32_t color, int radius)
{
    lv_obj_t *obj=lv_obj_create(parent);
    lv_obj_remove_style_all(obj);
    lv_obj_set_pos(obj,x,y); lv_obj_set_size(obj,w,h);
    lv_obj_set_style_bg_color(obj,lv_color_hex(color),0);
    lv_obj_set_style_bg_opa(obj,LV_OPA_COVER,0);
    lv_obj_set_style_radius(obj,radius,0);
    lv_obj_remove_flag(obj,LV_OBJ_FLAG_SCROLLABLE);
    return obj;
}

static void user_tap(lv_event_t *event)
{
    if (state == SETUP || ghost_wifi_ui_visible()) return;
    int command = state == IDLE || state == ERROR_STATE ? 1 : state == LISTENING ? 2 : 3;
    xQueueSend(commands,&command,0);
}

static void end_tap(lv_event_t *event)
{
    int command=3;
    if(state==CONNECTING || state==LISTENING || state==THINKING || state==SPEAKING)
        xQueueSend(commands,&command,0);
}

static void setup_touch(lv_event_t *event)
{
    if(lv_event_get_code(event)!=LV_EVENT_CLICKED) return;
    if(state==CONNECTING || state==LISTENING || state==THINKING || state==SPEAKING) {
        lv_label_set_text(status_label,"Finish or cancel the conversation before opening Wi-Fi settings.");return;
    }
    ghost_wifi_ui_open();
}

static void set_opa(void *obj, int32_t value)
{
    lv_obj_set_style_opa(obj,(lv_opa_t)value,0);
}

// Buttons fade out when Ghost is idle and nobody has touched the screen for a
// while; the next touch anywhere brings them back. While hidden they can't be
// pressed, so the first touch only reveals them and never starts a conversation.
static void show_controls(bool show)
{
    static bool shown=true;
    if(show==shown) return;
    shown=show;
    lv_obj_t *buttons[]={setup_button,talk_button,end_button};
    for(int i=0;i<3;i++) {
        lv_obj_t *b=buttons[i];
        if(show) lv_obj_add_flag(b,LV_OBJ_FLAG_CLICKABLE);
        else lv_obj_remove_flag(b,LV_OBJ_FLAG_CLICKABLE);
        lv_anim_delete(b,set_opa);
        lv_anim_t a;lv_anim_init(&a);
        lv_anim_set_var(&a,b);lv_anim_set_exec_cb(&a,set_opa);
        lv_anim_set_values(&a,lv_obj_get_style_opa(b,0),show?LV_OPA_COVER:LV_OPA_TRANSP);
        lv_anim_set_duration(&a,show?180:600);
        lv_anim_start(&a);
    }
}

static lv_obj_t *card_label(lv_obj_t *parent,int x,int y,int w,const lv_font_t *font,uint32_t color,const char *text)
{
    lv_obj_t *l=lv_label_create(parent);
    lv_obj_set_pos(l,x,y);
    if(w>0) {lv_obj_set_width(l,w);lv_label_set_long_mode(l,LV_LABEL_LONG_MODE_DOTS);}
    lv_obj_set_style_text_font(l,font,0);lv_obj_set_style_text_color(l,lv_color_hex(color),0);
    lv_label_set_text(l,text);
    return l;
}

// A small weather symbol from plain shapes: sun or moon, cloud, rain.
static void weather_icon(lv_obj_t *parent,int x,int y,int size,const char *desc,bool day)
{
    char d[32];int i=0;
    for(;desc[i] && i<31;i++) d[i]=(char)tolower((unsigned char)desc[i]);
    d[i]=0;
    bool rain=strstr(d,"rain")||strstr(d,"shower")||strstr(d,"drizzle")||strstr(d,"storm");
    bool cloud=rain||strstr(d,"cloud")||strstr(d,"overcast")||strstr(d,"fog")||strstr(d,"mist");
    bool clear=!cloud||strstr(d,"partly")||strstr(d,"mainly");
    int s=size;
    if(clear) {
        lv_obj_t *sun=shape(parent,x+s*45/100,y,s*48/100,s*48/100,day?0xffc94a:0xe8e2c4,LV_RADIUS_CIRCLE);
        if(!day) {lv_obj_t *bite=shape(parent,x+s*58/100,y-s*4/100,s*40/100,s*40/100,0x241b3d,LV_RADIUS_CIRCLE);(void)bite;}
        (void)sun;
    }
    if(cloud) {
        uint32_t c=rain?0x9aa3bf:0xd9dcec;
        shape(parent,x+s*8/100,y+s*30/100,s*44/100,s*44/100,c,LV_RADIUS_CIRCLE);
        shape(parent,x+s*30/100,y+s*20/100,s*50/100,s*50/100,c,LV_RADIUS_CIRCLE);
        shape(parent,x,y+s*46/100,s*92/100,s*26/100,c,s*13/100);
    }
    if(rain) for(int k=0;k<3;k++)
        shape(parent,x+s*20/100+k*s*24/100,y+s*80/100,s*6/100+2,s*18/100,0x6fb7ff,3);
}

static void hide_card(void)
{
    if(!card_panel) return;
    lv_obj_delete(card_panel);card_panel=NULL;
    lv_obj_remove_flag(avatar,LV_OBJ_FLAG_HIDDEN);lv_obj_remove_flag(shadow,LV_OBJ_FLAG_HIDDEN);
}

// Deleting the panel inside its own click handler is unsafe; the next frame does it.
static void card_tap(lv_event_t *event) {card_until=0;}

static void show_card(const weather_card_t *w)
{
    hide_card();
    lv_obj_add_flag(avatar,LV_OBJ_FLAG_HIDDEN);lv_obj_add_flag(shadow,LV_OBJ_FLAG_HIDDEN);
    lv_obj_t *p=card_panel=shape(lv_screen_active(),24,68,432,272,0x241b3d,22);
    lv_obj_add_flag(p,LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_event_cb(p,card_tap,LV_EVENT_CLICKED,NULL);
    char text[48];
    card_label(p,22,14,260,&lv_font_montserrat_20,0xb9b3cc,w->city[0]?w->city:"Weather");
    snprintf(text,sizeof text,"%d\xC2\xB0",w->temp);
    card_label(p,20,40,0,&lv_font_montserrat_48,0xffffff,text);
    card_label(p,22,98,270,&lv_font_montserrat_20,0xeeeafb,w->desc);
    weather_icon(p,312,18,96,w->desc,w->day);
    if(w->days) shape(p,18,136,396,2,0x3a2f57,1);
    for(int i=0;i<w->days;i++) {
        const card_day_t *d=&w->day_info[i];
        int x=14+i*136;
        card_label(p,x+8,148,0,&lv_font_montserrat_20,0xb9b3cc,d->dow);
        weather_icon(p,x+78,146,40,d->desc,true);
        snprintf(text,sizeof text,"%d\xC2\xB0 / %d\xC2\xB0",d->hi,d->lo);
        card_label(p,x+8,190,124,&lv_font_montserrat_24,0xffffff,text);
        card_label(p,x+8,222,124,&lv_font_montserrat_16,0xd2cde4,d->desc);
        if(d->rain>=0) {
            snprintf(text,sizeof text,"%d%% rain",d->rain);
            card_label(p,x+8,244,124,&lv_font_montserrat_16,0x6fb7ff,text);
        }
    }
    card_until=esp_timer_get_time()+(int64_t)GHOST_CARD_MS*1000;
    ESP_LOGW("ghost_card","Weather card shown: %d days",w->days);
}


// ── Ghost's outfit for the household modes ─────────────────────────────────
// Ghost Server's /api/v1/modes says whether Security Guard is on (a guard's
// peaked cap) or Ghost is Unplugged (the household's chosen unplugged hat).
// A small task asks every ~45 s while idle; the LVGL timer swaps the hat.
enum {HAT_NONE,HAT_GUARD,HAT_PLUG,HAT_TINFOIL,HAT_BUCKET,HAT_MINER};
static atomic_int want_hat=HAT_NONE;
static int shown_hat=-1;
static lv_obj_t *hat;
#define HY(y) ((y)+60)        /* hat container starts 60 px above the body image */

static void dot(lv_obj_t *p,int cx,int cy,int d,uint32_t color) {shape(p,cx-d/2,cy-d/2,d,d,color,LV_RADIUS_CIRCLE);}

static void build_hat(int kind)
{
    if(hat) {lv_obj_delete(hat);hat=NULL;}
    if(kind==HAT_NONE || !avatar) return;
    hat=lv_obj_create(avatar);lv_obj_remove_style_all(hat);
    lv_obj_set_pos(hat,0,-60);lv_obj_set_size(hat,ghost_art_body.header.w,100);
    lv_obj_add_flag(hat,LV_OBJ_FLAG_OVERFLOW_VISIBLE);
    lv_obj_remove_flag(hat,LV_OBJ_FLAG_SCROLLABLE|LV_OBJ_FLAG_CLICKABLE);
    const int cx=GHOST_ART_CX;
    switch(kind) {
    case HAT_GUARD:                                    // navy peaked cap, chequered band, visor, badge
        shape(hat,cx-72,HY(-24),144,42,0x16224a,18);
        for(int i=0;i<12;i++) shape(hat,cx-68+i*11,HY(12),11,12,(i%2)?0xffffff:0x16224a,0);
        shape(hat,cx-56,HY(22),112,10,0x09090f,5);
        dot(hat,cx,HY(-4),22,0xe6b850);dot(hat,cx,HY(-4),8,0xffffff);
        break;
    case HAT_PLUG: {                                   // beanie with its power plug pulled out
        shape(hat,cx-66,HY(-14),132,40,0x3a3a42,26);
        shape(hat,cx-72,HY(14),144,14,0xffb347,7);
        for(int i=0;i<=8;i++) {float t=i/8.0f;dot(hat,cx+(int)(t*78),HY(-14-(int)(sinf(t*3.14159f)*22)),6,0x8a8a96);}
        shape(hat,cx+74,HY(-34),20,24,0xffffff,4);
        shape(hat,cx+77,HY(-10),3,10,0xe6b850,1);shape(hat,cx+88,HY(-10),3,10,0xe6b850,1);
        break;}
    case HAT_TINFOIL:                                  // a stack of foil tiers making a cone
        for(int i=0;i<7;i++) {int w=128-i*18;shape(hat,cx-w/2,HY(10-i*7),w,9,i%2?0xdde0e8:0xc4c8d2,3);}
        shape(hat,cx-76,HY(16),152,8,0xc4c8d2,4);
        break;
    case HAT_BUCKET:                                   // off-grid bucket hat
        shape(hat,cx-58,HY(-20),116,40,0xa89668,16);
        shape(hat,cx-58,HY(6),116,8,0x36ac70,2);
        shape(hat,cx-86,HY(16),172,14,0x82724c,7);
        break;
    case HAT_MINER:                                    // hard hat with a lamp
        shape(hat,cx-68,HY(-20),136,46,0xf6c430,40);
        shape(hat,cx-80,HY(18),160,10,0xf6c430,5);
        dot(hat,cx,HY(0),28,0x241b35);dot(hat,cx,HY(0),18,0xfff4be);
        break;
    }
}

static int hat_named(const char *name)
{
    if(!name) return HAT_PLUG;
    if(!strcmp(name,"none")) return HAT_NONE;
    if(!strcmp(name,"tinfoil_hat")) return HAT_TINFOIL;
    if(!strcmp(name,"bucket_hat")) return HAT_BUCKET;
    if(!strcmp(name,"miner_helmet")) return HAT_MINER;
    return HAT_PLUG;
}

static void animate(lv_timer_t *timer)
{
    static int last=-1;
    static int last_wake=-1,last_wifi=-1;
    static int64_t previous_frame,report_at;
    static unsigned frame_count,slow_frames,max_frame_ms;
    if(ghost_wifi_ui_visible()) {previous_frame=report_at=0;frame_count=slow_frames=max_frame_ms=0;return;}
    int64_t now=esp_timer_get_time();
    unsigned elapsed=previous_frame?(unsigned)((now-previous_frame)/1000):33;
    previous_frame=now;frame_count++;
    if(elapsed>max_frame_ms) max_frame_ms=elapsed;
    if(elapsed>80) slow_frames++;
    if(!report_at) report_at=now;
    if(now-report_at>=5000000) {
        ESP_LOGW("ghost_motion","Frames=%u slow_over_80ms=%u max_interval_ms=%u",frame_count,slow_frames,max_frame_ms);
        report_at=now;frame_count=slow_frames=max_frame_ms=0;
    }
    int wanted_hat=want_hat;
    if(wanted_hat!=shown_hat) {shown_hat=wanted_hat;build_hat(wanted_hat);}
    if(card_ready) {
        weather_card_t w;
        taskENTER_CRITICAL(&card_mux);w=incoming;card_ready=false;taskEXIT_CRITICAL(&card_mux);
        show_card(&w);
    }
    if(card_panel && now>card_until) hide_card();
    int current=state;
    static int64_t busy_at;
    if(current!=IDLE) busy_at=now;
    show_controls(ghost_controls_visible(current!=IDLE,(int64_t)lv_display_get_inactive_time(NULL),
        (now-busy_at)/1000,GHOST_CONTROLS_HIDE_MS));
    ghost_pose_t pose=current==LISTENING?GHOST_ATTENTIVE:current==THINKING?GHOST_PONDER:
        current==SPEAKING?GHOST_TALK:current==CONNECTING?GHOST_WAIT:
        current==ERROR_STATE?GHOST_CONCERNED:GHOST_REST;
    ghost_motion_frame_t f;
    ghost_motion_step(&motion,elapsed/1000.0f,pose,speech_level/100.0f,&f);
    // The desktop/phone avatar as a still picture with a live face. The body
    // never moves: redrawing the 270x330 picture from flash every frame
    // starved the frame rate and the wake-word model (0.3.5-0.3.7: ~18 fps,
    // wake detect ~300 ms, flicker). Only the small eye and mouth patches
    // redraw, and only when they actually change.
    // Reactions (like the desktop): perk up when Ghost is woken, a happy
    // squint and big smile when it finishes answering, brows down on error.
    enum {REACT_NONE,REACT_PERK,REACT_HAPPY};
    static int prev_state=-1,reaction=REACT_NONE;
    static int64_t reaction_until;
    if(prev_state!=current) {
        if((prev_state==IDLE || prev_state==ERROR_STATE) && current==CONNECTING) {reaction=REACT_PERK;reaction_until=now+700000;}
        else if(prev_state==SPEAKING && current==IDLE) {reaction=REACT_HAPPY;reaction_until=now+1600000;}
        else if(current!=IDLE) reaction=REACT_NONE;
        prev_state=current;
    }
    if(reaction!=REACT_NONE && now>=reaction_until) reaction=REACT_NONE;
    // Night mode: after 10 quiet minutes the backlight dims and Ghost sleeps
    // (eyes shut, no movement). The wake word keeps listening; a touch or
    // "Hey Ghost" wakes it. Brightness changes only on the transition.
    // An error left on screen ("Tap to retry", "Connection lost") counts as resting too: the
    // wake word still listens there, and before 0.3.22 it kept the backlight at full all night.
    bool resting=current==IDLE || current==ERROR_STATE;
    static int64_t used_at;
    if(!resting) used_at=now;
    bool asleep=ghost_sleepy(resting,(int64_t)lv_display_get_inactive_time(NULL),(now-used_at)/1000);
    // Bright while in use or just touched / woken, dim when nobody's using it, lowest asleep.
    static int shown_light=-1;
    int light=ghost_brightness_step(shown_light,ghost_brightness(resting,
        (int64_t)lv_display_get_inactive_time(NULL),(now-used_at)/1000));
    if(light!=shown_light) {
        bsp_display_brightness_set(light);
        if(shown_light<0 || light==GHOST_BRIGHT_ON || light==GHOST_BRIGHT_DIM || light==GHOST_BRIGHT_SLEEP)
            ESP_LOGI("ghost_light","Backlight %d%% (state %d)",light,current);
        shown_light=light;
    }
    static int shown_blink=-1,shown_gx=99,shown_gy=99,shown_brow=99;
    int blink=256-(int)lroundf(f.blink*240);
    // Ease the happy squint in and out (~0.25 s) instead of snapping, which
    // read as a flicker at the end of a conversation.
    static float happy=0;
    happy+=((reaction==REACT_HAPPY?1.0f:0.0f)-happy)*0.25f;
    if(happy<0.02f) happy=0;
    int squint=256-(int)lroundf(happy*126.0f);
    if(blink>squint) blink=squint;
    if(asleep) blink=40;
    if(blink<32) blink=32;
    int gaze_x=asleep?0:2*(int)lroundf(fmaxf(-6,fminf(6,f.gaze_x*1.2f))/2.0f);
    int gaze_y=asleep?0:2*(int)lroundf(fmaxf(-4,fminf(4,f.gaze_y))/2.0f);
    int brow=(int)lroundf(f.brow);
    if(reaction==REACT_PERK) brow=-4;
    else if(reaction==REACT_HAPPY) brow=-2;
    else if(current==ERROR_STATE) brow=3;
    if(asleep) brow=1;
    for(int side=0;side<2;side++) {
        if(blink!=shown_blink) lv_obj_set_style_transform_scale_y(eyes[side],blink,0);
        if(gaze_x!=shown_gx || gaze_y!=shown_gy)
            lv_obj_set_pos(irises[side],(ghost_art_eye.header.w-ghost_art_iris.header.w)/2+gaze_x,
                (ghost_art_eye.header.h-ghost_art_iris.header.h)/2+gaze_y);
        if(brow!=shown_brow) lv_obj_set_y(brows[side],GHOST_ART_BROW_Y+brow);
    }
    shown_blink=blink;shown_gx=gaze_x;shown_gy=gaze_y;shown_brow=brow;
    // Friendly open smile at rest (like the desktop); speech opens it further.
    int shape_index=current==SPEAKING?1+(int)lroundf(f.mouth*4.0f):current==ERROR_STATE?0:2;
    if(reaction==REACT_HAPPY) shape_index=3;
    if(asleep) shape_index=0;
    if(shape_index<0) shape_index=0;
    if(shape_index>=GHOST_ART_MOUTHS) shape_index=GHOST_ART_MOUTHS-1;
    static int shown_mouth=-1;
    if(shape_index!=shown_mouth) {lv_image_set_src(mouth,mouths[shape_index]);shown_mouth=shape_index;}
    // Arms: seven real cloth poses rendered from the avatar model (low ..
    // raised), so the arm always stays joined to the body. A smoothed pose
    // value eases between them; the picture only swaps when the nearest pose
    // changes, so only the two small arm patches ever redraw.
    static float arm_pose[2]={GHOST_ART_ARM_REST,GHOST_ART_ARM_REST};
    static int shown_arm[2]={GHOST_ART_ARM_REST,GHOST_ART_ARM_REST};
    {
        float t=now/1000000.0f,level=speech_level/100.0f;
        for(int side=0;side<2;side++) {
            float phase=side?2.1f:0.0f,target;
            if(current==SPEAKING) target=3.4f+(0.8f+1.6f*level)*sinf(t*3.2f+phase);
            else if(current==LISTENING) target=4.6f+0.4f*sinf(t*1.4f+phase);
            else if(current==THINKING || current==CONNECTING) target=side?5.6f:2.6f;
            else if(current==ERROR_STATE) target=1.0f;
            else target=3.0f+0.7f*sinf(t*0.9f+phase);
            if(reaction==REACT_PERK) target=6.0f;
            else if(reaction==REACT_HAPPY) target=5.0f;
            if(asleep) target=2.0f;
            arm_pose[side]+=(target-arm_pose[side])*0.12f;
            int pose=(int)lroundf(arm_pose[side]);
            if(pose<0) pose=0;
            if(pose>=GHOST_ART_ARM_POSES) pose=GHOST_ART_ARM_POSES-1;
            if(pose!=shown_arm[side]) {
                lv_image_set_src(arms[side],side?arm_right[pose]:arm_left[pose]);
                shown_arm[side]=pose;
            }
        }
    }
    lv_bar_set_value(mic_meter,current==LISTENING?mic_level:0,LV_ANIM_OFF);
    int wake=ghost_wake_enabled();
    int wifi=ghost_wifi_ready();
    static char shown_ota[48];
    const char *ota=ghost_ota_status();
    bool ota_changed=strcmp(ota,shown_ota)!=0;
    if (current==last && wake==last_wake && wifi==last_wifi && !ota_changed) return;
    strlcpy(shown_ota,ota,sizeof(shown_ota));
    last_wake=wake;last_wifi=wifi;
    last=current;
    if(current==LISTENING) {lv_obj_remove_flag(mic_meter,LV_OBJ_FLAG_HIDDEN);lv_obj_remove_flag(mic_caption,LV_OBJ_FLAG_HIDDEN);}
    else {lv_obj_add_flag(mic_meter,LV_OBJ_FLAG_HIDDEN);lv_obj_add_flag(mic_caption,LV_OBJ_FLAG_HIDDEN);}
    const char *labels[]={!wifi?"Waiting for Wi-Fi... Ghost keeps trying":"", "Connecting to Ghost...",
        follow_up?"Anything else? Listening...":auto_finish?"Listening - pause when finished":"Listening - tap when finished",
        "Thinking...", "Speaking", error_text, "Setting up Ghost"};
    if (current!=SETUP) lv_label_set_text(status_label,current==IDLE && ota[0]?ota:labels[current]);
    bool active=current==CONNECTING || current==LISTENING || current==THINKING || current==SPEAKING;
    if(active) {
        lv_obj_remove_flag(end_button,LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_width(talk_button,300);lv_obj_align(talk_button,LV_ALIGN_BOTTOM_LEFT,20,-14);
    } else {
        lv_obj_add_flag(end_button,LV_OBJ_FLAG_HIDDEN);
        lv_obj_set_width(talk_button,320);lv_obj_align(talk_button,LV_ALIGN_BOTTOM_MID,0,-14);
    }
    if(active && current!=LISTENING) lv_obj_add_state(talk_button,LV_STATE_DISABLED);
    else lv_obj_remove_state(talk_button,LV_STATE_DISABLED);
    lv_label_set_text(talk_label,current==IDLE || current==ERROR_STATE ? "Tap to talk" :
        current==LISTENING ? "Send now" : "Please wait...");
    lv_obj_set_style_bg_color(talk_button,lv_color_hex(current==LISTENING?0x3c766c:0x65508c),0);
}

static void build_ui(void)
{
    lv_obj_t *screen=lv_screen_active();
    lv_obj_set_style_bg_color(screen,lv_color_hex(0x110924),0);
    lv_obj_set_style_text_color(screen,lv_color_hex(0xeeeafb),0);
    lv_obj_t *setup=setup_button=lv_button_create(screen);
    lv_obj_set_size(setup,94,48); lv_obj_align(setup,LV_ALIGN_TOP_RIGHT,-18,12);
    lv_obj_set_style_bg_color(setup,lv_color_hex(0x302943),0);
    lv_obj_add_event_cb(setup,setup_touch,LV_EVENT_ALL,NULL);
    lv_obj_t *setup_text=lv_label_create(setup);lv_label_set_text(setup_text,"Setup");lv_obj_center(setup_text);
    mic_caption=lv_label_create(screen);lv_label_set_text(mic_caption,"Mic");lv_obj_set_pos(mic_caption,24,59);
    mic_meter=lv_bar_create(screen);lv_obj_set_pos(mic_meter,64,65);lv_obj_set_size(mic_meter,180,8);
    lv_bar_set_range(mic_meter,0,100);lv_obj_set_style_bg_color(mic_meter,lv_color_hex(0x6fddb0),LV_PART_INDICATOR);
    lv_obj_add_flag(mic_meter,LV_OBJ_FLAG_HIDDEN);lv_obj_add_flag(mic_caption,LV_OBJ_FLAG_HIDDEN);
    ghost_motion_init(&motion,esp_random());
    static const lv_point_t sparkle_at[10]={{40,92},{432,118},{58,330},{418,300},{62,150},
        {372,404},{26,214},{452,222},{86,450},{404,176}};
    for(int i=0;i<10;i++) {
        sparkles[i]=lv_image_create(screen);lv_image_set_src(sparkles[i],&ghost_art_sparkle);
        lv_obj_set_pos(sparkles[i],sparkle_at[i].x,sparkle_at[i].y);
        lv_obj_set_style_opa(sparkles[i],(lv_opa_t)(90+(i*37)%120),0);
    }
    shadow=shape(screen,165,AVATAR_Y+ghost_art_body.header.h+4,150,12,0x05030c,LV_RADIUS_CIRCLE);
    lv_obj_set_style_bg_opa(shadow,45,0);
    avatar=lv_obj_create(screen);lv_obj_remove_style_all(avatar);
    lv_obj_set_size(avatar,ghost_art_body.header.w,ghost_art_body.header.h);lv_obj_set_pos(avatar,AVATAR_X,AVATAR_Y);
    lv_obj_remove_flag(avatar,LV_OBJ_FLAG_SCROLLABLE|LV_OBJ_FLAG_CLICKABLE);
    lv_obj_add_flag(avatar,LV_OBJ_FLAG_OVERFLOW_VISIBLE);       // hats sit above the body image
    lv_obj_t *body=lv_image_create(avatar);lv_image_set_src(body,&ghost_art_body);lv_obj_set_pos(body,0,0);
    arms[0]=lv_image_create(avatar);lv_image_set_src(arms[0],arm_left[GHOST_ART_ARM_REST]);
    lv_obj_set_pos(arms[0],GHOST_ART_ARM_L_X,GHOST_ART_ARM_L_Y);
    arms[1]=lv_image_create(avatar);lv_image_set_src(arms[1],arm_right[GHOST_ART_ARM_REST]);
    lv_obj_set_pos(arms[1],GHOST_ART_ARM_R_X,GHOST_ART_ARM_R_Y);
    int eye_w=ghost_art_eye.header.w,eye_h=ghost_art_eye.header.h;
    for(int side=0;side<2;side++) {
        int cx=GHOST_ART_CX+(side?GHOST_ART_EYE_DX:-GHOST_ART_EYE_DX);
        eyes[side]=lv_image_create(avatar);lv_image_set_src(eyes[side],&ghost_art_eye);
        lv_obj_set_pos(eyes[side],cx-eye_w/2,GHOST_ART_EYE_Y-eye_h/2);
        lv_obj_set_style_transform_pivot_y(eyes[side],eye_h/2,0);
        irises[side]=lv_image_create(eyes[side]);lv_image_set_src(irises[side],&ghost_art_iris);
        lv_obj_set_pos(irises[side],(eye_w-ghost_art_iris.header.w)/2,(eye_h-ghost_art_iris.header.h)/2);
        brows[side]=shape(avatar,cx-14,GHOST_ART_BROW_Y,28,4,0xb9b3cc,3);
    }
    mouth=lv_image_create(avatar);lv_image_set_src(mouth,mouths[2]);
    lv_obj_set_pos(mouth,GHOST_ART_CX-ghost_art_mouth0.header.w/2,GHOST_ART_MOUTH_Y-ghost_art_mouth0.header.h/4);
    status_label=lv_label_create(screen);
    lv_obj_set_width(status_label,440);lv_obj_set_height(status_label,56);
    lv_obj_set_style_text_align(status_label,LV_TEXT_ALIGN_CENTER,0);
    lv_obj_set_style_text_font(status_label,&lv_font_montserrat_20,0);
    lv_obj_align(status_label,LV_ALIGN_BOTTOM_MID,0,-76);
    talk_button=lv_button_create(screen);
    lv_obj_set_size(talk_button,320,56);lv_obj_align(talk_button,LV_ALIGN_BOTTOM_MID,0,-14);
    lv_obj_set_style_radius(talk_button,22,0);
    lv_obj_add_event_cb(talk_button,user_tap,LV_EVENT_CLICKED,NULL);
    talk_label=lv_label_create(talk_button);lv_obj_center(talk_label);
    lv_obj_set_style_text_font(talk_label,&lv_font_montserrat_20,0);
    end_button=lv_button_create(screen);lv_obj_set_size(end_button,120,56);
    lv_obj_align(end_button,LV_ALIGN_BOTTOM_RIGHT,-20,-14);
    lv_obj_set_style_bg_color(end_button,lv_color_hex(0x493d68),0);
    lv_obj_add_event_cb(end_button,end_tap,LV_EVENT_CLICKED,NULL);
    lv_obj_t *end_label=lv_label_create(end_button);lv_label_set_text(end_label,"End");lv_obj_center(end_label);
    lv_obj_add_flag(end_button,LV_OBJ_FLAG_HIDDEN);
    lv_timer_create(animate,33,NULL);
}


static bool screen_idle(void) {return state==IDLE || state==ERROR_STATE;}

// Asks Ghost Server which household modes are on (see build_hat). Only while
// idle, so it never competes with a conversation for memory or the network.
static void modes_task(void *arg)
{
    static char pem[GHOST_PIN_MAX],body[2048],url[200],auth[180];
    for(;;) {
        vTaskDelay(pdMS_TO_TICKS(shown_hat<0?5000:45000));
        if(state!=IDLE || !ghost_wifi_ready() || !config.key[0]) continue;
        int port=0;bool secure=ghost_server_pin(pem,sizeof(pem),&port);
        if(secure) {if(!ghost_https_url(config.server,port,"/api/v1/modes",url,sizeof(url))) continue;}
        else snprintf(url,sizeof(url),"%.150s/api/v1/modes",config.server);
        esp_http_client_config_t http={.url=url,.timeout_ms=8000,.disable_auto_redirect=true,
            .cert_pem=secure?pem:NULL,.skip_cert_common_name_check=secure};
        esp_http_client_handle_t client=esp_http_client_init(&http);
        if(!client) continue;
        snprintf(auth,sizeof(auth),"Bearer %.159s",config.key);
        esp_http_client_set_header(client,"Authorization",auth);
        esp_http_client_set_header(client,"X-Ghost-Firmware",ghost_ota_version());
        int len=-1;
        if(esp_http_client_open(client,0)==ESP_OK && esp_http_client_fetch_headers(client)>=0 &&
            esp_http_client_get_status_code(client)==200)
            len=esp_http_client_read_response(client,body,sizeof(body)-1);
        esp_http_client_cleanup(client);
        if(len<=0) continue;
        ghost_ota_confirm();   // reached Ghost Server: a version on trial keeps itself
        body[len]=0;
        cJSON *json=cJSON_Parse(body);
        if(!json) continue;
        // Ghost Server offers an update for this screen (only once it's been approved there).
        const cJSON *fw=cJSON_GetObjectItemCaseSensitive(json,"firmware");
        const cJSON *fv=cJSON_GetObjectItemCaseSensitive(fw,"version");
        const cJSON *fs=cJSON_GetObjectItemCaseSensitive(fw,"sha256");
        const cJSON *fz=cJSON_GetObjectItemCaseSensitive(fw,"size");
        if(cJSON_IsString(fv) && cJSON_IsString(fs) && cJSON_IsNumber(fz) && strlen(fv->valuestring)<24 &&
            strspn(fv->valuestring,"0123456789.")==strlen(fv->valuestring)) {
            char path[64];snprintf(path,sizeof(path),"/api/v1/firmware/%s/app.bin",fv->valuestring);
            static char fw_url[200];
            bool built=secure?ghost_https_url(config.server,port,path,fw_url,sizeof(fw_url)):
                snprintf(fw_url,sizeof(fw_url),"%.130s%s",config.server,path)<(int)sizeof(fw_url);
            if(built) ghost_ota_offer(fv->valuestring,fs->valuestring,(int)fz->valuedouble,fw_url,auth,secure?pem:NULL,screen_idle);
        }
        const cJSON *guard=cJSON_GetObjectItemCaseSensitive(json,"guard");
        const cJSON *unplugged=cJSON_GetObjectItemCaseSensitive(json,"unplugged");
        const cJSON *choice=cJSON_GetObjectItemCaseSensitive(json,"unplugged_hat");
        want_hat=cJSON_IsTrue(guard)?HAT_GUARD:cJSON_IsTrue(unplugged)?
            hat_named(cJSON_IsString(choice)?choice->valuestring:NULL):HAT_NONE;
        cJSON_Delete(json);
    }
}

static void fail(const char *message)
{
    if(state==ERROR_STATE) return;
    strlcpy(error_text,message,sizeof(error_text));
    ESP_LOGW("ghost_voice","%s",error_text);
    state=ERROR_STATE; abort_turn=true;
}

static void card_string(char *dst,size_t capacity,const cJSON *item)
{
    ghost_card_text(dst,capacity,cJSON_IsString(item)?item->valuestring:"");
}

static int card_int(const cJSON *item,int fallback)
{
    if(!cJSON_IsNumber(item)) return fallback;
    double v=item->valuedouble;
    return v<-99?-99:v>999?999:(int)v;
}

// Runs on the websocket task: validate and copy, nothing touches LVGL here.
static void take_card(const cJSON *json)
{
    const cJSON *kind=cJSON_GetObjectItemCaseSensitive(json,"kind");
    if(!cJSON_IsString(kind) || strcmp(kind->valuestring,"weather")) {
        ESP_LOGW("ghost_card","Ignored card kind=%s",cJSON_IsString(kind)?kind->valuestring:"?");return;
    }
    const cJSON *temp=cJSON_GetObjectItemCaseSensitive(json,"temp");
    if(!cJSON_IsNumber(temp)) {ESP_LOGW("ghost_card","Weather card without temperature");return;}
    weather_card_t w={0};
    card_string(w.city,sizeof w.city,cJSON_GetObjectItemCaseSensitive(json,"city"));
    card_string(w.desc,sizeof w.desc,cJSON_GetObjectItemCaseSensitive(json,"desc"));
    w.temp=card_int(temp,0);
    w.day=!cJSON_IsFalse(cJSON_GetObjectItemCaseSensitive(json,"day"));
    const cJSON *days=cJSON_GetObjectItemCaseSensitive(json,"days"),*day;
    cJSON_ArrayForEach(day,days) {
        if(w.days>=3 || !cJSON_IsArray(day) || cJSON_GetArraySize(day)<5) continue;
        card_day_t *d=&w.day_info[w.days++];
        card_string(d->dow,sizeof d->dow,cJSON_GetArrayItem(day,0));
        d->hi=card_int(cJSON_GetArrayItem(day,1),0);d->lo=card_int(cJSON_GetArrayItem(day,2),0);
        card_string(d->desc,sizeof d->desc,cJSON_GetArrayItem(day,3));
        d->rain=card_int(cJSON_GetArrayItem(day,4),-1);
        if(d->rain>100) d->rain=100;
    }
    taskENTER_CRITICAL(&card_mux);incoming=w;card_ready=true;taskEXIT_CRITICAL(&card_mux);
    ESP_LOGW("ghost_card","Weather card received: %s %d, %d days",w.city,w.temp,w.days);
}

static void websocket_event(void *arg,esp_event_base_t base,int32_t event_id,void *event_data)
{
    esp_websocket_event_data_t *data=event_data;
    if (event_id==WEBSOCKET_EVENT_CONNECTED) {
        ESP_LOGW("ghost_voice","Connected secure=%d in %lld ms internal_free=%u",(int)connect_secure,
            (long long)((esp_timer_get_time()-connect_started)/1000),
            (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
        return;
    }
    if (event_id==WEBSOCKET_EVENT_DISCONNECTED || event_id==WEBSOCKET_EVENT_ERROR) {
        // esp-tls reports every failed handshake with a pinned certificate as "verify
        // flags", -1 when the check never ran (the server restarting mid-handshake).
        // Only a real refusal is looked into, and only after the turn (see below).
        uint32_t flags=(uint32_t)data->error_handle.esp_tls_cert_verify_flags;
        if(connect_secure && flags && flags!=UINT32_MAX) cert_rejected=true;
        ESP_LOGW("ghost_voice","Transport event=%ld close=%d handshake=%d errno=%d",(long)event_id,
            data->close_status_code,data->error_handle.esp_ws_handshake_status_code,data->error_handle.esp_transport_sock_errno);
        disconnected=true; return;
    }
    if (event_id!=WEBSOCKET_EVENT_DATA) return;
    if (data->op_code==0x8) {
        if (data->data_len>=2) {
            unsigned code=((unsigned char)data->data_ptr[0]<<8)|(unsigned char)data->data_ptr[1];
            ESP_LOGW("ghost_voice","WebSocket closed with code %u",code);
            if(code==4401 || code==4403) fail("Pair and approve this device on Ghost Server.");
            else if(code==4400) fail("Server rejected the audio stream (4400).");
            else if(code==4429) fail("Another voice session is active. Wait and retry.");
            else if(code==4426) fail("Server requires HTTPS. This LAN prototype needs a TLS upgrade.");
        }
        disconnected=true; return;
    }
    if (data->op_code==0x9 || data->op_code==0xa) return;
    // An empty frame carries nothing; skip it rather than end the conversation.
    if(data->payload_len==0 && data->data_len==0) {
        ESP_LOGW("ghost_voice","Ignored empty frame op=%d",(int)data->op_code);return;
    }
    if(data->payload_offset==0) packet_opcode=data->op_code;
    if(data->payload_len <= 0 || data->payload_len > 4096 || data->payload_offset<0 ||
        data->data_len<0 || data->payload_offset+data->data_len > data->payload_len) {
        ESP_LOGW("ghost_voice","Rejected frame op=%d payload_len=%d offset=%d data_len=%d",
            (int)data->op_code,(int)data->payload_len,(int)data->payload_offset,(int)data->data_len);
        fail("Invalid server reply.");return;
    }
    memcpy(packet+data->payload_offset,data->data_ptr,data->data_len);
    if(data->payload_offset+data->data_len!=data->payload_len) return;
    if(packet_opcode==0x2) {
        if (state!=THINKING && state!=SPEAKING) {fail("Unexpected audio. Tap to retry.");return;}
        if(data->payload_len%2 ||
            xRingbufferSend(playback,packet,data->payload_len,pdMS_TO_TICKS(3000))!=pdTRUE) {
            fail("Playback stalled. Tap to try again."); return;
        }
        state=SPEAKING; return;
    }
    if(packet_opcode!=0x1 || data->payload_len > 512) {
        ESP_LOGW("ghost_voice","Rejected message opcode=%d payload_len=%d",packet_opcode,(int)data->payload_len);
        fail("Invalid server reply.");return;
    }
    packet[data->payload_len]=0;
    cJSON *json=cJSON_Parse(packet);
    cJSON *type=cJSON_GetObjectItemCaseSensitive(json,"type");
    if(cJSON_IsString(type)) {
        if(!strcmp(type->valuestring,"ready") && state==CONNECTING) {
            continuous_supported=cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(json,"continuous"));
            ESP_LOGW("ghost_voice","Voice ready; continuous=%d follow_up=%d",(int)continuous_supported,(int)follow_up);
            state=LISTENING;
        }
        else if(!strcmp(type->valuestring,"thinking")) state=THINKING;
        else if(!strcmp(type->valuestring,"speaking")) state=SPEAKING;
        else if(!strcmp(type->valuestring,"done")) {
            remote_follow_up=cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(json,"follow_up"));
            if(cJSON_IsTrue(cJSON_GetObjectItemCaseSensitive(json,"stand_down")))
                ESP_LOGW("ghost_voice","Another Ghost device is answering this \"Hey Ghost\"");
            remote_done=true;
        }
        else if(!strcmp(type->valuestring,"card")) take_card(json);
        else if(!strcmp(type->valuestring,"error")) {
            const cJSON *message=cJSON_GetObjectItemCaseSensitive(json,"message");
            fail(cJSON_IsString(message)?message->valuestring:"Ghost voice could not connect. Check the server, then retry.");
        }
    }
    cJSON_Delete(json);
}

static void drain_playback(void)
{
    size_t len;void *item;
    while((item=xRingbufferReceive(playback,&len,0))) vRingbufferReturnItem(playback,item);
}

static bool upload_audio(const int16_t *samples,size_t bytes,unsigned frames)
{
    int64_t began=esp_timer_get_time();
    int sent=esp_websocket_client_send_bin(socket_client,(const char *)samples,bytes,pdMS_TO_TICKS(3000));
    int64_t duration_ms=(esp_timer_get_time()-began)/1000;
    if(sent!=(int)bytes || duration_ms>250) {
        char unused_ssid[33];int rssi;ghost_wifi_status(unused_ssid,sizeof(unused_ssid),&rssi);
        ESP_LOGW("ghost_voice","Upload frames=%u bytes=%u sent=%d duration_ms=%lld wifi_rssi=%d internal_free=%u",
            frames,(unsigned)bytes,sent,(long long)duration_ms,rssi,
            (unsigned)esp_get_free_internal_heap_size());
    }
    // A failed WebSocket write may have sent part of the frame. Never retry it
    // on the same stream, which could duplicate audio or corrupt framing.
    if(sent!=(int)bytes) {fail("Audio upload stalled. Tap to retry.");return false;}
    return true;
}

static void play_task(void *arg)
{
    int16_t stereo[2048];
    while(true) {
        size_t len; void *item=xRingbufferReceiveUpTo(playback,&len,pdMS_TO_TICKS(50),2048);
        // Close the mouth only when speech actually stops (no audio for 50 ms),
        // not after every 64 ms chunk, which made it flicker while talking.
        if(!item) {speech_level=0;continue;}
        if(!abort_turn) {
            bsp_audio_poweramp_enable(true);
            const int16_t *mono=item;
            int64_t energy=0;
            for(size_t i=0;i<len/2;i++) {stereo[2*i]=stereo[2*i+1]=mono[i];energy+=(int64_t)mono[i]*mono[i];}
            int level=len?(int)(sqrtf((float)energy/(len/2))/45.0f):0;
            speech_level=level>100?100:level;
            if(esp_codec_dev_write(speaker,stereo,len*2)!=ESP_OK) fail("Speaker error. Restart Ghost.");
        }
        vRingbufferReturnItem(playback,item);
    }
}

// Idle wake-word microphone path. The board's I2S driver holds only ~90 ms
// of audio (6 x 240-frame DMA buffers), and the recognizer's detect() can
// take 90-120 ms, so reading the microphone from the voice task lost ~5% of
// the audio (0.3.14 log: audio_ms ~4600-4940 per ~5000 ms). A small
// high-priority task now only moves microphone frames into a 0.5 s ring;
// the voice task consumes from the ring at its own pace. It runs only while
// idle-listening for "Hey Ghost"; conversations read the microphone directly.
static RingbufHandle_t mic_ring;
static SemaphoreHandle_t mic_lock;
static atomic_bool mic_capturing;
static atomic_uint mic_dropped;

static void mic_task(void *arg)
{
    static int16_t stereo[640];
    static int16_t mono[320];
    while(true) {
        if(!mic_capturing) {vTaskDelay(pdMS_TO_TICKS(10));continue;}
        xSemaphoreTake(mic_lock,portMAX_DELAY);
        esp_err_t result=mic_capturing?esp_codec_dev_read(microphone,stereo,sizeof(stereo)):ESP_ERR_INVALID_STATE;
        xSemaphoreGive(mic_lock);
        if(result!=ESP_OK) {vTaskDelay(pdMS_TO_TICKS(20));continue;}
        for(int i=0;i<320;i++) mono[i]=stereo[i*2];   // ES7210 first microphone, as before
        if(xRingbufferSend(mic_ring,mono,sizeof(mono),0)!=pdTRUE) mic_dropped++;
    }
}

static void mic_ring_drain(void)
{
    size_t size;void *item;
    while((item=xRingbufferReceiveUpTo(mic_ring,&size,0,sizeof(int16_t)*1600))) vRingbufferReturnItem(mic_ring,item);
}

// Start/stop idle capture. Stopping waits for any in-flight read, so the
// voice task can read the microphone directly straight afterwards.
static void mic_capture(bool on)
{
    if(on==mic_capturing) return;
    if(on) {mic_ring_drain();mic_capturing=true;return;}
    mic_capturing=false;
    xSemaphoreTake(mic_lock,portMAX_DELAY);xSemaphoreGive(mic_lock);
    mic_ring_drain();
}

static void voice_task(void *arg)
{
    char uri[160],headers[200];
    int command;
    // Five 20 ms microphone frames per bounded 100 ms network message.
    // Static storage keeps the larger batch off the voice task's stack.
    static int16_t samples[1600];
    int16_t capture[640];
    int64_t wake_after=0;
    bool idle_monitoring=false;
    float noise_floor=60;
    float recent_peak=0;      // loudest recent speech, for how clearly "Hey Ghost" was heard
    float wake_score=0;
    while(true) {
        bool wake_turn=false;
        if(xQueueReceive(commands,&command,0)!=pdTRUE) {
            bool monitor=(state==IDLE || state==ERROR_STATE) && ghost_wake_enabled() &&
                !ghost_wifi_ui_visible() && ghost_wifi_ready() && esp_timer_get_time()>=wake_after;
            if(!monitor) {
                if(idle_monitoring) {mic_capture(false);ghost_wake_reset();idle_monitoring=false;}
                vTaskDelay(pdMS_TO_TICKS(20));continue;
            }
            if(!idle_monitoring) {ghost_wake_reset();mic_capture(true);idle_monitoring=true;}
            size_t got=0;
            int16_t *chunk=xRingbufferReceiveUpTo(mic_ring,&got,pdMS_TO_TICKS(200),sizeof(int16_t)*320);
            if(!chunk) continue;   // no audio yet; loop re-checks state, commands and Wi-Fi
            int n=(int)(got/sizeof(int16_t));
            int64_t energy=0;
            for(int i=0;i<n;i++) {
                int raw=chunk[i];energy+=(int64_t)raw*raw;
                samples[i]=ghost_wake_gain(raw);   // recognizer copy only: +6 dB, clipped
            }
            vRingbufferReturnItem(mic_ring,chunk);
            static int64_t mic_report_at;
            if(esp_timer_get_time()-mic_report_at>5000000) {
                if(mic_report_at) ESP_LOGW("ghost_mic","Idle capture ring dropped=%u",(unsigned)mic_dropped);
                mic_report_at=esp_timer_get_time();mic_dropped=0;
            }
            if(n<=0) continue;
            float rms=sqrtf((float)energy/n);
            if(rms<noise_floor*2) noise_floor=noise_floor*0.995f+rms*0.005f;
            recent_peak=fmaxf(rms,recent_peak*0.97f);   // ~1 s memory at 20 ms chunks
            if(!ghost_wake_feed(samples,n)) continue;
            // Setup or a saved toggle may have changed during inference.
            if(!ghost_wake_enabled() || ghost_wifi_ui_visible()) continue;
            command=1;wake_turn=true;
            // dB above this microphone's own background noise: quiet and loud mics compare fairly.
            wake_score=20.0f*log10f(fmaxf(recent_peak,1.0f)/fmaxf(noise_floor,1.0f));
            recent_peak=0;
        }
        if(command!=1) continue;
        mic_capture(false);ghost_wake_reset();idle_monitoring=false;
        if(state!=IDLE && state!=ERROR_STATE) continue;
        if(ghost_wifi_ui_visible()) continue;
        if(!ghost_wifi_ready()) {fail("Wi-Fi disconnected. Reconnecting...");continue;}
        drain_playback(); abort_turn=false; finish_turn=false;remote_done=false;disconnected=false;cert_rejected=false;
        mic_level=0;
        continuous_supported=false;remote_follow_up=false;follow_up=false;
        auto_finish=wake_turn;
        state=CONNECTING;
        // Encrypted, certificate-pinned WSS once the server's certificate is known;
        // never a silent fallback to plain once pinned.
        int tls_port=0;
        connect_secure=ghost_server_pin(voice_pin,sizeof(voice_pin),&tls_port);
        if(connect_secure) {
            char https[160];
            char path[64];
            if(wake_turn) snprintf(path,sizeof(path),"/api/v1/room-voice?continuous=1&wake=%.1f",wake_score);
            else strlcpy(path,"/api/v1/room-voice?continuous=1",sizeof(path));
            if(!ghost_https_url(config.server,tls_port,path,https,sizeof(https))) {
                fail("Ghost Server address is too long.");continue;
            }
            snprintf(uri,sizeof(uri),"wss://%.150s",https+8);
        } else if(wake_turn) snprintf(uri,sizeof(uri),"ws://%.88s/api/v1/room-voice?continuous=1&wake=%.1f",config.server+7,wake_score);
        else snprintf(uri,sizeof(uri),"ws://%.88s/api/v1/room-voice?continuous=1",config.server+7);
        snprintf(headers,sizeof(headers),"Authorization: Bearer %.159s\r\n",config.key);
        esp_websocket_client_config_t ws={.uri=uri,.headers=headers,.disable_auto_reconnect=true,
            .network_timeout_ms=12000,.buffer_size=4096,.task_stack=connect_secure?8192:6144,
            .cert_pem=connect_secure?voice_pin:NULL,.skip_cert_common_name_check=connect_secure};
        connect_started=esp_timer_get_time();
        socket_client=esp_websocket_client_init(&ws);
        if(!socket_client) {fail("Not enough memory to connect.");continue;}
        esp_websocket_register_events(socket_client,WEBSOCKET_EVENT_ANY,websocket_event,NULL);
        if(esp_websocket_client_start(socket_client)!=ESP_OK) fail("Could not open Ghost connection.");
        int64_t started=esp_timer_get_time(),record_started=0;
        int64_t connecting_started=started;
        int64_t next_frame_at=0;
        unsigned frames=0;
        size_t buffered=0;
        int64_t last_speech=0;
        unsigned voiced_frames=0;
        bool sent_stop=false;
        while(!abort_turn) {
            while(xQueueReceive(commands,&command,0)==pdTRUE) {
                if(command==2 && state==LISTENING) finish_turn=true;
                if(command==3) abort_turn=true;
            }
            if(abort_turn) break;
            if(state==LISTENING) {
                if(!record_started) record_started=esp_timer_get_time();
                if(finish_turn || esp_timer_get_time()-record_started>19000000) {
                    state=THINKING;
                    bool flushed=!buffered || upload_audio(samples,buffered*sizeof(samples[0]),frames);
                    buffered=0;
                    if(flushed) {
                        sent_stop=esp_websocket_client_send_text(socket_client,"{\"type\":\"stop\"}",15,pdMS_TO_TICKS(3000))>0;
                        if(!sent_stop) fail("Connection lost. Tap to try again.");
                    }
                } else {
                    // DMA can already contain several frames when recording starts.
                    // Never flush that backlog to the server faster than real time.
                    int64_t wait_us=next_frame_at-esp_timer_get_time();
                    if(wait_us>0) vTaskDelay(pdMS_TO_TICKS((wait_us+999)/1000));
                    int64_t read_started=esp_timer_get_time();
                    next_frame_at=read_started+20000;
                    memset(capture,0,sizeof(capture));
                    esp_err_t read_result=esp_codec_dev_read(microphone,capture,sizeof(capture));
                    int64_t read_us=esp_timer_get_time()-read_started;
                    if(read_result!=ESP_OK) {
                        ESP_LOGW("ghost_voice","Microphone read failed: %d",(int)read_result);
                        fail("Microphone read failed. Restart Ghost.");
                    } else {
                        // ES7210's first physical microphone; avoid summing opposite-phase inputs.
                        int peak=0;int64_t energy=0;
                        for(int i=0;i<320;i++) {
                            int value=capture[i*2];samples[buffered+i]=value;
                            int magnitude=value<0?-value:value;
                            if(magnitude>peak) peak=magnitude;
                            energy+=(int64_t)value*value;
                        }
                        unsigned rms=(unsigned)sqrtf((float)energy/320.0f);
                        if(auto_finish) {
                            int64_t now=esp_timer_get_time();
                            // A cough, a door or the tail of Ghost's own voice is a few
                            // loud frames; real speech is sustained. Only count speech
                            // once ~160 ms of voiced audio has been heard, so room
                            // noise can't keep a follow-up open forever.
                            if(rms>fmaxf(120,noise_floor*2.5f)) {
                                if(voiced_frames<GHOST_SPEECH_MIN_FRAMES) voiced_frames++;
                                if(voiced_frames>=GHOST_SPEECH_MIN_FRAMES) last_speech=now;
                            }
                            if(last_speech && now-last_speech>1300000) finish_turn=true;
                            if(!last_speech && now-record_started>(follow_up?10000000:6000000)) {
                                if(follow_up) {ESP_LOGW("ghost_voice","Conversation ended after quiet");abort_turn=true;}
                                else finish_turn=true;
                            }
                        }
                        // Perceptual speech meter: -50 dBFS is quiet, -18 dBFS is full.
                        float dbfs=20.0f*log10f(fmaxf((float)rms,1.0f)/32768.0f);
                        int meter=(int)((dbfs+50.0f)*100.0f/32.0f);
                        if(meter<0) meter=0;
                        if(meter>100) meter=100;
                        mic_level=(mic_level*2+meter)/3;
                        frames++;
                        buffered+=320;
                        if(buffered==1600) {if(!abort_turn) upload_audio(samples,sizeof(samples),frames);buffered=0;}
                        if(frames==1 || frames%50==0) {
                            char unused_ssid[33];int rssi;ghost_wifi_status(unused_ssid,sizeof(unused_ssid),&rssi);
                            ESP_LOGW("ghost_voice","Capture frames=%u elapsed_ms=%lld last_read_us=%lld peak=%d rms=%u wifi_rssi=%d",frames,
                                (long long)((esp_timer_get_time()-record_started)/1000),(long long)read_us,peak,rms,rssi);
                        }
                    }
                }
            } else vTaskDelay(pdMS_TO_TICKS(10));
            if(remote_done) {
                // A byte ring item may still be inside the codec write call.
                size_t free_space=xRingbufferGetCurFreeSize(playback);
                if(free_space>=64000-64) {
                    vTaskDelay(pdMS_TO_TICKS(150));
                    if(!continuous_supported || !remote_follow_up || abort_turn) break;
                    bsp_audio_poweramp_enable(false);speech_level=0;
                    // Discard microphone DMA backlog/room echo before opening
                    // the next activity, while continuing to honor End.
                    for(int i=0;i<16 && !abort_turn;i++) {
                        while(xQueueReceive(commands,&command,0)==pdTRUE) if(command==3) abort_turn=true;
                        if(!abort_turn && esp_codec_dev_read(microphone,capture,sizeof(capture))!=ESP_OK)
                            fail("Microphone read failed. Restart Ghost.");
                    }
                    if(abort_turn) break;
                    record_started=0;last_speech=0;voiced_frames=0;next_frame_at=0;frames=0;buffered=0;
                    finish_turn=false;remote_done=false;remote_follow_up=false;
                    follow_up=true;auto_finish=true;state=CONNECTING;connecting_started=esp_timer_get_time();
                    static const char start[]="{\"type\":\"start\"}";
                    if(esp_websocket_client_send_text(socket_client,start,sizeof(start)-1,pdMS_TO_TICKS(3000))!=(int)sizeof(start)-1)
                        fail("Could not continue conversation. Tap to retry.");
                    else ESP_LOGW("ghost_voice","Opening follow-up on the same voice session");
                }
            }
            if(disconnected && !remote_done && !abort_turn) {fail("Connection ended. Check Ghost Server and retry.");break;}
            if(esp_timer_get_time()-started>(continuous_supported?300000000:100000000) ||
                (state==CONNECTING && esp_timer_get_time()-connecting_started>20000000)) {fail("Ghost timed out. Tap to retry.");break;}
        }
        if(abort_turn) {
            if(state!=ERROR_STATE && esp_websocket_client_is_connected(socket_client)) {
                static const char cancel[]="{\"type\":\"cancel\"}";
                esp_websocket_client_send_text(socket_client,cancel,sizeof(cancel)-1,pdMS_TO_TICKS(1000));
            }
            drain_playback();
        }
        esp_websocket_client_stop(socket_client);
        esp_websocket_client_destroy(socket_client);socket_client=NULL;
        bsp_audio_poweramp_enable(false);
        speech_level=0;auto_finish=false;follow_up=false;wake_after=esp_timer_get_time()+2500000;
        memset(samples,0,sizeof(samples));
        memset(capture,0,sizeof(capture));
        if(cert_rejected) {
            // Ask the server (plain HTTP, like pairing) whether its certificate really changed.
            int same=ghost_server_pin_unchanged();
            ESP_LOGW("ghost_voice","Certificate refused; server still offers the pinned one: %d",same);
            strlcpy(error_text,same==0?"Ghost Server's certificate changed. Re-pair this screen in Setup > Server."
                :"Couldn't reach Ghost Server. Tap to try again.",sizeof(error_text));
            state=ERROR_STATE;cert_rejected=false;
        }
        if(state!=ERROR_STATE) state=IDLE;
    }
}

void app_main(void)
{
    // Do not erase the original NVS partition on initialization failure.
    esp_err_t nvs_result=nvs_flash_init();
    ghost_ota_init();   // a freshly updated version starts on trial (see ghost_ota.h)
    // Same as bsp_display_start(), but the LVGL task is pinned to core 0 so
    // core 1 is left to the voice task (wake recognizer needs most of a core).
    bsp_display_cfg_t display_cfg={.lvgl_port_cfg=ESP_LVGL_PORT_INIT_CONFIG()};
    display_cfg.lvgl_port_cfg.task_affinity=0;
    if(!bsp_display_start_with_config(&display_cfg)) return;
    bsp_display_brightness_set(GHOST_BRIGHT_ON);
    commands=xQueueCreate(4,sizeof(int));
    playback=xRingbufferCreate(64000,RINGBUF_TYPE_BYTEBUF);
    if(!commands || !playback) return;
    bsp_display_lock(0);build_ui();bsp_display_unlock();
    if(nvs_result!=ESP_OK) {status_message("Settings storage error. Original data was not erased.");return;}
    if(!ghost_config_connect(&config,status_message)) return;
    ghost_server_secure_start();
    // Configure the shared bus BEFORE constructing either codec. BSP's default
    // is 22.05 kHz mono, which differs from this application's stereo DMA layout.
    const i2s_std_config_t bus={
        .clk_cfg=I2S_STD_CLK_DEFAULT_CONFIG(16000),
        .slot_cfg=I2S_STD_PHILIP_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT,I2S_SLOT_MODE_STEREO),
        .gpio_cfg={.mclk=BSP_I2S_MCLK,.bclk=BSP_I2S_SCLK,.ws=BSP_I2S_LCLK,
            .dout=BSP_I2S_DOUT,.din=BSP_I2S_DSIN,
            .invert_flags={.mclk_inv=false,.bclk_inv=false,.ws_inv=false}}
    };
    if(bsp_audio_init(&bus)!=ESP_OK) {fail("Audio bus did not initialize.");return;}
    microphone=bsp_audio_codec_microphone_init();speaker=bsp_audio_codec_speaker_init();
    if(!microphone || !speaker) {fail("Audio hardware did not initialize.");return;}
    // Match the official Waveshare codec example's 16 kHz, 16-bit stereo I2S bus.
    esp_codec_dev_sample_info_t audio={.sample_rate=16000,.channel=2,.bits_per_sample=16};
    if(esp_codec_dev_open(speaker,&audio)!=ESP_OK || esp_codec_dev_open(microphone,&audio)!=ESP_OK) {
        fail("Audio format error. Restart Ghost.");return;
    }
    esp_codec_dev_set_in_gain(microphone,30.0f);
    nvs_handle_t audio_settings;uint8_t saved_volume;
    if(nvs_open("ghost_audio",NVS_READONLY,&audio_settings)==ESP_OK) {
        if(nvs_get_u8(audio_settings,"volume",&saved_volume)==ESP_OK && saved_volume<=100)
            output_volume=saved_volume;
        nvs_close(audio_settings);
    }
    if(apply_volume(output_volume)!=ESP_OK) {fail("Speaker volume did not initialize.");return;}
    audio_ready=true;
    status_message("Preparing local Hey Ghost detection...");
    ghost_wake_init(); // Recognition failure leaves manual tap-to-talk available.
    bsp_audio_poweramp_enable(false);
    mic_ring=xRingbufferCreate(16000,RINGBUF_TYPE_BYTEBUF);   // 0.5 s of 16 kHz mono
    mic_lock=xSemaphoreCreateMutex();
    if(!mic_ring || !mic_lock ||
        // Microphone mover outranks everything on core 1; it only blocks on I2S.
        xTaskCreatePinnedToCore(mic_task,"ghost_mic",3072,NULL,6,NULL,1)!=pdPASS) {fail("Not enough memory for microphone.");return;}
    if(xTaskCreate(play_task,"ghost_speaker",8192,NULL,5,NULL)!=pdPASS ||
        // Voice (wake word + conversation) owns core 1; LVGL is pinned to core 0
        // (see app_main). Logs: voice on core 1 shared with LVGL -> ~3% wake
        // audio loss but idle animation ~17 fps (0.3.11); voice on core 0 ->
        // smooth animation but 8-15% wake audio loss (0.3.12, core 0 also
        // carries Wi-Fi and the RGB panel refresh).
        xTaskCreatePinnedToCore(voice_task,"ghost_voice",16384,NULL,5,NULL,1)!=pdPASS) {fail("Not enough memory for voice.");return;}
    // Hats for Guard / Unplugged: stack in PSRAM, so internal RAM stays with audio and Wi-Fi.
    if(xTaskCreatePinnedToCoreWithCaps(modes_task,"ghost_modes",8192,NULL,2,NULL,0,MALLOC_CAP_SPIRAM)!=pdPASS)
        ESP_LOGW("ghost_modes","No memory for the modes task; hats stay off.");
    state=IDLE;
}
