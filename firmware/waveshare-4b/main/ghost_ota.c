#include "ghost_ota.h"
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "esp_app_desc.h"
#include "esp_heap_caps.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/sha256.h"

#define TAG "ghost_ota"
#define TRIAL_SECONDS 180         // a new version must reach Ghost Server within this
#define RESTART_AFTER_US (60LL * 60 * 1000000) // up this long and too short of memory to update: start afresh
#define TLS_NEEDS (24*1024)                    // less internal memory than this in one piece, and a connection may not open
#define RETRY_AFTER_US (30LL * 60 * 1000000)   // a failed update is tried again after 30 min

static atomic_bool trial, busy, reached;
static char status[48];
static char failed_version[32];
static bool begun_download;        // this try got as far as receiving something
static int64_t failed_at;

typedef struct {
    char version[32], sha[65], url[200], auth[180];
    char *pem;
    int size;
    bool (*idle)(void);
} job_t;

const char *ghost_ota_version(void) {return esp_app_get_description()->version;}
const char *ghost_ota_status(void) {return status;}

// "0.3.24" < "0.3.25" < "0.4.0"; anything unparsable is never "newer".
static bool newer(const char *offered, const char *mine)
{
    int a[3]={0},b[3]={0};
    if(sscanf(offered,"%d.%d.%d",&a[0],&a[1],&a[2])!=3) return false;
    sscanf(mine,"%d.%d.%d",&b[0],&b[1],&b[2]);
    for(int i=0;i<3;i++) if(a[i]!=b[i]) return a[i]>b[i];
    return false;
}

// Writes to flash, so it has an internal-RAM stack (flash writes can't run on a PSRAM stack).
static void trial_task(void *arg)
{
    for(int i=0;i<TRIAL_SECONDS && !reached;i++) vTaskDelay(pdMS_TO_TICKS(1000));
    if(reached) {
        if(esp_ota_mark_app_valid_cancel_rollback()==ESP_OK) ESP_LOGW(TAG,"Ghost %s kept",ghost_ota_version());
    } else {
        ESP_LOGE(TAG,"New version never reached Ghost Server; going back to the previous one");
        esp_ota_mark_app_invalid_rollback_and_reboot();
    }
    trial=false;
    vTaskDelete(NULL);
}

void ghost_ota_init(void)
{
    const esp_partition_t *running=esp_ota_get_running_partition();
    esp_ota_img_states_t st;
    ESP_LOGW(TAG,"Ghost %s running from %s",ghost_ota_version(),running?running->label:"?");
    if(running && esp_ota_get_state_partition(running,&st)==ESP_OK && st==ESP_OTA_IMG_PENDING_VERIFY) {
        trial=true;
        ESP_LOGW(TAG,"This version is on trial: it stays once it reaches Ghost Server");
        if(xTaskCreate(trial_task,"ghost_trial",3072,NULL,3,NULL)!=pdPASS) {
            trial=false;esp_ota_mark_app_valid_cancel_rollback();   // never strand a screen on a watchdog that can't run
        }
    }
}

// Called from the modes task (PSRAM stack): only flags it; trial_task does the flash write.
void ghost_ota_confirm(void) {reached=true;}

static void set_status(const char *s) {strlcpy(status,s,sizeof(status));}

