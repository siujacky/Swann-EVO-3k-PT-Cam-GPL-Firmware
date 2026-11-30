/* SPDX-License-Identifier: MIT */
/*
 * motor.c - IR requests to motor.ko: "6 1" (IR-cut out, IR LED on) / "6 0" on /dev/stepper0,
 * 3 bytes without a newline, as the stock app writes them (BRINGUP_SPEC 5.12, NPU_AUDIO_SPEC
 * A.4). motor.ko serialises them with pan/tilt moves and pulses the IR-cut coil itself, so
 * vf-capture never touches GPIO 20/23/24. The write blocks 12.3-13.7 ms in the driver (all 10
 * switches of run1-run3, RUN3_TRACE 4.1): it runs in this thread, never in the ISP thread. A new
 * request replaces one that has not been written yet.
 */
#include "vfc.h"

#include <fcntl.h>

_Atomic int g_ir_state = -1;
static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int want = -1, quit;
static int fd = -1;

static void *motor_thread(void *arg)
{
    (void)arg;
    hw_role("motor");
    pthread_mutex_lock(&mu);
    for (;;) {
        while (want < 0 && !quit)
            pthread_cond_wait(&cv, &mu);
        if (want < 0 && quit)
            break;
        int on = want;
        want = -1;
        pthread_mutex_unlock(&mu);
        if (fd < 0)
            fd = hw_open(XM_DEV_MOTOR, O_RDWR);      /* as the stock app opens it (both recordings) */
        if (fd < 0) {
            LOGW("IR %s: open %s: %s", on ? "on" : "off", XM_DEV_MOTOR, strerror(errno));
        } else {
            const char *cmd = on ? "6 1" : "6 0";
            ssize_t r = hw_write(fd, cmd, 3);
            if (r == 3) {
                atomic_store(&g_ir_state, on);
                LOGI("motor.ko: \"%s\" (IR %s)", cmd, on ? "on" : "off");
            } else {
                LOGW("motor.ko: write \"%s\": %s", cmd, r < 0 ? strerror(errno) : "short write");
            }
        }
        pthread_mutex_lock(&mu);
    }
    pthread_mutex_unlock(&mu);
    if (fd >= 0)
        hw_close(fd);
    fd = -1;
    return NULL;
}

int motor_start(void)
{
    quit = 0;
    if (pthread_create(&G.th_motor, NULL, motor_thread, NULL) != 0)
        return -1;
    G.th_motor_on = 1;
    return 0;
}

int motor_ir(int on)
{
    pthread_mutex_lock(&mu);
    want = on ? 1 : 0;
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&mu);
    return 0;
}

void motor_stop(void)
{
    if (!G.th_motor_on)
        return;
    pthread_mutex_lock(&mu);
    quit = 1;
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&mu);
    pthread_join(G.th_motor, NULL);
    G.th_motor_on = 0;
}
