/* Live voice: a call from this Echo to the Live Voice app in Home Assistant.
 *
 * Home Assistant's action "talk" brings a call token (only an action marked "calls" has one) and a one-time key
 * the app made.  The plugin connects to the app (the server on its card, TCP 16900), sends "LIVE1 <key>\n",
 * places the call and moves the call's audio both ways: 20 ms frames of 16 kHz mono s16le, 640 bytes each, with
 * no header.  The call keeps the Echo's microphone open, behind its echo suppressor, while the reply plays, so
 * speaking interrupts the reply.  Either side ends it: the app closes the connection, or the person here presses
 * the action button or says "hang up".
 *
 * sdk/ is hassmic's plugin SDK (MIT, sdk/LICENSE). */
#include "hassmic_plugin.h"
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#define FRAME_BYTES (HM_CALL_FRAME * 2)
#define KEY_LEN 32
#define OUT_MAX (8 * FRAME_BYTES)       /* 160 ms waiting for the app; a newer frame is dropped beyond that */

static int fd = -1;                     /* the connection to the app while a conversation is on */
static uint32_t seq;
static unsigned char in[FRAME_BYTES], out[OUT_MAX];
static size_t in_len, out_len;
static unsigned long dropped;

/* RESULT: what to tell hassmic (HM_RESULT_*), 0 when the call was never placed or hassmic ended it */
static void hang_up(int result)
{
    if (fd < 0) return;
    hm_unwatch(fd);
    close(fd);
    fd = -1;
    in_len = out_len = 0;
    if (result) hm_call_end(result);
    if (dropped) hm_log("conversation ended; %lu microphone frames dropped (the app read too slowly)", dropped);
    else hm_log("conversation ended");
}

static void flush(void)
{
    while (fd >= 0 && out_len) {
        ssize_t n = write(fd, out, out_len);
        if (n < 0) {
            if (errno != EAGAIN && errno != EINTR) hang_up(HM_RESULT_FAILED);
            return;
        }
        memmove(out, out + n, out_len - (size_t)n);
        out_len -= (size_t)n;
    }
}

/* the app's voice: whole frames to the call, numbered from 0 */
static void readable(void *ctx, int f)
{
    (void)ctx;
    for (;;) {
        ssize_t n = read(f, in + in_len, FRAME_BYTES - in_len);
        if (n == 0) { hang_up(HM_RESULT_HUNG_UP); return; }
        if (n < 0) {
            if (errno != EAGAIN && errno != EINTR) hang_up(HM_RESULT_FAILED);
            return;
        }
        in_len += (size_t)n;
        if (in_len == FRAME_BYTES) {
            int16_t pcm[HM_CALL_FRAME];
            memcpy(pcm, in, FRAME_BYTES);
            hm_call_audio(seq++, pcm);  /* -1 when hassmic's socket is full: the app paces, so the frame is lost */
            in_len = 0;
        }
    }
}

static int is_key(const char *s)
{
    return strlen(s) == KEY_LEN && strspn(s, "0123456789abcdef") == KEY_LEN;
}

static void action(void *ctx, const char *name, int from, const struct hm_arg *args, int n)
{
    char token[33], hello[8 + KEY_LEN];
    int why = 0;
    (void)ctx; (void)from;
    if (strcmp(name, "talk")) return;
    if (fd >= 0) { hm_log("talk: a conversation is already on"); return; }
    if (n < 1 || !is_key(args[0].value)) { hm_log("talk: refused, no valid key"); return; }
    snprintf(token, sizeof token, "%s", hm_action_token());   /* good once, for 10 s */
    fd = hm_connect(0, 0, &why);
    if (fd < 0) { hm_log("talk: the app does not answer (error %d): check the server on this card", why); return; }
    snprintf(hello, sizeof hello, "LIVE1 %s\n", args[0].value);
    memcpy(out, hello, strlen(hello));  /* the first bytes on a new connection: the app reads them before any audio */
    out_len = strlen(hello);
    flush();
    if (fd < 0) return;
    if (hm_call_out(token, "Live voice", &why)) {
        hm_log("talk: the Echo did not place the call (error %d: busy, or the microphones are off)", why);
        hang_up(0);
        return;
    }
    if (hm_watch(fd, readable) || hm_call_live("", &why)) {
        hm_log("talk: the call did not go live (error %d)", why);
        hang_up(HM_RESULT_FAILED);
        return;
    }
    seq = 0;
    dropped = 0;
    hm_log("conversation on");
}

/* the room's microphone: one frame every 20 ms while the call is live */
static void call_audio(void *ctx, uint32_t s, const int16_t *pcm, int n)
{
    (void)ctx; (void)s;
    if (fd < 0 || n != HM_CALL_FRAME) return;
    if (out_len + FRAME_BYTES > OUT_MAX) dropped++;
    else { memcpy(out + out_len, pcm, FRAME_BYTES); out_len += FRAME_BYTES; }
    flush();
}

/* hassmic ended the call (the button, "hang up", the plugin stopped): close the app's side */
static void call_hangup(void *ctx, int why)
{
    (void)ctx; (void)why;
    hang_up(0);
}

static void stop(void *ctx)
{
    (void)ctx;
    hang_up(0);
}

int main(void)
{
    static const struct hm_callbacks cb = {
        .action = action, .call_audio = call_audio, .call_hangup = call_hangup, .stop = stop,
    };
    return hm_run(&cb, NULL) ? 1 : 0;
}