static bool download(job_t *job)
{
    const esp_partition_t *slot=esp_ota_get_next_update_partition(NULL);
    if(!slot || job->size<=0 || (size_t)job->size>slot->size) {ESP_LOGE(TAG,"No room for this update");return false;}
    esp_http_client_config_t http={.url=job->url,.timeout_ms=15000,.disable_auto_redirect=true,
        .cert_pem=job->pem,.skip_cert_common_name_check=job->pem!=NULL,.buffer_size=4096};
    esp_http_client_handle_t client=esp_http_client_init(&http);
    if(!client) return false;
    esp_http_client_set_header(client,"Authorization",job->auth);
    bool ok=false;esp_ota_handle_t ota=0;bool begun=false;
    unsigned char *buf=heap_caps_malloc(4096,MALLOC_CAP_SPIRAM);
    mbedtls_sha256_context sha;mbedtls_sha256_init(&sha);mbedtls_sha256_starts(&sha,0);
    if(!buf || esp_http_client_open(client,0)!=ESP_OK || esp_http_client_fetch_headers(client)<0 ||
        esp_http_client_get_status_code(client)!=200) {ESP_LOGE(TAG,"Download didn't start");goto done;}
    if(esp_ota_begin(slot,job->size,&ota)!=ESP_OK) {ESP_LOGE(TAG,"Couldn't prepare the spare slot");goto done;}
    begun=begun_download=true;
    int got=0,shown=-1;
    while(got<job->size) {
        if(job->idle && !job->idle()) {ESP_LOGW(TAG,"Someone's talking to Ghost; update postponed");goto done;}
        int n=esp_http_client_read(client,(char*)buf,4096);
        if(n<=0) {ESP_LOGE(TAG,"Download stopped at %d of %d",got,job->size);goto done;}
        if(got+n>job->size) {ESP_LOGE(TAG,"Server sent more than promised");goto done;}
        mbedtls_sha256_update(&sha,buf,n);
        if(esp_ota_write(ota,buf,n)!=ESP_OK) {ESP_LOGE(TAG,"Flash write failed");goto done;}
        got+=n;
        int pct=(int)(got*100LL/job->size);
        if(pct/5!=shown) {shown=pct/5;snprintf(status,sizeof(status),"Updating Ghost %d%%",pct);}
    }
    unsigned char digest[32];char hex[65];
    mbedtls_sha256_finish(&sha,digest);
    for(int i=0;i<32;i++) sprintf(hex+i*2,"%02x",digest[i]);
    if(strcasecmp(hex,job->sha)) {ESP_LOGE(TAG,"Checksum doesn't match; update thrown away");goto done;}
    // esp_ota_end checks the image, and its signature (CONFIG_SECURE_SIGNED_ON_UPDATE_NO_SECURE_BOOT).
    esp_err_t end=esp_ota_end(ota);begun=false;
    if(end!=ESP_OK) {ESP_LOGE(TAG,"Update rejected: %s",esp_err_to_name(end));goto done;}
    if(esp_ota_set_boot_partition(slot)!=ESP_OK) {ESP_LOGE(TAG,"Couldn't select the new version");goto done;}
    ok=true;
done:
    if(begun) esp_ota_abort(ota);
    mbedtls_sha256_free(&sha);
    free(buf);
    esp_http_client_cleanup(client);
    return ok;
}

static void ota_task(void *arg)
{
    job_t *job=arg;
    // Wait for a quiet moment: nobody talking for a little while.
    for(int quiet=0;quiet<10;) {vTaskDelay(pdMS_TO_TICKS(1000));quiet=job->idle && !job->idle()?0:quiet+1;}
    ESP_LOGW(TAG,"Updating Ghost %s -> %s (%d bytes)",ghost_ota_version(),job->version,job->size);
    set_status("Updating Ghost...");
    begun_download=false;
    if(download(job)) {
        set_status("Update installed. Restarting...");
        ESP_LOGW(TAG,"Ghost %s installed; restarting into it",job->version);
        vTaskDelay(pdMS_TO_TICKS(1500));
        esp_restart();
    }
    if(!begun_download && esp_timer_get_time()>RESTART_AFTER_US && (!job->idle || job->idle()) &&
        heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL)<TLS_NEEDS) {
        ESP_LOGE(TAG,"The download couldn't start; restarting to try again");
        esp_restart();
    }
    strlcpy(failed_version,job->version,sizeof(failed_version));
    failed_at=esp_timer_get_time();
    set_status("");
    free(job->pem);free(job);
    busy=false;
    vTaskDelete(NULL);
}

void ghost_ota_offer(const char *version, const char *sha256_hex, int size, const char *url,
                     const char *auth, const char *pem, bool (*idle)(void))
{
    if(!version || !sha256_hex || strlen(sha256_hex)!=64 || !url || !auth) return;
    if(trial || !newer(version,ghost_ota_version())) return;   // finish the trial first
    if(!strcmp(version,failed_version) && esp_timer_get_time()-failed_at<RETRY_AFTER_US) return;
    if(atomic_exchange(&busy,true)) return;
    job_t *job=heap_caps_calloc(1,sizeof(*job),MALLOC_CAP_SPIRAM);
    if(!job) {busy=false;return;}
    strlcpy(job->version,version,sizeof(job->version));strlcpy(job->sha,sha256_hex,sizeof(job->sha));
    strlcpy(job->url,url,sizeof(job->url));strlcpy(job->auth,auth,sizeof(job->auth));
    job->pem=pem?strdup(pem):NULL;job->size=size;job->idle=idle;
    // Internal-RAM stack: the task writes flash. It only exists while an update runs.
    if(xTaskCreatePinnedToCore(ota_task,"ghost_ota",6144,job,2,NULL,0)!=pdPASS) {
        // After days of running there may be no piece of internal memory big enough left. A fresh start has it, and
        // the update is offered again a few seconds later. Never soon after starting, so it can't go round and round.
        bool quiet=idle && idle();
        ESP_LOGE(TAG,"No memory to update%s",quiet?"; restarting to make room":"");
        free(job->pem);free(job);busy=false;
        if(quiet && esp_timer_get_time()>RESTART_AFTER_US) esp_restart();
    }
}
